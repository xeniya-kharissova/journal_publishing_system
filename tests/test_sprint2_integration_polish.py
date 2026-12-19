"""HTTP API tests for Ticket 09b: Sprint 2 integration polish and stale-invitation cleanup."""

import io
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_sample_manuscript_pdf


def _blank_pdf() -> bytes:
    return build_sample_manuscript_pdf()


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str = "Journal of Integration Polish",
    slug: str = "journal-integration-polish",
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": title, "slug": slug},
    )
    assert resp.status_code == 201, resp.text
    journal = resp.json()
    cfg = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
        },
    )
    assert cfg.status_code == 200, cfg.text
    return journal


def _assign_role(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    journal_id: int,
    user_id: int,
    role: str,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_and_submit_manuscript(
    client: TestClient,
    author_headers: dict[str, str],
    *,
    journal_id: int,
    title: str = "Integration Polish Manuscript",
    filename: str = "author_smith_secret.pdf",
) -> dict[str, Any]:
    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": "Detailed abstract for Sprint 2 integration polish testing.",
            "keywords": ["integration", "polish"],
            "co_authors": [
                {
                    "full_name": "Dr. Primary Author",
                    "email": "primary.author@university.edu",
                    "is_corresponding": True,
                }
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    manuscript_id = draft_resp.json()["id"]

    upload_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=author_headers,
        files={"file": (filename, _blank_pdf(), "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    submit_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/submit",
        headers=author_headers,
        json={"note": "Author submission note containing Dr. Primary Author"},
    )
    assert submit_resp.status_code == 200, submit_resp.text
    return submit_resp.json()


def test_cors_exposes_content_disposition_on_cross_origin_pdf_download(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="cors-download-journal")
    author = register_user(email="cors.author@uni.edu", full_name="Dr. CORS Author")
    author_headers = auth_headers_for(email=author["email"])
    chief = register_user(email="cors.chief@uni.edu", full_name="Prof. CORS Chief")
    chief_headers = auth_headers_for(email=chief["email"])
    reviewer = register_user(email="cors.reviewer@uni.edu", full_name="Dr. CORS Reviewer")
    reviewer_headers = auth_headers_for(email=reviewer["email"])

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    ms = _create_and_submit_manuscript(
        client,
        author_headers,
        journal_id=journal["id"],
        filename="smith_identifying_draft.pdf",
    )
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/desk-review", headers=chief_headers).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=chief_headers).status_code == 200

    inv = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": reviewer["id"]},
    )
    assert inv.status_code == 201, inv.text
    inv_id = inv.json()["id"]
    assert client.post(f"/api/v1/review-invitations/{inv_id}/accept", headers=reviewer_headers).status_code == 200

    # Cross-origin download by author exposes Content-Disposition with original filename
    author_dl = client.get(
        f"/api/v1/manuscripts/{ms['id']}/versions/1/download",
        headers={**author_headers, "Origin": "http://localhost:5173"},
    )
    assert author_dl.status_code == 200, author_dl.text
    assert author_dl.headers.get("access-control-allow-origin") == "http://localhost:5173"
    exposed = [h.strip().lower() for h in author_dl.headers.get("access-control-expose-headers", "").split(",")]
    assert "content-disposition" in exposed
    assert "smith_identifying_draft.pdf" in author_dl.headers.get("content-disposition", "")

    # Cross-origin download by double-anonymous reviewer exposes Content-Disposition with anonymized filename
    reviewer_dl = client.get(
        f"/api/v1/manuscripts/{ms['id']}/versions/1/download",
        headers={**reviewer_headers, "Origin": "http://localhost:5173"},
    )
    assert reviewer_dl.status_code == 200, reviewer_dl.text
    assert reviewer_dl.headers.get("access-control-allow-origin") == "http://localhost:5173"
    exposed_rev = [h.strip().lower() for h in reviewer_dl.headers.get("access-control-expose-headers", "").split(",")]
    assert "content-disposition" in exposed_rev
    assert f'filename="manuscript_{ms["id"]}_v1.pdf"' in reviewer_dl.headers.get("content-disposition", "")


def test_editorial_decision_cancels_open_invitations_and_exposes_manuscript_status(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="stale-decision-journal")
    author = register_user(email="dec.author@uni.edu", full_name="Dr. Dec Author")
    author_headers = auth_headers_for(email=author["email"])
    chief = register_user(email="dec.chief@uni.edu", full_name="Prof. Dec Chief")
    chief_headers = auth_headers_for(email=chief["email"])
    rev_completed = register_user(email="dec.rev1@uni.edu", full_name="Dr. Rev Completed")
    rev_completed_headers = auth_headers_for(email=rev_completed["email"])
    rev_accepted = register_user(email="dec.rev2@uni.edu", full_name="Dr. Rev Accepted")
    rev_accepted_headers = auth_headers_for(email=rev_accepted["email"])
    rev_pending = register_user(email="dec.rev3@uni.edu", full_name="Dr. Rev Pending")
    rev_pending_headers = auth_headers_for(email=rev_pending["email"])
    rev_declined = register_user(email="dec.rev4@uni.edu", full_name="Dr. Rev Declined")
    rev_declined_headers = auth_headers_for(email=rev_declined["email"])

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    for rev in (rev_completed, rev_accepted, rev_pending, rev_declined):
        _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev["id"], role="reviewer")

    ms = _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"])
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/desk-review", headers=chief_headers).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=chief_headers).status_code == 200

    inv1 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_completed["id"]},
    ).json()
    assert inv1["manuscript_status"] == "under_review"

    inv2 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_accepted["id"]},
    ).json()
    inv3 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_pending["id"]},
    ).json()
    inv4 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_declined["id"]},
    ).json()

    # Rev1 accepts and submits review -> completed
    assert client.post(f"/api/v1/review-invitations/{inv1['id']}/accept", headers=rev_completed_headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv1['id']}/review",
            headers=rev_completed_headers,
            json={
                "originality_score": 4,
                "methodology_score": 4,
                "clarity_score": 4,
                "significance_score": 4,
                "recommendation": "minor_revision",
                "comments_to_author": "Solid paper, minor edits needed.",
            },
        ).status_code
        == 201
    )
    # Rev2 accepts without submitting -> accepted
    assert client.post(f"/api/v1/review-invitations/{inv2['id']}/accept", headers=rev_accepted_headers).status_code == 200
    # Rev3 stays pending
    # Rev4 declines -> declined
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv4['id']}/decline",
            headers=rev_declined_headers,
            json={"decline_reason": "Out of scope"},
        ).status_code
        == 200
    )

    # Confirm pending reviewer sees 1 pending invitation before decision
    pre_pending = client.get("/api/v1/review-invitations?status=pending", headers=rev_pending_headers)
    assert pre_pending.status_code == 200
    assert pre_pending.json()["total"] == 1
    assert pre_pending.json()["items"][0]["manuscript_status"] == "under_review"

    # Issue minor_revision decision -> closes remaining pending/accepted invitations for round 1
    dec_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/decisions",
        headers=chief_headers,
        json={"decision": "minor_revision", "decision_letter": "Please revise section 2."},
    )
    assert dec_resp.status_code == 201, dec_resp.text

    all_invs = client.get(f"/api/v1/manuscripts/{ms['id']}/invitations", headers=chief_headers)
    assert all_invs.status_code == 200
    by_id = {item["id"]: item for item in all_invs.json()}
    assert by_id[inv1["id"]]["status"] == "completed"
    assert by_id[inv2["id"]]["status"] == "cancelled"
    assert by_id[inv3["id"]]["status"] == "cancelled"
    assert by_id[inv4["id"]]["status"] == "declined"
    for item in by_id.values():
        assert item["manuscript_status"] == "revision_requested"

    # Reviewer 3's pending count drops to 0 and detail reflects cancelled + revision_requested
    post_pending = client.get("/api/v1/review-invitations?status=pending", headers=rev_pending_headers)
    assert post_pending.status_code == 200
    assert post_pending.json()["total"] == 0

    inv3_detail = client.get(f"/api/v1/review-invitations/{inv3['id']}", headers=rev_pending_headers)
    assert inv3_detail.status_code == 200
    assert inv3_detail.json()["status"] == "cancelled"
    assert inv3_detail.json()["manuscript_status"] == "revision_requested"

    # Decision when NO open invitations exist (round 2) succeeds cleanly without error
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/versions",
            headers=author_headers,
            files={"file": ("revised_v2.pdf", _blank_pdf(), "application/pdf")},
        ).status_code
        == 201
    )
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/resubmit", headers=author_headers).status_code == 200
    reject_r2 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/decisions",
        headers=chief_headers,
        json={"decision": "reject", "decision_letter": "Insufficient revision."},
    )
    assert reject_r2.status_code == 201, reject_r2.text


def test_withdrawal_cancels_open_invitations_and_exposes_manuscript_status(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="stale-withdraw-journal")
    author = register_user(email="wd.author@uni.edu", full_name="Dr. Withdraw Author")
    author_headers = auth_headers_for(email=author["email"])
    chief = register_user(email="wd.chief@uni.edu", full_name="Prof. Withdraw Chief")
    chief_headers = auth_headers_for(email=chief["email"])
    rev_accepted = register_user(email="wd.rev1@uni.edu", full_name="Dr. WD Accepted")
    rev_accepted_headers = auth_headers_for(email=rev_accepted["email"])
    rev_pending = register_user(email="wd.rev2@uni.edu", full_name="Dr. WD Pending")
    rev_pending_headers = auth_headers_for(email=rev_pending["email"])
    rev_declined = register_user(email="wd.rev3@uni.edu", full_name="Dr. WD Declined")
    rev_declined_headers = auth_headers_for(email=rev_declined["email"])

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    for rev in (rev_accepted, rev_pending, rev_declined):
        _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev["id"], role="reviewer")

    ms = _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"])
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/desk-review", headers=chief_headers).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=chief_headers).status_code == 200

    inv1 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_accepted["id"]},
    ).json()
    inv2 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_pending["id"]},
    ).json()
    inv3 = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev_declined["id"]},
    ).json()

    assert client.post(f"/api/v1/review-invitations/{inv1['id']}/accept", headers=rev_accepted_headers).status_code == 200
    assert client.post(f"/api/v1/review-invitations/{inv3['id']}/decline", headers=rev_declined_headers).status_code == 200

    # Author withdraws manuscript -> open pending/accepted invitations become cancelled
    wd_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/withdraw",
        headers=author_headers,
        json={"note": "Withdrawing to submit elsewhere."},
    )
    assert wd_resp.status_code == 200, wd_resp.text
    assert wd_resp.json()["status"] == "withdrawn"

    all_invs = client.get(f"/api/v1/manuscripts/{ms['id']}/invitations", headers=chief_headers)
    assert all_invs.status_code == 200
    by_id = {item["id"]: item for item in all_invs.json()}
    assert by_id[inv1["id"]]["status"] == "cancelled"
    assert by_id[inv2["id"]]["status"] == "cancelled"
    assert by_id[inv3["id"]]["status"] == "declined"
    for item in by_id.values():
        assert item["manuscript_status"] == "withdrawn"

    # Pending reviewer sees 0 pending invitations
    pending_list = client.get("/api/v1/review-invitations?status=pending", headers=rev_pending_headers)
    assert pending_list.status_code == 200
    assert pending_list.json()["total"] == 0


def test_admin_email_logs_recipient_email_supports_case_insensitive_substring_search(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="email-substring-journal")
    chief_alpha = register_user(email="chief.alpha@uni-alpha.edu", full_name="Prof. Alpha")
    chief_beta = register_user(email="chief.beta@uni-beta.edu", full_name="Prof. Beta")
    author = register_user(email="author.sub@uni-gamma.edu", full_name="Dr. Submitter")
    author_headers = auth_headers_for(email=author["email"])

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief_alpha["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief_beta["id"], role="chief_editor")

    # Submitting generates email_logs to both chief_alpha and chief_beta
    _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"])

    # Case-insensitive substring on domain fragment matches only chief_alpha
    # (1 registration verification email + 1 manuscript_submitted email)
    sub_resp = client.get(
        "/api/v1/admin/email-logs",
        headers=admin_headers,
        params={"recipient_email": "UNI-ALPHA"},
    )
    assert sub_resp.status_code == 200, sub_resp.text
    assert sub_resp.json()["total"] == 2
    assert all(
        item["recipient_email"] == "chief.alpha@uni-alpha.edu"
        for item in sub_resp.json()["items"]
    )

    # Substring on local-part fragment matches both chief.* recipients (2 each)
    both_resp = client.get(
        "/api/v1/admin/email-logs",
        headers=admin_headers,
        params={"recipient_email": "chief."},
    )
    assert both_resp.status_code == 200, both_resp.text
    assert both_resp.json()["total"] == 4

    # LIKE wildcard characters (%) are treated literally, not as wildcards
    wildcard_resp = client.get(
        "/api/v1/admin/email-logs",
        headers=admin_headers,
        params={"recipient_email": "%alpha%"},
    )
    assert wildcard_resp.status_code == 200, wildcard_resp.text
    assert wildcard_resp.json()["total"] == 0


def test_user_search_matches_affiliation_alongside_name_and_email(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
) -> None:
    active_quantum = register_user(
        email="alice.r@example.org",
        full_name="Dr. Alice Researcher",
        affiliation="Institute for Quantum Photonics",
    )
    inactive_quantum = register_user(
        email="bob.inactive@example.org",
        full_name="Dr. Bob Inactive",
        affiliation="Institute for Quantum Photonics",
    )
    no_affil = register_user(
        email="carol.none@example.org",
        full_name="Dr. Carol NoAffil",
        affiliation=None,
    )
    assert (
        client.patch(
            f"/api/v1/admin/users/{inactive_quantum['id']}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )

    # Case-insensitive affiliation substring finds active user only
    affil_resp = client.get(
        "/api/v1/users/search",
        headers=admin_headers,
        params={"q": "quantum"},
    )
    assert affil_resp.status_code == 200, affil_resp.text
    assert affil_resp.json()["total"] == 1
    assert affil_resp.json()["items"][0]["id"] == active_quantum["id"]
    assert affil_resp.json()["items"][0]["affiliation"] == "Institute for Quantum Photonics"

    # Existing name/email matching still works for users with affiliation=None
    null_affil_resp = client.get(
        "/api/v1/users/search",
        headers=admin_headers,
        params={"q": "carol.none"},
    )
    assert null_affil_resp.status_code == 200, null_affil_resp.text
    assert null_affil_resp.json()["total"] == 1
    assert null_affil_resp.json()["items"][0]["id"] == no_affil["id"]

    # min_length=2 guard is preserved
    short_resp = client.get(
        "/api/v1/users/search",
        headers=admin_headers,
        params={"q": "q"},
    )
    assert short_resp.status_code == 400
    assert short_resp.json()["code"] == "invalid_search_query"


def test_assigned_editor_name_and_changed_by_name_with_strict_double_anonymous_masking(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="display-names-journal")
    author = register_user(email="dn.author@uni.edu", full_name="Dr. Ada Lovelace")
    author_headers = auth_headers_for(email=author["email"])
    chief = register_user(email="dn.chief@uni.edu", full_name="Prof. Grace Hopper")
    chief_headers = auth_headers_for(email=chief["email"])
    editor = register_user(email="dn.editor@uni.edu", full_name="Dr. Alan Turing")
    editor_headers = auth_headers_for(email=editor["email"])
    reviewer = register_user(email="dn.reviewer@uni.edu", full_name="Dr. Claude Shannon")
    reviewer_headers = auth_headers_for(email=reviewer["email"])

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    ms = _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"])
    assert ms["assigned_editor_id"] is None
    assert ms["assigned_editor_name"] is None

    # Assign Handling Editor -> assigned_editor_name populated everywhere
    assigned_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/assign-editor",
        headers=chief_headers,
        json={"editor_id": editor["id"]},
    )
    assert assigned_resp.status_code == 200, assigned_resp.text
    assert assigned_resp.json()["assigned_editor_id"] == editor["id"]
    assert assigned_resp.json()["assigned_editor_name"] == "Dr. Alan Turing"

    my_list = client.get("/api/v1/manuscripts", headers=author_headers)
    assert my_list.status_code == 200
    assert my_list.json()["items"][0]["assigned_editor_name"] == "Dr. Alan Turing"

    queue_list = client.get(f"/api/v1/journals/{journal['id']}/manuscripts", headers=chief_headers)
    assert queue_list.status_code == 200
    assert queue_list.json()["items"][0]["assigned_editor_name"] == "Dr. Alan Turing"

    # Handling Editor advances manuscript to under_review and invites reviewer
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/desk-review",
            headers=editor_headers,
            json={"note": "Starting desk review."},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/advance-to-review",
            headers=editor_headers,
            json={"note": "Advancing to peer review."},
        ).status_code
        == 200
    )
    inv = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=editor_headers,
        json={"reviewer_id": reviewer["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{inv['id']}/accept", headers=reviewer_headers).status_code == 200

    # Author & editor see unmasked changed_by_name in status history
    for headers in (author_headers, editor_headers, admin_headers):
        hist_resp = client.get(f"/api/v1/manuscripts/{ms['id']}/status-history", headers=headers)
        assert hist_resp.status_code == 200, hist_resp.text
        entries = hist_resp.json()
        assert len(entries) == 3
        assert entries[0]["changed_by_id"] == author["id"]
        assert entries[0]["changed_by_name"] == "Dr. Ada Lovelace"
        assert entries[1]["changed_by_id"] == editor["id"]
        assert entries[1]["changed_by_name"] == "Dr. Alan Turing"
        assert entries[2]["changed_by_id"] == editor["id"]
        assert entries[2]["changed_by_name"] == "Dr. Alan Turing"

    # Under double_anonymous (default), reviewer sees assigned_editor_name on manuscript
    # but changed_by_id, changed_by_name, and note are STRICTLY masked to None in status history
    rev_ms = client.get(f"/api/v1/manuscripts/{ms['id']}", headers=reviewer_headers)
    assert rev_ms.status_code == 200
    assert rev_ms.json()["submitter_id"] is None
    assert rev_ms.json()["co_authors"] == []
    assert rev_ms.json()["assigned_editor_name"] == "Dr. Alan Turing"

    rev_hist_da = client.get(f"/api/v1/manuscripts/{ms['id']}/status-history", headers=reviewer_headers)
    assert rev_hist_da.status_code == 200, rev_hist_da.text
    assert len(rev_hist_da.json()) == 3
    for entry in rev_hist_da.json():
        assert entry["changed_by_id"] is None
        assert entry["changed_by_name"] is None
        assert entry["note"] is None

    # Under single_anonymous, reviewer sees unmasked changed_by_name
    cfg_resp = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=chief_headers,
        json={"anonymity_mode": "single_anonymous"},
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    rev_hist_sa = client.get(f"/api/v1/manuscripts/{ms['id']}/status-history", headers=reviewer_headers)
    assert rev_hist_sa.status_code == 200, rev_hist_sa.text
    assert rev_hist_sa.json()[0]["changed_by_id"] == author["id"]
    assert rev_hist_sa.json()[0]["changed_by_name"] == "Dr. Ada Lovelace"
    assert rev_hist_sa.json()[0]["note"] is not None


def test_journal_manuscripts_unassigned_only_filter_pagination_and_conflict(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="unassigned-queue-journal")
    author = register_user(email="uq.author@uni.edu", full_name="Dr. UQ Author")
    author_headers = auth_headers_for(email=author["email"])
    chief = register_user(email="uq.chief@uni.edu", full_name="Prof. UQ Chief")
    chief_headers = auth_headers_for(email=chief["email"])
    editor = register_user(email="uq.editor@uni.edu", full_name="Dr. UQ Editor")
    editor_headers = auth_headers_for(email=editor["email"])

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")

    # 1 draft (must never appear in queue) + 3 submitted manuscripts
    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal["id"],
            "title": "Private Draft",
            "abstract": "Draft abstract.",
            "keywords": ["draft"],
            "co_authors": [],
        },
    )
    assert draft_resp.status_code == 201

    ms_assigned = _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"], title="Assigned Paper")
    ms_unassigned_1 = _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"], title="Unassigned Paper 1")
    ms_unassigned_2 = _create_and_submit_manuscript(client, author_headers, journal_id=journal["id"], title="Unassigned Paper 2")

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_assigned['id']}/assign-editor",
            headers=chief_headers,
            json={"editor_id": editor["id"]},
        ).status_code
        == 200
    )

    # Chief Editor with unassigned_only=true sees only the 2 unassigned submitted manuscripts with accurate pagination
    page1 = client.get(
        f"/api/v1/journals/{journal['id']}/manuscripts",
        headers=chief_headers,
        params={"unassigned_only": "true", "page": 1, "page_size": 1},
    )
    assert page1.status_code == 200, page1.text
    assert page1.json()["total"] == 2
    assert len(page1.json()["items"]) == 1
    assert page1.json()["items"][0]["assigned_editor_id"] is None

    page2 = client.get(
        f"/api/v1/journals/{journal['id']}/manuscripts",
        headers=chief_headers,
        params={"unassigned_only": "true", "page": 2, "page_size": 1},
    )
    assert page2.status_code == 200, page2.text
    assert page2.json()["total"] == 2
    assert len(page2.json()["items"]) == 1
    returned_ids = {page1.json()["items"][0]["id"], page2.json()["items"][0]["id"]}
    assert returned_ids == {ms_unassigned_1["id"], ms_unassigned_2["id"]}

    # System Admin also gets the same unassigned-only results
    admin_unassigned = client.get(
        f"/api/v1/journals/{journal['id']}/manuscripts",
        headers=admin_headers,
        params={"unassigned_only": "true"},
    )
    assert admin_unassigned.status_code == 200, admin_unassigned.text
    assert admin_unassigned.json()["total"] == 2
    assert {item["id"] for item in admin_unassigned.json()["items"]} == {
        ms_unassigned_1["id"],
        ms_unassigned_2["id"],
    }

    # Combining unassigned_only=true with assigned_editor_id returns 400 Bad Request
    for headers in (chief_headers, admin_headers, editor_headers):
        conflict_resp = client.get(
            f"/api/v1/journals/{journal['id']}/manuscripts",
            headers=headers,
            params={"unassigned_only": "true", "assigned_editor_id": editor["id"]},
        )
        assert conflict_resp.status_code == 400, conflict_resp.text
        body = conflict_resp.json()
        assert body["code"] == "conflicting_queue_filters"
        assert "message" in body
        assert "details" in body

    # Non-chief Handling Editor with unassigned_only=true receives clean empty paginated result
    he_unassigned = client.get(
        f"/api/v1/journals/{journal['id']}/manuscripts",
        headers=editor_headers,
        params={"unassigned_only": "true"},
    )
    assert he_unassigned.status_code == 200, he_unassigned.text
    assert he_unassigned.json() == {
        "page": 1,
        "page_size": 20,
        "total": 0,
        "items": [],
    }

    # Non-chief Handling Editor with default unassigned_only=false still sees assigned manuscript
    he_default = client.get(
        f"/api/v1/journals/{journal['id']}/manuscripts",
        headers=editor_headers,
    )
    assert he_default.status_code == 200, he_default.text
    assert he_default.json()["total"] == 1
    assert he_default.json()["items"][0]["id"] == ms_assigned["id"]
