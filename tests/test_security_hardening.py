"""Tests for 14c: refresh token revocation, auth rate limiting, co-author read-only access, and /ready probe."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi.testclient import TestClient

from app.core.config import Settings


def test_refresh_token_includes_jti_and_logout_revokes_token_idempotently(
    client: TestClient,
    test_settings: Settings,
    register_user: Callable[..., dict[str, Any]],
    login_user: Callable[..., dict[str, Any]],
) -> None:
    """Logout persists refresh token jti, blocks subsequent /auth/refresh with 401 token_revoked, and is idempotent."""
    register_user(email="logout.author@university.edu")
    tokens = login_user(email="logout.author@university.edu")
    refresh_token = tokens["refresh_token"]

    decoded = jwt.decode(
        refresh_token,
        test_settings.jwt_secret_key,
        algorithms=[test_settings.jwt_algorithm],
    )
    assert isinstance(decoded.get("jti"), str)
    assert len(decoded["jti"]) >= 16

    logout_resp = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
    )
    assert logout_resp.status_code == 204, logout_resp.text

    # Repeat logout with the same refresh token must be idempotent.
    repeat_logout_resp = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
    )
    assert repeat_logout_resp.status_code == 204, repeat_logout_resp.text

    # Refreshing with the revoked token must fail with 401 token_revoked.
    refresh_resp = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refresh_resp.status_code == 401, refresh_resp.text
    assert refresh_resp.json()["code"] == "token_revoked"


def test_refresh_remains_backwards_compatible_with_legacy_token_without_jti(
    client: TestClient,
    test_settings: Settings,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    """A valid refresh token lacking a jti claim is still accepted for backwards compatibility."""
    user = register_user(email="legacy.refresh@university.edu")
    now = datetime.now(UTC)
    legacy_refresh = jwt.encode(
        {
            "sub": str(user["id"]),
            "type": "refresh",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(days=1)).timestamp()),
        },
        test_settings.jwt_secret_key,
        algorithm=test_settings.jwt_algorithm,
    )

    refresh_resp = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": legacy_refresh},
    )
    assert refresh_resp.status_code == 200, refresh_resp.text
    body = refresh_resp.json()
    assert body["access_token"]
    assert body["refresh_token"]


def test_auth_rate_limiting_blocks_excess_login_reset_and_resend_requests(
    test_settings: Settings,
    session_factory: Any,
    storage_adapter: Any,
) -> None:
    """Sliding-window rate limiter enforces 429 rate_limit_exceeded + Retry-After on login, reset, and resend."""
    from app.api.deps import get_storage_adapter
    from app.core.config import get_settings
    from app.core.database import get_db
    from app.main import create_app

    rate_limited_settings = test_settings.model_copy(
        update={
            "rate_limit_enabled": True,
            "rate_limit_window_seconds": 60,
            "rate_limit_login_max_requests": 2,
            "rate_limit_password_reset_max_requests": 2,
            "rate_limit_email_verification_resend_max_requests": 2,
        }
    )
    app = create_app(rate_limited_settings)

    def _override_get_db() -> Any:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: rate_limited_settings
    app.dependency_overrides[get_storage_adapter] = lambda: storage_adapter

    with TestClient(app) as rl_client:
        reg_resp = rl_client.post(
            "/api/v1/auth/register",
            json={
                "email": "ratelimit.user@university.edu",
                "password": "SecurePass123!",
                "full_name": "Dr. Rate Limit",
            },
        )
        assert reg_resp.status_code == 201, reg_resp.text

        # 1. Login rate limit (2 allowed, 3rd returns 429)
        login_1 = rl_client.post(
            "/api/v1/auth/login",
            json={"email": "ratelimit.user@university.edu", "password": "SecurePass123!"},
        )
        assert login_1.status_code == 200, login_1.text
        access_token = login_1.json()["access_token"]

        login_2 = rl_client.post(
            "/api/v1/auth/login",
            json={"email": "ratelimit.user@university.edu", "password": "WrongPassword1!"},
        )
        assert login_2.status_code == 401, login_2.text

        login_3 = rl_client.post(
            "/api/v1/auth/login",
            json={"email": "ratelimit.user@university.edu", "password": "SecurePass123!"},
        )
        assert login_3.status_code == 429, login_3.text
        assert login_3.json()["code"] == "rate_limit_exceeded"
        assert int(login_3.headers["Retry-After"]) >= 1

        # 2. Password reset request rate limit (2 allowed, 3rd returns 429)
        for _ in range(2):
            reset_ok = rl_client.post(
                "/api/v1/auth/password-reset/request",
                json={"email": "ratelimit.user@university.edu"},
            )
            assert reset_ok.status_code == 202, reset_ok.text

        reset_blocked = rl_client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "ratelimit.user@university.edu"},
        )
        assert reset_blocked.status_code == 429, reset_blocked.text
        assert reset_blocked.json()["code"] == "rate_limit_exceeded"
        assert int(reset_blocked.headers["Retry-After"]) >= 1

        # 3. Email verification resend rate limit (2 allowed, 3rd returns 429)
        auth_headers = {"Authorization": f"Bearer {access_token}"}
        for _ in range(2):
            resend_ok = rl_client.post(
                "/api/v1/auth/email-verification/resend",
                headers=auth_headers,
            )
            assert resend_ok.status_code == 202, resend_ok.text

        resend_blocked = rl_client.post(
            "/api/v1/auth/email-verification/resend",
            headers=auth_headers,
        )
        assert resend_blocked.status_code == 429, resend_blocked.text
        assert resend_blocked.json()["code"] == "rate_limit_exceeded"
        assert int(resend_blocked.headers["Retry-After"]) >= 1

    app.dependency_overrides.clear()


def test_registered_coauthor_readonly_access_blocks_mutations_and_preserves_self_coi(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Registered co-authors get read-only access across listings, versions, history, decisions, and masked reviews while mutations and Self-COI remain blocked."""
    from tests.pdf_helpers import build_sample_manuscript_pdf

    submitter = register_user(email="submitter.co@university.edu", full_name="Dr. Primary Author")
    coauthor = register_user(email="coauthor.editor@university.edu", full_name="Dr. Co-Author Editor")
    reviewer = register_user(email="reviewer.co@university.edu", full_name="Dr. Blind Reviewer")
    outsider = register_user(email="outsider.co@university.edu", full_name="Dr. Unrelated User")

    submitter_headers = auth_headers_for(email=submitter["email"])
    coauthor_headers = auth_headers_for(email=coauthor["email"])
    reviewer_headers = auth_headers_for(email=reviewer["email"])
    outsider_headers = auth_headers_for(email=outsider["email"])

    # Create a double-anonymous journal where coauthor is ALSO Chief Editor (tests Self-COI recusal).
    journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": "Journal of Collaborative Security",
            "slug": "jcs-coauthor",
            "description": "Double-anonymous journal for co-author read-only tests.",
            "scope_keywords": ["security", "collaboration"],
        },
    )
    assert journal_resp.status_code == 201, journal_resp.text
    journal_id = journal_resp.json()["id"]

    cfg_resp = client.patch(
        f"/api/v1/journals/{journal_id}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": "double_anonymous",
            "min_reviewers": 1,
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
            "require_plagiarism_check": False,
        },
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    # Grant co-author chief_editor role (tests Self-COI recusal) and reviewer role to reviewer.
    member_resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": coauthor["id"], "role": "chief_editor"},
    )
    assert member_resp.status_code == 201, member_resp.text
    reviewer_member_resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": reviewer["id"], "role": "reviewer"},
    )
    assert reviewer_member_resp.status_code == 201, reviewer_member_resp.text

    # Submitter creates a draft with coauthor linked via user_id.
    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=submitter_headers,
        json={
            "journal_id": journal_id,
            "title": "Zero-Trust Peer Review Architectures",
            "abstract": "An investigation of zero-trust mechanisms in scholarly publishing.",
            "keywords": ["security", "peer-review"],
            "co_authors": [
                {
                    "full_name": submitter["full_name"],
                    "email": submitter["email"],
                    "is_corresponding": True,
                    "user_id": submitter["id"],
                },
                {
                    "full_name": coauthor["full_name"],
                    "email": coauthor["email"],
                    "is_corresponding": False,
                    "user_id": coauthor["id"],
                },
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    manuscript_id = draft_resp.json()["id"]

    pdf_bytes = build_sample_manuscript_pdf("Zero-Trust Peer Review Architectures")

    # Co-author sees the manuscript in GET /api/v1/manuscripts/me and GET /api/v1/manuscripts.
    me_resp = client.get("/api/v1/manuscripts/me", headers=coauthor_headers)
    assert me_resp.status_code == 200, me_resp.text
    assert [item["id"] for item in me_resp.json()["items"]] == [manuscript_id]

    list_resp = client.get("/api/v1/manuscripts", headers=coauthor_headers)
    assert list_resp.status_code == 200, list_resp.text
    assert [item["id"] for item in list_resp.json()["items"]] == [manuscript_id]

    # Co-author can inspect details (and sees co_authors unmasked as an author), outsider cannot.
    detail_resp = client.get(f"/api/v1/manuscripts/{manuscript_id}", headers=coauthor_headers)
    assert detail_resp.status_code == 200, detail_resp.text
    assert len(detail_resp.json()["co_authors"]) == 2
    assert client.get(f"/api/v1/manuscripts/{manuscript_id}", headers=outsider_headers).status_code == 403

    # Co-author CANNOT mutate draft, upload versions, submit, or withdraw (all 403).
    assert (
        client.patch(
            f"/api/v1/manuscripts/{manuscript_id}",
            headers=coauthor_headers,
            json={"title": "Hijacked Title"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{manuscript_id}/versions",
            headers=coauthor_headers,
            files={"file": ("coauthor.pdf", pdf_bytes, "application/pdf")},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{manuscript_id}/submit",
            headers=coauthor_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{manuscript_id}/withdraw",
            headers=coauthor_headers,
        ).status_code
        == 403
    )

    # Submitter uploads v1 and submits.
    upload_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=submitter_headers,
        files={"file": ("paper_v1.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    assert (
        client.post(f"/api/v1/manuscripts/{manuscript_id}/submit", headers=submitter_headers).status_code
        == 200
    )

    # Co-author can list versions, download v1, and read status history.
    versions_resp = client.get(f"/api/v1/manuscripts/{manuscript_id}/versions", headers=coauthor_headers)
    assert versions_resp.status_code == 200, versions_resp.text
    assert len(versions_resp.json()) == 1

    download_resp = client.get(
        f"/api/v1/manuscripts/{manuscript_id}/versions/1/download",
        headers=coauthor_headers,
    )
    assert download_resp.status_code == 200, download_resp.text
    assert download_resp.content.startswith(b"%PDF-")

    history_resp = client.get(
        f"/api/v1/manuscripts/{manuscript_id}/status-history",
        headers=coauthor_headers,
    )
    assert history_resp.status_code == 200, history_resp.text
    assert len(history_resp.json()) >= 1

    # Admin advances manuscript to under_review, invites reviewer, reviewer submits review.
    assert (
        client.post(f"/api/v1/manuscripts/{manuscript_id}/desk-review", headers=admin_headers).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{manuscript_id}/advance-to-review",
            headers=admin_headers,
        ).status_code
        == 200
    )
    inv_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/invitations",
        headers=admin_headers,
        json={"reviewer_id": reviewer["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    invitation_id = inv_resp.json()["id"]
    assert (
        client.post(
            f"/api/v1/review-invitations/{invitation_id}/accept",
            headers=reviewer_headers,
        ).status_code
        == 200
    )
    review_resp = client.post(
        f"/api/v1/review-invitations/{invitation_id}/review",
        headers=reviewer_headers,
        json={
            "originality_score": 4,
            "methodology_score": 4,
            "clarity_score": 4,
            "significance_score": 5,
            "recommendation": "minor_revision",
            "comments_to_author": "Please clarify section 3.",
            "confidential_comments_to_editor": "Confidential note for editors only.",
        },
    )
    assert review_resp.status_code == 201, review_resp.text

    # Before a formal decision, co-author (even though chief_editor!) sees NO reviews (Self-COI preserved)
    # and CANNOT issue an editorial decision (403).
    pre_decision_reviews = client.get(
        f"/api/v1/manuscripts/{manuscript_id}/reviews",
        headers=coauthor_headers,
    )
    assert pre_decision_reviews.status_code == 200, pre_decision_reviews.text
    assert pre_decision_reviews.json() == []

    self_coi_decision = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/decisions",
        headers=coauthor_headers,
        json={
            "decision": "minor_revision",
            "decision_letter": "Self-COI should block this.",
        },
    )
    assert self_coi_decision.status_code == 403, self_coi_decision.text

    # Admin issues minor_revision decision.
    decision_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/decisions",
        headers=admin_headers,
        json={
            "decision": "minor_revision",
            "decision_letter": "Please address reviewer comments.",
        },
    )
    assert decision_resp.status_code == 201, decision_resp.text

    # Now co-author CAN view decisions and anonymity-masked reviews (reviewer identity + confidential note hidden).
    coauthor_decisions = client.get(
        f"/api/v1/manuscripts/{manuscript_id}/decisions",
        headers=coauthor_headers,
    )
    assert coauthor_decisions.status_code == 200, coauthor_decisions.text
    assert len(coauthor_decisions.json()) == 1
    assert coauthor_decisions.json()[0]["decision"] == "minor_revision"

    coauthor_reviews = client.get(
        f"/api/v1/manuscripts/{manuscript_id}/reviews",
        headers=coauthor_headers,
    )
    assert coauthor_reviews.status_code == 200, coauthor_reviews.text
    assert len(coauthor_reviews.json()) == 1
    masked_review = coauthor_reviews.json()[0]
    assert masked_review["comments_to_author"] == "Please clarify section 3."
    assert masked_review["confidential_comments_to_editor"] is None
    assert masked_review["reviewer_id"] is None
    assert masked_review["reviewer_name"] is None
    assert masked_review["reviewer_label"] == "Reviewer #1"

    # Co-author still CANNOT resubmit while in revision_requested (403).
    assert (
        client.post(
            f"/api/v1/manuscripts/{manuscript_id}/resubmit",
            headers=coauthor_headers,
        ).status_code
        == 403
    )


def test_readiness_probe_returns_200_when_healthy_and_503_when_degraded(
    client: TestClient,
    test_settings: Settings,
    session_factory: Any,
    tmp_path: Any,
) -> None:
    """GET /ready returns 200 when DB and storage are healthy, and 503 with diagnostics when either is degraded."""
    from app.adapters.storage import LocalFilesystemStorageAdapter
    from app.api.deps import get_storage_adapter
    from app.core.config import get_settings
    from app.core.database import get_db
    from app.main import create_app

    # 1. Healthy probe on default TestClient (unauthenticated)
    ok_resp = client.get("/ready")
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["status"] == "ready"
    assert ok_resp.json()["database"] == "ok"
    assert ok_resp.json()["storage"] == "ok"

    # 2. Degraded storage (missing directory) -> 503
    missing_dir = tmp_path / "does_not_exist_storage"
    app_bad_storage = create_app(test_settings)

    def _override_get_db() -> Any:
        with session_factory() as session:
            yield session

    app_bad_storage.dependency_overrides[get_db] = _override_get_db
    app_bad_storage.dependency_overrides[get_settings] = lambda: test_settings
    app_bad_storage.dependency_overrides[get_storage_adapter] = (
        lambda: LocalFilesystemStorageAdapter(missing_dir)
    )
    with TestClient(app_bad_storage) as bad_storage_client:
        degraded_storage = bad_storage_client.get("/ready")
        assert degraded_storage.status_code == 503, degraded_storage.text
        body = degraded_storage.json()
        assert body["status"] == "not_ready"
        assert body["database"] == "ok"
        assert body["storage"] == "error"
        assert body["details"]["storage"]
    app_bad_storage.dependency_overrides.clear()

    # 3. Degraded database (SELECT 1 raises) -> 503
    class _BrokenSession:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("Simulated DB connection failure")

    valid_storage = tmp_path / "valid_storage"
    valid_storage.mkdir(parents=True, exist_ok=True)
    app_bad_db = create_app(test_settings)

    def _override_broken_db() -> Any:
        yield _BrokenSession()

    app_bad_db.dependency_overrides[get_db] = _override_broken_db
    app_bad_db.dependency_overrides[get_settings] = lambda: test_settings
    app_bad_db.dependency_overrides[get_storage_adapter] = (
        lambda: LocalFilesystemStorageAdapter(valid_storage)
    )
    with TestClient(app_bad_db) as bad_db_client:
        degraded_db = bad_db_client.get("/ready")
        assert degraded_db.status_code == 503, degraded_db.text
        body = degraded_db.json()
        assert body["status"] == "not_ready"
        assert body["database"] == "error"
        assert body["storage"] == "ok"
        assert body["details"]["database"]
    app_bad_db.dependency_overrides.clear()


def test_default_login_rate_limit_and_env_example_config_hygiene() -> None:
    """Default login rate limit is demo-safe (30/min) and .env.example documents every Settings field."""
    from pathlib import Path

    default_settings = Settings(_env_file=None)
    assert default_settings.rate_limit_login_max_requests == 30

    env_example_path = Path(__file__).resolve().parent.parent / ".env.example"
    env_example_text = env_example_path.read_text(encoding="utf-8")
    missing_keys = [
        field_name.upper()
        for field_name in Settings.model_fields
        if f"{field_name.upper()}=" not in env_example_text
    ]
    assert missing_keys == [], f"Missing settings in .env.example: {missing_keys}"


def test_rate_limiter_ignores_spoofed_xff_unless_client_is_trusted_proxy_and_never_limits_refresh(
    test_settings: Settings,
    session_factory: Any,
    storage_adapter: Any,
) -> None:
    """Spoofed X-Forwarded-For does not bypass rate limits by default, works for trusted proxies, and /auth/refresh stays unthrottled."""
    from app.api.deps import get_storage_adapter
    from app.core.config import get_settings
    from app.core.database import get_db
    from app.main import create_app

    def _build_client(settings_override: Settings) -> tuple[Any, TestClient]:
        app = create_app(settings_override)

        def _override_get_db() -> Any:
            with session_factory() as session:
                yield session

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_settings] = lambda: settings_override
        app.dependency_overrides[get_storage_adapter] = lambda: storage_adapter
        return app, TestClient(app)

    # 1. Default trusted_proxies="" -> spoofed X-Forwarded-For headers MUST NOT bypass login limit.
    untrusted_settings = test_settings.model_copy(
        update={
            "rate_limit_enabled": True,
            "rate_limit_window_seconds": 60,
            "rate_limit_login_max_requests": 2,
            "rate_limit_register_max_requests": 2,
            "rate_limit_password_reset_confirm_max_requests": 2,
            "rate_limit_email_verification_confirm_max_requests": 2,
            "rate_limit_trusted_proxies": "",
        }
    )
    app_untrusted, rl_client = _build_client(untrusted_settings)
    with rl_client:
        reg_resp = rl_client.post(
            "/api/v1/auth/register",
            json={
                "email": "xff.spoof@university.edu",
                "password": "SecurePass123!",
                "full_name": "Dr. Spoof Test",
            },
        )
        assert reg_resp.status_code == 201, reg_resp.text

        # Second registration consumes the 2/min register quota; 3rd returns 429.
        reg_resp_2 = rl_client.post(
            "/api/v1/auth/register",
            json={
                "email": "xff.spoof2@university.edu",
                "password": "SecurePass123!",
                "full_name": "Dr. Spoof Test 2",
            },
        )
        assert reg_resp_2.status_code == 201, reg_resp_2.text
        reg_resp_3 = rl_client.post(
            "/api/v1/auth/register",
            json={
                "email": "xff.spoof3@university.edu",
                "password": "SecurePass123!",
                "full_name": "Dr. Spoof Test 3",
            },
        )
        assert reg_resp_3.status_code == 429, reg_resp_3.text
        assert reg_resp_3.json()["code"] == "rate_limit_exceeded"

        # First two logins with different spoofed XFF headers consume the direct socket host's quota.
        r1 = rl_client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "198.51.100.1"},
            json={"email": "xff.spoof@university.edu", "password": "SecurePass123!"},
        )
        assert r1.status_code == 200, r1.text
        refresh_token = r1.json()["refresh_token"]

        r2 = rl_client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "198.51.100.2"},
            json={"email": "xff.spoof@university.edu", "password": "WrongPassword1!"},
        )
        assert r2.status_code == 401, r2.text

        # 3rd login with a brand new spoofed XFF header MUST still be blocked with 429.
        r3 = rl_client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "198.51.100.3"},
            json={"email": "xff.spoof@university.edu", "password": "SecurePass123!"},
        )
        assert r3.status_code == 429, r3.text
        assert r3.json()["code"] == "rate_limit_exceeded"

        # /auth/refresh MUST NOT be rate-limited even after multiple calls.
        current_refresh = refresh_token
        for _ in range(5):
            ref_resp = rl_client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": current_refresh},
            )
            assert ref_resp.status_code == 200, ref_resp.text
            current_refresh = ref_resp.json()["refresh_token"]

        # /password-reset/confirm and /email-verification/confirm enforce their rate limits (2 allowed, 3rd -> 429).
        for path in ("/api/v1/auth/password-reset/confirm", "/api/v1/auth/email-verification/confirm"):
            body = (
                {"token": "invalid-token-value-1234567890", "new_password": "NewSecurePass123!"}
                if "password-reset" in path
                else {"token": "invalid-token-value-1234567890"}
            )
            for _ in range(2):
                resp = rl_client.post(path, json=body)
                assert resp.status_code != 429, resp.text
            blocked = rl_client.post(path, json=body)
            assert blocked.status_code == 429, blocked.text
            assert blocked.json()["code"] == "rate_limit_exceeded"

    app_untrusted.dependency_overrides.clear()

    # 2. Trusted proxy configured ("testclient" is Starlette TestClient's request.client.host) -> XFF honored.
    trusted_settings = test_settings.model_copy(
        update={
            "rate_limit_enabled": True,
            "rate_limit_window_seconds": 60,
            "rate_limit_login_max_requests": 2,
            "rate_limit_trusted_proxies": "10.0.0.1, testclient",
        }
    )
    app_trusted, trusted_client = _build_client(trusted_settings)
    with trusted_client:
        # Exhaust quota for real client IP 203.0.113.10 even when caller prepends spoofed leftmost IPs.
        for spoofed_ip in ("198.51.100.1", "198.51.100.2"):
            resp = trusted_client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": f"{spoofed_ip}, 203.0.113.10, 10.0.0.1"},
                json={"email": "xff.spoof@university.edu", "password": "WrongPassword1!"},
            )
            assert resp.status_code == 401, resp.text

        blocked_same_ip = trusted_client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "198.51.100.3, 203.0.113.10, 10.0.0.1"},
            json={"email": "xff.spoof@university.edu", "password": "SecurePass123!"},
        )
        assert blocked_same_ip.status_code == 429, blocked_same_ip.text

        # Different client IP behind the trusted proxy gets its own fresh bucket.
        allowed_other_ip = trusted_client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "203.0.113.20, 10.0.0.1"},
            json={"email": "xff.spoof@university.edu", "password": "SecurePass123!"},
        )
        assert allowed_other_ip.status_code == 200, allowed_other_ip.text

    app_trusted.dependency_overrides.clear()


def test_sliding_window_rate_limiter_evicts_expired_buckets_and_caps_memory() -> None:
    """Expired bucket keys are evicted from _buckets and total tracked keys stay capped at max_buckets."""
    from app.core.rate_limit import SlidingWindowRateLimiter

    limiter = SlidingWindowRateLimiter(max_buckets=3)

    assert limiter.check_and_record("k1", max_requests=2, window_seconds=60, now=100.0) == (True, 0)
    assert limiter.check_and_record("k2", max_requests=2, window_seconds=60, now=105.0) == (True, 0)
    assert set(limiter._buckets.keys()) == {"k1", "k2"}

    # Advance past the 60s window -> k1 and k2 expire and must be evicted when the next request arrives.
    assert limiter.check_and_record("k3", max_requests=2, window_seconds=60, now=170.0) == (True, 0)
    assert set(limiter._buckets.keys()) == {"k3"}

    # Flood with distinct keys inside the same window -> tracked bucket count never exceeds max_buckets.
    for idx in range(10):
        allowed, retry_after = limiter.check_and_record(
            f"flood:{idx}",
            max_requests=2,
            window_seconds=60,
            now=171.0 + idx * 0.1,
        )
        assert allowed is True
        assert retry_after == 0
        assert len(limiter._buckets) <= 3

