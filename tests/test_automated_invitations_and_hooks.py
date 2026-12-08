"""HTTP boundary tests for ticket 10b: automated editor/reviewer invitations, preview RBAC, alerts & quorum."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_searchable_pdf


def _make_scholarly_pdf(
    *,
    title: str,
    abstract: str,
    keywords: list[str],
    body_extra: str,
) -> bytes:
    kw_line = ", ".join(keywords)
    text = (
        f"{title}\n\n"
        f"Abstract\n{abstract}\n\n"
        f"Keywords: {kw_line}\n\n"
        f"1. Introduction\n{body_extra}\n\n"
        "2. Methodology and Evaluation\n"
        "Our experimental methodology evaluates system performance, correctness, scalability, "
        "and reproducibility under controlled benchmark workloads across multiple configurations.\n\n"
        "References\n"
        "[1] Lamport, L. (1998). The Part-Time Parliament. ACM TOCS."
    )
    return build_searchable_pdf(text, title_metadata=title)


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    slug: str,
    title: str,
    scope_keywords: list[str] | None = None,
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "scope_keywords": scope_keywords or ["distributed systems", "machine learning"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _assign_role(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    journal_id: int,
    user_id: int,
    role: str,
) -> None:
    resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert resp.status_code == 201, resp.text


def _update_profile(
    client: TestClient,
    headers: dict[str, str],
    **fields: Any,
) -> None:
    resp = client.patch("/api/v1/users/me", headers=headers, json=fields)
    assert resp.status_code == 200, resp.text


def _create_draft_and_upload_v1(
    client: TestClient,
    author_headers: dict[str, str],
    *,
    journal_id: int,
    title: str,
    abstract: str,
    keywords: list[str],
    co_authors: list[dict[str, Any]],
    pdf_body: str | None = None,
) -> dict[str, Any]:
    create_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": abstract,
            "keywords": keywords,
            "subject_area": "Computer Science",
            "co_authors": co_authors,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ms = create_resp.json()

    pdf_bytes = _make_scholarly_pdf(
        title=title,
        abstract=abstract,
        keywords=keywords,
        body_extra=pdf_body or (
            "We evaluate consensus safety, latency bounds, deterministic state replication, "
            "and fault-tolerant quorum protocols across geographically distributed clusters."
        ),
    )
    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions",
        headers=author_headers,
        files={"file": ("paper_v1.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    return ms


def test_workflow_config_automation_defaults_and_update(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """New journals default automation flags to True and SLA response days to 7; Chief Editor can update."""
    journal = _create_journal(
        client,
        admin_headers,
        slug="auto-defaults-j",
        title="Automated Defaults Journal",
    )
    cfg = journal["workflow_config"]
    assert cfg["auto_assign_editor"] is True
    assert cfg["auto_invite_reviewers"] is True
    assert cfg["auto_run_plagiarism_on_submit"] is True
    assert cfg["editor_invitation_sla_days"] == 7
    assert cfg["reviewer_invitation_response_days"] == 7

    chief = register_user(email="chief.cfg@uni.edu", full_name="Chief Cfg", affiliation="Uni A")
    author = register_user(email="author.cfg@uni.edu", full_name="Author Cfg", affiliation="Uni B")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    chief_headers = auth_headers_for(email=chief["email"])
    author_headers = auth_headers_for(email=author["email"])

    # Author cannot update workflow config
    denied = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=author_headers,
        json={"auto_assign_editor": False},
    )
    assert denied.status_code == 403

    # Chief Editor updates toggles and deadlines
    patched = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=chief_headers,
        json={
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
            "editor_invitation_sla_days": 5,
            "reviewer_invitation_response_days": 4,
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["auto_assign_editor"] is False
    assert body["auto_invite_reviewers"] is False
    assert body["auto_run_plagiarism_on_submit"] is False
    assert body["editor_invitation_sla_days"] == 5
    assert body["reviewer_invitation_response_days"] == 4


def test_end_to_end_automated_workflow_preview_fallback_quorum_and_revision(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Full 10b automated lifecycle: submit -> preview RBAC -> decline fallback -> accept -> auto reviewers -> backfill -> quorum -> revision."""
    journal = _create_journal(
        client,
        admin_headers,
        slug="j-auto-e2e",
        title="Journal of Automated Systems",
    )
    jid = journal["id"]

    chief = register_user(email="chief.e2e@uni-c.edu", full_name="Prof. Chief", affiliation="Central Uni")
    editor_coi = register_user(
        email="editor.coi@uni-author.edu",
        full_name="Dr. Conflicted Editor",
        affiliation="Author University",
    )
    editor1 = register_user(
        email="editor1.e2e@uni-e1.edu",
        full_name="Dr. Top Editor",
        affiliation="Editor One Tech",
    )
    editor2 = register_user(
        email="editor2.e2e@uni-e2.edu",
        full_name="Dr. Backup Editor",
        affiliation="Editor Two Tech",
    )
    rev_coi = register_user(
        email="rev.coi@uni-author.edu",
        full_name="Dr. Conflicted Reviewer",
        affiliation="Author University",
    )
    rev1 = register_user(email="rev1.e2e@uni-r1.edu", full_name="Dr. Rev One", affiliation="Rev One Uni")
    rev2 = register_user(email="rev2.e2e@uni-r2.edu", full_name="Dr. Rev Two", affiliation="Rev Two Uni")
    rev3 = register_user(email="rev3.e2e@uni-r3.edu", full_name="Dr. Rev Three", affiliation="Rev Three Uni")
    author = register_user(
        email="author.e2e@uni-author.edu",
        full_name="Dr. Alice Author",
        affiliation="Author University",
    )

    for uid, role in [
        (chief["id"], "chief_editor"),
        (editor_coi["id"], "handling_editor"),
        (editor1["id"], "handling_editor"),
        (editor2["id"], "handling_editor"),
        (rev_coi["id"], "reviewer"),
        (rev1["id"], "reviewer"),
        (rev2["id"], "reviewer"),
        (rev3["id"], "reviewer"),
        (author["id"], "author"),
    ]:
        _assign_role(client, admin_headers, journal_id=jid, user_id=uid, role=role)

    chief_h = auth_headers_for(email=chief["email"])
    ed1_h = auth_headers_for(email=editor1["email"])
    ed2_h = auth_headers_for(email=editor2["email"])
    r1_h = auth_headers_for(email=rev1["email"])
    r2_h = auth_headers_for(email=rev2["email"])
    r3_h = auth_headers_for(email=rev3["email"])
    author_h = auth_headers_for(email=author["email"])

    # Set expertise keywords so ranking order is deterministic: editor1 > editor2; rev1, rev2 > rev3
    _update_profile(client, auth_headers_for(email=editor_coi["email"]), expertise_keywords=["consensus", "distributed systems", "fault tolerance"])
    _update_profile(client, ed1_h, expertise_keywords=["consensus", "distributed systems", "fault tolerance"])
    _update_profile(client, ed2_h, expertise_keywords=["distributed systems"])
    _update_profile(client, auth_headers_for(email=rev_coi["email"]), expertise_keywords=["consensus", "distributed systems", "fault tolerance"])
    _update_profile(client, r1_h, expertise_keywords=["consensus", "distributed systems", "fault tolerance"])
    _update_profile(client, r2_h, expertise_keywords=["consensus", "distributed systems"])
    _update_profile(client, r3_h, expertise_keywords=["software engineering"])

    ms = _create_draft_and_upload_v1(
        client,
        author_h,
        journal_id=jid,
        title="Deterministic Consensus for Fault-Tolerant Distributed Systems",
        abstract="We present a consensus protocol for fault-tolerant distributed systems with low latency.",
        keywords=["consensus", "distributed systems", "fault tolerance"],
        co_authors=[
            {
                "full_name": author["full_name"],
                "email": author["email"],
                "affiliation": author["affiliation"],
                "is_corresponding": True,
                "user_id": author["id"],
            }
        ],
    )
    ms_id = ms["id"]

    # 1. Submit triggers: auto technical check + auto editor invitation (skipping editor_coi) + auto plagiarism check
    submit_resp = client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=author_h)
    assert submit_resp.status_code == 200, submit_resp.text
    assert submit_resp.json()["status"] == "submitted"
    assert submit_resp.json()["assigned_editor_id"] is None

    # Check editor1 received automated pending invitation with flat preview fields
    ed1_invs = client.get("/api/v1/editor-invitations/me?status=pending", headers=ed1_h)
    assert ed1_invs.status_code == 200, ed1_invs.text
    assert ed1_invs.json()["total"] == 1
    inv1 = ed1_invs.json()["items"][0]
    assert inv1["manuscript_id"] == ms_id
    assert inv1["editor_id"] == editor1["id"]
    assert inv1["is_automated"] is True
    assert inv1["invited_by_id"] is None
    assert inv1["status"] == "pending"
    assert inv1["manuscript_title"] == "Deterministic Consensus for Fault-Tolerant Distributed Systems"
    assert "consensus protocol" in inv1["abstract"]
    assert inv1["keywords"] == ["consensus", "distributed systems", "fault tolerance"]
    assert inv1["journal_title"] == "Journal of Automated Systems"
    assert inv1["technical_check_status"] in {"passed", "failed"}
    assert inv1["plagiarism_status"] == "clean"

    # editor1 received editor_invited notification
    ed1_notifs = client.get("/api/v1/notifications", headers=ed1_h).json()["items"]
    assert any(n["event_type"] == "editor_invited" and n["entity_id"] == inv1["id"] for n in ed1_notifs)

    # 2. Pending Editor Read-Only Preview RBAC
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=ed1_h).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/technical-checks", headers=ed1_h).status_code == 200
    plag_preview = client.get(f"/api/v1/manuscripts/{ms_id}/plagiarism-reports", headers=ed1_h)
    assert plag_preview.status_code == 200
    assert len(plag_preview.json()) == 1
    assert plag_preview.json()[0]["checked_by_id"] is None

    # PDF download and editorial actions remain 403 Forbidden until accept
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/1/download", headers=ed1_h).status_code == 403
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=ed1_h).status_code == 403
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=ed1_h).status_code == 403
    assert client.post(f"/api/v1/manuscripts/{ms_id}/versions/1/plagiarism-checks", headers=ed1_h).status_code == 403

    # Uninvited editor2 cannot preview yet
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=ed2_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{ms_id}/plagiarism-reports", headers=ed2_h).status_code == 403

    # Non-invited user cannot respond to inv1
    assert client.post(
        f"/api/v1/editor-invitations/{inv1['id']}/respond",
        headers=ed2_h,
        json={"action": "accept"},
    ).status_code == 403

    # 3. editor1 declines -> automatic fallback to editor2
    dec_resp = client.post(
        f"/api/v1/editor-invitations/{inv1['id']}/respond",
        headers=ed1_h,
        json={"action": "decline", "decline_reason": "Currently at conference"},
    )
    assert dec_resp.status_code == 200, dec_resp.text
    assert dec_resp.json()["status"] == "declined"
    assert dec_resp.json()["decline_reason"] == "Currently at conference"

    # Re-responding to non-pending returns 409
    assert client.post(
        f"/api/v1/editor-invitations/{inv1['id']}/respond",
        headers=ed1_h,
        json={"action": "accept"},
    ).status_code == 409

    # editor1 loses preview access after declining
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=ed1_h).status_code == 403

    # editor2 was automatically invited
    ed2_invs = client.get("/api/v1/editor-invitations/me?status=pending", headers=ed2_h)
    assert ed2_invs.status_code == 200
    assert ed2_invs.json()["total"] == 1
    inv2 = ed2_invs.json()["items"][0]
    assert inv2["editor_id"] == editor2["id"]
    assert inv2["is_automated"] is True

    # 4. editor2 accepts -> assigned + submitted -> desk_review (require_desk_review=True)
    acc_resp = client.post(
        f"/api/v1/editor-invitations/{inv2['id']}/respond",
        headers=ed2_h,
        json={"action": "accept"},
    )
    assert acc_resp.status_code == 200, acc_resp.text
    assert acc_resp.json()["status"] == "accepted"

    ms_after_accept = client.get(f"/api/v1/manuscripts/{ms_id}", headers=ed2_h).json()
    assert ms_after_accept["assigned_editor_id"] == editor2["id"]
    assert ms_after_accept["status"] == "desk_review"

    # editor2 now has PDF download access
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/1/download", headers=ed2_h).status_code == 200

    # Chief Editor sees full editor invitation history; Author / Handling Editor get 403
    hist = client.get(f"/api/v1/manuscripts/{ms_id}/editor-invitations", headers=chief_h)
    assert hist.status_code == 200
    assert [item["status"] for item in hist.json()] == ["declined", "accepted"]
    assert client.get(f"/api/v1/manuscripts/{ms_id}/editor-invitations", headers=author_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{ms_id}/editor-invitations", headers=ed2_h).status_code == 403

    # 5. Human-in-the-loop: editor2 advances to under_review -> auto-invites top-2 COI-free reviewers (rev1, rev2)
    adv_resp = client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=ed2_h)
    assert adv_resp.status_code == 200, adv_resp.text
    assert adv_resp.json()["status"] == "under_review"
    assert adv_resp.json()["current_review_round"] == 1

    r_invs = client.get(f"/api/v1/manuscripts/{ms_id}/invitations", headers=ed2_h).json()
    assert len(r_invs) == 2
    invited_rids = {inv["reviewer_id"] for inv in r_invs}
    assert invited_rids == {rev1["id"], rev2["id"]}
    assert rev_coi["id"] not in invited_rids
    assert all(inv["invited_by_id"] is None for inv in r_invs)

    # Verify double-anonymous safety of reviewer_invited notification
    r1_notifs = client.get("/api/v1/notifications", headers=r1_h).json()["items"]
    r1_inv_notif = next(n for n in r1_notifs if n["event_type"] == "reviewer_invited")
    assert author["full_name"] not in r1_inv_notif["body"]
    assert author["email"] not in r1_inv_notif["body"]

    # 6. rev2 declines -> rev3 automatically backfilled
    inv_r1 = next(inv for inv in r_invs if inv["reviewer_id"] == rev1["id"])
    inv_r2 = next(inv for inv in r_invs if inv["reviewer_id"] == rev2["id"])
    decl_r2 = client.post(
        f"/api/v1/review-invitations/{inv_r2['id']}/decline",
        headers=r2_h,
        json={"decline_reason": "Busy this month"},
    )
    assert decl_r2.status_code == 200, decl_r2.text

    r_invs_after = client.get(f"/api/v1/manuscripts/{ms_id}/invitations", headers=ed2_h).json()
    assert len(r_invs_after) == 3
    inv_r3 = next(inv for inv in r_invs_after if inv["reviewer_id"] == rev3["id"])
    assert inv_r3["status"] == "pending"

    # 7. rev1 and rev3 accept and submit reviews -> reviews_quorum_reached sent once to editor2
    assert client.post(f"/api/v1/review-invitations/{inv_r1['id']}/accept", headers=r1_h).status_code == 200
    assert client.post(f"/api/v1/review-invitations/{inv_r3['id']}/accept", headers=r3_h).status_code == 200

    assert client.post(
        f"/api/v1/review-invitations/{inv_r1['id']}/review",
        headers=r1_h,
        json={
            "originality_score": 5,
            "methodology_score": 4,
            "clarity_score": 4,
            "significance_score": 5,
            "recommendation": "minor_revision",
            "comments_to_author": "Strong protocol; clarify proof.",
        },
    ).status_code == 201

    # Not yet at quorum (1 < 2)
    ed2_notifs_before = client.get("/api/v1/notifications", headers=ed2_h).json()["items"]
    assert not any(n["event_type"] == "reviews_quorum_reached" for n in ed2_notifs_before)

    assert client.post(
        f"/api/v1/review-invitations/{inv_r3['id']}/review",
        headers=r3_h,
        json={
            "originality_score": 3,
            "methodology_score": 4,
            "clarity_score": 4,
            "significance_score": 3,
            "recommendation": "major_revision",
            "comments_to_author": "Add larger cluster benchmark.",
        },
    ).status_code == 201

    ed2_notifs_after = client.get("/api/v1/notifications", headers=ed2_h).json()["items"]
    quorum_notifs = [n for n in ed2_notifs_after if n["event_type"] == "reviews_quorum_reached"]
    assert len(quorum_notifs) == 1
    q_body = quorum_notifs[0]["body"]
    assert "originality=4.00" in q_body
    assert "methodology=4.00" in q_body
    assert "clarity=4.00" in q_body
    assert "significance=4.00" in q_body
    assert "minor_revision=1" in q_body
    assert "major_revision=1" in q_body
    # Human-in-the-loop: manuscript stays under_review (no auto decision)
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=ed2_h).json()["status"] == "under_review"

    # 8. Issue minor_revision -> upload v2 -> resubmit -> auto-plagiarism on v2 + prioritize Round 1 reviewers (rev1, rev3)
    dec_issue = client.post(
        f"/api/v1/manuscripts/{ms_id}/decisions",
        headers=ed2_h,
        json={
            "decision": "minor_revision",
            "decision_letter": "Please address both reviewers' comments.",
        },
    )
    assert dec_issue.status_code == 201, dec_issue.text

    v2_pdf = _make_scholarly_pdf(
        title="Deterministic Consensus for Fault-Tolerant Distributed Systems",
        abstract="We present an improved consensus protocol with cluster benchmarks.",
        keywords=["consensus", "distributed systems", "fault tolerance"],
        body_extra="Expanded evaluation on 64-node geo-distributed clusters with latency histograms.",
    )
    v2_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_h,
        files={"file": ("paper_v2.pdf", v2_pdf, "application/pdf")},
        data={"response_to_reviewers": "Added 64-node benchmarks and clarified proofs."},
    )
    assert v2_resp.status_code == 201, v2_resp.text

    resub_resp = client.post(f"/api/v1/manuscripts/{ms_id}/resubmit", headers=author_h)
    assert resub_resp.status_code == 200, resub_resp.text
    assert resub_resp.json()["current_review_round"] == 2

    # Plagiarism report automatically created for v2
    plag_v2 = client.get(f"/api/v1/manuscripts/{ms_id}/plagiarism-reports?version_number=2", headers=ed2_h).json()
    assert len(plag_v2) == 1

    # Round 2 invitations prioritized rev1 and rev3 (previous round completers)
    r2_invs = client.get(f"/api/v1/manuscripts/{ms_id}/invitations?review_round=2", headers=ed2_h).json()
    assert len(r2_invs) == 2
    assert {inv["reviewer_id"] for inv in r2_invs} == {rev1["id"], rev3["id"]}


def test_editor_accept_when_desk_review_disabled_auto_advances_and_invites_reviewers(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """When require_desk_review=False, accepting EditorInvitation transitions submitted -> under_review and auto-invites reviewers."""
    journal = _create_journal(client, admin_headers, slug="no-desk-auto", title="Direct Review Journal")
    jid = journal["id"]
    assert client.patch(
        f"/api/v1/journals/{jid}/workflow-config",
        headers=admin_headers,
        json={"require_desk_review": False, "min_reviewers": 1},
    ).status_code == 200

    editor = register_user(email="ed.nodesk@uni.edu", full_name="Dr. Direct Ed", affiliation="Uni E")
    reviewer = register_user(email="rev.nodesk@uni.edu", full_name="Dr. Direct Rev", affiliation="Uni R")
    author = register_user(email="auth.nodesk@uni.edu", full_name="Dr. Direct Auth", affiliation="Uni A")
    _assign_role(client, admin_headers, journal_id=jid, user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=jid, user_id=reviewer["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=jid, user_id=author["id"], role="author")

    ed_h = auth_headers_for(email=editor["email"])
    auth_h = auth_headers_for(email=author["email"])

    ms = _create_draft_and_upload_v1(
        client,
        auth_h,
        journal_id=jid,
        title="Direct Peer Review Workflow Validation",
        abstract="Testing direct transition to peer review upon editor acceptance.",
        keywords=["workflow", "peer review"],
        co_authors=[{"full_name": author["full_name"], "email": author["email"], "is_corresponding": True, "user_id": author["id"]}],
    )
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=auth_h).status_code == 200

    inv = client.get("/api/v1/editor-invitations/me?status=pending", headers=ed_h).json()["items"][0]
    acc = client.post(
        f"/api/v1/editor-invitations/{inv['id']}/respond",
        headers=ed_h,
        json={"action": "accept"},
    )
    assert acc.status_code == 200, acc.text

    ms_state = client.get(f"/api/v1/manuscripts/{ms['id']}", headers=ed_h).json()
    assert ms_state["status"] == "under_review"
    assert ms_state["current_review_round"] == 1

    rev_invs = client.get(f"/api/v1/manuscripts/{ms['id']}/invitations", headers=ed_h).json()
    assert len(rev_invs) == 1
    assert rev_invs[0]["reviewer_id"] == reviewer["id"]


def test_plagiarism_flagged_alert_on_high_similarity_and_double_submission(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Auto-plagiarism on submit emits plagiarism_flagged to COI-free Chief Editors and invited Handling Editor."""
    j1 = _create_journal(client, admin_headers, slug="plag-j1", title="Plagiarism Journal One")
    j2 = _create_journal(client, admin_headers, slug="plag-j2", title="Plagiarism Journal Two")

    chief2 = register_user(email="chief2.plag@uni.edu", full_name="Chief Two", affiliation="Uni C2")
    editor2 = register_user(email="editor2.plag@uni.edu", full_name="Editor Two", affiliation="Uni E2")
    author1 = register_user(email="auth1.plag@uni.edu", full_name="Author One", affiliation="Uni A1")
    author2 = register_user(email="auth2.plag@uni.edu", full_name="Author Two", affiliation="Uni A2")

    _assign_role(client, admin_headers, journal_id=j2["id"], user_id=chief2["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=j2["id"], user_id=editor2["id"], role="handling_editor")

    shared_body = (
        "Quantum error correction using surface codes achieves exponential suppression of logical error rates "
        "when physical qubit decoherence falls below the fault-tolerance threshold across superconducting lattices. "
        "Our experimental syndrome decoding pipeline reduces decoding latency by forty percent on cryogenic hardware."
    )

    ms1 = _create_draft_and_upload_v1(
        client,
        auth_headers_for(email=author1["email"]),
        journal_id=j1["id"],
        title="Surface Code Quantum Error Correction Pipeline",
        abstract="Cryogenic syndrome decoding for superconducting surface code lattices.",
        keywords=["quantum", "error correction"],
        co_authors=[{"full_name": author1["full_name"], "email": author1["email"], "is_corresponding": True, "user_id": author1["id"]}],
        pdf_body=shared_body,
    )
    assert client.post(
        f"/api/v1/manuscripts/{ms1['id']}/submit",
        headers=auth_headers_for(email=author1["email"]),
    ).status_code == 200

    ms2 = _create_draft_and_upload_v1(
        client,
        auth_headers_for(email=author2["email"]),
        journal_id=j2["id"],
        title="Surface Code Quantum Error Correction Pipeline",
        abstract="Cryogenic syndrome decoding for superconducting surface code lattices.",
        keywords=["quantum", "error correction"],
        co_authors=[{"full_name": author2["full_name"], "email": author2["email"], "is_corresponding": True, "user_id": author2["id"]}],
        pdf_body=shared_body,
    )
    assert client.post(
        f"/api/v1/manuscripts/{ms2['id']}/submit",
        headers=auth_headers_for(email=author2["email"]),
    ).status_code == 200

    chief2_h = auth_headers_for(email=chief2["email"])
    editor2_h = auth_headers_for(email=editor2["email"])

    reports = client.get(f"/api/v1/manuscripts/{ms2['id']}/plagiarism-reports", headers=chief2_h).json()
    assert len(reports) == 1
    assert reports[0]["status"] == "high_similarity"
    assert reports[0]["potential_double_submission"] is True

    # Both Chief Editor and pending invited Handling Editor received plagiarism_flagged
    chief_notifs = client.get("/api/v1/notifications", headers=chief2_h).json()["items"]
    editor_notifs = client.get("/api/v1/notifications", headers=editor2_h).json()["items"]
    assert any(n["event_type"] == "plagiarism_flagged" for n in chief_notifs)
    assert any(n["event_type"] == "plagiarism_flagged" for n in editor_notifs)

    # Pending editor sees high_similarity directly in /editor-invitations/me
    ed_inv = client.get("/api/v1/editor-invitations/me?status=pending", headers=editor2_h).json()["items"][0]
    assert ed_inv["plagiarism_status"] == "high_similarity"


def test_pool_exhaustion_escalations_and_manual_overrides(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Exhausted editor/reviewer pools emit escalation notifications; manual invite/cancel/assign-editor remain compatible."""
    journal = _create_journal(client, admin_headers, slug="pool-esc-j", title="Escalation Journal")
    jid = journal["id"]

    chief = register_user(email="chief.esc@uni.edu", full_name="Chief Esc", affiliation="Uni C")
    ed1 = register_user(email="ed1.esc@uni.edu", full_name="Editor One Esc", affiliation="Uni E1")
    ed_coi = register_user(email="ed.coi.esc@uni-a.edu", full_name="Conflicted Ed", affiliation="Uni Author")
    rev1 = register_user(email="rev1.esc@uni.edu", full_name="Only Reviewer", affiliation="Uni R1")
    author = register_user(email="auth.esc@uni-a.edu", full_name="Author Esc", affiliation="Uni Author")

    _assign_role(client, admin_headers, journal_id=jid, user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=jid, user_id=ed1["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=jid, user_id=ed_coi["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=jid, user_id=rev1["id"], role="reviewer")

    chief_h = auth_headers_for(email=chief["email"])
    ed1_h = auth_headers_for(email=ed1["email"])
    auth_h = auth_headers_for(email=author["email"])

    ms = _create_draft_and_upload_v1(
        client,
        auth_h,
        journal_id=jid,
        title="Escalation Path Verification Manuscript",
        abstract="Testing candidate pool exhaustion escalation for editors and reviewers.",
        keywords=["escalation", "workflow"],
        co_authors=[{"full_name": author["full_name"], "email": author["email"], "affiliation": author["affiliation"], "is_corresponding": True, "user_id": author["id"]}],
    )
    ms_id = ms["id"]
    assert client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=auth_h).status_code == 200

    # ed1 is the only non-COI editor -> declines -> Chief Editor gets manual escalation
    inv = client.get("/api/v1/editor-invitations/me?status=pending", headers=ed1_h).json()["items"][0]
    assert client.post(
        f"/api/v1/editor-invitations/{inv['id']}/respond",
        headers=ed1_h,
        json={"action": "decline"},
    ).status_code == 200

    chief_notifs = client.get("/api/v1/notifications", headers=chief_h).json()["items"]
    assert any("Manual Editor Assignment Required" in n["title"] for n in chief_notifs)

    # Manual editor invite enforces 3-rule COI (shared affiliation -> 409)
    coi_inv = client.post(
        f"/api/v1/manuscripts/{ms_id}/editor-invitations",
        headers=chief_h,
        json={"editor_id": ed_coi["id"]},
    )
    assert coi_inv.status_code == 409
    assert coi_inv.json()["code"] == "editor_conflict_of_interest"

    # Manual editor invite for ed1 succeeds, then Chief Editor cancels it (200), second cancel returns 409
    manual_inv = client.post(
        f"/api/v1/manuscripts/{ms_id}/editor-invitations",
        headers=chief_h,
        json={"editor_id": ed1["id"]},
    )
    assert manual_inv.status_code == 201, manual_inv.text
    assert manual_inv.json()["is_automated"] is False
    assert manual_inv.json()["invited_by_id"] == chief["id"]

    cancel_resp = client.post(
        f"/api/v1/editor-invitations/{manual_inv.json()['id']}/cancel",
        headers=chief_h,
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"
    assert client.post(
        f"/api/v1/editor-invitations/{manual_inv.json()['id']}/cancel",
        headers=chief_h,
    ).status_code == 409

    # Manual POST /assign-editor still works and cancels any pending editor invitation
    manual_inv2 = client.post(
        f"/api/v1/manuscripts/{ms_id}/editor-invitations",
        headers=chief_h,
        json={"editor_id": ed1["id"]},
    ).json()
    assign_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/assign-editor",
        headers=chief_h,
        json={"editor_id": ed1["id"]},
    )
    assert assign_resp.status_code == 200
    hist = client.get(f"/api/v1/manuscripts/{ms_id}/editor-invitations", headers=chief_h).json()
    inv2_row = next(item for item in hist if item["id"] == manual_inv2["id"])
    assert inv2_row["status"] == "cancelled"

    # Advance to under_review with min_reviewers=2 but only 1 reviewer -> invites rev1 AND escalates to ed1
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=ed1_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=ed1_h).status_code == 200
    ed1_notifs = client.get("/api/v1/notifications", headers=ed1_h).json()["items"]
    assert any("Manual Reviewer Assignment Required" in n["title"] for n in ed1_notifs)


def test_disabling_automation_toggles_restores_purely_manual_behavior(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Setting automation flags to False prevents auto-plagiarism, auto-editor-invite, and auto-reviewer-invite."""
    journal = _create_journal(client, admin_headers, slug="manual-only-j", title="Manual Only Journal")
    jid = journal["id"]
    assert client.patch(
        f"/api/v1/journals/{jid}/workflow-config",
        headers=admin_headers,
        json={
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
        },
    ).status_code == 200

    chief = register_user(email="chief.man@uni.edu", full_name="Chief Man", affiliation="Uni C")
    ed = register_user(email="ed.man@uni.edu", full_name="Editor Man", affiliation="Uni E")
    rev = register_user(email="rev.man@uni.edu", full_name="Rev Man", affiliation="Uni R")
    auth = register_user(email="auth.man@uni.edu", full_name="Auth Man", affiliation="Uni A")

    _assign_role(client, admin_headers, journal_id=jid, user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=jid, user_id=ed["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=jid, user_id=rev["id"], role="reviewer")

    chief_h = auth_headers_for(email=chief["email"])
    auth_h = auth_headers_for(email=auth["email"])

    ms = _create_draft_and_upload_v1(
        client,
        auth_h,
        journal_id=jid,
        title="Pure Manual Workflow Paper",
        abstract="Verifying zero automatic side-effects when automation toggles are disabled.",
        keywords=["manual", "workflow"],
        co_authors=[{"full_name": auth["full_name"], "email": auth["email"], "is_corresponding": True, "user_id": auth["id"]}],
    )
    ms_id = ms["id"]

    assert client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=auth_h).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/editor-invitations", headers=chief_h).json() == []
    assert client.get(f"/api/v1/manuscripts/{ms_id}/plagiarism-reports", headers=chief_h).json() == []

    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=chief_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=chief_h).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/invitations", headers=chief_h).json() == []
