"""Password hashing (Argon2) and JWT token creation/verification utilities."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings
from app.core.errors import UnauthorizedError

_password_hasher = PasswordHasher()

COMMON_WEAK_PASSWORDS: frozenset[str] = frozenset(
    {
        "password",
        "password1",
        "password123",
        "12345678",
        "123456789",
        "1234567890",
        "qwerty123",
        "qwertyuiop",
        "abc12345",
        "letmein1",
        "welcome1",
        "admin123",
        "iloveyou1",
        "changeme1",
        "passw0rd",
    }
)


def validate_password_strength(password: str, *, email: str | None = None) -> str:
    """Validate password strength rules for registration and password reset."""
    if len(password) < 8 or len(password) > 128:
        raise ValueError("Password must be between 8 and 128 characters long.")

    if len(set(password)) == 1:
        raise ValueError("Password must not consist of a single repeated character.")

    normalized = password.strip().lower()
    if normalized in COMMON_WEAK_PASSWORDS:
        raise ValueError("Password is too common. Please choose a stronger password.")

    if email is not None and normalized == email.strip().lower():
        raise ValueError("Password must not match your email address.")

    if not any("A" <= ch <= "Z" for ch in password):
        raise ValueError("Password must contain at least one uppercase letter (A-Z).")

    if not any("a" <= ch <= "z" for ch in password):
        raise ValueError("Password must contain at least one lowercase letter (a-z).")

    if not any("0" <= ch <= "9" for ch in password):
        raise ValueError("Password must contain at least one digit (0-9).")

    return password


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2 hash."""
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def create_access_token(user_id: int, settings: Settings) -> tuple[str, int]:
    """Create a signed JWT access token and return (token, expires_in_seconds)."""
    expires_delta = timedelta(minutes=settings.access_token_expire_minutes)
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
        "jti": str(uuid4()),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return token, int(expires_delta.total_seconds())


def create_refresh_token(user_id: int, settings: Settings) -> str:
    """Create a signed JWT refresh token."""
    expires_delta = timedelta(days=settings.refresh_token_expire_days)
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "type": "refresh",
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
        "jti": str(uuid4()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_token_payload(
    token: str,
    *,
    expected_type: str,
    settings: Settings,
) -> dict[str, Any]:
    """Decode and validate a JWT token, returning its validated claims dictionary."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "type", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError(
            "Token has expired.",
            code="token_expired",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError(
            "Invalid authentication token.",
            code="invalid_token",
        ) from exc

    if payload.get("type") != expected_type:
        raise UnauthorizedError(
            f"Expected a {expected_type} token.",
            code="invalid_token_type",
        )

    try:
        int(payload["sub"])
    except (TypeError, ValueError) as exc:
        raise UnauthorizedError(
            "Invalid token subject.",
            code="invalid_token",
        ) from exc

    return payload


def decode_token(token: str, *, expected_type: str, settings: Settings) -> int:
    """Decode and validate a JWT token, returning the authenticated user_id."""
    payload = decode_token_payload(
        token,
        expected_type=expected_type,
        settings=settings,
    )
    return int(payload["sub"])
