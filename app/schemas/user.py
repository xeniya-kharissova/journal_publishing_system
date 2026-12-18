"""User profile and System Admin user management schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.orcid import normalize_optional_orcid
from app.models.journal import JournalRole


class UserProfileResponse(BaseModel):
    """Public/authenticated representation of a user profile (excludes password hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    full_name: str
    affiliation: str | None
    bio: str | None
    orcid: str | None
    expertise_keywords: list[str]
    max_active_reviews: int
    max_active_edits: int
    annual_edit_quota: int
    annual_review_quota: int
    is_available: bool
    is_system_admin: bool
    is_active: bool
    is_email_verified: bool
    created_at: datetime
    updated_at: datetime


class UserProfileUpdateRequest(BaseModel):
    """Fields an authenticated user may update on their own profile."""

    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    affiliation: str | None = Field(default=None, max_length=255)
    bio: str | None = Field(default=None, max_length=4000)
    orcid: str | None = Field(default=None, max_length=64)
    expertise_keywords: list[str] | None = Field(default=None, max_length=50)
    max_active_reviews: int | None = Field(default=None, ge=0, le=50)
    max_active_edits: int | None = Field(default=None, ge=1, le=200)
    annual_edit_quota: int | None = Field(default=None, ge=1, le=1000)
    annual_review_quota: int | None = Field(default=None, ge=1, le=500)
    is_available: bool | None = None

    @field_validator("orcid")
    @classmethod
    def _validate_orcid(cls, value: str | None) -> str | None:
        return normalize_optional_orcid(value)

    @field_validator("expertise_keywords")
    @classmethod
    def _clean_keywords(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_item in value:
            item = raw_item.strip()
            if not item:
                continue
            key = item.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(item)
        return cleaned


class AdminUserStatusUpdateRequest(BaseModel):
    """Payload for System Admin account status, quota, and availability updates."""

    is_active: bool | None = None
    max_active_reviews: int | None = Field(default=None, ge=0, le=50)
    max_active_edits: int | None = Field(default=None, ge=1, le=200)
    annual_edit_quota: int | None = Field(default=None, ge=1, le=1000)
    annual_review_quota: int | None = Field(default=None, ge=1, le=500)
    is_available: bool | None = None


class UserJournalRoleResponse(BaseModel):
    """Flat representation of an authenticated user's role in an active journal."""

    journal_id: int
    journal_slug: str
    journal_title: str
    role: JournalRole


class UserSearchItemResponse(BaseModel):
    """Minimal safe user fields returned by active-user search."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: EmailStr
    affiliation: str | None
