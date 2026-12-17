"""HTTP API tests for optional Article Processing Charge (APC) invoicing, waivers, and quality gate."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_searchable_pdf


def _setup_journal(
    client: TestClient,
    *,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
    slug: str,
    title: str,
    apc_enabled: bool = True,
    apc_amount_cents: int = 75000,
    apc_currency: str = "USD",
) -> dict[str, Any]:
    journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "issn": "2049-8801",
            "description": "Peer-reviewed journal for APC workflow testing.",
            "scope_keywords": ["open access", "publishing", "peer review"],
            "publisher_name": "Open Academic Press",
            "doi_prefix": "10.5555",
            "apc_enabled": apc_enabled,
            "apc_amount_cents": apc_amount_cents,
            "apc_currency": apc_currency,
        },
    )
    assert journal_resp.status_code == 201, journal_resp.text
    journal = journal_resp.json()

    cfg_resp = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": "double_anonymous",
            "min_reviewers": 1,
            "require_desk_review": False,
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
        },
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    chief = register_user(email=f"chief.{slug}@uni.edu", full_name="Prof. Chief Editor")
    editor = register_user(email=f"editor.{slug}@uni.edu", full_name="Dr. Handling Editor")
    reviewer = register_user(
        email=f"reviewer.{slug}@ext.edu",
        full_name="Dr. External Reviewer",
        affiliation="External Institute",
    )
    author = register_user(
        email=f"author.{slug}@author.edu",
        full_name="Dr. Lead Author",
        affiliation="Author University",
    )
    other_author = register_user(
        email=f"other.{slug}@other.edu",
        full_name="Dr. Other Author",
        affiliation="Other University",
    )

    for user, role in (
        (chief, "chief_editor"),
        (editor, "handling_editor"),
        (reviewer, "reviewer"),
        (author, "author"),
        (other_author, "author"),
    ):
        mem_resp = client.post(
            f"/api/v1/journals/{journal['id']}/members",
            headers=admin_headers,
            json={"user_id": user["id"], "role": role},
        )
        assert mem_resp.status_code == 201, mem_resp.text

    vol_resp = client.post(
        f"/api/v1/journals/{journal['id']}/volumes",
        headers=auth_headers_for(email=chief["email"]),
        json={"number": 1, "year": 2026, "title": "Volume 1 (2026)"},
    )
    assert vol_resp.status_code == 201, vol_resp.text
    volume = vol_resp.json()

    issue_resp = client.post(
        f"/api/v1/journals/{journal['id']}/volumes/{volume['id']}/issues",
        headers=auth_headers_for(email=chief["email"]),
        json={"number": 1, "title": "Issue 1", "status": "published"},
    )
    assert issue_resp.status_code == 201, issue_resp.text

    return {
        "journal": journal,
        "issue": issue_resp.json(),
        "chief": chief,
        "editor": editor,
        "reviewer": reviewer,
        "author": author,
        "other_author": other_author,
        "chief_headers": auth_headers_for(email=chief["email"]),
        "editor_headers": auth_headers_for(email=editor["email"]),
        "reviewer_headers": auth_headers_for(email=reviewer["email"]),
        "author_headers": auth_headers_for(email=author["email"]),
        "other_author_headers": auth_headers_for(email=other_author["email"]),
    }


def _create_accepted_manuscript(
    client: TestClient,
    ctx: dict[str, Any],
    *,
    title: str = "Scalable Open-Access Publishing Systems",
    enter_production: bool = False,
    author_override: dict[str, Any] | None = None,
    author_headers_override: dict[str, str] | None = None,
) -> dict[str, Any]:
    author = author_override or ctx["author"]
    author_headers = author_headers_override or ctx["author_headers"]

    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": ctx["journal"]["id"],
            "title": title,
            "abstract": "An evaluation of scholarly open-access publication pipelines and peer review.",
            "keywords": ["open access", "peer review", "publishing"],
            "subject_area": "Computer Science",
            "co_authors": [
                {
                    "full_name": author["full_name"],
                    "email": author["email"],
                    "affiliation": author["affiliation"] or "Author University",
                    "is_corresponding": True,
                }
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    manuscript_id = draft_resp.json()["id"]

    pdf_bytes = build_searchable_pdf(
        f"{title}\n\n"
        "Abstract\nAn evaluation of scholarly open-access publication pipelines and peer review.\n\n"
        "1. Introduction\nThis paper presents empirical findings on editorial workflows.\n\n"
        "2. References\n[1] Smith, A. (2024). Open Publishing. Journal of Systems."
    )
    upload_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=author_headers,
        files={"file": ("manuscript.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    submit_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/submit",
        headers=author_headers,
    )
    assert submit_resp.status_code == 200, submit_resp.text

    assign_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["editor"]["id"]},
    )
    assert assign_resp.status_code == 200, assign_resp.text

    advance_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/advance-to-review",
        headers=ctx["editor_headers"],
    )
    assert advance_resp.status_code == 200, advance_resp.text

    inv_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/invitations",
        headers=ctx["editor_headers"],
        json={"reviewer_id": ctx["reviewer"]["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    invitation_id = inv_resp.json()["id"]

    accept_inv_resp = client.post(
        f"/api/v1/review-invitations/{invitation_id}/accept",
        headers=ctx["reviewer_headers"],
    )
    assert accept_inv_resp.status_code == 200, accept_inv_resp.text

    review_resp = client.post(
        f"/api/v1/review-invitations/{invitation_id}/review",
        headers=ctx["reviewer_headers"],
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 5,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Strong contribution, ready for publication.",
        },
    )
    assert review_resp.status_code == 201, review_resp.text

    decision_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/decisions",
        headers=ctx["editor_headers"],
        json={
            "decision": "accept",
            "decision_letter": "Congratulations, your manuscript has been accepted.",
        },
    )
    assert decision_resp.status_code == 201, decision_resp.text

    if enter_production:
        prod_resp = client.post(
            f"/api/v1/manuscripts/{manuscript_id}/production",
            headers=ctx["editor_headers"],
            json={"issue_id": ctx["issue"]["id"], "page_range": "1-12"},
        )
        assert prod_resp.status_code == 200, prod_resp.text
        return prod_resp.json()

    get_resp = client.get(f"/api/v1/manuscripts/{manuscript_id}", headers=author_headers)
    assert get_resp.status_code == 200, get_resp.text
    return get_resp.json()


def test_apc_disabled_journal_skips_invoice_and_publishes_without_gate(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-disabled-j",
        title="Free Open-Access Journal",
        apc_enabled=False,
        apc_amount_cents=0,
        apc_currency="USD",
    )
    ms = _create_accepted_manuscript(client, ctx, enter_production=True)

    # No invoice was automatically generated
    inv_resp = client.get(
        f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
        headers=ctx["author_headers"],
    )
    assert inv_resp.status_code == 404
    assert inv_resp.json()["code"] == "apc_invoice_not_found"

    # Publishing succeeds directly without any APC invoice
    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/publish",
        headers=ctx["editor_headers"],
    )
    assert pub_resp.status_code == 200, pub_resp.text
    assert pub_resp.json()["status"] == "published"
    assert pub_resp.json()["doi"] is not None


def test_apc_enabled_auto_invoice_simulated_payment_receipt_and_publication_gate(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-paid-j",
        title="APC Enabled Journal",
        apc_enabled=True,
        apc_amount_cents=85000,
        apc_currency="EUR",
    )
    ms = _create_accepted_manuscript(client, ctx, enter_production=True)

    # Auto-created pending invoice tied to manuscript and submitting author
    inv_resp = client.get(
        f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
        headers=ctx["author_headers"],
    )
    assert inv_resp.status_code == 200, inv_resp.text
    invoice = inv_resp.json()
    assert invoice["manuscript_id"] == ms["id"]
    assert invoice["journal_id"] == ctx["journal"]["id"]
    assert invoice["payer_user_id"] == ctx["author"]["id"]
    assert invoice["amount_cents"] == 85000
    assert invoice["currency"] == "EUR"
    assert invoice["status"] == "pending"
    assert invoice["invoice_number"].startswith("INV-")
    assert invoice["paid_at"] is None
    assert invoice["receipt_number"] is None

    # Receipt is unavailable before payment
    receipt_before = client.get(
        f"/api/v1/apc-invoices/{invoice['id']}/receipt",
        headers=ctx["author_headers"],
    )
    assert receipt_before.status_code == 409
    assert receipt_before.json()["code"] == "apc_receipt_unavailable"

    # Publication Quality Gate blocks production -> published while invoice is pending
    blocked_pub = client.post(
        f"/api/v1/manuscripts/{ms['id']}/publish",
        headers=ctx["editor_headers"],
    )
    assert blocked_pub.status_code == 409, blocked_pub.text
    assert blocked_pub.json()["code"] == "apc_payment_required"

    # Handling Editor cannot override the APC quality gate
    editor_override = client.post(
        f"/api/v1/manuscripts/{ms['id']}/publish",
        headers=ctx["editor_headers"],
        json={"override_reason": "Handling editor trying to bypass APC"},
    )
    assert editor_override.status_code == 403
    assert editor_override.json()["code"] == "quality_gate_override_forbidden"

    # Author submits simulated payment (pending -> paid)
    pay_resp = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/pay",
        headers=ctx["author_headers"],
    )
    assert pay_resp.status_code == 200, pay_resp.text
    paid_invoice = pay_resp.json()
    assert paid_invoice["status"] == "paid"
    assert paid_invoice["paid_at"] is not None
    assert paid_invoice["paid_by_id"] == ctx["author"]["id"]
    assert paid_invoice["receipt_number"].startswith("RCPT-")

    # Paying an already paid invoice returns 409 Conflict
    double_pay = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/pay",
        headers=ctx["author_headers"],
    )
    assert double_pay.status_code == 409
    assert double_pay.json()["code"] == "invalid_invoice_transition"

    # Author retrieves simulated payment receipt
    receipt_resp = client.get(
        f"/api/v1/apc-invoices/{invoice['id']}/receipt",
        headers=ctx["author_headers"],
    )
    assert receipt_resp.status_code == 200, receipt_resp.text
    receipt = receipt_resp.json()
    assert receipt["invoice_id"] == invoice["id"]
    assert receipt["invoice_number"] == invoice["invoice_number"]
    assert receipt["receipt_number"] == paid_invoice["receipt_number"]
    assert receipt["manuscript_id"] == ms["id"]
    assert receipt["amount_cents"] == 85000
    assert receipt["currency"] == "EUR"
    assert receipt["status"] == "paid"
    assert receipt["payer_email"] == ctx["author"]["email"]

    # Now production -> published succeeds
    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/publish",
        headers=ctx["editor_headers"],
    )
    assert pub_resp.status_code == 200, pub_resp.text
    assert pub_resp.json()["status"] == "published"


def test_apc_waiver_request_chief_editor_approval_and_publish(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-waiver-j",
        title="APC Waiver Journal",
        apc_enabled=True,
        apc_amount_cents=60000,
        apc_currency="USD",
    )
    ms = _create_accepted_manuscript(client, ctx, enter_production=True)
    invoice = client.get(
        f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
        headers=ctx["author_headers"],
    ).json()

    # Author submits waiver request with written justification
    req_resp = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/waiver-request",
        headers=ctx["author_headers"],
        json={"reason": "Unfunded early-career research from a low-income institution."},
    )
    assert req_resp.status_code == 200, req_resp.text
    requested = req_resp.json()
    assert requested["status"] == "pending"
    assert requested["waiver_requested"] is True
    assert "early-career" in requested["waiver_request_reason"]
    assert requested["waiver_requested_at"] is not None

    # Author cannot self-approve waiver
    self_approve = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/waive",
        headers=ctx["author_headers"],
        json={"waiver_reason": "Self-approved"},
    )
    assert self_approve.status_code == 403
    assert self_approve.json()["code"] == "apc_chief_editor_required"

    # Chief Editor approves waiver (pending -> waived)
    waive_resp = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/waive",
        headers=ctx["chief_headers"],
        json={"waiver_reason": "Approved under institutional hardship waiver policy."},
    )
    assert waive_resp.status_code == 200, waive_resp.text
    waived = waive_resp.json()
    assert waived["status"] == "waived"
    assert waived["waiver_reason"] == "Approved under institutional hardship waiver policy."
    assert waived["waived_by_id"] == ctx["chief"]["id"]
    assert waived["waived_at"] is not None

    # Invalid transitions on a waived invoice return 409 Conflict
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/pay",
            headers=ctx["author_headers"],
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/refund",
            headers=ctx["chief_headers"],
            json={"refund_reason": "Cannot refund waived invoice"},
        ).status_code
        == 409
    )

    # Publishing succeeds once waived
    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/publish",
        headers=ctx["editor_headers"],
    )
    assert pub_resp.status_code == 200, pub_resp.text
    assert pub_resp.json()["status"] == "published"


def test_apc_chief_editor_override_on_publish_and_audit_trail(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-override-j",
        title="APC Override Journal",
        apc_enabled=True,
        apc_amount_cents=50000,
        apc_currency="USD",
    )
    ms = _create_accepted_manuscript(client, ctx, enter_production=True)

    # Chief Editor publishes with an audited override_reason even though invoice is pending
    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/publish",
        headers=ctx["chief_headers"],
        json={
            "note": "Fast-track special issue publication.",
            "override_reason": "University consortium invoice billed offline under institutional agreement.",
        },
    )
    assert pub_resp.status_code == 200, pub_resp.text
    published = pub_resp.json()
    assert published["status"] == "published"
    assert published["doi"] is not None

    # Verify override reason is recorded in status-history audit trail
    history_resp = client.get(
        f"/api/v1/manuscripts/{ms['id']}/status-history",
        headers=ctx["chief_headers"],
    )
    assert history_resp.status_code == 200, history_resp.text
    publish_history = [
        entry for entry in history_resp.json() if entry["to_status"] == "published"
    ]
    assert len(publish_history) == 1
    assert "APC quality gate override:" in (publish_history[0]["note"] or "")
    assert "institutional agreement" in (publish_history[0]["note"] or "")


def test_apc_chief_editor_list_filter_mark_paid_refund_and_manual_creation(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-admin-j",
        title="APC Management Journal",
        apc_enabled=True,
        apc_amount_cents=40000,
        apc_currency="USD",
    )
    ms1 = _create_accepted_manuscript(client, ctx, title="Article One", enter_production=True)
    ms2 = _create_accepted_manuscript(client, ctx, title="Article Two", enter_production=False)

    inv1 = client.get(
        f"/api/v1/manuscripts/{ms1['id']}/apc-invoice",
        headers=ctx["chief_headers"],
    ).json()
    inv2 = client.get(
        f"/api/v1/manuscripts/{ms2['id']}/apc-invoice",
        headers=ctx["chief_headers"],
    ).json()

    # Chief Editor marks inv1 as paid
    mark_paid = client.post(
        f"/api/v1/apc-invoices/{inv1['id']}/pay",
        headers=ctx["chief_headers"],
    )
    assert mark_paid.status_code == 200, mark_paid.text
    assert mark_paid.json()["status"] == "paid"
    assert mark_paid.json()["paid_by_id"] == ctx["chief"]["id"]

    # Chief Editor refunds inv1 (paid -> refunded)
    refund_resp = client.post(
        f"/api/v1/apc-invoices/{inv1['id']}/refund",
        headers=ctx["chief_headers"],
        json={"refund_reason": "Duplicate institutional wire transfer."},
    )
    assert refund_resp.status_code == 200, refund_resp.text
    refunded = refund_resp.json()
    assert refunded["status"] == "refunded"
    assert refunded["refund_reason"] == "Duplicate institutional wire transfer."
    assert refunded["refunded_by_id"] == ctx["chief"]["id"]
    assert refunded["refunded_at"] is not None

    # Refunding again returns 409 Conflict
    double_refund = client.post(
        f"/api/v1/apc-invoices/{inv1['id']}/refund",
        headers=ctx["chief_headers"],
    )
    assert double_refund.status_code == 409
    assert double_refund.json()["code"] == "invalid_invoice_transition"

    # Refunded invoice no longer satisfies publication gate
    pub_after_refund = client.post(
        f"/api/v1/manuscripts/{ms1['id']}/publish",
        headers=ctx["editor_headers"],
    )
    assert pub_after_refund.status_code == 409
    assert pub_after_refund.json()["code"] == "apc_payment_required"

    # Chief Editor lists all journal invoices and filters by status
    all_list = client.get(
        f"/api/v1/journals/{ctx['journal']['id']}/apc-invoices",
        headers=ctx["chief_headers"],
    )
    assert all_list.status_code == 200, all_list.text
    assert all_list.json()["total"] == 2

    pending_list = client.get(
        f"/api/v1/journals/{ctx['journal']['id']}/apc-invoices?status=pending",
        headers=ctx["chief_headers"],
    )
    assert pending_list.status_code == 200
    assert pending_list.json()["total"] == 1
    assert pending_list.json()["items"][0]["id"] == inv2["id"]

    refunded_list = client.get(
        f"/api/v1/journals/{ctx['journal']['id']}/apc-invoices?status=refunded",
        headers=ctx["chief_headers"],
    )
    assert refunded_list.status_code == 200
    assert refunded_list.json()["total"] == 1
    assert refunded_list.json()["items"][0]["id"] == inv1["id"]

    # Duplicate manual invoice creation returns 409 Conflict
    dup_create = client.post(
        f"/api/v1/manuscripts/{ms2['id']}/apc-invoice",
        headers=ctx["chief_headers"],
    )
    assert dup_create.status_code == 409
    assert dup_create.json()["code"] == "apc_invoice_already_exists"


def test_apc_manual_invoice_creation_on_disabled_journal_by_chief_editor(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-manual-j",
        title="Manual Invoice Journal",
        apc_enabled=False,
        apc_amount_cents=0,
        apc_currency="USD",
    )
    ms = _create_accepted_manuscript(client, ctx, enter_production=False)

    # Chief Editor explicitly issues an invoice with custom amount/currency
    create_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
        headers=ctx["chief_headers"],
        json={"amount_cents": 25000, "currency": "GBP"},
    )
    assert create_resp.status_code == 201, create_resp.text
    inv = create_resp.json()
    assert inv["amount_cents"] == 25000
    assert inv["currency"] == "GBP"
    assert inv["status"] == "pending"


def test_apc_rbac_and_cross_author_isolation(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx_a = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-rbac-a",
        title="Journal A",
        apc_enabled=True,
        apc_amount_cents=50000,
        apc_currency="USD",
    )
    ctx_b = _setup_journal(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="apc-rbac-b",
        title="Journal B",
        apc_enabled=True,
        apc_amount_cents=50000,
        apc_currency="USD",
    )
    ms = _create_accepted_manuscript(client, ctx_a, enter_production=False)
    invoice = client.get(
        f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
        headers=ctx_a["author_headers"],
    ).json()

    # Another author cannot view, pay, request waiver, waive, or refund
    assert (
        client.get(
            f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
            headers=ctx_a["other_author_headers"],
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/apc-invoices/{invoice['id']}",
            headers=ctx_a["other_author_headers"],
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/pay",
            headers=ctx_a["other_author_headers"],
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/waiver-request",
            headers=ctx_a["other_author_headers"],
            json={"reason": "Not my manuscript"},
        ).status_code
        == 403
    )

    # Submitting author cannot list journal invoices, self-approve waivers, or issue refunds
    assert (
        client.get(
            f"/api/v1/journals/{ctx_a['journal']['id']}/apc-invoices",
            headers=ctx_a["author_headers"],
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/waive",
            headers=ctx_a["author_headers"],
            json={"waiver_reason": "Self-waive"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/refund",
            headers=ctx_a["author_headers"],
        ).status_code
        == 403
    )

    # Chief Editor of Journal B cannot view or manage Journal A's invoices
    assert (
        client.get(
            f"/api/v1/journals/{ctx_a['journal']['id']}/apc-invoices",
            headers=ctx_b["chief_headers"],
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/apc-invoices/{invoice['id']}",
            headers=ctx_b["chief_headers"],
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/waive",
            headers=ctx_b["chief_headers"],
            json={"waiver_reason": "Cross-journal interference"},
        ).status_code
        == 403
    )

    # After author pays, another author still cannot view the receipt and author still cannot refund
    pay_resp = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/pay",
        headers=ctx_a["author_headers"],
    )
    assert pay_resp.status_code == 200
    assert (
        client.get(
            f"/api/v1/apc-invoices/{invoice['id']}/receipt",
            headers=ctx_a["other_author_headers"],
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/apc-invoices/{invoice['id']}/refund",
            headers=ctx_a["author_headers"],
        ).status_code
        == 403
    )
