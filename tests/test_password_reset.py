"""HTTP API tests for email-based password reset flow."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import re
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.email import EmailAdapter, EmailDispatchResult
from app.adapters.storage import StorageAdapter
from app.api.deps import get_email_adapter, get_storage_adapter
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.main import create_app
from app.models.notification import EmailLogStatus
from app.models.password_reset import PasswordResetToken


@dataclass(frozen=True)
class CapturedEmail:
    """In-memory record of an outgoing email captured during password reset tests."""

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


def _extract_reset_token(email_body: str) -> str:
    match = re.search(r"Reset Token:\s*(\S+)", email_body)
    assert match is not None, f"Reset token not found in email body:\n{email_body}"
    return match.group(1)


@pytest.fixture
def email_adapter() -> InMemoryEmailAdapter:
    return InMemoryEmailAdapter()


@contextmanager
def _client_with_email_adapter(
    *,
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_adapter: EmailAdapter,
) -> Generator[TestClient, None, None]:
    """Create a TestClient with DB, settings, storage, and custom EmailAdapter overrides."""
    app = create_app(test_settings)

    def _override_get_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_storage_adapter] = lambda: storage_adapter
    app.dependency_overrides[get_email_adapter] = lambda: email_adapter

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def reset_client(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_adapter: InMemoryEmailAdapter,
) -> Generator[TestClient, None, None]:
    """TestClient wired with an in-memory EmailAdapter override."""
    with _client_with_email_adapter(
        test_settings=test_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
        email_adapter=email_adapter,
    ) as test_client:
        yield test_client


def test_password_reset_request_dispatches_email_and_stores_only_sha256_hash(
    reset_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    user = register_user(email="reset.author@university.edu", password="InitialPassword123!")

    response = reset_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "  RESET.AUTHOR@University.EDU "},
    )
    assert response.status_code == 202
    body = response.json()
    assert "message" in body and body["message"]

    assert len(email_adapter.sent) == 1
    captured = email_adapter.sent[0]
    assert captured.recipient_email == "reset.author@university.edu"
    assert "reset" in captured.subject.lower()

    raw_token = _extract_reset_token(captured.body)
    assert len(raw_token) >= 32

    expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    tokens = list(db_session.scalars(select(PasswordResetToken)).all())
    assert len(tokens) == 1
    assert tokens[0].user_id == user["id"]
    assert tokens[0].token_hash == expected_hash
    assert tokens[0].token_hash != raw_token
    assert tokens[0].used_at is None
    assert tokens[0].expires_at > tokens[0].created_at


def test_password_reset_request_non_existent_and_inactive_user_uniform_202_no_email(
    reset_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    admin_headers: dict[str, str],
) -> None:
    active_user = register_user(email="active.check@university.edu", password="ActivePassword123!")
    inactive_user = register_user(email="inactive.check@university.edu", password="InactivePassword123!")

    deactivate_res = reset_client.patch(
        f"/api/v1/admin/users/{inactive_user['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivate_res.status_code == 200

    unknown_resp = reset_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "does.not.exist@university.edu"},
    )
    inactive_resp = reset_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": inactive_user["email"]},
    )
    active_resp = reset_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": active_user["email"]},
    )

    assert unknown_resp.status_code == 202
    assert inactive_resp.status_code == 202
    assert active_resp.status_code == 202
    # Uniform response body prevents email enumeration
    assert unknown_resp.json() == active_resp.json()
    assert inactive_resp.json() == active_resp.json()

    # Only the active user receives an email and gets a token row
    assert len(email_adapter.sent) == 1
    assert email_adapter.sent[0].recipient_email == active_user["email"]
    tokens = list(db_session.scalars(select(PasswordResetToken)).all())
    assert len(tokens) == 1
    assert tokens[0].user_id == active_user["id"]


def test_password_reset_confirm_updates_password_and_allows_new_login(
    reset_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    user = register_user(email="confirm.user@university.edu", password="OldPassword123!")

    req_resp = reset_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": user["email"]},
    )
    assert req_resp.status_code == 202
    raw_token = _extract_reset_token(email_adapter.sent[0].body)

    confirm_resp = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": "BrandNewPassword456!"},
    )
    assert confirm_resp.status_code == 200
    assert "message" in confirm_resp.json()

    # Old password no longer works
    old_login = reset_client.post(
        "/api/v1/auth/login",
        json={"email": user["email"], "password": "OldPassword123!"},
    )
    assert old_login.status_code == 401
    assert old_login.json()["code"] == "invalid_credentials"

    # New password works
    new_login = reset_client.post(
        "/api/v1/auth/login",
        json={"email": user["email"], "password": "BrandNewPassword456!"},
    )
    assert new_login.status_code == 200
    assert new_login.json()["access_token"]

    # Token is marked used
    token_row = db_session.scalar(select(PasswordResetToken))
    assert token_row is not None
    assert token_row.used_at is not None


def test_password_reset_confirm_rejects_reused_invalid_expired_and_short_password(
    reset_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    user = register_user(email="edge.user@university.edu", password="InitialPassword123!")

    # Unknown token -> 400
    unknown_resp = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": "non-existent-reset-token", "new_password": "ValidPassword123!"},
    )
    assert unknown_resp.status_code == 400
    assert unknown_resp.json()["code"] == "invalid_password_reset_token"

    # Short password -> 422
    short_pw_resp = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": "some-token", "new_password": "short"},
    )
    assert short_pw_resp.status_code == 422
    assert short_pw_resp.json()["code"] == "validation_error"

    # Reused token -> 400
    reset_client.post("/api/v1/auth/password-reset/request", json={"email": user["email"]})
    first_token = _extract_reset_token(email_adapter.sent[-1].body)
    ok_resp = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": first_token, "new_password": "FirstResetPassword123!"},
    )
    assert ok_resp.status_code == 200

    reuse_resp = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": first_token, "new_password": "SecondResetPassword123!"},
    )
    assert reuse_resp.status_code == 400
    assert reuse_resp.json()["code"] == "password_reset_token_already_used"

    # Expired token -> 400
    reset_client.post("/api/v1/auth/password-reset/request", json={"email": user["email"]})
    expired_raw = _extract_reset_token(email_adapter.sent[-1].body)
    expired_hash = hashlib.sha256(expired_raw.encode("utf-8")).hexdigest()
    token_row = db_session.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == expired_hash)
    )
    assert token_row is not None
    token_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    expired_resp = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": expired_raw, "new_password": "ThirdResetPassword123!"},
    )
    assert expired_resp.status_code == 400
    assert expired_resp.json()["code"] == "password_reset_token_expired"


def test_password_reset_confirm_invalidates_other_open_tokens_for_same_user_only(
    reset_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    user_a = register_user(email="multi.a@university.edu", password="UserAPassword123!")
    user_b = register_user(email="multi.b@university.edu", password="UserBPassword123!")

    # Issue two tokens for user A and one for user B
    reset_client.post("/api/v1/auth/password-reset/request", json={"email": user_a["email"]})
    token_a1 = _extract_reset_token(email_adapter.sent[-1].body)
    reset_client.post("/api/v1/auth/password-reset/request", json={"email": user_a["email"]})
    token_a2 = _extract_reset_token(email_adapter.sent[-1].body)
    reset_client.post("/api/v1/auth/password-reset/request", json={"email": user_b["email"]})
    token_b = _extract_reset_token(email_adapter.sent[-1].body)

    assert token_a1 != token_a2

    # Confirming token_a2 succeeds and invalidates token_a1
    confirm_a2 = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": token_a2, "new_password": "UserANewPassword456!"},
    )
    assert confirm_a2.status_code == 200

    confirm_a1 = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": token_a1, "new_password": "UserAAnotherPass789!"},
    )
    assert confirm_a1.status_code == 400
    assert confirm_a1.json()["code"] == "password_reset_token_already_used"

    # User B's token remains valid and unaffected
    confirm_b = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": token_b, "new_password": "UserBNewPassword456!"},
    )
    assert confirm_b.status_code == 200


def test_password_reset_confirm_rejects_deactivated_user(
    reset_client: TestClient,
    email_adapter: InMemoryEmailAdapter,
    register_user: Callable[..., dict[str, Any]],
    admin_headers: dict[str, str],
) -> None:
    user = register_user(email="deactivated.confirm@university.edu", password="OldPassword123!")
    reset_client.post("/api/v1/auth/password-reset/request", json={"email": user["email"]})
    raw_token = _extract_reset_token(email_adapter.sent[-1].body)

    deactivate_res = reset_client.patch(
        f"/api/v1/admin/users/{user['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivate_res.status_code == 200

    confirm_res = reset_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": "NewPassword456!"},
    )
    assert confirm_res.status_code == 403
    assert confirm_res.json()["code"] == "account_deactivated"


def test_password_reset_request_survives_email_adapter_failure(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    class CrashingEmailAdapter(EmailAdapter):
        def send_email(
            self,
            *,
            recipient_email: str,
            subject: str,
            body: str,
        ) -> EmailDispatchResult:
            raise RuntimeError(f"Simulated email outage for {recipient_email}")

    user = register_user(email="crash.safe@university.edu", password="SafePassword123!")

    with _client_with_email_adapter(
        test_settings=test_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
        email_adapter=CrashingEmailAdapter(),
    ) as crash_client:
        resp = crash_client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": user["email"]},
        )
        assert resp.status_code == 202
        assert "message" in resp.json()
