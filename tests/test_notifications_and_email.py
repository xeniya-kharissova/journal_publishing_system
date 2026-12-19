"""HTTP API tests for in-app notifications, pluggable EmailAdapter, audit logs, and email templates."""

from collections.abc import Callable, Generator
from dataclasses import dataclass
import io
import smtplib
from typing import Any

from fastapi.testclient import TestClient
from pypdf import PdfWriter
import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.email import EmailAdapter, EmailDispatchResult
from app.adapters.storage import StorageAdapter
from app.api.deps import get_email_adapter, get_storage_adapter
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.main import create_app
from app.models.notification import EmailLogStatus


@dataclass(frozen=True)
class CapturedEmail:
    """In-memory record of an outgoing email captured during workflow tests."""

    recipient_email: str
    subject: str
    body: str


class InMemoryEmailAdapter(EmailAdapter):
    """Deterministic in-memory EmailAdapter capturing outgoing emails without DB or network I/O."""

    def __init__(self) -> None:
        self.sent: list[CapturedEmail] = []

    def send_email(
        self,
        *,
        recipient_email: str,
        subject: str,
        body: str,
    ) -> EmailDispatchResult:
        self.sent.append(
            CapturedEmail(
                recipient_email=recipient_email,
                subject=subject,
                body=body,
            )
        )
        return EmailDispatchResult(
            status=EmailLogStatus.LOGGED,
            provider="memory",
            error_message=None,
            persist_audit_log=False,
        )


class CrashingEmailAdapter(EmailAdapter):
    """Test adapter that always raises to verify workflow HTTP endpoints never fail."""

    def send_email(
        self,
        *,
        recipient_email: str,
        subject: str,
        body: str,
    ) -> EmailDispatchResult:
        raise RuntimeError(f"Simulated fatal adapter crash for {recipient_email}")


def _make_pdf(title: str = "Sample Manuscript") -> bytes:
    from tests.pdf_helpers import build_sample_manuscript_pdf

    return build_sample_manuscript_pdf(title)


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str = "Journal of Notification Systems",
    slug: str = "jns-core",
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "description": "Journal for testing notifications and email templates.",
            "scope_keywords": ["systems", "notifications"],
        },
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
    headers: dict[str, str],
    *,
    journal_id: int,
    user_id: int,
    role: str,
) -> None:
    resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=headers,
        json={"user_id": user_id, "role": role},
    )
    assert resp.status_code == 201, resp.text


def _create_and_upload_draft(
    client: TestClient,
    author_headers: dict[str, str],
    *,
    journal_id: int,
    title: str,
    co_authors: list[dict[str, Any]],
) -> dict[str, Any]:
    create_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": "Detailed abstract covering methodology and findings.",
            "keywords": ["testing", "workflow"],
            "co_authors": co_authors,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ms = create_resp.json()

    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions",
        headers=author_headers,
        files={"file": ("paper_v1.pdf", _make_pdf(title), "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    return ms


def _build_client_with_email_override(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_override: Callable[[], EmailAdapter] | None = None,
) -> Generator[TestClient, None, None]:
    app = create_app(test_settings)

    def _override_get_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_storage_adapter] = lambda: storage_adapter
    if email_override is not None:
        app.dependency_overrides[get_email_adapter] = email_override

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture
def capture_email_adapter() -> InMemoryEmailAdapter:
    """In-memory EmailAdapter capturing outgoing emails for workflow tests."""
    return InMemoryEmailAdapter()


@pytest.fixture
def capture_client(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    capture_email_adapter: InMemoryEmailAdapter,
) -> Generator[TestClient, None, None]:
    """TestClient whose EmailAdapter dependency is overridden with InMemoryEmailAdapter."""
    yield from _build_client_with_email_override(
        test_settings,
        session_factory,
        storage_adapter,
        email_override=lambda: capture_email_adapter,
    )


def _register_and_headers(
    client: TestClient,
    *,
    email: str,
    full_name: str,
    affiliation: str = "Test University",
    password: str = "SecurePass123!",
) -> tuple[dict[str, Any], dict[str, str]]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": full_name,
            "affiliation": affiliation,
        },
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return reg.json(), {"Authorization": f"Bearer {login.json()['access_token']}"}


def _create_admin_headers(
    client: TestClient,
    db_session: Session,
    *,
    email: str,
    full_name: str = "Admin User",
) -> dict[str, str]:
    from app.models.user import User

    admin, _ = _register_and_headers(client, email=email, full_name=full_name)
    user = db_session.get(User, admin["id"])
    assert user is not None
    user.is_system_admin = True
    db_session.commit()
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "SecurePass123!"},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_all_10_workflow_events_emit_notifications_and_captured_emails_with_fallback(
    capture_client: TestClient,
    capture_email_adapter: InMemoryEmailAdapter,
    db_session: Session,
) -> None:
    """Verify all 10 active Sprint 2 workflow events persist notifications and dispatch emails."""
    admin_headers = _create_admin_headers(capture_client, db_session, email="admin.wf@example.org")

    chief, chief_headers = _register_and_headers(
        capture_client, email="chief.wf@example.org", full_name="Chief Editor"
    )
    editor, editor_headers = _register_and_headers(
        capture_client, email="editor.wf@example.org", full_name="Handling Editor"
    )
    rev1, rev1_headers = _register_and_headers(
        capture_client, email="rev1.wf@example.org", full_name="Reviewer One"
    )
    rev2, rev2_headers = _register_and_headers(
        capture_client, email="rev2.wf@example.org", full_name="Reviewer Two"
    )
    rev3, rev3_headers = _register_and_headers(
        capture_client, email="rev3.wf@example.org", full_name="Reviewer Three"
    )
    author, author_headers = _register_and_headers(
        capture_client, email="author.wf@example.org", full_name="Main Author"
    )

    journal = _create_journal(capture_client, admin_headers, slug="wf-10-events")
    journal_id = journal["id"]
    _assign_role(capture_client, admin_headers, journal_id=journal_id, user_id=chief["id"], role="chief_editor")
    _assign_role(capture_client, admin_headers, journal_id=journal_id, user_id=editor["id"], role="handling_editor")
    _assign_role(capture_client, admin_headers, journal_id=journal_id, user_id=rev1["id"], role="reviewer")
    _assign_role(capture_client, admin_headers, journal_id=journal_id, user_id=rev2["id"], role="reviewer")
    _assign_role(capture_client, admin_headers, journal_id=journal_id, user_id=rev3["id"], role="reviewer")

    # Configure min_reviewers=1 for fast decision test
    cfg_resp = capture_client.patch(
        f"/api/v1/journals/{journal_id}/workflow-config",
        headers=chief_headers,
        json={"min_reviewers": 1},
    )
    assert cfg_resp.status_code == 200

    # --- Event 1: manuscript_submitted -> Chief Editor ---
    ms1 = _create_and_upload_draft(
        capture_client,
        author_headers,
        journal_id=journal_id,
        title="Scalable Event Pipelines",
        co_authors=[{"full_name": "Main Author", "email": author["email"], "is_corresponding": True}],
    )
    capture_email_adapter.sent.clear()
    submit_resp = capture_client.post(f"/api/v1/manuscripts/{ms1['id']}/submit", headers=author_headers)
    assert submit_resp.status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief["email"]]
    chief_notifs = capture_client.get("/api/v1/notifications", headers=chief_headers).json()
    assert chief_notifs["items"][0]["event_type"] == "manuscript_submitted"
    assert chief_notifs["items"][0]["entity_type"] == "manuscript"
    assert chief_notifs["items"][0]["entity_id"] == ms1["id"]

    # --- Event 2: editor_assigned -> Handling Editor ---
    capture_email_adapter.sent.clear()
    assign_resp = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/assign-editor",
        headers=chief_headers,
        json={"editor_id": editor["id"]},
    )
    assert assign_resp.status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [editor["email"]]
    ed_notifs = capture_client.get("/api/v1/notifications", headers=editor_headers).json()
    assert ed_notifs["items"][0]["event_type"] == "editor_assigned"

    # Advance to under_review
    assert capture_client.post(f"/api/v1/manuscripts/{ms1['id']}/desk-review", headers=editor_headers).status_code == 200
    assert capture_client.post(f"/api/v1/manuscripts/{ms1['id']}/advance-to-review", headers=editor_headers).status_code == 200

    # --- Event 4: reviewer_invited -> Invited Reviewer ---
    capture_email_adapter.sent.clear()
    inv1 = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/invitations",
        headers=editor_headers,
        json={"reviewer_id": rev1["id"]},
    )
    assert inv1.status_code == 201
    inv1_id = inv1.json()["id"]
    assert [e.recipient_email for e in capture_email_adapter.sent] == [rev1["email"]]
    rev1_notifs = capture_client.get("/api/v1/notifications", headers=rev1_headers).json()
    assert rev1_notifs["items"][0]["event_type"] == "reviewer_invited"
    assert rev1_notifs["items"][0]["entity_type"] == "review_invitation"
    assert rev1_notifs["items"][0]["entity_id"] == inv1_id

    # --- Event 5a: invitation_responded (accepted) -> Assigned Handling Editor ---
    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/review-invitations/{inv1_id}/accept", headers=rev1_headers).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [editor["email"]]
    assert "accepted" in capture_email_adapter.sent[0].body.lower()
    ed_notifs = capture_client.get("/api/v1/notifications", headers=editor_headers).json()
    assert ed_notifs["items"][0]["event_type"] == "invitation_responded"

    # --- Event 5b: invitation_responded (declined) -> Assigned Handling Editor ---
    inv2 = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/invitations",
        headers=editor_headers,
        json={"reviewer_id": rev2["id"]},
    )
    assert inv2.status_code == 201
    inv2_id = inv2.json()["id"]
    capture_email_adapter.sent.clear()
    assert capture_client.post(
        f"/api/v1/review-invitations/{inv2_id}/decline",
        headers=rev2_headers,
        json={"decline_reason": "Schedule conflict"},
    ).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [editor["email"]]
    assert "declined" in capture_email_adapter.sent[0].body.lower()
    ed_notifs = capture_client.get("/api/v1/notifications", headers=editor_headers).json()
    assert ed_notifs["items"][0]["event_type"] == "invitation_responded"

    # --- Event 6: invitation_cancelled -> Cancelled Reviewer ---
    inv3 = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/invitations",
        headers=editor_headers,
        json={"reviewer_id": rev3["id"]},
    )
    assert inv3.status_code == 201
    inv3_id = inv3.json()["id"]
    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/review-invitations/{inv3_id}/cancel", headers=editor_headers).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [rev3["email"]]
    rev3_notifs = capture_client.get("/api/v1/notifications", headers=rev3_headers).json()
    assert rev3_notifs["items"][0]["event_type"] == "invitation_cancelled"

    # --- Event 7: review_submitted -> Assigned Handling Editor ---
    capture_email_adapter.sent.clear()
    review_resp = capture_client.post(
        f"/api/v1/review-invitations/{inv1_id}/review",
        headers=rev1_headers,
        json={
            "originality_score": 4,
            "methodology_score": 4,
            "clarity_score": 4,
            "significance_score": 5,
            "recommendation": "minor_revision",
            "comments_to_author": "Please expand the evaluation section.",
            "confidential_comments_to_editor": "Solid submission overall.",
        },
    )
    assert review_resp.status_code == 201
    assert [e.recipient_email for e in capture_email_adapter.sent] == [
        editor["email"],
        editor["email"],
    ]
    ed_notifs = capture_client.get("/api/v1/notifications", headers=editor_headers).json()
    assert {n["event_type"] for n in ed_notifs["items"][:2]} == {
        "review_submitted",
        "reviews_quorum_reached",
    }

    # --- Event 8: decision_issued -> Submitting Author ---
    capture_email_adapter.sent.clear()
    decision_resp = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/decisions",
        headers=editor_headers,
        json={
            "decision": "minor_revision",
            "decision_letter": "Please address the reviewer comments and upload v2.",
        },
    )
    assert decision_resp.status_code == 201
    assert [e.recipient_email for e in capture_email_adapter.sent] == [author["email"]]
    assert "minor_revision" in capture_email_adapter.sent[0].subject
    author_notifs = capture_client.get("/api/v1/notifications", headers=author_headers).json()
    assert author_notifs["items"][0]["event_type"] == "decision_issued"

    # --- Event 9: revision_submitted -> Assigned Handling Editor ---
    upload_v2 = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/versions",
        headers=author_headers,
        files={"file": ("paper_v2.pdf", _make_pdf("v2"), "application/pdf")},
        data={"response_to_reviewers": "Expanded evaluation section."},
    )
    assert upload_v2.status_code == 201
    capture_email_adapter.sent.clear()
    resubmit_resp = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/resubmit",
        headers=author_headers,
    )
    assert resubmit_resp.status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [editor["email"]]
    ed_notifs = capture_client.get("/api/v1/notifications", headers=editor_headers).json()
    assert ed_notifs["items"][0]["event_type"] == "revision_submitted"

    # --- Event 10: manuscript_withdrawn -> Assigned Handling Editor ---
    capture_email_adapter.sent.clear()
    withdraw_resp = capture_client.post(
        f"/api/v1/manuscripts/{ms1['id']}/withdraw",
        headers=author_headers,
        json={"note": "Withdrawing to submit extended version later."},
    )
    assert withdraw_resp.status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [editor["email"]]
    ed_notifs = capture_client.get("/api/v1/notifications", headers=editor_headers).json()
    assert ed_notifs["items"][0]["event_type"] == "manuscript_withdrawn"

    # --- Event 3: desk_rejected -> Submitting Author (separate manuscript) ---
    ms2 = _create_and_upload_draft(
        capture_client,
        author_headers,
        journal_id=journal_id,
        title="Out of Scope Paper",
        co_authors=[{"full_name": "Main Author", "email": author["email"], "is_corresponding": True}],
    )
    assert capture_client.post(f"/api/v1/manuscripts/{ms2['id']}/submit", headers=author_headers).status_code == 200
    assert capture_client.post(f"/api/v1/manuscripts/{ms2['id']}/desk-review", headers=chief_headers).status_code == 200
    capture_email_adapter.sent.clear()
    desk_rej = capture_client.post(
        f"/api/v1/manuscripts/{ms2['id']}/desk-reject",
        headers=chief_headers,
        json={"rationale": "Outside the journal's computing scope."},
    )
    assert desk_rej.status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [author["email"]]
    assert "Outside the journal's computing scope." in capture_email_adapter.sent[0].body
    author_notifs = capture_client.get("/api/v1/notifications", headers=author_headers).json()
    assert author_notifs["items"][0]["event_type"] == "desk_rejected"

    # --- Fallback test: unassigned manuscript invitation_responded & withdrawn -> Chief Editor ---
    ms3 = _create_and_upload_draft(
        capture_client,
        author_headers,
        journal_id=journal_id,
        title="Unassigned Manuscript Fallback Test",
        co_authors=[{"full_name": "Main Author", "email": author["email"], "is_corresponding": True}],
    )
    assert capture_client.post(f"/api/v1/manuscripts/{ms3['id']}/submit", headers=author_headers).status_code == 200
    assert capture_client.post(f"/api/v1/manuscripts/{ms3['id']}/desk-review", headers=chief_headers).status_code == 200
    assert capture_client.post(f"/api/v1/manuscripts/{ms3['id']}/advance-to-review", headers=chief_headers).status_code == 200
    inv_fb = capture_client.post(
        f"/api/v1/manuscripts/{ms3['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev1["id"]},
    )
    assert inv_fb.status_code == 201
    capture_email_adapter.sent.clear()
    assert capture_client.post(
        f"/api/v1/review-invitations/{inv_fb.json()['id']}/accept",
        headers=rev1_headers,
    ).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief["email"]]

    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/manuscripts/{ms3['id']}/withdraw", headers=author_headers).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief["email"]]

    # --- Edge case 1: Withdrawing an unsubmitted private draft must NOT notify Chief Editors ---
    ms_draft = _create_and_upload_draft(
        capture_client,
        author_headers,
        journal_id=journal_id,
        title="Private Never-Submitted Draft",
        co_authors=[{"full_name": "Main Author", "email": author["email"], "is_corresponding": True}],
    )
    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/manuscripts/{ms_draft['id']}/withdraw", headers=author_headers).status_code == 200
    assert capture_email_adapter.sent == []

    # --- Edge case 2: Revoked Handling Editor falls back to Chief Editor on subsequent alerts ---
    ms_revoked = _create_and_upload_draft(
        capture_client,
        author_headers,
        journal_id=journal_id,
        title="Revoked Editor Fallback Paper",
        co_authors=[{"full_name": "Main Author", "email": author["email"], "is_corresponding": True}],
    )
    assert capture_client.post(f"/api/v1/manuscripts/{ms_revoked['id']}/submit", headers=author_headers).status_code == 200
    assert capture_client.post(
        f"/api/v1/manuscripts/{ms_revoked['id']}/assign-editor",
        headers=chief_headers,
        json={"editor_id": editor["id"]},
    ).status_code == 200
    members = capture_client.get(
        f"/api/v1/journals/{journal_id}/members?role=handling_editor",
        headers=chief_headers,
    ).json()["items"]
    editor_membership_id = next(m["id"] for m in members if m["user_id"] == editor["id"])
    assert capture_client.delete(
        f"/api/v1/journals/{journal_id}/members/{editor_membership_id}",
        headers=chief_headers,
    ).status_code == 204
    capture_email_adapter.sent.clear()
    assert capture_client.post(
        f"/api/v1/manuscripts/{ms_revoked['id']}/withdraw",
        headers=author_headers,
    ).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief["email"]]


def test_coi_filtered_recipient_exclusion_for_chief_editor_author_and_coauthor(
    capture_client: TestClient,
    capture_email_adapter: InMemoryEmailAdapter,
    db_session: Session,
) -> None:
    """Self-COI Chief Editors (submitter or co-author) must be excluded from editorial alerts."""
    admin_headers = _create_admin_headers(capture_client, db_session, email="admin.coi@example.org")

    chief_conflicted, chief_conflicted_headers = _register_and_headers(
        capture_client, email="chief.conflicted@example.org", full_name="Conflicted Chief"
    )
    chief_clean, chief_clean_headers = _register_and_headers(
        capture_client, email="chief.clean@example.org", full_name="Clean Chief"
    )
    other_author, other_author_headers = _register_and_headers(
        capture_client, email="author.other@example.org", full_name="Other Author"
    )

    journal = _create_journal(capture_client, admin_headers, slug="coi-notif-journal")
    _assign_role(capture_client, admin_headers, journal_id=journal["id"], user_id=chief_conflicted["id"], role="chief_editor")
    _assign_role(capture_client, admin_headers, journal_id=journal["id"], user_id=chief_clean["id"], role="chief_editor")

    # Case 1: Conflicted Chief submits own manuscript -> only clean Chief receives notification & email
    ms_own = _create_and_upload_draft(
        capture_client,
        chief_conflicted_headers,
        journal_id=journal["id"],
        title="Chief's Own Submission",
        co_authors=[{"full_name": "Conflicted Chief", "email": chief_conflicted["email"], "is_corresponding": True}],
    )
    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/manuscripts/{ms_own['id']}/submit", headers=chief_conflicted_headers).status_code == 200

    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief_clean["email"]]
    assert capture_client.get("/api/v1/notifications", headers=chief_conflicted_headers).json()["total"] == 0
    assert capture_client.get("/api/v1/notifications", headers=chief_clean_headers).json()["total"] == 1

    # Case 2: Another author lists conflicted Chief as co-author by email (different case) -> excluded on submit & withdraw
    ms_co = _create_and_upload_draft(
        capture_client,
        other_author_headers,
        journal_id=journal["id"],
        title="Co-Authored Submission With Chief",
        co_authors=[
            {"full_name": "Other Author", "email": other_author["email"], "is_corresponding": True},
            {"full_name": "Conflicted Chief", "email": "CHIEF.CONFLICTED@EXAMPLE.ORG", "is_corresponding": False},
        ],
    )
    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/manuscripts/{ms_co['id']}/submit", headers=other_author_headers).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief_clean["email"]]

    capture_email_adapter.sent.clear()
    assert capture_client.post(f"/api/v1/manuscripts/{ms_co['id']}/withdraw", headers=other_author_headers).status_code == 200
    assert [e.recipient_email for e in capture_email_adapter.sent] == [chief_clean["email"]]

    assert capture_client.get("/api/v1/notifications", headers=chief_conflicted_headers).json()["total"] == 0
    assert capture_client.get("/api/v1/notifications", headers=chief_clean_headers).json()["total"] == 3


def test_notification_inbox_pagination_unread_filter_mark_read_and_ownership_isolation(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Verify inbox pagination, unread_only filtering, unread_count badge, read/read-all, and cross-user 403."""
    chief = register_user(email="chief.inbox@example.org", full_name="Inbox Chief")
    author = register_user(email="author.inbox@example.org", full_name="Inbox Author")
    outsider = register_user(email="outsider.inbox@example.org", full_name="Inbox Outsider")

    chief_headers = auth_headers_for(email=chief["email"])
    author_headers = auth_headers_for(email=author["email"])
    outsider_headers = auth_headers_for(email=outsider["email"])

    journal = _create_journal(client, admin_headers, slug="inbox-journal")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")

    # Submit 3 manuscripts so Chief receives 3 distinct notifications
    for idx in range(1, 4):
        ms = _create_and_upload_draft(
            client,
            author_headers,
            journal_id=journal["id"],
            title=f"Inbox Paper #{idx}",
            co_authors=[{"full_name": "Inbox Author", "email": author["email"], "is_corresponding": True}],
        )
        assert client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=author_headers).status_code == 200

    # Unauthenticated request fails with 401
    assert client.get("/api/v1/notifications").status_code == 401

    # Page 1 of size 2 -> newest first, unread_count=3
    page1 = client.get("/api/v1/notifications?unread_only=false&page=1&page_size=2", headers=chief_headers)
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["page"] == 1
    assert body1["page_size"] == 2
    assert body1["total"] == 3
    assert body1["unread_count"] == 3
    assert len(body1["items"]) == 2
    assert body1["items"][0]["id"] > body1["items"][1]["id"]
    assert "Inbox Paper #3" in body1["items"][0]["body"]
    assert "Inbox Paper #2" in body1["items"][1]["body"]

    first_notif_id = body1["items"][0]["id"]

    # Cross-user ownership isolation: outsider cannot mark chief's notification as read
    forbidden = client.post(f"/api/v1/notifications/{first_notif_id}/read", headers=outsider_headers)
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "notification_access_forbidden"

    # Non-existent notification returns 404
    not_found = client.post("/api/v1/notifications/999999/read", headers=chief_headers)
    assert not_found.status_code == 404
    assert not_found.json()["code"] == "notification_not_found"

    # Mark single notification as read (and verify idempotency)
    read_one = client.post(f"/api/v1/notifications/{first_notif_id}/read", headers=chief_headers)
    assert read_one.status_code == 200
    assert read_one.json()["id"] == first_notif_id
    assert read_one.json()["is_read"] is True

    read_again = client.post(f"/api/v1/notifications/{first_notif_id}/read", headers=chief_headers)
    assert read_again.status_code == 200
    assert read_again.json()["is_read"] is True

    # Filter unread_only=true -> total=2, unread_count=2; unread_only=false -> total=3, unread_count=2
    unread_resp = client.get("/api/v1/notifications?unread_only=true", headers=chief_headers).json()
    assert unread_resp["total"] == 2
    assert unread_resp["unread_count"] == 2
    assert all(not item["is_read"] for item in unread_resp["items"])

    all_resp = client.get("/api/v1/notifications?unread_only=false", headers=chief_headers).json()
    assert all_resp["total"] == 3
    assert all_resp["unread_count"] == 2

    # Mark all remaining unread notifications as read
    read_all = client.post("/api/v1/notifications/read-all", headers=chief_headers)
    assert read_all.status_code == 200
    assert read_all.json() == {"updated_count": 2}

    after_unread = client.get("/api/v1/notifications?unread_only=true", headers=chief_headers).json()
    assert after_unread["total"] == 0
    assert after_unread["unread_count"] == 0
    assert after_unread["items"] == []

    # Second read-all updates 0 rows
    read_all_again = client.post("/api/v1/notifications/read-all", headers=chief_headers)
    assert read_all_again.status_code == 200
    assert read_all_again.json() == {"updated_count": 0}


def test_database_email_adapter_persistence_and_admin_email_logs_rbac(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Verify default DatabaseEmailAdapter persists to email_logs and GET /admin/email-logs enforces Admin RBAC."""
    chief = register_user(email="chief.logs@example.org", full_name="Chief Logs")
    editor = register_user(email="editor.logs@example.org", full_name="Editor Logs")
    author = register_user(email="author.logs@example.org", full_name="Author Logs")

    chief_headers = auth_headers_for(email=chief["email"])
    author_headers = auth_headers_for(email=author["email"])

    journal = _create_journal(client, admin_headers, slug="email-logs-journal")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")

    ms = _create_and_upload_draft(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Audit Trail Persistence Paper",
        co_authors=[{"full_name": "Author Logs", "email": author["email"], "is_corresponding": True}],
    )
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=author_headers).status_code == 200
    assert client.post(
        f"/api/v1/manuscripts/{ms['id']}/assign-editor",
        headers=chief_headers,
        json={"editor_id": editor["id"]},
    ).status_code == 200

    # Non-admins receive 403 Forbidden; unauthenticated receives 401
    assert client.get("/api/v1/admin/email-logs").status_code == 401
    for headers in (author_headers, chief_headers):
        denied = client.get("/api/v1/admin/email-logs", headers=headers)
        assert denied.status_code == 403
        assert denied.json()["code"] == "admin_required"

    # System Admin inspects persisted database email logs newest-first
    # (4 registration verification emails + 2 workflow emails = 6 total)
    logs_resp = client.get("/api/v1/admin/email-logs?page=1&page_size=20", headers=admin_headers)
    assert logs_resp.status_code == 200
    data = logs_resp.json()
    assert data["page"] == 1
    assert data["page_size"] == 20
    assert data["total"] == 6
    assert len(data["items"]) == 6

    newest, older = data["items"][0], data["items"][1]
    assert newest["id"] > older["id"]
    assert newest["recipient_email"] == editor["email"]
    assert newest["provider"] == "database"
    assert newest["status"] == "logged"
    assert newest["error_message"] is None
    assert "Handling Editor Assignment" in newest["subject"]

    assert older["recipient_email"] == chief["email"]
    assert older["provider"] == "database"
    assert older["status"] == "logged"

    # Filtering & pagination on /admin/email-logs (chief has 1 verification + 1 submission email)
    paged = client.get(
        f"/api/v1/admin/email-logs?page=1&page_size=1&status=logged&recipient_email={chief['email']}",
        headers=admin_headers,
    )
    assert paged.status_code == 200
    assert paged.json()["total"] == 2
    assert len(paged.json()["items"]) == 1
    assert paged.json()["items"][0]["recipient_email"] == chief["email"]


def test_per_journal_email_templates_catalog_customization_unknown_placeholders_and_rbac(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Verify 15-template catalog, per-journal customization, safe unknown placeholder handling, is_active toggle, and RBAC."""
    chief1 = register_user(email="chief1.tpl@example.org", full_name="Chief One")
    chief2 = register_user(email="chief2.tpl@example.org", full_name="Chief Two")
    editor1 = register_user(email="editor1.tpl@example.org", full_name="Editor One")
    author1 = register_user(email="author1.tpl@example.org", full_name="Author One")

    chief1_headers = auth_headers_for(email=chief1["email"])
    chief2_headers = auth_headers_for(email=chief2["email"])
    editor1_headers = auth_headers_for(email=editor1["email"])
    author1_headers = auth_headers_for(email=author1["email"])

    j1 = _create_journal(client, admin_headers, title="Journal Alpha", slug="journal-alpha-tpl")
    j2 = _create_journal(client, admin_headers, title="Journal Beta", slug="journal-beta-tpl")

    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=chief1["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=editor1["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=j2["id"], user_id=chief2["id"], role="chief_editor")

    # RBAC: author, handling_editor, and chief_editor of ANOTHER journal get 403 on GET and PUT
    for denied_headers in (author1_headers, editor1_headers, chief2_headers):
        assert client.get(f"/api/v1/journals/{j1['id']}/email-templates", headers=denied_headers).status_code == 403
        assert (
            client.put(
                f"/api/v1/journals/{j1['id']}/email-templates/manuscript_submitted",
                headers=denied_headers,
                json={"subject_template": "Sub", "body_template": "Body", "is_active": True},
            ).status_code
            == 403
        )

    # GET returns all 17 supported event types (all default initially)
    list_resp = client.get(f"/api/v1/journals/{j1['id']}/email-templates", headers=chief1_headers)
    assert list_resp.status_code == 200
    templates = list_resp.json()
    assert len(templates) == 17
    event_types = {t["event_type"] for t in templates}
    expected_17 = {
        "manuscript_submitted",
        "editor_assigned",
        "desk_rejected",
        "reviewer_invited",
        "invitation_responded",
        "invitation_cancelled",
        "review_submitted",
        "decision_issued",
        "revision_submitted",
        "manuscript_withdrawn",
        "editor_invited",
        "plagiarism_flagged",
        "reviews_quorum_reached",
        "editor_reminder",
        "reviewer_reminder",
        "author_revision_reminder",
        "manuscript_published",
    }
    assert event_types == expected_17
    assert all(t["customized"] is False and t["is_active"] is True for t in templates)

    # System Admin can also inspect templates
    assert client.get(f"/api/v1/journals/{j1['id']}/email-templates", headers=admin_headers).status_code == 200

    # Unknown event type rejected with 400
    bad_event = client.put(
        f"/api/v1/journals/{j1['id']}/email-templates/nonexistent_event",
        headers=chief1_headers,
        json={"subject_template": "Hi", "body_template": "Body", "is_active": True},
    )
    assert bad_event.status_code == 400
    assert bad_event.json()["code"] == "invalid_email_template_event_type"

    # Newlines in subject_template rejected with 422 (prevents SMTP header injection / EmailMessage ValueError)
    newline_subject = client.put(
        f"/api/v1/journals/{j1['id']}/email-templates/manuscript_submitted",
        headers=chief1_headers,
        json={"subject_template": "Line 1\nBcc: attacker@evil.org", "body_template": "Body", "is_active": True},
    )
    assert newline_subject.status_code == 422
    assert newline_subject.json()["code"] == "validation_error"

    # Customize manuscript_submitted with valid AND unknown/malformed placeholders
    put_resp = client.put(
        f"/api/v1/journals/{j1['id']}/email-templates/manuscript_submitted",
        headers=chief1_headers,
        json={
            "subject_template": "CUSTOM [{journal_title}] Paper #{manuscript_id} {unknown_key}",
            "body_template": "Received \"{manuscript_title}\" in {journal_title}. Literal {unclosed and {a.b} and {future_var}.",
            "is_active": True,
        },
    )
    assert put_resp.status_code == 200
    put_data = put_resp.json()
    assert put_data["customized"] is True
    assert put_data["is_active"] is True
    assert put_data["updated_at"] is not None

    # Re-fetch list: 1 customized, 14 default
    refetched = {
        t["event_type"]: t
        for t in client.get(f"/api/v1/journals/{j1['id']}/email-templates", headers=chief1_headers).json()
    }
    assert refetched["manuscript_submitted"]["customized"] is True
    assert sum(1 for t in refetched.values() if t["customized"]) == 1

    baseline_email_logs_total = client.get(
        "/api/v1/admin/email-logs", headers=admin_headers
    ).json()["total"]

    # Trigger manuscript_submitted -> renders custom template safely without failing on unknown/malformed placeholders
    ms1 = _create_and_upload_draft(
        client,
        author1_headers,
        journal_id=j1["id"],
        title="Custom Template Paper",
        co_authors=[{"full_name": "Author One", "email": author1["email"], "is_corresponding": True}],
    )
    assert client.post(f"/api/v1/manuscripts/{ms1['id']}/submit", headers=author1_headers).status_code == 200

    logs_data = client.get("/api/v1/admin/email-logs", headers=admin_headers).json()
    assert logs_data["total"] == baseline_email_logs_total + 1
    logs = logs_data["items"]
    assert logs[0]["subject"] == f"CUSTOM [Journal Alpha] Paper #{ms1['id']} {{unknown_key}}"
    assert (
        logs[0]["body"]
        == 'Received "Custom Template Paper" in Journal Alpha. Literal {unclosed and {a.b} and {future_var}.'
    )

    # Upsert same event with is_active=False -> pauses outgoing emails while still creating in-app notifications
    disable_resp = client.put(
        f"/api/v1/journals/{j1['id']}/email-templates/manuscript_submitted",
        headers=chief1_headers,
        json={
            "subject_template": "Paused Subject",
            "body_template": "Paused Body",
            "is_active": False,
        },
    )
    assert disable_resp.status_code == 200
    assert disable_resp.json()["is_active"] is False

    ms2 = _create_and_upload_draft(
        client,
        author1_headers,
        journal_id=j1["id"],
        title="Paused Email Paper",
        co_authors=[{"full_name": "Author One", "email": author1["email"], "is_corresponding": True}],
    )
    assert client.post(f"/api/v1/manuscripts/{ms2['id']}/submit", headers=author1_headers).status_code == 200

    # Email count stays unchanged (email paused), while Chief still received 2nd in-app notification
    assert (
        client.get("/api/v1/admin/email-logs", headers=admin_headers).json()["total"]
        == baseline_email_logs_total + 1
    )
    assert client.get("/api/v1/notifications", headers=chief1_headers).json()["total"] == 2


def test_smtp_email_adapter_success_and_non_fatal_failure_handling(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SmtpEmailAdapter records sent/failed in email_logs and never breaks HTTP workflow requests."""
    smtp_settings = test_settings.model_copy(
        update={
            "smtp_host": "smtp.test.invalid",
            "smtp_port": 587,
            "smtp_username": "mailer",
            "smtp_password": "secret",
            "smtp_from_email": "editorial@journal-platform.org",
            "smtp_use_tls": True,
        }
    )

    smtp_calls: list[dict[str, Any]] = []

    class _FakeSmtpSuccess:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout

        def __enter__(self) -> "_FakeSmtpSuccess":
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        def starttls(self) -> None:
            smtp_calls.append({"action": "starttls"})

        def login(self, username: str, password: str) -> None:
            smtp_calls.append({"action": "login", "username": username})

        def send_message(self, message: Any) -> None:
            smtp_calls.append(
                {
                    "action": "send_message",
                    "to": message["To"],
                    "from": message["From"],
                    "subject": message["Subject"],
                }
            )

    def _failing_smtp(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("Connection refused by unreachable SMTP server")

    gen = _build_client_with_email_override(
        smtp_settings,
        session_factory,
        storage_adapter,
        email_override=None,  # Uses get_email_adapter -> SmtpEmailAdapter because smtp_host is set
    )
    smtp_client = next(gen)
    try:
        monkeypatch.setattr(smtplib, "SMTP", _failing_smtp)
        admin_headers = _create_admin_headers(smtp_client, db_session, email="admin.smtp@example.org", full_name="Admin SMTP")
        chief, chief_headers = _register_and_headers(smtp_client, email="chief.smtp@example.org", full_name="Chief SMTP")
        editor, _ = _register_and_headers(smtp_client, email="editor.smtp@example.org", full_name="Editor SMTP")
        author, author_headers = _register_and_headers(smtp_client, email="author.smtp@example.org", full_name="Author SMTP")

        journal = _create_journal(smtp_client, admin_headers, slug="smtp-journal")
        _assign_role(smtp_client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
        _assign_role(smtp_client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")

        ms = _create_and_upload_draft(
            smtp_client,
            author_headers,
            journal_id=journal["id"],
            title="SMTP Resilience Paper",
            co_authors=[{"full_name": "Author SMTP", "email": author["email"], "is_corresponding": True}],
        )

        baseline_logs_count = smtp_client.get(
            "/api/v1/admin/email-logs", headers=admin_headers
        ).json()["total"]

        # 1. Unreachable SMTP must NOT fail POST /submit, still creates notification, logs status="failed"
        submit_resp = smtp_client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=author_headers)
        assert submit_resp.status_code == 200
        assert submit_resp.json()["status"] == "submitted"

        assert smtp_client.get("/api/v1/notifications", headers=chief_headers).json()["total"] == 1
        failed_logs_data = smtp_client.get("/api/v1/admin/email-logs", headers=admin_headers).json()
        assert failed_logs_data["total"] == baseline_logs_count + 1
        failed_logs = failed_logs_data["items"]
        assert failed_logs[0]["provider"] == "smtp"
        assert failed_logs[0]["status"] == "failed"
        assert "Connection refused" in (failed_logs[0]["error_message"] or "")

        # 2. Working SMTP records status="sent" and invokes TLS + login + send_message
        monkeypatch.setattr(smtplib, "SMTP", _FakeSmtpSuccess)
        assign_resp = smtp_client.post(
            f"/api/v1/manuscripts/{ms['id']}/assign-editor",
            headers=chief_headers,
            json={"editor_id": editor["id"]},
        )
        assert assign_resp.status_code == 200
        assert [c["action"] for c in smtp_calls] == ["starttls", "login", "send_message"]
        assert smtp_calls[2]["to"] == editor["email"]

        all_logs = smtp_client.get("/api/v1/admin/email-logs", headers=admin_headers).json()["items"]
        assert all_logs[0]["provider"] == "smtp"
        assert all_logs[0]["status"] == "sent"
        assert all_logs[0]["error_message"] is None
    finally:
        try:
            next(gen)
        except StopIteration:
            pass

    # 3. Even an unexpected exception raised directly by a custom EmailAdapter never fails the HTTP request
    crash_gen = _build_client_with_email_override(
        test_settings,
        session_factory,
        storage_adapter,
        email_override=lambda: CrashingEmailAdapter(),
    )
    crash_client = next(crash_gen)
    try:
        ms_crash = _create_and_upload_draft(
            crash_client,
            author_headers,
            journal_id=journal["id"],
            title="Crashing Adapter Resilience Paper",
            co_authors=[{"full_name": "Author SMTP", "email": author["email"], "is_corresponding": True}],
        )
        resp = crash_client.post(f"/api/v1/manuscripts/{ms_crash['id']}/submit", headers=author_headers)
        assert resp.status_code == 200
        assert resp.json()["status"] == "submitted"
        assert crash_client.get("/api/v1/notifications", headers=chief_headers).json()["total"] == 2
    finally:
        try:
            next(crash_gen)
        except StopIteration:
            pass


def test_double_anonymous_safety_in_notifications_and_emails(
    capture_client: TestClient,
    capture_email_adapter: InMemoryEmailAdapter,
    db_session: Session,
) -> None:
    """Notifications and rendered emails must never leak author or reviewer identities or confidential notes."""
    admin_headers = _create_admin_headers(capture_client, db_session, email="admin.da@example.org", full_name="Admin DA")

    chief, chief_headers = _register_and_headers(capture_client, email="chief.da@example.org", full_name="Chief DA")
    author, author_headers = _register_and_headers(
        capture_client,
        email="secret.author@hidden-uni.edu",
        full_name="Dr. Secret AuthorName",
        affiliation="Secret Institute of Cryptography",
    )
    rev1, rev1_headers = _register_and_headers(
        capture_client,
        email="masked.reviewer1@blind-lab.org",
        full_name="Dr. Masked ReviewerOne",
        affiliation="Blind Review Lab One",
    )
    rev2, rev2_headers = _register_and_headers(
        capture_client,
        email="masked.reviewer2@blind-lab.org",
        full_name="Dr. Masked ReviewerTwo",
        affiliation="Blind Review Lab Two",
    )

    journal = _create_journal(capture_client, admin_headers, slug="da-notif-journal")
    _assign_role(capture_client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(capture_client, admin_headers, journal_id=journal["id"], user_id=rev1["id"], role="reviewer")
    _assign_role(capture_client, admin_headers, journal_id=journal["id"], user_id=rev2["id"], role="reviewer")

    # Enforce double_anonymous and min_reviewers=1
    assert capture_client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=chief_headers,
        json={"anonymity_mode": "double_anonymous", "min_reviewers": 1},
    ).status_code == 200

    ms = _create_and_upload_draft(
        capture_client,
        author_headers,
        journal_id=journal["id"],
        title="Zero-Knowledge Proofs in Distributed Ledgers",
        co_authors=[
            {
                "full_name": "Dr. Secret AuthorName",
                "email": "secret.author@hidden-uni.edu",
                "affiliation": "Secret Institute of Cryptography",
                "is_corresponding": True,
            },
            {
                "full_name": "Prof. Hidden CoAuthor",
                "email": "hidden.coauthor@hidden-uni.edu",
                "affiliation": "Clandestine Lab",
                "is_corresponding": False,
            },
        ],
    )
    assert capture_client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=author_headers).status_code == 200
    assert capture_client.post(f"/api/v1/manuscripts/{ms['id']}/desk-review", headers=chief_headers).status_code == 200
    assert capture_client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=chief_headers).status_code == 200

    # Invite rev1 and rev2 -> check reviewer_invited + invitation_cancelled contain ZERO author PII
    capture_email_adapter.sent.clear()
    inv1 = capture_client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev1["id"]},
    ).json()
    inv2 = capture_client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=chief_headers,
        json={"reviewer_id": rev2["id"]},
    ).json()
    assert capture_client.post(f"/api/v1/review-invitations/{inv2['id']}/cancel", headers=chief_headers).status_code == 200

    forbidden_author_tokens = (
        "Secret AuthorName",
        "secret.author@hidden-uni.edu",
        "Secret Institute of Cryptography",
        "Hidden CoAuthor",
        "hidden.coauthor@hidden-uni.edu",
        "Clandestine Lab",
    )
    for email in capture_email_adapter.sent:
        combined = f"{email.subject}\n{email.body}"
        for token in forbidden_author_tokens:
            assert token not in combined

    for headers in (rev1_headers, rev2_headers):
        notifs = capture_client.get("/api/v1/notifications", headers=headers).json()["items"]
        assert len(notifs) >= 1
        for notif in notifs:
            combined = f"{notif['title']}\n{notif['body']}"
            for token in forbidden_author_tokens:
                assert token not in combined

    # rev1 accepts, submits review with confidential editor note, editor issues decision -> check ZERO reviewer/confidential leak
    assert capture_client.post(f"/api/v1/review-invitations/{inv1['id']}/accept", headers=rev1_headers).status_code == 200
    assert capture_client.post(
        f"/api/v1/review-invitations/{inv1['id']}/review",
        headers=rev1_headers,
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 4,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Clear proofs and strong benchmarks.",
            "confidential_comments_to_editor": "TOP SECRET CONFIDENTIAL NOTE FOR EDITOR ONLY",
        },
    ).status_code == 201

    capture_email_adapter.sent.clear()
    assert capture_client.post(
        f"/api/v1/manuscripts/{ms['id']}/decisions",
        headers=chief_headers,
        json={
            "decision": "accept",
            "decision_letter": "Your paper has been accepted for publication.",
        },
    ).status_code == 201

    forbidden_reviewer_tokens = (
        "Masked ReviewerOne",
        "masked.reviewer1@blind-lab.org",
        "Blind Review Lab One",
        "TOP SECRET CONFIDENTIAL NOTE FOR EDITOR ONLY",
    )
    assert len(capture_email_adapter.sent) == 1
    decision_email = capture_email_adapter.sent[0]
    for token in forbidden_reviewer_tokens:
        assert token not in f"{decision_email.subject}\n{decision_email.body}"

    author_notifs = capture_client.get("/api/v1/notifications", headers=author_headers).json()["items"]
    assert len(author_notifs) == 1
    for token in forbidden_reviewer_tokens:
        assert token not in f"{author_notifs[0]['title']}\n{author_notifs[0]['body']}"
