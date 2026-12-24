"""HTTP API & Alembic tests for issue #22: Workflow SoD, APC terminal guard, resubmit 409, and SQLite downgrade hardening."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import create_db_engine, create_session_factory
from app.models.journal import Journal, JournalMembership, JournalRole, JournalWorkflowConfig
from app.models.manuscript import Manuscript, ManuscriptStatus
from app.models.user import User
from tests.pdf_helpers import build_sample_manuscript_pdf

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _setup_journal_and_users(
    client: TestClient,
    *,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    slug: str,
    require_desk_review: bool = True,
    apc_enabled: bool = False,
    apc_amount_cents: int = 50000,
) -> dict[str, Any]:
    journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": f"Hardening Journal {slug}",
            "slug": slug,
            "apc_enabled": apc_enabled,
            "apc_amount_cents": apc_amount_cents,
            "apc_currency": "USD",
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
            "require_desk_review": require_desk_review,
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
        },
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    chief = register_user(email=f"chief.{slug}@uni.edu", full_name="Prof. Chief")
    editor = register_user(email=f"editor.{slug}@uni.edu", full_name="Dr. Primary Editor")
    dual = register_user(
        email=f"dual.{slug}@ext.edu",
        full_name="Dr. Dual Role",
        affiliation="External Institute",
    )
    author = register_user(
        email=f"author.{slug}@author.edu",
        full_name="Dr. Author",
        affiliation="Author University",
    )

    for user, role in (
        (chief, "chief_editor"),
        (editor, "handling_editor"),
        (dual, "reviewer"),
        (dual, "handling_editor"),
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
        "editor": editor,
        "dual": dual,
        "author": author,
        "chief_headers": auth_headers_for(email=chief["email"]),
        "editor_headers": auth_headers_for(email=editor["email"]),
        "dual_headers": auth_headers_for(email=dual["email"]),
        "author_headers": auth_headers_for(email=author["email"]),
    }


def _create_and_submit_manuscript(
    client: TestClient,
    *,
    journal_id: int,
    author_headers: dict[str, str],
    title: str = "Workflow Hardening Manuscript",
) -> dict[str, Any]:
    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": "Empirical study for workflow, APC, and migration hardening.",
            "keywords": ["workflow", "hardening"],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    ms_id = draft_resp.json()["id"]

    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": ("paper_v1.pdf", build_sample_manuscript_pdf(), "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    submit_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/submit",
        headers=author_headers,
    )
    assert submit_resp.status_code == 200, submit_resp.text
    return submit_resp.json()


def _advance_to_under_review(
    client: TestClient,
    *,
    ms_id: int,
    chief_headers: dict[str, str],
    editor_id: int,
    editor_headers: dict[str, str],
) -> None:
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=chief_headers,
            json={"editor_id": editor_id},
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=editor_headers).status_code == 200
    assert (
        client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=editor_headers).status_code
        == 200
    )


def test_reviewer_cannot_be_assigned_or_invited_as_handling_editor_sod(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """A user with a pending, accepted, or completed review invitation on a manuscript cannot be assigned or invited as Handling Editor."""
    ctx = _setup_journal_and_users(
        client,
        admin_headers=admin_headers,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        slug="sod-rev-to-ed",
    )
    ms = _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author_headers=ctx["author_headers"],
    )
    _advance_to_under_review(
        client,
        ms_id=ms["id"],
        chief_headers=ctx["chief_headers"],
        editor_id=ctx["editor"]["id"],
        editor_headers=ctx["editor_headers"],
    )

    # Invite dual-role user as reviewer (status = pending).
    inv_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=ctx["editor_headers"],
        json={"reviewer_id": ctx["dual"]["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    invitation = inv_resp.json()

    # Pending review invitation blocks both direct assignment and editor invitation.
    assign_pending = client.post(
        f"/api/v1/manuscripts/{ms['id']}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["dual"]["id"]},
    )
    assert assign_pending.status_code == 409, assign_pending.text
    assert assign_pending.json()["code"] == "editor_conflict_of_interest"

    invite_pending = client.post(
        f"/api/v1/manuscripts/{ms['id']}/editor-invitations",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["dual"]["id"]},
    )
    assert invite_pending.status_code == 409, invite_pending.text
    assert invite_pending.json()["code"] == "editor_conflict_of_interest"

    # Accept review invitation -> still blocked.
    accept_resp = client.post(
        f"/api/v1/review-invitations/{invitation['id']}/accept",
        headers=ctx["dual_headers"],
    )
    assert accept_resp.status_code == 200, accept_resp.text

    assign_accepted = client.post(
        f"/api/v1/manuscripts/{ms['id']}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["dual"]["id"]},
    )
    assert assign_accepted.status_code == 409, assign_accepted.text
    assert assign_accepted.json()["code"] == "editor_conflict_of_interest"

    # Submit review (status = completed) -> still blocked.
    review_resp = client.post(
        f"/api/v1/review-invitations/{invitation['id']}/review",
        headers=ctx["dual_headers"],
        json={
            "originality_score": 4,
            "methodology_score": 4,
            "clarity_score": 4,
            "significance_score": 4,
            "recommendation": "accept",
            "comments_to_author": "Solid manuscript with clear methodology.",
        },
    )
    assert review_resp.status_code == 201, review_resp.text

    assign_completed = client.post(
        f"/api/v1/manuscripts/{ms['id']}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["dual"]["id"]},
    )
    assert assign_completed.status_code == 409, assign_completed.text
    assert assign_completed.json()["code"] == "editor_conflict_of_interest"

    invite_completed = client.post(
        f"/api/v1/manuscripts/{ms['id']}/editor-invitations",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["dual"]["id"]},
    )
    assert invite_completed.status_code == 409, invite_completed.text
    assert invite_completed.json()["code"] == "editor_conflict_of_interest"


def test_assigned_handling_editor_cannot_submit_review_sod(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    db_session: Session,
) -> None:
    """Even if an accepted review invitation exists, the manuscript's assigned Handling Editor cannot submit a review."""
    ctx = _setup_journal_and_users(
        client,
        admin_headers=admin_headers,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        slug="sod-ed-review-submit",
    )
    ms = _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author_headers=ctx["author_headers"],
    )
    _advance_to_under_review(
        client,
        ms_id=ms["id"],
        chief_headers=ctx["chief_headers"],
        editor_id=ctx["editor"]["id"],
        editor_headers=ctx["editor_headers"],
    )

    inv_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=ctx["editor_headers"],
        json={"reviewer_id": ctx["dual"]["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    invitation_id = inv_resp.json()["id"]

    accept_resp = client.post(
        f"/api/v1/review-invitations/{invitation_id}/accept",
        headers=ctx["dual_headers"],
    )
    assert accept_resp.status_code == 200, accept_resp.text

    # Simulate legacy/pre-existing state where the same user is also assigned_editor_id.
    manuscript_row = db_session.get(Manuscript, ms["id"])
    assert manuscript_row is not None
    manuscript_row.assigned_editor_id = ctx["dual"]["id"]
    db_session.commit()

    submit_review_resp = client.post(
        f"/api/v1/review-invitations/{invitation_id}/review",
        headers=ctx["dual_headers"],
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 5,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Self-conflicted review attempt.",
        },
    )
    assert submit_review_resp.status_code in (403, 409), submit_review_resp.text
    assert submit_review_resp.json()["code"] == "reviewer_conflict_of_interest"


def test_apc_mutations_blocked_on_withdrawn_and_rejected_manuscripts(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    db_session: Session,
) -> None:
    """APC pay, waiver-request, and waive return 409 manuscript_terminal_status on withdrawn/rejected manuscripts."""
    ctx = _setup_journal_and_users(
        client,
        admin_headers=admin_headers,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        slug="apc-terminal-guard",
        require_desk_review=False,
        apc_enabled=True,
        apc_amount_cents=60000,
    )
    ms = _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author_headers=ctx["author_headers"],
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/assign-editor",
            headers=ctx["chief_headers"],
            json={"editor_id": ctx["editor"]["id"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/advance-to-review",
            headers=ctx["editor_headers"],
        ).status_code
        == 200
    )

    # Accept manuscript with Chief Editor override so pending APC invoice is auto-created.
    decision_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/decisions",
        headers=ctx["chief_headers"],
        json={
            "decision": "accept",
            "decision_letter": "Accepted for publication.",
            "override_reason": "Editorial board fast-track for APC terminal guard test.",
        },
    )
    assert decision_resp.status_code == 201, decision_resp.text

    invoice_resp = client.get(
        f"/api/v1/manuscripts/{ms['id']}/apc-invoice",
        headers=ctx["author_headers"],
    )
    assert invoice_resp.status_code == 200, invoice_resp.text
    invoice_id = invoice_resp.json()["id"]

    # Author withdraws the accepted manuscript.
    withdraw_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/withdraw",
        headers=ctx["author_headers"],
        json={"note": "Author withdrew manuscript after acceptance."},
    )
    assert withdraw_resp.status_code == 200, withdraw_resp.text
    assert withdraw_resp.json()["status"] == "withdrawn"

    # Pay, waiver-request, and waive must all fail with 409 manuscript_terminal_status.
    pay_resp = client.post(
        f"/api/v1/apc-invoices/{invoice_id}/pay",
        headers=ctx["author_headers"],
        json={},
    )
    assert pay_resp.status_code == 409, pay_resp.text
    assert pay_resp.json()["code"] == "manuscript_terminal_status"

    waiver_req_resp = client.post(
        f"/api/v1/apc-invoices/{invoice_id}/waiver-request",
        headers=ctx["author_headers"],
        json={"reason": "Requesting waiver after withdrawal."},
    )
    assert waiver_req_resp.status_code == 409, waiver_req_resp.text
    assert waiver_req_resp.json()["code"] == "manuscript_terminal_status"

    waive_resp = client.post(
        f"/api/v1/apc-invoices/{invoice_id}/waive",
        headers=ctx["chief_headers"],
        json={"waiver_reason": "Attempting waiver approval on withdrawn manuscript."},
    )
    assert waive_resp.status_code == 409, waive_resp.text
    assert waive_resp.json()["code"] == "manuscript_terminal_status"

    # Also verify rejected terminal status is blocked identically.
    manuscript_row = db_session.get(Manuscript, ms["id"])
    assert manuscript_row is not None
    manuscript_row.status = ManuscriptStatus.REJECTED.value
    db_session.commit()

    pay_rejected = client.post(
        f"/api/v1/apc-invoices/{invoice_id}/pay",
        headers=ctx["author_headers"],
        json={},
    )
    assert pay_rejected.status_code == 409, pay_rejected.text
    assert pay_rejected.json()["code"] == "manuscript_terminal_status"


def test_resubmit_on_desk_review_and_submitted_returns_409_without_mutating_status(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Calling resubmit on a desk_review or submitted manuscript returns 409 invalid_status_transition and does not mutate status."""
    ctx = _setup_journal_and_users(
        client,
        admin_headers=admin_headers,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        slug="resubmit-409-guard",
    )
    ms = _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author_headers=ctx["author_headers"],
    )
    assert ms["status"] == "submitted"

    resubmit_submitted = client.post(
        f"/api/v1/manuscripts/{ms['id']}/resubmit",
        headers=ctx["author_headers"],
        json={"note": "Premature resubmit while submitted."},
    )
    assert resubmit_submitted.status_code == 409, resubmit_submitted.text
    assert resubmit_submitted.json()["code"] == "invalid_status_transition"

    ms_still_submitted = client.get(
        f"/api/v1/manuscripts/{ms['id']}",
        headers=ctx["author_headers"],
    )
    assert ms_still_submitted.status_code == 200, ms_still_submitted.text
    assert ms_still_submitted.json()["status"] == "submitted"

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/assign-editor",
            headers=ctx["chief_headers"],
            json={"editor_id": ctx["editor"]["id"]},
        ).status_code
        == 200
    )
    desk_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/desk-review",
        headers=ctx["editor_headers"],
    )
    assert desk_resp.status_code == 200, desk_resp.text
    assert desk_resp.json()["status"] == "desk_review"

    history_before = client.get(
        f"/api/v1/manuscripts/{ms['id']}/status-history",
        headers=ctx["author_headers"],
    )
    assert history_before.status_code == 200, history_before.text
    history_count_before = len(history_before.json())

    resubmit_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/resubmit",
        headers=ctx["author_headers"],
        json={"note": "Premature resubmit during desk review."},
    )
    assert resubmit_resp.status_code == 409, resubmit_resp.text
    assert resubmit_resp.json()["code"] == "invalid_status_transition"

    # Verify manuscript status and history were untouched.
    ms_after = client.get(
        f"/api/v1/manuscripts/{ms['id']}",
        headers=ctx["author_headers"],
    )
    assert ms_after.status_code == 200, ms_after.text
    assert ms_after.json()["status"] == "desk_review"

    history_after = client.get(
        f"/api/v1/manuscripts/{ms['id']}/status-history",
        headers=ctx["author_headers"],
    )
    assert history_after.status_code == 200, history_after.text
    assert len(history_after.json()) == history_count_before


def test_sqlite_alembic_upgrade_downgrade_upgrade_roundtrip_with_fk_data(tmp_path: Path) -> None:
    """SQLite Alembic upgrade head -> downgrade across batch_alter_table revisions with FK rows -> upgrade head succeeds cleanly."""
    db_path = tmp_path / "alembic_roundtrip.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    alembic_cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(alembic_cfg, "head")

    # Seed parent + child rows referencing users and journals so op.batch_alter_table("users")
    # and op.batch_alter_table("journal_workflow_configs") rebuild populated tables with live FKs.
    engine = create_db_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        session_local = create_session_factory(engine)
        with session_local() as session:
            user = User(
                email="seed@uni.edu",
                password_hash="hashed-password",
                full_name="Seed User",
            )
            journal = Journal(
                title="Seed Journal",
                slug="seed-journal",
            )
            session.add_all([user, journal])
            session.flush()
            session.add(JournalWorkflowConfig(journal_id=journal.id))
            session.add(
                JournalMembership(
                    journal_id=journal.id,
                    user_id=user.id,
                    role=JournalRole.AUTHOR.value,
                )
            )
            session.commit()
    finally:
        engine.dispose()

    # Downgrade across 0017 and 0009-0011 with live FK-linked rows, then back to head, then full base -> head.
    command.downgrade(alembic_cfg, "0008_create_plagiarism_reports")
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")

    # Verify runtime engine still enforces PRAGMA foreign_keys=ON and database has zero FK violations.
    verify_engine = create_db_engine(db_url)
    try:
        with verify_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
            assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    finally:
        verify_engine.dispose()
