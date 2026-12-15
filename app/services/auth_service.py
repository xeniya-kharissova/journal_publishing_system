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
    decode_token,
    hash_password,
    verify_password,
)
from app.models.password_reset import PasswordResetToken
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetConfirmResponse,
    PasswordResetRequest,
    PasswordResetRequestResponse,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)

logger = logging.getLogger(__name__)

_PASSWORD_RESET_REQUEST_ACK = (
    "If an active account exists for that email address, "
    "password reset instructions have been sent."
)


def _hash_reset_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a plaintext password reset token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize naive SQLite datetimes to UTC-aware datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def register_user(db: Session, payload: RegisterRequest) -> User:
    """Register a new user account with a unique email and hashed password."""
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

    access_token, expires_in = create_access_token(user.id, settings)
    refresh_token = create_refresh_token(user.id, settings)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


def refresh_tokens(db: Session, payload: RefreshRequest, settings: Settings) -> TokenResponse:
    """Validate a refresh token for an active user and issue a fresh token pair."""
    user_id = decode_token(
        payload.refresh_token,
        expected_type="refresh",
        settings=settings,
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
        token_hash=_hash_reset_token(raw_token),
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
    try:
        email_adapter.send_email(
            recipient_email=user.email,
            subject="Password Reset Instructions",
            body=body,
        )
    except Exception as exc:
        logger.warning(
            "Password reset email dispatch failed (non-fatal): user_id=%s error=%s: %s",
            user.id,
            type(exc).__name__,
            exc,
        )

    return PasswordResetRequestResponse(message=_PASSWORD_RESET_REQUEST_ACK)


def confirm_password_reset(
    db: Session,
    payload: PasswordResetConfirmRequest,
) -> PasswordResetConfirmResponse:
    """Validate a single-use reset token, update the user's password, and invalidate open tokens."""
    token_hash = _hash_reset_token(payload.token.strip())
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
    reset_token.used_at = now
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.commit()

    return PasswordResetConfirmResponse(message="Password has been reset successfully.")
