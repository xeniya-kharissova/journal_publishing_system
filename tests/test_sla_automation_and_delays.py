"""HTTP boundary tests for ticket 10c: SLA automation sweep, reminders, auto-expiry/reassignment & delay dashboard."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.storage import StorageAdapter
from app.models.editor_invitation import EditorInvitation, EditorInvitationStatus
from app.models.manuscript import Manuscript, ManuscriptStatus
from app.models.notification import EmailLog, Notification, NotificationEventType
from app.models.review import ReviewInvitation, ReviewInvitationStatus
from scripts.seed_demo import seed_demo_data
from tests.pdf_helpers import build_searchable_pdf


def _make_scholarly_pdf(
    *,
    title: str,
    abstract: str,
    keywords: list[str],
    body_extra: str = "Our evaluation benchmarks distributed consensus and deterministic replay under realistic workloads.",
) -> bytes:
    kw_line = ", ".join(keywords)
    text = (
        f"{title}\n\n"
        f"Abstract\n{abstract}\n\n"
        f"Keywords: {kw_line}\n\n"
        f"1. Introduction\n{body_extra}\n\n"
        "2. Methodology and Evaluation\n"
        "We evaluate throughput, tail latency, correctness invariants, and reproducibility across diverse testbeds.\n\n"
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
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "scope_keywords": ["distributed systems", "consensus", "machine learning"],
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


def _create_and_submit_manuscript(
    client: TestClient,
    author_headers: dict[str, str],
    *,
    journal_id: int,
    title: str,
    abstract: str,
    keywords: list[str],
    author: dict[str, Any],
) -> dict[str, Any]:
    create_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": abstract,
            "keywords": keywords,
            "subject_area": "Distributed Systems",
            "co_authors": [
                {
                    "full_name": author["full_name"],
                    "email": author["email"],
                    "affiliation": author["affiliation"],
                    "is_corresponding": True,
                    "user_id": author["id"],
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ms = create_resp.json()

    pdf_bytes = _make_scholarly_pdf(title=title, abstract=abstract, keywords=keywords)
    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions",
        headers=author_headers,
        files={"file": ("paper_v1.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    submit_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/submit",
        headers=author_headers,
    )
    assert submit_resp.status_code == 200, submit_resp.text
    return submit_resp.json()


def test_editor_invitation_auto_expiry_reassignment_and_pool_exhaustion(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Expired pending EditorInvitation auto-expires and invites candidate #2; exhaustion escalates Chief Editor."""
    journal = _create_journal(client, admin_headers, slug="sla-ed-j", title="SLA Editor Journal")

    chief = register_user(email="chief.sla@uni.edu", full_name="Chief SLA", affiliation="Uni Chief")
    ed1 = register_user(email="ed1.sla@uni.edu", full_name="Editor One", affiliation="Uni One")
    ed2 = register_user(email="ed2.sla@uni.edu", full_name="Editor Two", affiliation="Uni Two")
    author = register_user(email="author.sla@uni.edu", full_name="Author SLA", affiliation="Uni Author")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=ed1["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=ed2["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=author["id"], role="author")

    _update_profile(
        client,
        auth_headers_for(email=ed1["email"]),
        expertise_keywords=["distributed systems", "consensus", "fault tolerance"],
    )
    _update_profile(
        client,
        auth_headers_for(email=ed2["email"]),
        expertise_keywords=["distributed systems", "networking"],
    )

    author_headers = auth_headers_for(email=author["email"])
    chief_headers = auth_headers_for(email=chief["email"])

    ms = _create_and_submit_manuscript(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Consensus Protocols Under Network Partitions",
        abstract="Analysis of distributed systems consensus and fault tolerance.",
        keywords=["distributed systems", "consensus", "fault tolerance"],
        author=author,
    )

    # Candidate #1 (ed1) should have received the initial automated pending EditorInvitation.
    invs_before = client.get(
        f"/api/v1/manuscripts/{ms['id']}/editor-invitations",
        headers=chief_headers,
    )
    assert invs_before.status_code == 200
    assert len(invs_before.json()) == 1
    first_inv_id = invs_before.json()[0]["id"]
    first_editor_id = invs_before.json()[0]["editor_id"]
    assert first_editor_id == ed1["id"]

    # Backdate candidate #1's invitation past due_at.
    now = datetime.now(UTC)
    inv_row = db_session.get(EditorInvitation, first_inv_id)
    assert inv_row is not None
    inv_row.created_at = now - timedelta(days=9)
    inv_row.due_at = now - timedelta(days=2)
    db_session.commit()

    # Chief Editor runs SLA sweep for their own journal.
    sweep1 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=chief_headers,
    )
    assert sweep1.status_code == 200, sweep1.text
    s1 = sweep1.json()
    assert s1["editor_invitations_expired"] == 1
    assert s1["editor_reassignments_created"] == 1
    assert s1["escalations_sent"] == 0

    # Verify candidate #1 expired and candidate #2 (ed2) was automatically invited.
    invs_after_1 = client.get(
        f"/api/v1/manuscripts/{ms['id']}/editor-invitations",
        headers=chief_headers,
    ).json()
    assert len(invs_after_1) == 2
    assert invs_after_1[0]["status"] == "expired"
    assert invs_after_1[1]["editor_id"] == ed2["id"]
    assert invs_after_1[1]["status"] == "pending"
    assert invs_after_1[1]["is_automated"] is True

    # Re-running sweep immediately is a no-op (idempotent).
    sweep_noop = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=chief_headers,
    )
    assert sweep_noop.status_code == 200
    assert sweep_noop.json()["editor_invitations_expired"] == 0
    assert sweep_noop.json()["editor_reassignments_created"] == 0

    # Now expire candidate #2's invitation as well -> pool exhausted -> Chief Editor escalated.
    second_inv_id = invs_after_1[1]["id"]
    inv2_row = db_session.get(EditorInvitation, second_inv_id)
    assert inv2_row is not None
    inv2_row.created_at = now - timedelta(days=10)
    inv2_row.due_at = now - timedelta(days=3)
    db_session.commit()

    sweep2 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=chief_headers,
    )
    assert sweep2.status_code == 200
    s2 = sweep2.json()
    assert s2["editor_invitations_expired"] == 1
    assert s2["editor_reassignments_created"] == 0
    assert s2["escalations_sent"] == 1

    # Chief Editor should have a manual escalation notification.
    chief_notifs = client.get("/api/v1/notifications", headers=chief_headers).json()["items"]
    assert any("Manual Editor Assignment Required" in n["title"] for n in chief_notifs)


def test_reviewer_invitation_auto_expiry_reassignment_and_double_anonymous_reminders(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Expired pending ReviewInvitation triggers replacement; approaching reminders are deduplicated & double-anonymous safe."""
    journal = _create_journal(client, admin_headers, slug="sla-rev-j", title="SLA Reviewer Journal")

    chief = register_user(email="chief.rev@uni.edu", full_name="Chief Rev", affiliation="Uni Chief")
    editor = register_user(email="ed.rev@uni.edu", full_name="Handling Rev", affiliation="Uni Ed")
    rev1 = register_user(email="rev1.sla@uni-a.edu", full_name="Reviewer Alpha", affiliation="Uni A")
    rev2 = register_user(email="rev2.sla@uni-b.edu", full_name="Reviewer Beta", affiliation="Uni B")
    rev3 = register_user(email="rev3.sla@uni-c.edu", full_name="Reviewer Gamma", affiliation="Uni C")
    author = register_user(
        email="secret.author.identity@uni-secret.edu",
        full_name="Dr. Secret Identity Author",
        affiliation="Secret Stealth University",
    )

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    for r in (rev1, rev2, rev3):
        _assign_role(client, admin_headers, journal_id=journal["id"], user_id=r["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=author["id"], role="author")

    # Configure double_anonymous, min_reviewers=2, require_desk_review=False, auto_invite_reviewers=True
    cfg_resp = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": "double_anonymous",
            "min_reviewers": 2,
            "require_desk_review": False,
            "auto_assign_editor": True,
            "auto_invite_reviewers": True,
            "reviewer_invitation_response_days": 7,
            "review_sla_days": 21,
        },
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    _update_profile(client, auth_headers_for(email=rev1["email"]), expertise_keywords=["distributed systems", "consensus", "fault tolerance"])
    _update_profile(client, auth_headers_for(email=rev2["email"]), expertise_keywords=["distributed systems", "consensus"])
    _update_profile(client, auth_headers_for(email=rev3["email"]), expertise_keywords=["distributed systems", "databases"])

    author_headers = auth_headers_for(email=author["email"])
    editor_headers = auth_headers_for(email=editor["email"])
    rev2_headers = auth_headers_for(email=rev2["email"])

    ms = _create_and_submit_manuscript(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Fault-Tolerant Replicated State Machines",
        abstract="We evaluate distributed systems consensus and fault tolerance.",
        keywords=["distributed systems", "consensus", "fault tolerance"],
        author=author,
    )

    # Editor accepts invitation -> desk review disabled -> advances to under_review -> auto-invites rev1 & rev2
    ed_invs = client.get("/api/v1/editor-invitations/me", headers=editor_headers).json()["items"]
    assert len(ed_invs) == 1
    acc = client.post(
        f"/api/v1/editor-invitations/{ed_invs[0]['id']}/respond",
        headers=editor_headers,
        json={"action": "accept"},
    )
    assert acc.status_code == 200, acc.text

    rev_invs_resp = client.get(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=editor_headers,
    )
    assert rev_invs_resp.status_code == 200, rev_invs_resp.text
    rev_invs = rev_invs_resp.json()
    assert len(rev_invs) == 2

    # Pick rev1's invitation to expire (> 7 days response deadline), and rev2's invitation to be at >= 75% (6/7 days)
    now = datetime.now(UTC)
    inv_by_rev = {inv["reviewer_id"]: inv["id"] for inv in rev_invs}
    r1_row = db_session.get(ReviewInvitation, inv_by_rev[rev1["id"]])
    r2_row = db_session.get(ReviewInvitation, inv_by_rev[rev2["id"]])
    assert r1_row is not None and r2_row is not None

    r1_row.created_at = now - timedelta(days=8)
    r1_row.due_at = now + timedelta(days=13)
    r2_row.created_at = now - timedelta(days=6)
    r2_row.due_at = now + timedelta(days=15)
    db_session.commit()

    # Run SLA sweep as System Admin
    sweep1 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=admin_headers,
    )
    assert sweep1.status_code == 200, sweep1.text
    s1 = sweep1.json()
    assert s1["review_invitations_expired"] == 1
    assert s1["reviewer_reassignments_created"] == 1
    assert s1["reminders_sent"] == 1

    # Verify rev1 is expired, rev3 was automatically invited as replacement, and rev2 received a reminder.
    rev_invs_after_resp = client.get(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=editor_headers,
    )
    assert rev_invs_after_resp.status_code == 200, rev_invs_after_resp.text
    rev_invs_after = rev_invs_after_resp.json()
    status_by_rev = {inv["reviewer_id"]: inv["status"] for inv in rev_invs_after}
    assert status_by_rev[rev1["id"]] == "expired"
    assert status_by_rev[rev2["id"]] == "pending"
    assert status_by_rev[rev3["id"]] == "pending"

    # Double-anonymous safety check on rev2's reminder notification & email log!
    rev2_notifs = client.get("/api/v1/notifications", headers=rev2_headers).json()["items"]
    reminder_notifs = [n for n in rev2_notifs if n["event_type"] == NotificationEventType.REVIEWER_REMINDER.value]
    assert len(reminder_notifs) == 1
    for secret in ("Secret Identity Author", "secret.author.identity@uni-secret.edu", "Secret Stealth University"):
        assert secret not in reminder_notifs[0]["title"]
        assert secret not in reminder_notifs[0]["body"]

    email_logs = list(
        db_session.scalars(
            select(EmailLog).where(EmailLog.recipient_email == rev2["email"])
        ).all()
    )
    assert len(email_logs) >= 1
    for log in email_logs:
        for secret in ("Secret Identity Author", "secret.author.identity@uni-secret.edu", "Secret Stealth University"):
            assert secret not in log.subject
            assert secret not in log.body

    # Repeated sweep must be strictly deduplicated (0 new reminders, 0 new expiries).
    sweep2 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=admin_headers,
    )
    assert sweep2.status_code == 200
    s2 = sweep2.json()
    assert s2["reminders_sent"] == 0
    assert s2["review_invitations_expired"] == 0
    assert s2["reviewer_reassignments_created"] == 0


def test_author_revision_reminder_overdue_escalation_and_no_auto_academic_decisions(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Approaching revision emits deduplicated author_revision_reminder; overdue desk_review escalates without auto-deciding."""
    journal = _create_journal(client, admin_headers, slug="sla-stage-j", title="SLA Stage Journal")

    chief = register_user(email="chief.stage@uni.edu", full_name="Chief Stage", affiliation="Uni Chief")
    editor = register_user(email="ed.stage@uni.edu", full_name="Handling Stage", affiliation="Uni Ed")
    author = register_user(email="author.stage@uni.edu", full_name="Author Stage", affiliation="Uni Author")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=author["id"], role="author")

    client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "desk_review_sla_days": 7,
            "revision_sla_days": 20,
        },
    )

    author_headers = auth_headers_for(email=author["email"])
    chief_headers = auth_headers_for(email=chief["email"])
    editor_headers = auth_headers_for(email=editor["email"])

    # Manuscript 1: overdue desk_review (> 7 days)
    ms_desk = _create_and_submit_manuscript(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Overdue Desk Review Paper",
        abstract="Testing overdue desk review escalation.",
        keywords=["distributed systems"],
        author=author,
    )
    assign_resp = client.post(
        f"/api/v1/manuscripts/{ms_desk['id']}/assign-editor",
        headers=chief_headers,
        json={"editor_id": editor["id"]},
    )
    assert assign_resp.status_code == 200, assign_resp.text
    desk_resp = client.post(f"/api/v1/manuscripts/{ms_desk['id']}/desk-review", headers=editor_headers)
    assert desk_resp.status_code == 200, desk_resp.text

    # Manuscript 2: revision_requested approaching 20-day SLA (16 days elapsed = 80%)
    ms_rev = _create_and_submit_manuscript(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Revision Approaching Deadline Paper",
        abstract="Testing author revision reminder.",
        keywords=["machine learning"],
        author=author,
    )
    now = datetime.now(UTC)
    desk_row = db_session.get(Manuscript, ms_desk["id"])
    rev_row = db_session.get(Manuscript, ms_rev["id"])
    assert desk_row is not None and rev_row is not None

    desk_row.stage_entered_at = now - timedelta(days=10)
    rev_row.status = ManuscriptStatus.REVISION_REQUESTED.value
    rev_row.current_review_round = 1
    rev_row.assigned_editor_id = editor["id"]
    rev_row.stage_entered_at = now - timedelta(days=16)
    db_session.commit()

    sweep1 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=chief_headers,
    )
    assert sweep1.status_code == 200, sweep1.text
    s1 = sweep1.json()
    assert s1["reminders_sent"] == 1
    assert s1["escalations_sent"] == 1

    # Desk review manuscript MUST remain in desk_review (no automated academic rejection/advancement).
    db_session.refresh(desk_row)
    assert desk_row.status == ManuscriptStatus.DESK_REVIEW.value

    # Author received author_revision_reminder.
    author_notifs = client.get("/api/v1/notifications", headers=author_headers).json()["items"]
    assert any(
        n["event_type"] == NotificationEventType.AUTHOR_REVISION_REMINDER.value
        for n in author_notifs
    )

    # Chief Editor received overdue stage escalation.
    chief_notifs = client.get("/api/v1/notifications", headers=chief_headers).json()["items"]
    assert any("Overdue Editorial Stage Escalation" in n["title"] for n in chief_notifs)

    # Second sweep is 100% idempotent (0 reminders, 0 escalations).
    sweep2 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=chief_headers,
    )
    assert sweep2.status_code == 200
    assert sweep2.json()["reminders_sent"] == 0
    assert sweep2.json()["escalations_sent"] == 0


def test_workflow_delays_dashboard_classification_sorting_filtering_and_rbac(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Workflow-delays classifies warning/overdue, omits on_track/terminal, sorts by urgency, and enforces RBAC."""
    j1 = _create_journal(client, admin_headers, slug="delay-j1", title="Delay Journal 1")
    j2 = _create_journal(client, admin_headers, slug="delay-j2", title="Delay Journal 2")

    chief1 = register_user(email="chief1.d@uni.edu", full_name="Chief One", affiliation="Uni 1")
    chief2 = register_user(email="chief2.d@uni.edu", full_name="Chief Two", affiliation="Uni 2")
    ed1 = register_user(email="ed1.d@uni.edu", full_name="Editor Alpha", affiliation="Uni E1")
    ed2 = register_user(email="ed2.d@uni.edu", full_name="Editor Beta", affiliation="Uni E2")
    reviewer = register_user(email="rev.d@uni.edu", full_name="Reviewer D", affiliation="Uni R")
    author = register_user(email="auth.d@uni.edu", full_name="Author D", affiliation="Uni A")

    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=chief1["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=j2["id"], user_id=chief2["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=ed1["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=ed2["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=reviewer["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=author["id"], role="author")

    client.patch(
        f"/api/v1/journals/{j1['id']}/workflow-config",
        headers=admin_headers,
        json={
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "desk_review_sla_days": 10,
        },
    )

    author_headers = auth_headers_for(email=author["email"])
    chief1_headers = auth_headers_for(email=chief1["email"])
    chief2_headers = auth_headers_for(email=chief2["email"])
    ed1_headers = auth_headers_for(email=ed1["email"])
    reviewer_headers = auth_headers_for(email=reviewer["email"])

    # Create 4 manuscripts in j1:
    # 1. Overdue by 5 days (assigned to ed1)
    # 2. Overdue by 2 days (assigned to ed2)
    # 3. Warning at 80% (8/10 days, assigned to ed1)
    # 4. On-track at 20% (2/10 days, assigned to ed1) + 1 rejected terminal manuscript
    ms_ov_5 = _create_and_submit_manuscript(
        client, author_headers, journal_id=j1["id"], title="Very Overdue Paper",
        abstract="Abstract 1.", keywords=["systems"], author=author,
    )
    ms_ov_2 = _create_and_submit_manuscript(
        client, author_headers, journal_id=j1["id"], title="Moderately Overdue Paper",
        abstract="Abstract 2.", keywords=["systems"], author=author,
    )
    ms_warn = _create_and_submit_manuscript(
        client, author_headers, journal_id=j1["id"], title="Warning Paper",
        abstract="Abstract 3.", keywords=["systems"], author=author,
    )
    ms_ok = _create_and_submit_manuscript(
        client, author_headers, journal_id=j1["id"], title="On Track Paper",
        abstract="Abstract 4.", keywords=["systems"], author=author,
    )
    ms_term = _create_and_submit_manuscript(
        client, author_headers, journal_id=j1["id"], title="Rejected Terminal Paper",
        abstract="Abstract 5.", keywords=["systems"], author=author,
    )

    now = datetime.now(UTC)
    for ms_dict, ed_id, status_val, days_ago in (
        (ms_ov_5, ed1["id"], ManuscriptStatus.DESK_REVIEW.value, 15),
        (ms_ov_2, ed2["id"], ManuscriptStatus.DESK_REVIEW.value, 12),
        (ms_warn, ed1["id"], ManuscriptStatus.DESK_REVIEW.value, 8),
        (ms_ok, ed1["id"], ManuscriptStatus.DESK_REVIEW.value, 2),
        (ms_term, ed1["id"], ManuscriptStatus.REJECTED.value, 25),
    ):
        row = db_session.get(Manuscript, ms_dict["id"])
        assert row is not None
        row.assigned_editor_id = ed_id
        row.status = status_val
        row.stage_entered_at = now - timedelta(days=days_ago)
    db_session.commit()

    # Chief Editor sees all 3 delayed items sorted by urgency (overdue desc, then warning).
    resp = client.get(f"/api/v1/journals/{j1['id']}/workflow-delays", headers=chief1_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["journal_id"] == j1["id"]
    assert data["total_overdue"] == 2
    assert data["total_warnings"] == 1
    assert len(data["items"]) == 3

    titles = [item["manuscript_title"] for item in data["items"]]
    assert titles == ["Very Overdue Paper", "Moderately Overdue Paper", "Warning Paper"]
    assert data["items"][0]["severity"] == "overdue"
    assert data["items"][0]["days_overdue"] >= 4.9
    assert data["items"][0]["sla_days"] == 10
    assert data["items"][0]["assignee_name"] == "Editor Alpha"
    assert data["items"][0]["target_type"] == "manuscript"
    assert isinstance(data["items"][0]["suggested_actions"], list) and data["items"][0]["suggested_actions"]
    assert data["items"][2]["severity"] == "warning"
    assert data["items"][2]["days_overdue"] == 0.0

    # Filter ?severity=warning
    warn_only = client.get(
        f"/api/v1/journals/{j1['id']}/workflow-delays?severity=warning",
        headers=chief1_headers,
    ).json()
    assert warn_only["total_warnings"] == 1
    assert warn_only["total_overdue"] == 2
    assert len(warn_only["items"]) == 1
    assert warn_only["items"][0]["manuscript_title"] == "Warning Paper"

    # Handling Editor (ed1) sees ONLY their own assigned manuscripts (not ed2's!).
    ed1_delays = client.get(
        f"/api/v1/journals/{j1['id']}/workflow-delays",
        headers=ed1_headers,
    )
    assert ed1_delays.status_code == 200
    ed1_titles = [item["manuscript_title"] for item in ed1_delays.json()["items"]]
    assert ed1_titles == ["Very Overdue Paper", "Warning Paper"]
    assert "Moderately Overdue Paper" not in ed1_titles

    # Negative RBAC checks for workflow-delays (403 for author, reviewer, other journal's chief editor)
    assert client.get(f"/api/v1/journals/{j1['id']}/workflow-delays", headers=author_headers).status_code == 403
    assert client.get(f"/api/v1/journals/{j1['id']}/workflow-delays", headers=reviewer_headers).status_code == 403
    assert client.get(f"/api/v1/journals/{j1['id']}/workflow-delays", headers=chief2_headers).status_code == 403

    # Negative RBAC checks for run-sweep:
    # Chief Editor cannot run global sweep or sweep another journal; Handling Editor/Author/Reviewer get 403.
    assert client.post("/api/v1/admin/automation/run-sweep", headers=chief1_headers).status_code == 403
    assert client.post(f"/api/v1/admin/automation/run-sweep?journal_id={j1['id']}", headers=chief2_headers).status_code == 403
    assert client.post(f"/api/v1/admin/automation/run-sweep?journal_id={j1['id']}", headers=ed1_headers).status_code == 403
    assert client.post(f"/api/v1/admin/automation/run-sweep?journal_id={j1['id']}", headers=author_headers).status_code == 403
    assert client.post(f"/api/v1/admin/automation/run-sweep?journal_id={j1['id']}", headers=reviewer_headers).status_code == 403

    # System Admin CAN run global sweep (no journal_id).
    global_sweep = client.post("/api/v1/admin/automation/run-sweep", headers=admin_headers)
    assert global_sweep.status_code == 200
    assert global_sweep.json()["journal_id"] is None


def test_demo_seed_live_sla_sweep_reassignment_and_reminder(
    client: TestClient,
    db_session: Session,
    storage_adapter: StorageAdapter,
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Seeded demo database yields live reminder, editor invitation expiry, and reassignment to candidate #2 on one sweep."""
    summary1 = seed_demo_data(db_session, storage_adapter)
    summary2 = seed_demo_data(db_session, storage_adapter)
    assert summary1 == summary2

    admin_demo_headers = auth_headers_for(
        email="admin@journal-platform.org",
        password="DemoPassword123!",
    )

    sweep_resp = client.post(
        "/api/v1/admin/automation/run-sweep",
        headers=admin_demo_headers,
    )
    assert sweep_resp.status_code == 200, sweep_resp.text
    summary = sweep_resp.json()
    assert summary["editor_invitations_expired"] >= 1
    assert summary["editor_reassignments_created"] >= 1
    assert summary["reminders_sent"] >= 1

    # Candidate #2 (Dr. Maya Lin, editor.ml@journal-platform.org) should now hold a pending EditorInvitation!
    ed_ml_headers = auth_headers_for(
        email="editor.ml@journal-platform.org",
        password="DemoPassword123!",
    )
    ml_invs = client.get("/api/v1/editor-invitations/me?status=pending", headers=ed_ml_headers)
    assert ml_invs.status_code == 200
    assert ml_invs.json()["total"] >= 1


def test_reviewer_pool_exhaustion_and_overdue_accepted_review_escalation(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Exhausted reviewer pool escalates Handling Editor; overdue accepted review escalates once and appears in workflow-delays."""
    journal = _create_journal(client, admin_headers, slug="sla-exh-j", title="SLA Exhaustion Journal")

    chief = register_user(email="chief.exh@uni.edu", full_name="Chief Exh", affiliation="Uni Chief")
    editor = register_user(email="ed.exh@uni.edu", full_name="Handling Exh", affiliation="Uni Ed")
    rev1 = register_user(email="rev1.exh@uni-a.edu", full_name="Reviewer Exh One", affiliation="Uni A")
    rev2 = register_user(email="rev2.exh@uni-b.edu", full_name="Reviewer Exh Two", affiliation="Uni B")
    author = register_user(email="auth.exh@uni-z.edu", full_name="Author Exh", affiliation="Uni Z")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev1["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev2["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=author["id"], role="author")

    client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "min_reviewers": 2,
            "require_desk_review": False,
            "auto_assign_editor": True,
            "auto_invite_reviewers": True,
            "reviewer_invitation_response_days": 5,
            "review_sla_days": 14,
        },
    )

    author_headers = auth_headers_for(email=author["email"])
    editor_headers = auth_headers_for(email=editor["email"])
    rev1_headers = auth_headers_for(email=rev1["email"])

    ms = _create_and_submit_manuscript(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Pool Exhaustion and Overdue Review Paper",
        abstract="Testing reviewer pool exhaustion and overdue accepted review escalation.",
        keywords=["distributed systems"],
        author=author,
    )

    ed_invs = client.get("/api/v1/editor-invitations/me", headers=editor_headers).json()["items"]
    client.post(
        f"/api/v1/editor-invitations/{ed_invs[0]['id']}/respond",
        headers=editor_headers,
        json={"action": "accept"},
    )

    rev_invs = client.get(f"/api/v1/manuscripts/{ms['id']}/invitations", headers=editor_headers).json()
    assert len(rev_invs) == 2
    inv_by_rev = {inv["reviewer_id"]: inv["id"] for inv in rev_invs}

    # rev1 accepts, then becomes overdue past due_at; rev2 never responds past response deadline (and no rev3 exists!)
    acc_resp = client.post(
        f"/api/v1/review-invitations/{inv_by_rev[rev1['id']]}/accept",
        headers=rev1_headers,
    )
    assert acc_resp.status_code == 200, acc_resp.text

    now = datetime.now(UTC)
    r1_row = db_session.get(ReviewInvitation, inv_by_rev[rev1["id"]])
    r2_row = db_session.get(ReviewInvitation, inv_by_rev[rev2["id"]])
    assert r1_row is not None and r2_row is not None

    r1_row.created_at = now - timedelta(days=18)
    r1_row.due_at = now - timedelta(days=4)
    r2_row.created_at = now - timedelta(days=7)
    r2_row.due_at = now + timedelta(days=7)
    db_session.commit()

    # Workflow-delays should show both invitations as overdue before sweep.
    delays = client.get(f"/api/v1/journals/{journal['id']}/workflow-delays", headers=editor_headers).json()
    delay_stages = {item["stage_or_status"] for item in delays["items"]}
    assert "review_in_progress" in delay_stages
    assert "review_invitation_pending" in delay_stages

    # Run sweep: rev2 expires (pool exhausted -> 1 escalation) and rev1 overdue accepted -> 1 escalation.
    sweep1 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=admin_headers,
    )
    assert sweep1.status_code == 200, sweep1.text
    s1 = sweep1.json()
    assert s1["review_invitations_expired"] == 1
    assert s1["reviewer_reassignments_created"] == 0
    assert s1["escalations_sent"] == 2

    # Handling Editor should have received both escalation notifications.
    ed_notifs = client.get("/api/v1/notifications", headers=editor_headers).json()["items"]
    assert any("Manual Reviewer Assignment Required" in n["title"] for n in ed_notifs)
    assert any("Overdue Peer Review Escalation" in n["title"] for n in ed_notifs)

    # Repeated sweep is 100% idempotent.
    sweep2 = client.post(
        f"/api/v1/admin/automation/run-sweep?journal_id={journal['id']}",
        headers=admin_headers,
    )
    assert sweep2.status_code == 200
    assert sweep2.json()["escalations_sent"] == 0
    assert sweep2.json()["review_invitations_expired"] == 0

