"""Authentication request and response schemas."""

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.core.security import validate_password_strength


class RegisterRequest(BaseModel):
    """Payload for registering a new platform user."""

    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(..., min_length=1, max_length=255)
    affiliation: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _validate_password_policy(self) -> "RegisterRequest":
        validate_password_strength(self.password, email=str(self.email))
        return self


class LoginRequest(BaseModel):
    """Payload for email/password login."""

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    """Payload for refreshing an expired access token."""

    refresh_token: str = Field(..., min_length=1)


class LogoutRequest(BaseModel):
    """Payload for revoking a refresh token on logout."""

    refresh_token: str = Field(..., min_length=1)


class TokenResponse(BaseModel):
    """JWT access and refresh token pair."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(..., description="Access token lifetime in seconds.")


class PasswordResetRequest(BaseModel):
    """Payload for requesting an email-based password reset."""

    email: EmailStr


class PasswordResetRequestResponse(BaseModel):
    """Uniform acknowledgement returned for password reset requests."""

    message: str


class PasswordResetConfirmRequest(BaseModel):
    """Payload for confirming a password reset with a single-use token."""

    token: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, value: str) -> str:
        return validate_password_strength(value)


class PasswordResetConfirmResponse(BaseModel):
    """Confirmation returned after successfully updating a user's password."""

    message: str


class EmailVerificationConfirmRequest(BaseModel):
    """Payload for confirming an account's email address with a single-use token."""

    token: str = Field(..., min_length=1, max_length=256)


class EmailVerificationConfirmResponse(BaseModel):
    """Confirmation returned after verifying an account's email address."""

    message: str


class EmailVerificationResendResponse(BaseModel):
    """Acknowledgement returned after requesting a verification email resend."""

    message: str
