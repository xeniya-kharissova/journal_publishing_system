"""Authentication endpoints: register, login, token refresh, and password reset."""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.api.deps import get_current_user, get_email_adapter
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.rate_limit import rate_limit_dependency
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
from app.schemas.user import UserProfileResponse
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Authentication"])

_register_rate_limit = rate_limit_dependency("auth_register", "rate_limit_register_max_requests")
_login_rate_limit = rate_limit_dependency("auth_login", "rate_limit_login_max_requests")
_password_reset_rate_limit = rate_limit_dependency(
    "auth_password_reset_request",
    "rate_limit_password_reset_max_requests",
)
_password_reset_confirm_rate_limit = rate_limit_dependency(
    "auth_password_reset_confirm",
    "rate_limit_password_reset_confirm_max_requests",
)
_email_verification_resend_rate_limit = rate_limit_dependency(
    "auth_email_verification_resend",
    "rate_limit_email_verification_resend_max_requests",
)
_email_verification_confirm_rate_limit = rate_limit_dependency(
    "auth_email_verification_confirm",
    "rate_limit_email_verification_confirm_max_requests",
)


@router.post(
    "/register",
    response_model=UserProfileResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user account",
    dependencies=[Depends(_register_rate_limit)],
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> UserProfileResponse:
    """Create a new platform user with a unique email and securely hashed password."""
    user = auth_service.register_user(
        db,
        payload,
        settings=settings,
        email_adapter=email_adapter,
    )
    return UserProfileResponse.model_validate(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Log in with email and password",
    dependencies=[Depends(_login_rate_limit)],
)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    """Authenticate an active user and return JWT access and refresh tokens."""
    return auth_service.authenticate_user(db, payload, settings)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Refresh an access token",
)
def refresh(
    payload: RefreshRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    """Exchange a valid refresh token for a fresh JWT access and refresh token pair."""
    return auth_service.refresh_tokens(db, payload, settings)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a refresh token (logout)",
)
def logout(
    payload: LogoutRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Idempotently revoke the supplied refresh token so it can no longer be refreshed."""
    auth_service.logout_user(db, payload, settings)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/password-reset/request",
    response_model=PasswordResetRequestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request an email password reset",
    dependencies=[Depends(_password_reset_rate_limit)],
)
def request_password_reset(
    payload: PasswordResetRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> PasswordResetRequestResponse:
    """Always return 202 Accepted and email a single-use reset token for active matching accounts."""
    return auth_service.request_password_reset(db, payload, settings, email_adapter)


@router.post(
    "/password-reset/confirm",
    response_model=PasswordResetConfirmResponse,
    status_code=status.HTTP_200_OK,
    summary="Confirm a password reset using a single-use token",
    dependencies=[Depends(_password_reset_confirm_rate_limit)],
)
def confirm_password_reset(
    payload: PasswordResetConfirmRequest,
    db: Session = Depends(get_db),
) -> PasswordResetConfirmResponse:
    """Validate a single-use reset token, update the password, and invalidate other open tokens."""
    return auth_service.confirm_password_reset(db, payload)


@router.post(
    "/email-verification/confirm",
    response_model=EmailVerificationConfirmResponse,
    status_code=status.HTTP_200_OK,
    summary="Confirm an account's email address using a single-use token",
    dependencies=[Depends(_email_verification_confirm_rate_limit)],
)
def confirm_email_verification(
    payload: EmailVerificationConfirmRequest,
    db: Session = Depends(get_db),
) -> EmailVerificationConfirmResponse:
    """Validate a single-use verification token, mark the user's email verified, and invalidate other open tokens."""
    return auth_service.confirm_email_verification(db, payload)


@router.post(
    "/email-verification/resend",
    response_model=EmailVerificationResendResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Resend an email verification token for the authenticated user",
    dependencies=[Depends(_email_verification_resend_rate_limit)],
)
def resend_email_verification(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> EmailVerificationResendResponse:
    """Invalidate open tokens and dispatch a fresh verification email (idempotent no-op if already verified)."""
    return auth_service.resend_email_verification(
        db,
        current_user=current_user,
        settings=settings,
        email_adapter=email_adapter,
    )
