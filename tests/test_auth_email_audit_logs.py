"""HTTP API tests for persisting auth verification and password-reset emails in EmailLog."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
import re
import smtplib
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.email import EmailAdapter
from app.adapters.storage import StorageAdapter
from app.api.deps import get_email_adapter, get_storage_adapter
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.main import create_app
from app.models.notification import EmailLog


def _extract_verification_token(email_body: str) -> str:
    match = re.search(r"Verification Token:\s*(\S+)", email_body)
    assert match is not None, f"Verification token not found in email body:\n{email_body}"
    return match.group(1)


def _extract_reset_token(email_body: str) -> str:
    match = re.search(r"Reset Token:\s*(\S+)", email_body)
    assert match is not None, f"Reset token not found in email body:\n{email_body}"
    return match.group(1)


@contextmanager
def _build_client(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    email_adapter: EmailAdapter | None = None,
) -> Generator[TestClient, None, None]:
    app = create_app(settings)

    def _override_get_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_adapter] = lambda: storage_adapter
    if email_adapter is not None:
        app.dependency_overrides[get_email_adapter] = lambda: email_adapter

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_register_and_resend_persist_verification_emails_in_admin_email_logs(
    client: TestClient,
    admin_headers: dict[str, str],
) -> None:
    email = "verify.audit@university.edu"
    password = "StrongPassword123!"

    reg_resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": "Dr. Verify Audit",
        },
    )
    assert reg_resp.status_code == 201

    logs_after_reg = client.get(
        f"/api/v1/admin/email-logs?recipient_email={email}",
        headers=admin_headers,
    )
    assert logs_after_reg.status_code == 200
    reg_items = logs_after_reg.json()["items"]
    assert len(reg_items) == 1
    assert reg_items[0]["recipient_email"] == email
    assert reg_items[0]["subject"] == "Verify Your Email Address"
    assert reg_items[0]["provider"] == "database"
    assert reg_items[0]["status"] == "logged"
    assert reg_items[0]["error_message"] is None
    first_token = _extract_verification_token(reg_items[0]["body"])

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_resp.status_code == 200
    user_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    resend_resp = client.post(
        "/api/v1/auth/email-verification/resend",
        headers=user_headers,
    )
    assert resend_resp.status_code == 202

    logs_after_resend = client.get(
        f"/api/v1/admin/email-logs?recipient_email={email}",
        headers=admin_headers,
    )
    assert logs_after_resend.status_code == 200
    resend_items = logs_after_resend.json()["items"]
    assert len(resend_items) == 2
    assert resend_items[0]["subject"] == "Verify Your Email Address"
    assert resend_items[0]["provider"] == "database"
    assert resend_items[0]["status"] == "logged"
    second_token = _extract_verification_token(resend_items[0]["body"])
    assert second_token != first_token

    # Token retrieved from /admin/email-logs completes verification end-to-end
    confirm_resp = client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": second_token},
    )
    assert confirm_resp.status_code == 200

    # Resend after verification is a no-op and writes no additional EmailLog row
    noop_resp = client.post(
        "/api/v1/auth/email-verification/resend",
        headers=user_headers,
    )
    assert noop_resp.status_code == 202
    logs_after_noop = client.get(
        f"/api/v1/admin/email-logs?recipient_email={email}",
        headers=admin_headers,
    )
    assert logs_after_noop.status_code == 200
    assert logs_after_noop.json()["total"] == 2


def test_password_reset_request_persists_email_log_and_skips_unknown_or_inactive(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
) -> None:
    active_user = register_user(
        email="reset.audit@university.edu",
        password="InitialPassword123!",
        full_name="Dr. Reset Audit",
    )
    inactive_user = register_user(
        email="inactive.audit@university.edu",
        password="InitialPassword123!",
        full_name="Dr. Inactive Audit",
    )
    deactivate_resp = client.patch(
        f"/api/v1/admin/users/{inactive_user['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivate_resp.status_code == 200

    # Active user password-reset request logs reset instructions
    reset_resp = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": active_user["email"]},
    )
    assert reset_resp.status_code == 202

    active_logs = client.get(
        f"/api/v1/admin/email-logs?recipient_email={active_user['email']}",
        headers=admin_headers,
    ).json()["items"]
    reset_logs = [item for item in active_logs if item["subject"] == "Password Reset Instructions"]
    assert len(reset_logs) == 1
    assert reset_logs[0]["provider"] == "database"
    assert reset_logs[0]["status"] == "logged"
    assert reset_logs[0]["error_message"] is None
    reset_token = _extract_reset_token(reset_logs[0]["body"])

    # Token retrieved from /admin/email-logs completes password reset end-to-end
    confirm_resp = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "UpdatedPassword456!"},
    )
    assert confirm_resp.status_code == 200

    # Unknown email -> 202 Accepted and 0 EmailLog rows
    unknown_email = "nobody.audit@university.edu"
    unknown_resp = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": unknown_email},
    )
    assert unknown_resp.status_code == 202
    unknown_logs = client.get(
        f"/api/v1/admin/email-logs?recipient_email={unknown_email}",
        headers=admin_headers,
    ).json()
    assert unknown_logs["total"] == 0

    # Deactivated user -> 202 Accepted and no Password Reset Instructions row
    inactive_resp = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": inactive_user["email"]},
    )
    assert inactive_resp.status_code == 202
    inactive_logs = client.get(
        f"/api/v1/admin/email-logs?recipient_email={inactive_user['email']}",
        headers=admin_headers,
    ).json()["items"]
    assert not any(item["subject"] == "Password Reset Instructions" for item in inactive_logs)


def test_auth_email_logging_handles_none_stub_and_non_fatal_failures(
    test_settings: Settings,
    session_factory: sessionmaker[Session],
    storage_adapter: StorageAdapter,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Custom EmailAdapter stub returning None does not break auth endpoints and writes no EmailLog
    class NoneReturningStub(EmailAdapter):
        def __init__(self) -> None:
            self.calls: list[str] = []

        def send_email(
            self,
            *,
            recipient_email: str,
            subject: str,
            body: str,
        ) -> Any:
            _ = body
            self.calls.append(f"{recipient_email}:{subject}")
            return None

    stub = NoneReturningStub()
    with _build_client(
        settings=test_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
        email_adapter=stub,
    ) as stub_client:
        email = "stub.none@university.edu"
        password = "StrongPassword123!"
        assert stub_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Dr. Stub None"},
        ).status_code == 201

        login_resp = stub_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}
        assert stub_client.post("/api/v1/auth/email-verification/resend", headers=headers).status_code == 202
        assert stub_client.post("/api/v1/auth/password-reset/request", json={"email": email}).status_code == 202

        assert len(stub.calls) == 3
        stub_logs = stub_client.get(
            f"/api/v1/admin/email-logs?recipient_email={email}",
            headers=admin_headers,
        ).json()
        assert stub_logs["total"] == 0

    # 2. Unreachable SMTP records failed EmailLog rows without failing auth requests
    smtp_settings = test_settings.model_copy(
        update={
            "smtp_host": "smtp.test.invalid",
            "smtp_port": 587,
            "smtp_from_email": "editorial@journal-platform.org",
            "smtp_use_tls": True,
        }
    )

    def _failing_smtp(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("Connection refused by unreachable SMTP server")

    monkeypatch.setattr(smtplib, "SMTP", _failing_smtp)
    with _build_client(
        settings=smtp_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
    ) as smtp_client:
        smtp_email = "smtp.fail.auth@university.edu"
        smtp_password = "StrongPassword123!"
        assert smtp_client.post(
            "/api/v1/auth/register",
            json={
                "email": smtp_email,
                "password": smtp_password,
                "full_name": "Dr. SMTP Fail",
            },
        ).status_code == 201
        smtp_login = smtp_client.post(
            "/api/v1/auth/login",
            json={"email": smtp_email, "password": smtp_password},
        )
        smtp_user_headers = {"Authorization": f"Bearer {smtp_login.json()['access_token']}"}
        assert smtp_client.post(
            "/api/v1/auth/email-verification/resend",
            headers=smtp_user_headers,
        ).status_code == 202
        assert smtp_client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": smtp_email},
        ).status_code == 202

        smtp_logs = smtp_client.get(
            f"/api/v1/admin/email-logs?recipient_email={smtp_email}",
            headers=admin_headers,
        ).json()["items"]
        assert len(smtp_logs) == 3
        assert all(item["provider"] == "smtp" for item in smtp_logs)
        assert all(item["status"] == "failed" for item in smtp_logs)
        assert all("Connection refused" in (item["error_message"] or "") for item in smtp_logs)

    # 3. Audit-log DB commit failure is non-fatal for auth endpoints
    original_commit = Session.commit

    def _failing_email_log_commit(self: Session) -> None:
        if any(isinstance(obj, EmailLog) for obj in self.new):
            raise RuntimeError("Simulated email_logs write failure")
        original_commit(self)

    monkeypatch.setattr(Session, "commit", _failing_email_log_commit)
    with _build_client(
        settings=test_settings,
        session_factory=session_factory,
        storage_adapter=storage_adapter,
    ) as db_fail_client:
        resilient_email = "audit.fail@university.edu"
        assert db_fail_client.post(
            "/api/v1/auth/register",
            json={
                "email": resilient_email,
                "password": "StrongPassword123!",
                "full_name": "Dr. Audit Fail",
            },
        ).status_code == 201
        assert db_fail_client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": resilient_email},
        ).status_code == 202
