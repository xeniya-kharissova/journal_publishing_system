"""Authentication and token lifecycle business logic."""

from datetime import UTC, datetime, timedelta
import hashlib
import logging
import secrets

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.core.config import Settings
from app.core.errors import BadRequestError, ConflictError, ForbiddenError, UnauthorizedError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token_payload,
    hash_password,
    verify_password,
)
from app.models.email_verification import EmailVerificationToken
from app.models.password_reset import PasswordResetToken
from app.models.revoked_token import RevokedToken
from app.models.user import User
from app.schemas.auth import (
    EmailVerificationConfirmRequest,
    EmailVerificationConfirmResponse,
    EmailVerificationResendResponse,
    LoginRequest,
    LogoutRequest,
    PasswordResetConfirmRequest,
    PasswordResetConfirmResponse,
    PasswordResetRequest,
    PasswordResetRequestResponse,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from app.services import notification_service

logger = logging.getLogger(__name__)

_PASSWORD_RESET_REQUEST_ACK = (
    "If an active account exists for that email address, "
    "password reset instructions have been sent."
)


def _hash_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a plaintext single-use token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _dispatch_and_audit_auth_email(
    db: Session,
    *,
    user: User,
    subject: str,
    body: str,
    email_adapter: EmailAdapter | None,
    failure_context: str,
) -> None:
    """Dispatch an authentication email and persist its audit log without raising."""
    if email_adapter is None:
        return

    try:
        result = email_adapter.send_email(
            recipient_email=user.email,
            subject=subject,
            body=body,
        )
    except Exception as exc:
        logger.warning(
            "%s dispatch failed (non-fatal): user_id=%s error=%s: %s",
            failure_context,
            user.id,
            type(exc).__name__,
            exc,
        )
    else:
        notification_service.persist_email_audit_log(
            db,
            recipient_email=user.email,
            subject=subject,
            body=body,
            result=result,
        )


def _issue_email_verification_token(
    db: Session,
    *,
    user: User,
    expire_hours: int,
    email_adapter: EmailAdapter | None,
) -> None:
    """Create a single-use SHA-256 hashed verification token and dispatch verification email."""
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=expire_hours)

    verification_token = EmailVerificationToken(
        user_id=user.id,
        token_hash=_hash_token(raw_token),
        expires_at=expires_at,
        created_at=now,
    )
    db.add(verification_token)
    db.commit()

    body = (
        f"Hello {user.full_name},\n\n"
        "Please verify your email address to complete your account setup.\n\n"
        f"Verification Token: {raw_token}\n\n"
        f"This single-use token expires in {expire_hours} hours.\n"
        "If you did not create this account, you can safely ignore this email."
    )
    _dispatch_and_audit_auth_email(
        db,
        user=user,
        subject="Verify Your Email Address",
        body=body,
        email_adapter=email_adapter,
        failure_context="Email verification",
    )


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize naive SQLite datetimes to UTC-aware datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def register_user(
    db: Session,
    payload: RegisterRequest,
    *,
    settings: Settings | None = None,
    email_adapter: EmailAdapter | None = None,
) -> User:
    """Register a new user account, mark email unverified, and dispatch a verification token."""
    normalized_email = payload.email.strip().lower()
    existing = db.scalar(select(User).where(User.email == normalized_email))
    if existing is not None:
        raise ConflictError(
            "A user with this email address is already registered.",
            code="email_already_registered",
            details={"email": normalized_email},
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        affiliation=payload.affiliation.strip() if payload.affiliation else None,
        expertise_keywords=[],
        is_email_verified=False,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            "A user with this email address is already registered.",
            code="email_already_registered",
            details={"email": normalized_email},
        ) from exc

    db.refresh(user)
    expire_hours = (
        settings.email_verification_token_expire_hours if settings is not None else 24
    )
    _issue_email_verification_token(
        db,
        user=user,
        expire_hours=expire_hours,
        email_adapter=email_adapter,
    )
    db.refresh(user)
    return user


def authenticate_user(db: Session, payload: LoginRequest, settings: Settings) -> TokenResponse:
    """Verify credentials for an active user and issue JWT access and refresh tokens."""
    normalized_email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise UnauthorizedError(
            "Invalid email or password.",
            code="invalid_credentials",
        )

    if not user.is_active:
        raise ForbiddenError(
            "This user account has been deactivated.",
            code="account_deactivated",
        )

    if (
        settings.require_email_verification
        and not user.is_system_admin
        and not user.is_email_verified
    ):
        raise ForbiddenError(
            "Please verify your email address before logging in.",
            code="email_not_verified",
        )

    access_token, expires_in = create_access_token(user.id, settings)
    refresh_token = create_refresh_token(user.id, settings)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


def refresh_tokens(db: Session, payload: RefreshRequest, settings: Settings) -> TokenResponse:
    """Validate a non-revoked refresh token for an active user and issue a fresh token pair."""
    token_payload = decode_token_payload(
        payload.refresh_token,
        expected_type="refresh",
        settings=settings,
    )
    user_id = int(token_payload["sub"])
    raw_jti = token_payload.get("jti")
    if isinstance(raw_jti, str) and raw_jti.strip():
        revoked = db.scalar(
            select(RevokedToken.id).where(RevokedToken.jti == raw_jti.strip())
        )
        if revoked is not None:
            raise UnauthorizedError(
                "Refresh token has been revoked.",
                code="token_revoked",
            )

    user = db.get(User, user_id)
    if user is None:
        raise UnauthorizedError(
            "Invalid authentication token.",
            code="invalid_token",
        )

    if not user.is_active:
        raise ForbiddenError(
            "This user account has been deactivated.",
            code="account_deactivated",
        )

    access_token, expires_in = create_access_token(user.id, settings)
    refresh_token = create_refresh_token(user.id, settings)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


def logout_user(db: Session, payload: LogoutRequest, settings: Settings) -> None:
    """Idempotently revoke a valid refresh token by recording its jti in revoked_tokens."""
    token_payload = decode_token_payload(
        payload.refresh_token,
        expected_type="refresh",
        settings=settings,
    )
    user_id = int(token_payload["sub"])
    user = db.get(User, user_id)
    if user is None:
        raise UnauthorizedError(
            "Invalid authentication token.",
            code="invalid_token",
        )

    raw_jti = token_payload.get("jti")
    if not isinstance(raw_jti, str) or not raw_jti.strip():
        return

    jti = raw_jti.strip()[:64]
    existing = db.scalar(select(RevokedToken.id).where(RevokedToken.jti == jti))
    if existing is not None:
        return

    exp_ts = int(token_payload["exp"])
    expires_at = datetime.fromtimestamp(exp_ts, tz=UTC)
    revoked = RevokedToken(
        jti=jti,
        user_id=user.id,
        expires_at=expires_at,
        revoked_at=datetime.now(UTC),
    )
    db.add(revoked)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def request_password_reset(
    db: Session,
    payload: PasswordResetRequest,
    settings: Settings,
    email_adapter: EmailAdapter,
) -> PasswordResetRequestResponse:
    """Generate a single-use SHA-256 hashed reset token and dispatch reset email for active users."""
    normalized_email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not user.is_active:
        return PasswordResetRequestResponse(message=_PASSWORD_RESET_REQUEST_ACK)

    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=settings.password_reset_token_expire_minutes)

    reset_token = PasswordResetToken(
        user_id=user.id,
        token_hash=_hash_token(raw_token),
        expires_at=expires_at,
        created_at=now,
    )
    db.add(reset_token)
    db.commit()

    body = (
        f"Hello {user.full_name},\n\n"
        "We received a request to reset the password for your account.\n\n"
        f"Reset Token: {raw_token}\n\n"
        f"This single-use token expires in {settings.password_reset_token_expire_minutes} minutes.\n"
        "If you did not request a password reset, you can safely ignore this email."
    )
    _dispatch_and_audit_auth_email(
        db,
        user=user,
        subject="Password Reset Instructions",
        body=body,
        email_adapter=email_adapter,
        failure_context="Password reset email",
    )

    return PasswordResetRequestResponse(message=_PASSWORD_RESET_REQUEST_ACK)


def confirm_password_reset(
    db: Session,
    payload: PasswordResetConfirmRequest,
) -> PasswordResetConfirmResponse:
    """Validate a single-use reset token, update the user's password, and invalidate open tokens."""
    token_hash = _hash_token(payload.token.strip())
    reset_token = db.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    )
    if reset_token is None:
        raise BadRequestError(
            "Password reset token is invalid or has expired.",
            code="invalid_password_reset_token",
        )

    if reset_token.used_at is not None:
        raise BadRequestError(
            "Password reset token has already been used.",
            code="password_reset_token_already_used",
        )

    now = datetime.now(UTC)
    if _ensure_utc(reset_token.expires_at) <= now:
        raise BadRequestError(
            "Password reset token has expired.",
            code="password_reset_token_expired",
        )

    user = db.get(User, reset_token.user_id)
    if user is None:
        raise BadRequestError(
            "Password reset token is invalid or has expired.",
            code="invalid_password_reset_token",
        )

    if not user.is_active:
        raise ForbiddenError(
            "This user account has been deactivated.",
            code="account_deactivated",
        )

    user.password_hash = hash_password(payload.new_password)
    user.is_email_verified = True
    reset_token.used_at = now
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.commit()

    return PasswordResetConfirmResponse(message="Password has been reset successfully.")


def confirm_email_verification(
    db: Session,
    payload: EmailVerificationConfirmRequest,
) -> EmailVerificationConfirmResponse:
    """Validate a single-use verification token, mark email verified, and invalidate open tokens."""
    token_hash = _hash_token(payload.token.strip())
    verification_token = db.scalar(
        select(EmailVerificationToken).where(
            EmailVerificationToken.token_hash == token_hash
        )
    )
    if verification_token is None:
        raise BadRequestError(
            "Email verification token is invalid or has expired.",
            code="invalid_email_verification_token",
        )

    if verification_token.used_at is not None:
        raise BadRequestError(
            "Email verification token has already been used.",
            code="email_verification_token_already_used",
        )

    now = datetime.now(UTC)
    if _ensure_utc(verification_token.expires_at) <= now:
        raise BadRequestError(
            "Email verification token has expired.",
            code="email_verification_token_expired",
        )

    user = db.get(User, verification_token.user_id)
    if user is None:
        raise BadRequestError(
            "Email verification token is invalid or has expired.",
            code="invalid_email_verification_token",
        )

    if not user.is_active:
        raise ForbiddenError(
            "This user account has been deactivated.",
            code="account_deactivated",
        )

    user.is_email_verified = True
    verification_token.used_at = now
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.commit()

    return EmailVerificationConfirmResponse(
        message="Email address has been verified successfully."
    )


def resend_email_verification(
    db: Session,
    *,
    current_user: User,
    settings: Settings,
    email_adapter: EmailAdapter,
) -> EmailVerificationResendResponse:
    """Invalidate prior open tokens and dispatch a fresh verification email if unverified."""
    if current_user.is_email_verified:
        return EmailVerificationResendResponse(
            message="Your email address is already verified."
        )

    now = datetime.now(UTC)
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == current_user.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    _issue_email_verification_token(
        db,
        user=current_user,
        expire_hours=settings.email_verification_token_expire_hours,
        email_adapter=email_adapter,
    )
    return EmailVerificationResendResponse(
        message="A fresh verification email has been sent."
    )
