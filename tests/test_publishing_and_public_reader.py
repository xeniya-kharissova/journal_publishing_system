"""HTTP API tests for Volumes, Issues, Production, Publication (PDF/HTML), DOI minting & Public Search."""

from collections.abc import Callable
import io
from typing import Any

from fastapi.testclient import TestClient


def _build_pdf_with_lines(lines: list[str]) -> bytes:
    """Generate a valid minimal single-page searchable PDF containing extractable ASCII lines."""
    stream_parts = ["BT", "/F1 11 Tf", "50 760 Td", "14 TL"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx == 0:
            stream_parts.append(f"({escaped}) Tj")
        else:
            stream_parts.append(f"T* ({escaped}) Tj")
    stream_parts.append("ET")
    stream = "\n".join(stream_parts).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n"
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\n"
            b"endobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"\nendstream\nendobj\n"
        ),
    ]

    buffer = io.BytesIO()
    buffer.write(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(buffer.tell())
        buffer.write(obj)

    xref_pos = buffer.tell()
    buffer.write(f"xref\n0 {len(offsets)}\n".encode("latin-1"))
    buffer.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buffer.write(f"{offset:010d} 00000 n \n".encode("latin-1"))

    buffer.write(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("latin-1")
    )
    return buffer.getvalue()


def _setup_journal_and_roles(
    client: TestClient,
    *,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
    slug: str = "jcs-pub",
    title: str = "Journal of Computing & Publishing",
    doi_prefix: str = "10.5555",
) -> dict[str, Any]:
    """Create a journal with Chief Editor, Handling Editor, Reviewer, and Author accounts."""
    journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "issn": "2049-3630",
            "description": "Peer-reviewed scholarly journal for computing research.",
            "scope_keywords": ["distributed systems", "algorithms", "publishing"],
            "publisher_name": "Open Academic Press",
            "doi_prefix": doi_prefix,
        },
    )
    assert journal_resp.status_code == 201, journal_resp.text
    journal = journal_resp.json()

    # Configure simple workflow: 1 reviewer, desk review off, automation off for deterministic tests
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
        email=f"reviewer.{slug}@other-uni.edu",
        full_name="Dr. External Reviewer",
        affiliation="External Institute",
    )
    author = register_user(
        email=f"author.{slug}@author-uni.edu",
        full_name="Dr. Lead Author",
        affiliation="Author University",
    )

    for user, role in (
        (chief, "chief_editor"),
        (editor, "handling_editor"),
        (reviewer, "reviewer"),
        (author, "author"),
    ):
        mem_resp = client.post(
            f"/api/v1/journals/{journal['id']}/members",
            headers=admin_headers,
            json={"user_id": user["id"], "role": role},
        )
        assert mem_resp.status_code == 201, mem_resp.text

    return {
        "journal": journal,
        "chief": chief,
        "chief_headers": auth_headers_for(email=chief["email"]),
        "editor": editor,
        "editor_headers": auth_headers_for(email=editor["email"]),
        "reviewer": reviewer,
        "reviewer_headers": auth_headers_for(email=reviewer["email"]),
        "author": author,
        "author_headers": auth_headers_for(email=author["email"]),
    }


def test_volumes_and_issues_crud_uniqueness_and_rbac(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Chief Editor (or Admin) manages volumes and issues; non-Chief-Editors get 403 on writes."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
    )
    journal_id = ctx["journal"]["id"]

    # Non-Chief-Editors (handling_editor, author, reviewer) receive 403 on volume creation
    for headers in (ctx["editor_headers"], ctx["author_headers"], ctx["reviewer_headers"]):
        forbidden = client.post(
            f"/api/v1/journals/{journal_id}/volumes",
            headers=headers,
            json={"number": 1, "year": 2026, "title": "Inaugural Volume"},
        )
        assert forbidden.status_code == 403

    # Chief Editor creates Volume 1
    vol_resp = client.post(
        f"/api/v1/journals/{journal_id}/volumes",
        headers=ctx["chief_headers"],
        json={"number": 1, "year": 2026, "title": "Inaugural Volume"},
    )
    assert vol_resp.status_code == 201, vol_resp.text
    vol = vol_resp.json()
    assert vol["journal_id"] == journal_id
    assert vol["number"] == 1
    assert vol["year"] == 2026
    assert vol["title"] == "Inaugural Volume"

    # Duplicate volume number in same journal returns 409 Conflict
    dup_vol = client.post(
        f"/api/v1/journals/{journal_id}/volumes",
        headers=ctx["chief_headers"],
        json={"number": 1, "year": 2026, "title": "Duplicate"},
    )
    assert dup_vol.status_code == 409
    assert dup_vol.json()["code"] == "duplicate_volume_number"

    # Chief Editor updates Volume 1
    upd_vol = client.patch(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}",
        headers=ctx["chief_headers"],
        json={"title": "Volume 1: Foundations"},
    )
    assert upd_vol.status_code == 200, upd_vol.text
    assert upd_vol.json()["title"] == "Volume 1: Foundations"

    # Handling Editor cannot update volume (403)
    he_upd_vol = client.patch(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}",
        headers=ctx["editor_headers"],
        json={"title": "Unauthorized"},
    )
    assert he_upd_vol.status_code == 403

    # Both Chief Editor and Handling Editor can list volumes
    for headers in (ctx["chief_headers"], ctx["editor_headers"]):
        list_vols = client.get(f"/api/v1/journals/{journal_id}/volumes", headers=headers)
        assert list_vols.status_code == 200
        assert len(list_vols.json()) == 1
        assert list_vols.json()[0]["title"] == "Volume 1: Foundations"

    # Non-Chief-Editor cannot create issue (403)
    he_issue = client.post(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}/issues",
        headers=ctx["editor_headers"],
        json={"number": 1, "title": "Spring Issue"},
    )
    assert he_issue.status_code == 403

    # Chief Editor creates Issue 1 (defaults to draft, published_at is None)
    issue_resp = client.post(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}/issues",
        headers=ctx["chief_headers"],
        json={"number": 1, "title": "Spring Issue"},
    )
    assert issue_resp.status_code == 201, issue_resp.text
    issue = issue_resp.json()
    assert issue["volume_id"] == vol["id"]
    assert issue["number"] == 1
    assert issue["status"] == "draft"
    assert issue["published_at"] is None

    # Duplicate issue number in same volume returns 409 Conflict
    dup_issue = client.post(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}/issues",
        headers=ctx["chief_headers"],
        json={"number": 1, "title": "Duplicate Issue"},
    )
    assert dup_issue.status_code == 409
    assert dup_issue.json()["code"] == "duplicate_issue_number"

    # Chief Editor publishes Issue 1 -> published_at automatically stamped
    pub_issue = client.patch(
        f"/api/v1/journals/{journal_id}/issues/{issue['id']}",
        headers=ctx["chief_headers"],
        json={"status": "published", "title": "Spring 2026 Special Issue"},
    )
    assert pub_issue.status_code == 200, pub_issue.text
    assert pub_issue.json()["status"] == "published"
    assert pub_issue.json()["published_at"] is not None
    assert pub_issue.json()["title"] == "Spring 2026 Special Issue"

    # List issues in volume
    list_issues = client.get(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}/issues",
        headers=ctx["editor_headers"],
    )
    assert list_issues.status_code == 200
    assert len(list_issues.json()) == 1
    assert list_issues.json()[0]["status"] == "published"


def _create_accepted_manuscript(
    client: TestClient,
    ctx: dict[str, Any],
    *,
    title: str = "Deterministic Consensus for Geo-Distributed Ledgers",
    abstract: str = "We present a deterministic consensus protocol achieving sub-second finality across wide-area networks.",
    keywords: list[str] | None = None,
    pdf_lines: list[str] | None = None,
) -> dict[str, Any]:
    """Drive a manuscript cleanly through the real API to accepted status."""
    kw = keywords or ["distributed systems", "consensus", "fault tolerance"]
    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=ctx["author_headers"],
        json={
            "journal_id": ctx["journal"]["id"],
            "title": title,
            "abstract": abstract,
            "keywords": kw,
            "subject_area": "Distributed Computing",
            "co_authors": [
                {
                    "full_name": ctx["author"]["full_name"],
                    "email": ctx["author"]["email"],
                    "affiliation": "Author University",
                    "orcid": "0000-0002-1825-0097",
                    "is_corresponding": True,
                    "user_id": ctx["author"]["id"],
                },
                {
                    "full_name": "Dr. Second CoAuthor",
                    "email": "coauthor@partner-uni.edu",
                    "affiliation": "Partner Institute",
                    "orcid": "0000-0001-5109-3700",
                    "is_corresponding": False,
                },
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    ms_id = draft_resp.json()["id"]

    pdf_bytes = _build_pdf_with_lines(
        pdf_lines
        or [
            title,
            "Abstract",
            abstract,
            "1. Introduction",
            "Consensus algorithms underpin modern replicated state machines in geo-distributed environments.",
            "2. Evaluation",
            "Our experimental evaluation demonstrates deterministic throughput and bounded tail latency.",
        ]
    )
    v1_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=ctx["author_headers"],
        files={"file": ("manuscript_v1.pdf", pdf_bytes, "application/pdf")},
    )
    assert v1_resp.status_code == 201, v1_resp.text

    sub_resp = client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=ctx["author_headers"])
    assert sub_resp.status_code == 200, sub_resp.text

    assign_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["editor"]["id"]},
    )
    assert assign_resp.status_code == 200, assign_resp.text

    adv_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/advance-to-review",
        headers=ctx["editor_headers"],
    )
    assert adv_resp.status_code == 200, adv_resp.text

    inv_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=ctx["editor_headers"],
        json={"reviewer_id": ctx["reviewer"]["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    inv_id = inv_resp.json()["id"]

    acc_inv = client.post(
        f"/api/v1/review-invitations/{inv_id}/accept",
        headers=ctx["reviewer_headers"],
    )
    assert acc_inv.status_code == 200, acc_inv.text

    rev_resp = client.post(
        f"/api/v1/review-invitations/{inv_id}/review",
        headers=ctx["reviewer_headers"],
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 5,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Solid contribution and clear proofs.",
            "confidential_comments_to_editor": "Recommend immediate acceptance.",
        },
    )
    assert rev_resp.status_code == 201, rev_resp.text

    dec_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/decisions",
        headers=ctx["editor_headers"],
        json={
            "decision": "accept",
            "decision_letter": "We are pleased to accept your manuscript for publication.",
        },
    )
    assert dec_resp.status_code == 201, dec_resp.text
    ms_resp = client.get(f"/api/v1/manuscripts/{ms_id}", headers=ctx["editor_headers"])
    assert ms_resp.status_code == 200
    assert ms_resp.json()["status"] == "accepted"
    return ms_resp.json()


def test_production_camera_ready_upload_publish_doi_and_notification(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Accepted -> production -> optional camera-ready PDF -> publish mints DOI & notifies author."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-prod",
        doi_prefix="10.7777",
    )
    other_ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="other-journal",
        title="Other Journal",
        doi_prefix="10.8888",
    )
    ms = _create_accepted_manuscript(client, ctx)
    ms_id = ms["id"]

    # Create Volume & published Issue in target journal, plus an issue in other_journal
    vol = client.post(
        f"/api/v1/journals/{ctx['journal']['id']}/volumes",
        headers=ctx["chief_headers"],
        json={"number": 12, "year": 2026, "title": "Volume 12"},
    ).json()
    issue = client.post(
        f"/api/v1/journals/{ctx['journal']['id']}/volumes/{vol['id']}/issues",
        headers=ctx["chief_headers"],
        json={"number": 2, "title": "Summer Issue", "status": "published"},
    ).json()

    other_vol = client.post(
        f"/api/v1/journals/{other_ctx['journal']['id']}/volumes",
        headers=other_ctx["chief_headers"],
        json={"number": 1, "year": 2026},
    ).json()
    other_issue = client.post(
        f"/api/v1/journals/{other_ctx['journal']['id']}/volumes/{other_vol['id']}/issues",
        headers=other_ctx["chief_headers"],
        json={"number": 1, "status": "published"},
    ).json()

    # Author cannot move manuscript into production (403)
    author_prod = client.post(
        f"/api/v1/manuscripts/{ms_id}/production",
        headers=ctx["author_headers"],
    )
    assert author_prod.status_code == 403

    # Cannot publish directly from accepted without entering production (409)
    premature_pub = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=ctx["editor_headers"],
        json={"issue_id": issue["id"], "page_range": "1-14"},
    )
    assert premature_pub.status_code == 409
    assert premature_pub.json()["code"] == "invalid_status_transition"

    # Assigned Handling Editor moves accepted -> production
    prod_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/production",
        headers=ctx["editor_headers"],
        json={"note": "Entering copyediting and camera-ready layout."},
    )
    assert prod_resp.status_code == 200, prod_resp.text
    assert prod_resp.json()["status"] == "production"

    # Count technical check reports before camera-ready upload
    tc_before = client.get(
        f"/api/v1/manuscripts/{ms_id}/technical-checks",
        headers=ctx["editor_headers"],
    ).json()

    # Author cannot upload during production (403)
    camera_pdf = _build_pdf_with_lines(
        [
            "Deterministic Consensus for Geo-Distributed Ledgers (Camera-Ready)",
            f"By {ctx['author']['full_name']} ({ctx['author']['email']})",
            "1. Introduction",
            "This is the final camera-ready typeset manuscript including author names and emails.",
            "2. Conclusion",
            "Final production proofs verified without triggering double-anonymous leak screening.",
        ]
    )
    author_cam = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=ctx["author_headers"],
        files={"file": ("camera_ready.pdf", camera_pdf, "application/pdf")},
    )
    assert author_cam.status_code == 403

    # Assigned Handling Editor uploads camera-ready PDF v2 (no Double-Anonymous Leak Check triggered)
    cam_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=ctx["editor_headers"],
        files={"file": ("camera_ready_v2.pdf", camera_pdf, "application/pdf")},
    )
    assert cam_resp.status_code == 201, cam_resp.text
    assert cam_resp.json()["version_number"] == 2

    # No additional technical check / leak check was run for camera-ready upload
    tc_after = client.get(
        f"/api/v1/manuscripts/{ms_id}/technical-checks",
        headers=ctx["editor_headers"],
    ).json()
    assert len(tc_after) == len(tc_before)

    # Assigning issue from another journal fails with 400
    bad_issue = client.patch(
        f"/api/v1/manuscripts/{ms_id}/production",
        headers=ctx["editor_headers"],
        json={"issue_id": other_issue["id"], "page_range": "10-22"},
    )
    assert bad_issue.status_code == 400
    assert bad_issue.json()["code"] == "issue_journal_mismatch"

    # Publishing without an assigned issue fails with 400
    no_issue_pub = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=ctx["editor_headers"],
        json={"note": "Trying without issue"},
    )
    assert no_issue_pub.status_code == 400
    assert no_issue_pub.json()["code"] == "issue_required_for_publication"

    # Assign issue and page_range in production
    assign_issue_resp = client.patch(
        f"/api/v1/manuscripts/{ms_id}/production",
        headers=ctx["editor_headers"],
        json={"issue_id": issue["id"], "page_range": "15-32"},
    )
    assert assign_issue_resp.status_code == 200, assign_issue_resp.text
    assert assign_issue_resp.json()["issue_id"] == issue["id"]
    assert assign_issue_resp.json()["page_range"] == "15-32"

    # Publish manuscript -> mints deterministic DOI, sets published_at, logs history, notifies author
    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=ctx["chief_headers"],
        json={"note": "Approved for immediate open-access release."},
    )
    assert pub_resp.status_code == 200, pub_resp.text
    published = pub_resp.json()
    assert published["status"] == "published"
    assert published["published_at"] is not None
    assert published["issue_id"] == issue["id"]
    assert published["page_range"] == "15-32"
    pub_year = int(published["published_at"][:4])
    expected_doi = f"10.7777/jcs-prod.{pub_year}.{ms_id}"
    assert published["doi"] == expected_doi

    # Audit history records accepted -> production -> published
    history = client.get(
        f"/api/v1/manuscripts/{ms_id}/status-history",
        headers=ctx["chief_headers"],
    ).json()
    transitions = [(h["from_status"], h["to_status"]) for h in history]
    assert ("accepted", "production") in transitions
    assert ("production", "published") in transitions

    # Submitting author received manuscript_published notification with minted DOI
    notifs = client.get("/api/v1/notifications", headers=ctx["author_headers"]).json()
    pub_notifs = [n for n in notifs["items"] if n["event_type"] == "manuscript_published"]
    assert len(pub_notifs) == 1
    assert expected_doi in pub_notifs[0]["body"]
    assert pub_notifs[0]["entity_id"] == ms_id

    # Admin email audit log contains the manuscript_published email to author
    email_logs = client.get(
        f"/api/v1/admin/email-logs?recipient_email={ctx['author']['email']}",
        headers=admin_headers,
    ).json()
    assert any(expected_doi in log["body"] for log in email_logs["items"])

    # Publishing again returns 409 Conflict
    dup_pub = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=ctx["chief_headers"],
    )
    assert dup_pub.status_code == 409

    # Reverting an issue with published articles back to draft returns 409 Conflict
    revert_issue = client.patch(
        f"/api/v1/journals/{ctx['journal']['id']}/issues/{issue['id']}",
        headers=ctx["chief_headers"],
        json={"status": "draft"},
    )
    assert revert_issue.status_code == 409
    assert revert_issue.json()["code"] == "issue_has_published_articles"


def test_public_volumes_issues_toc_article_html_pdf_and_privacy(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Unauthenticated readers browse published issues, view auto-HTML & PDF; drafts/unpublished stay 404."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="open-pub",
        title="Open Systems Journal",
        doi_prefix="10.4242",
    )
    journal_id = ctx["journal"]["id"]
    slug = ctx["journal"]["slug"]

    vol1 = client.post(
        f"/api/v1/journals/{journal_id}/volumes",
        headers=ctx["chief_headers"],
        json={"number": 1, "year": 2026, "title": "Annual Volume 1"},
    ).json()
    vol2_draft_only = client.post(
        f"/api/v1/journals/{journal_id}/volumes",
        headers=ctx["chief_headers"],
        json={"number": 2, "year": 2027, "title": "Upcoming Volume 2"},
    ).json()

    pub_issue = client.post(
        f"/api/v1/journals/{journal_id}/volumes/{vol1['id']}/issues",
        headers=ctx["chief_headers"],
        json={"number": 1, "title": "Spring Issue", "status": "published"},
    ).json()
    draft_issue = client.post(
        f"/api/v1/journals/{journal_id}/volumes/{vol1['id']}/issues",
        headers=ctx["chief_headers"],
        json={"number": 2, "title": "Draft Autumn Issue", "status": "draft"},
    ).json()
    client.post(
        f"/api/v1/journals/{journal_id}/volumes/{vol2_draft_only['id']}/issues",
        headers=ctx["chief_headers"],
        json={"number": 1, "title": "Unpublished Future Issue", "status": "draft"},
    )

    # Create two accepted manuscripts: publish one (with XSS-sensitive title chars), keep second unpublished
    ms_pub = _create_accepted_manuscript(
        client,
        ctx,
        title="Formal Verification of <script>alert(1)</script> Distributed Protocols",
        abstract="Rigorous safety proofs for asynchronous consensus networks.",
        keywords=["formal verification", "consensus"],
    )
    ms_unpub = _create_accepted_manuscript(
        client,
        ctx,
        title="Secret Unpublished Manuscript In Production",
        abstract="This article must remain completely hidden until explicitly published.",
        keywords=["confidential"],
    )

    # Move both to production
    client.post(
        f"/api/v1/manuscripts/{ms_pub['id']}/production",
        headers=ctx["editor_headers"],
        json={"issue_id": pub_issue["id"], "page_range": "1-18"},
    )
    client.post(
        f"/api/v1/manuscripts/{ms_unpub['id']}/production",
        headers=ctx["editor_headers"],
        json={"issue_id": pub_issue["id"], "page_range": "19-30"},
    )

    # Upload camera-ready PDF for ms_pub so public PDF & HTML reflect latest version
    camera_pdf = _build_pdf_with_lines(
        [
            "Formal Verification of Distributed Protocols",
            "1. Introduction",
            "Camera-ready paragraph one explaining TLA+ safety invariants in detail.",
            "2. Experimental Results",
            "Camera-ready paragraph two reporting verified latency bounds across five regions.",
        ]
    )
    v2_resp = client.post(
        f"/api/v1/manuscripts/{ms_pub['id']}/versions",
        headers=ctx["editor_headers"],
        files={"file": ("camera_ready_final.pdf", camera_pdf, "application/pdf")},
    )
    assert v2_resp.status_code == 201

    published = client.post(
        f"/api/v1/manuscripts/{ms_pub['id']}/publish",
        headers=ctx["chief_headers"],
    ).json()
    doi = published["doi"]

    # 1. Public volumes endpoint shows only Volume 1 with only pub_issue (draft issues & draft-only volume hidden)
    pub_vols_resp = client.get(f"/api/v1/public/journals/{slug}/volumes")
    assert pub_vols_resp.status_code == 200, pub_vols_resp.text
    pub_vols = pub_vols_resp.json()
    assert len(pub_vols) == 1
    assert pub_vols[0]["id"] == vol1["id"]
    assert len(pub_vols[0]["issues"]) == 1
    assert pub_vols[0]["issues"][0]["id"] == pub_issue["id"]

    # 2. Public issue TOC shows only the published article (ms_unpub in same issue is hidden)
    toc_resp = client.get(f"/api/v1/public/journals/{slug}/issues/{pub_issue['id']}")
    assert toc_resp.status_code == 200, toc_resp.text
    toc = toc_resp.json()
    assert toc["volume_number"] == 1
    assert toc["volume_year"] == 2026
    assert len(toc["articles"]) == 1
    assert toc["articles"][0]["id"] == ms_pub["id"]
    assert toc["articles"][0]["doi"] == doi
    assert toc["articles"][0]["page_range"] == "1-18"

    # Draft issue returns 404 publicly
    assert client.get(f"/api/v1/public/journals/{slug}/issues/{draft_issue['id']}").status_code == 404

    # 3. Public article detail metadata
    detail_resp = client.get(f"/api/v1/public/articles/{ms_pub['id']}")
    assert detail_resp.status_code == 200, detail_resp.text
    detail = detail_resp.json()
    assert detail["doi"] == doi
    assert detail["journal_slug"] == slug
    assert detail["volume_number"] == 1
    assert detail["issue_number"] == 1
    assert detail["page_range"] == "1-18"
    assert len(detail["authors"]) == 2
    assert detail["authors"][0]["orcid"] == "0000-0002-1825-0097"
    assert detail["authors"][0]["affiliation"] == "Author University"
    assert detail["html_url"] == f"/api/v1/public/articles/{ms_pub['id']}/html"
    assert detail["pdf_url"] == f"/api/v1/public/articles/{ms_pub['id']}/pdf"

    # Unpublished manuscript returns 404 on detail, html, and pdf
    assert client.get(f"/api/v1/public/articles/{ms_unpub['id']}").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_unpub['id']}/html").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_unpub['id']}/pdf").status_code == 404

    # 4. Auto-generated server-rendered HTML view (text/html, XSS-escaped, full metadata + extracted_text + PDF link)
    html_resp = client.get(f"/api/v1/public/articles/{ms_pub['id']}/html")
    assert html_resp.status_code == 200, html_resp.text
    assert html_resp.headers["content-type"].startswith("text/html")
    body = html_resp.text
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert doi in body
    assert "0000-0002-1825-0097" in body
    assert "Rigorous safety proofs for asynchronous consensus networks." in body
    assert "Camera-ready paragraph one explaining TLA+ safety invariants in detail." in body
    assert f"/api/v1/public/articles/{ms_pub['id']}/pdf" in body

    # 5. Public PDF download returns latest camera-ready PDF bytes
    pdf_resp = client.get(f"/api/v1/public/articles/{ms_pub['id']}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content == camera_pdf

    # 5b. An article published into a draft issue remains hidden (404) until its issue is published
    ms_draft_issue = _create_accepted_manuscript(
        client,
        ctx,
        title="Early Article Assigned To Draft Issue",
        abstract="Hidden publicly until its parent issue transitions to published.",
        keywords=["early-view"],
    )
    client.post(
        f"/api/v1/manuscripts/{ms_draft_issue['id']}/production",
        headers=ctx["editor_headers"],
        json={"issue_id": draft_issue["id"], "page_range": "1-8"},
    )
    pub_in_draft = client.post(
        f"/api/v1/manuscripts/{ms_draft_issue['id']}/publish",
        headers=ctx["chief_headers"],
    ).json()
    assert pub_in_draft["doi"] != doi
    assert client.get(f"/api/v1/public/articles/{ms_draft_issue['id']}").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_draft_issue['id']}/html").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_draft_issue['id']}/pdf").status_code == 404
    assert client.get("/api/v1/public/articles?q=Early%20Article").json()["total"] == 0

    # Once Chief Editor publishes the draft issue, the article becomes publicly visible
    client.patch(
        f"/api/v1/journals/{journal_id}/issues/{draft_issue['id']}",
        headers=ctx["chief_headers"],
        json={"status": "published"},
    )
    assert client.get(f"/api/v1/public/articles/{ms_draft_issue['id']}").status_code == 200
    assert client.get("/api/v1/public/articles?q=Early%20Article").json()["total"] == 1

    # 6. Deactivating journal hides public volumes, issues, and articles
    client.patch(
        f"/api/v1/journals/{journal_id}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert client.get(f"/api/v1/public/journals/{slug}/volumes").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_pub['id']}").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_pub['id']}/html").status_code == 404
    assert client.get(f"/api/v1/public/articles/{ms_pub['id']}/pdf").status_code == 404


def test_public_article_search_filters_and_pagination(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """GET /api/v1/public/articles searches title, abstract, keywords, DOI, journal_slug, year with pagination."""
    ctx_a = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="alpha-cs",
        title="Alpha CS Journal",
        doi_prefix="10.1111",
    )
    ctx_b = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="beta-bio",
        title="Beta Bio Journal",
        doi_prefix="10.2222",
    )

    vol_a = client.post(
        f"/api/v1/journals/{ctx_a['journal']['id']}/volumes",
        headers=ctx_a["chief_headers"],
        json={"number": 1, "year": 2026},
    ).json()
    issue_a = client.post(
        f"/api/v1/journals/{ctx_a['journal']['id']}/volumes/{vol_a['id']}/issues",
        headers=ctx_a["chief_headers"],
        json={"number": 1, "status": "published"},
    ).json()

    vol_b = client.post(
        f"/api/v1/journals/{ctx_b['journal']['id']}/volumes",
        headers=ctx_b["chief_headers"],
        json={"number": 1, "year": 2026},
    ).json()
    issue_b = client.post(
        f"/api/v1/journals/{ctx_b['journal']['id']}/volumes/{vol_b['id']}/issues",
        headers=ctx_b["chief_headers"],
        json={"number": 1, "status": "published"},
    ).json()

    ms_a = _create_accepted_manuscript(
        client,
        ctx_a,
        title="Zero-Knowledge Proofs for Privacy-Preserving Audits",
        abstract="Cryptographic verification of ledger state using succinct non-interactive arguments.",
        keywords=["cryptography", "zk-snarks"],
    )
    ms_b = _create_accepted_manuscript(
        client,
        ctx_b,
        title="Single-Cell Transcriptomics Pipeline for Oncology",
        abstract="High-throughput genomic sequencing analysis across clinical cohorts.",
        keywords=["genomics", "oncology"],
    )
    # Keep a third manuscript unpublished to verify it never appears in search
    _create_accepted_manuscript(
        client,
        ctx_a,
        title="Unpublished Zero-Knowledge Draft",
        abstract="Should never show up in public search.",
        keywords=["zk-snarks"],
    )

    client.post(
        f"/api/v1/manuscripts/{ms_a['id']}/production",
        headers=ctx_a["editor_headers"],
        json={"issue_id": issue_a["id"], "page_range": "1-10"},
    )
    pub_a = client.post(
        f"/api/v1/manuscripts/{ms_a['id']}/publish",
        headers=ctx_a["chief_headers"],
    ).json()

    client.post(
        f"/api/v1/manuscripts/{ms_b['id']}/production",
        headers=ctx_b["editor_headers"],
        json={"issue_id": issue_b["id"], "page_range": "1-12"},
    )
    pub_b = client.post(
        f"/api/v1/manuscripts/{ms_b['id']}/publish",
        headers=ctx_b["chief_headers"],
    ).json()

    # Base listing returns only the 2 published articles
    all_resp = client.get("/api/v1/public/articles")
    assert all_resp.status_code == 200, all_resp.text
    assert all_resp.json()["total"] == 2

    # Match by title (excludes unpublished article with same title phrase)
    by_title = client.get("/api/v1/public/articles?q=Zero-Knowledge").json()
    assert by_title["total"] == 1
    assert by_title["items"][0]["id"] == ms_a["id"]

    # Match by abstract
    by_abstract = client.get("/api/v1/public/articles?q=genomic%20sequencing").json()
    assert by_abstract["total"] == 1
    assert by_abstract["items"][0]["id"] == ms_b["id"]

    # Match by keyword
    by_kw = client.get("/api/v1/public/articles?q=zk-snarks").json()
    assert by_kw["total"] == 1
    assert by_kw["items"][0]["id"] == ms_a["id"]

    # Match by DOI
    by_doi = client.get(f"/api/v1/public/articles?q={pub_b['doi']}").json()
    assert by_doi["total"] == 1
    assert by_doi["items"][0]["id"] == ms_b["id"]

    # Filter by journal_slug
    by_journal = client.get("/api/v1/public/articles?journal_slug=alpha-cs").json()
    assert by_journal["total"] == 1
    assert by_journal["items"][0]["id"] == ms_a["id"]

    # Filter by year (matching vs non-matching)
    pub_year = int(pub_a["published_at"][:4])
    by_year = client.get(f"/api/v1/public/articles?year={pub_year}").json()
    assert by_year["total"] == 2
    by_old_year = client.get("/api/v1/public/articles?year=1999").json()
    assert by_old_year["total"] == 0
    assert by_old_year["items"] == []

    # Pagination
    paged = client.get("/api/v1/public/articles?page=1&page_size=1").json()
    assert paged["total"] == 2
    assert paged["page"] == 1
    assert paged["page_size"] == 1
    assert len(paged["items"]) == 1
