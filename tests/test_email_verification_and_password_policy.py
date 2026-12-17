"""HTTP API tests for email verification flow and password strength policy."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import io
import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.email import EmailAdapter, EmailDispatchResult
from app.adapters.storage import StorageAdapter
from app.api.deps import get_email_adapter, get_storage_adapter
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models.email_verification import EmailVerificationToken
from app.models.journal import Journal, JournalWorkflowConfig
from app.models.notification import EmailLogStatus
from app.models.user import User

def _build_valid_pdf_bytes() -> bytes:
    """Create a valid minimal single-page PDF containing extractable ASCII text."""
    stream = b"BT /F1 12 Tf 72 720 Td (Verification Gated Scholarly Manuscript Content For Testing Submission) Tj ET\n"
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
            + b"endstream\nendobj\n"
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


@dataclass(frozen=True)
class CapturedEmail:
    """In-memory record of an outgoing email captured during verification tests."""

    recipient_email: str
    subject: str
    body: str


class InMemoryEmailAdapter(EmailAdapter):
    """Deterministic in-memory EmailAdapter capturing outgoing emails without I/O."""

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


def _extract_verification_token(email_body: str) -> str:
    match = re.search(r"Verification Token:\s*(\S+)", email_body)
    assert match is not None, f"Verification token not found in email body:\n{email_body}"
    return match.group(1)


def _extract_reset_token(email_body: str) -> str:
    match = re.search(r"Reset Token:\s*(\S+)", email_body)
    assert match is not None, f"Reset token not found in email body:\n{email_body}"
    return match.group(1)


@pytest.fixture
def email_adapter() -> InMemoryEmailAdapter:
    return InMemoryEmailAdapter()


@contextmanager
def _build_client(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_adapter: EmailAdapter,
) -> Generator[TestClient, None, None]:
    app = create_app(settings)

    def _override_get_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_adapter] = lambda: storage_adapter
    app.dependency_overrides[get_email_adapter] = lambda: email_adapter

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def verify_client(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_adapter: InMemoryEmailAdapter,
) -> Generator[TestClient, None, None]:
    with _build_client(
        settings=test_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
        email_adapter=email_adapter,
    ) as test_client:
        yield test_client


def test_registration_sets_unverified_and_dispatches_sha256_token(
    verify_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
    admin_headers: dict[str, str],
) -> None:
    register_resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "new.scholar@university.edu",
            "password": "StrongPassword123!",
            "full_name": "Dr. New Scholar",
            "affiliation": "Northbridge University",
        },
    )
    assert register_resp.status_code == 201
    created = register_resp.json()
    assert created["is_email_verified"] is False

    # Email dispatched with verification token
    assert len(email_adapter.sent) == 1
    captured = email_adapter.sent[0]
    assert captured.recipient_email == "new.scholar@university.edu"
    assert "verify" in captured.subject.lower()
    raw_token = _extract_verification_token(captured.body)
    assert len(raw_token) >= 32

    # Only SHA-256 hash stored in DB
    expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    tokens = list(
        db_session.scalars(
            select(EmailVerificationToken).where(
                EmailVerificationToken.user_id == created["id"]
            )
        ).all()
    )
    assert len(tokens) == 1
    assert tokens[0].token_hash == expected_hash
    assert tokens[0].token_hash != raw_token
    assert tokens[0].used_at is None
    assert tokens[0].expires_at > tokens[0].created_at

    # Exposed on GET /users/me and GET /admin/users
    login_resp = verify_client.post(
        "/api/v1/auth/login",
        json={"email": "new.scholar@university.edu", "password": "StrongPassword123!"},
    )
    assert login_resp.status_code == 200
    me_resp = verify_client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {login_resp.json()['access_token']}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["is_email_verified"] is False

    admin_list_resp = verify_client.get("/api/v1/admin/users", headers=admin_headers)
    assert admin_list_resp.status_code == 200
    matching = [
        item for item in admin_list_resp.json()["items"] if item["id"] == created["id"]
    ]
    assert len(matching) == 1
    assert matching[0]["is_email_verified"] is False


def test_registration_survives_email_adapter_failure(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
) -> None:
    class CrashingEmailAdapter(EmailAdapter):
        def send_email(
            self,
            *,
            recipient_email: str,
            subject: str,
            body: str,
        ) -> EmailDispatchResult:
            raise RuntimeError(f"SMTP outage for {recipient_email}")

    with _build_client(
        settings=test_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
        email_adapter=CrashingEmailAdapter(),
    ) as crash_client:
        resp = crash_client.post(
            "/api/v1/auth/register",
            json={
                "email": "resilient.user@university.edu",
                "password": "StrongPassword123!",
                "full_name": "Dr. Resilient User",
            },
        )
        assert resp.status_code == 201
        assert resp.json()["is_email_verified"] is False


def test_email_verification_confirm_and_edge_cases(
    verify_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
    admin_headers: dict[str, str],
) -> None:
    # Unknown token -> 400
    unknown_resp = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": "unknown-verification-token"},
    )
    assert unknown_resp.status_code == 400
    assert unknown_resp.json()["code"] == "invalid_email_verification_token"

    # Register and confirm
    reg_resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "confirm.verify@university.edu",
            "password": "StrongPassword123!",
            "full_name": "Dr. Confirm Verify",
        },
    )
    assert reg_resp.status_code == 201
    raw_token = _extract_verification_token(email_adapter.sent[-1].body)

    confirm_resp = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": raw_token},
    )
    assert confirm_resp.status_code == 200
    assert "message" in confirm_resp.json()

    login_resp = verify_client.post(
        "/api/v1/auth/login",
        json={"email": "confirm.verify@university.edu", "password": "StrongPassword123!"},
    )
    me_resp = verify_client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {login_resp.json()['access_token']}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["is_email_verified"] is True

    # Reused token -> 400
    reuse_resp = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": raw_token},
    )
    assert reuse_resp.status_code == 400
    assert reuse_resp.json()["code"] == "email_verification_token_already_used"

    # Expired token -> 400
    exp_user_resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "expired.verify@university.edu",
            "password": "StrongPassword123!",
            "full_name": "Dr. Expired Verify",
        },
    )
    assert exp_user_resp.status_code == 201
    expired_raw = _extract_verification_token(email_adapter.sent[-1].body)
    expired_hash = hashlib.sha256(expired_raw.encode("utf-8")).hexdigest()
    token_row = db_session.scalar(
        select(EmailVerificationToken).where(
            EmailVerificationToken.token_hash == expired_hash
        )
    )
    assert token_row is not None
    token_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    expired_resp = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": expired_raw},
    )
    assert expired_resp.status_code == 400
    assert expired_resp.json()["code"] == "email_verification_token_expired"

    # Deactivated user -> 403
    deact_user = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "deact.verify@university.edu",
            "password": "StrongPassword123!",
            "full_name": "Dr. Deact Verify",
        },
    ).json()
    deact_token = _extract_verification_token(email_adapter.sent[-1].body)
    deact_patch = verify_client.patch(
        f"/api/v1/admin/users/{deact_user['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact_patch.status_code == 200

    deact_confirm = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": deact_token},
    )
    assert deact_confirm.status_code == 403
    assert deact_confirm.json()["code"] == "account_deactivated"


def test_email_verification_resend_invalidates_old_token_and_noop_when_verified(
    verify_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
) -> None:
    # Requires authentication
    unauth_resp = verify_client.post("/api/v1/auth/email-verification/resend")
    assert unauth_resp.status_code == 401

    reg_resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "resend.user@university.edu",
            "password": "StrongPassword123!",
            "full_name": "Dr. Resend User",
        },
    )
    assert reg_resp.status_code == 201
    first_token = _extract_verification_token(email_adapter.sent[-1].body)

    login_resp = verify_client.post(
        "/api/v1/auth/login",
        json={"email": "resend.user@university.edu", "password": "StrongPassword123!"},
    )
    headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # Resend issues a new token and invalidates the old one
    resend_resp = verify_client.post(
        "/api/v1/auth/email-verification/resend",
        headers=headers,
    )
    assert resend_resp.status_code == 202
    assert len(email_adapter.sent) == 2
    second_token = _extract_verification_token(email_adapter.sent[-1].body)
    assert second_token != first_token

    old_confirm = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": first_token},
    )
    assert old_confirm.status_code == 400
    assert old_confirm.json()["code"] == "email_verification_token_already_used"

    new_confirm = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": second_token},
    )
    assert new_confirm.status_code == 200

    # Already verified -> idempotent 202 no-op without sending another email
    noop_resp = verify_client.post(
        "/api/v1/auth/email-verification/resend",
        headers=headers,
    )
    assert noop_resp.status_code == 202
    assert len(email_adapter.sent) == 2


def test_password_reset_confirm_verifies_email_and_invalidates_open_verification_tokens(
    verify_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
) -> None:
    reg_resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "reset.verifies@university.edu",
            "password": "InitialPassword123!",
            "full_name": "Dr. Reset Verifies",
        },
    )
    assert reg_resp.status_code == 201
    assert reg_resp.json()["is_email_verified"] is False
    verification_token = _extract_verification_token(email_adapter.sent[-1].body)

    reset_req = verify_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "reset.verifies@university.edu"},
    )
    assert reset_req.status_code == 202
    reset_token = _extract_reset_token(email_adapter.sent[-1].body)

    reset_confirm = verify_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "UpdatedPassword456!"},
    )
    assert reset_confirm.status_code == 200

    login_resp = verify_client.post(
        "/api/v1/auth/login",
        json={"email": "reset.verifies@university.edu", "password": "UpdatedPassword456!"},
    )
    assert login_resp.status_code == 200
    me_resp = verify_client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {login_resp.json()['access_token']}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["is_email_verified"] is True

    # Prior open verification token was invalidated by password reset confirmation
    stale_verify = verify_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": verification_token},
    )
    assert stale_verify.status_code == 400
    assert stale_verify.json()["code"] == "email_verification_token_already_used"


def test_require_email_verification_gate_blocks_login_and_submission_until_confirmed(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
) -> None:
    strict_settings = test_settings.model_copy(update={"require_email_verification": True})

    # Seed an active journal for submission test
    journal = Journal(
        slug="strict-verify-journal",
        title="Journal of Strict Verification",
        is_active=True,
    )
    db_session.add(journal)
    db_session.flush()
    db_session.add(JournalWorkflowConfig(journal_id=journal.id))
    db_session.commit()

    with _build_client(
        settings=strict_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
        email_adapter=email_adapter,
    ) as strict_client:
        # Register non-admin author
        author_resp = strict_client.post(
            "/api/v1/auth/register",
            json={
                "email": "strict.author@university.edu",
                "password": "StrongPassword123!",
                "full_name": "Dr. Strict Author",
            },
        )
        assert author_resp.status_code == 201
        author = author_resp.json()
        author_token = _extract_verification_token(email_adapter.sent[-1].body)

        # Unverified non-admin login is blocked with 403 email_not_verified
        blocked_login = strict_client.post(
            "/api/v1/auth/login",
            json={"email": "strict.author@university.edu", "password": "StrongPassword123!"},
        )
        assert blocked_login.status_code == 403
        assert blocked_login.json()["code"] == "email_not_verified"

        # Unverified system admin is exempted from login block
        admin_reg = strict_client.post(
            "/api/v1/auth/register",
            json={
                "email": "strict.admin@university.edu",
                "password": "AdminPassword123!",
                "full_name": "Strict Admin",
            },
        ).json()
        admin_db = db_session.get(User, admin_reg["id"])
        assert admin_db is not None
        admin_db.is_system_admin = True
        db_session.commit()

        admin_login = strict_client.post(
            "/api/v1/auth/login",
            json={"email": "strict.admin@university.edu", "password": "AdminPassword123!"},
        )
        assert admin_login.status_code == 200

        # Simulate an unverified author who already has an access token trying to submit a draft
        access_token, _ = create_access_token(author["id"], strict_settings)
        author_headers = {"Authorization": f"Bearer {access_token}"}

        draft_resp = strict_client.post(
            "/api/v1/manuscripts",
            headers=author_headers,
            json={
                "journal_id": journal.id,
                "title": "Verification Gated Submission",
                "abstract": "A complete abstract for testing email verification enforcement.",
                "keywords": ["verification", "security"],
            },
        )
        assert draft_resp.status_code == 201
        manuscript_id = draft_resp.json()["id"]

        upload_resp = strict_client.post(
            f"/api/v1/manuscripts/{manuscript_id}/versions",
            headers=author_headers,
            files={"file": ("paper.pdf", _build_valid_pdf_bytes(), "application/pdf")},
        )
        assert upload_resp.status_code == 201, upload_resp.text

        blocked_submit = strict_client.post(
            f"/api/v1/manuscripts/{manuscript_id}/submit",
            headers=author_headers,
        )
        assert blocked_submit.status_code == 403
        assert blocked_submit.json()["code"] == "email_not_verified"

        # Confirm email verification -> both login and manuscript submission now succeed
        confirm_resp = strict_client.post(
            "/api/v1/auth/email-verification/confirm",
            json={"token": author_token},
        )
        assert confirm_resp.status_code == 200

        allowed_login = strict_client.post(
            "/api/v1/auth/login",
            json={"email": "strict.author@university.edu", "password": "StrongPassword123!"},
        )
        assert allowed_login.status_code == 200
        fresh_headers = {"Authorization": f"Bearer {allowed_login.json()['access_token']}"}

        allowed_submit = strict_client.post(
            f"/api/v1/manuscripts/{manuscript_id}/submit",
            headers=fresh_headers,
        )
        assert allowed_submit.status_code == 200
        assert allowed_submit.json()["status"] == "submitted"


@pytest.mark.parametrize(
    "weak_password",
    [
        "aaaaaaaa",
        "11111111",
        "12345678",
        "password",
        "password123",
        "qwerty123",
        "alllowercase1",
        "NOUPPERCASE1",
        "NoDigitsHere",
        "Short1!",
        "weak.check@university.edu",
        "WEAK.CHECK@UNIVERSITY.EDU",
    ],
)
def test_password_strength_policy_rejects_weak_passwords_on_register(
    verify_client: TestClient,
    weak_password: str,
) -> None:
    resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "weak.check@university.edu",
            "password": weak_password,
            "full_name": "Dr. Weak Password",
        },
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


@pytest.mark.parametrize(
    "weak_password",
    [
        "aaaaaaaa",
        "12345678",
        "password123",
        "alllowercase1",
        "NOUPPERCASE1",
        "NoDigitsHere",
    ],
)
def test_password_strength_policy_rejects_weak_passwords_on_reset_confirm(
    verify_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    weak_password: str,
) -> None:
    reg_resp = verify_client.post(
        "/api/v1/auth/register",
        json={
            "email": "reset.policy@university.edu",
            "password": "StrongPassword123!",
            "full_name": "Dr. Reset Policy",
        },
    )
    assert reg_resp.status_code == 201
    verify_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "reset.policy@university.edu"},
    )
    raw_token = _extract_reset_token(email_adapter.sent[-1].body)

    resp = verify_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": weak_password},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


def test_login_does_not_reject_legacy_weak_password(
    verify_client: TestClient,
    db_session: Session,
) -> None:
    legacy_user = User(
        email="legacy.user@university.edu",
        password_hash=hash_password("aaaaaaaa"),
        full_name="Dr. Legacy Account",
        expertise_keywords=[],
        is_active=True,
        is_email_verified=True,
    )
    db_session.add(legacy_user)
    db_session.commit()

    login_resp = verify_client.post(
        "/api/v1/auth/login",
        json={"email": "legacy.user@university.edu", "password": "aaaaaaaa"},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["access_token"]
