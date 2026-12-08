"""Pydantic schemas for Handling Editor invitations and read-only preview payloads."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.editor_invitation import EditorInvitationStatus
from app.models.manuscript import ManuscriptStatus
from app.models.plagiarism import PlagiarismStatus
from app.models.technical_check import TechnicalCheckStatus


class EditorInvitationCreateRequest(BaseModel):
    """Payload for manually inviting a Handling Editor to a manuscript."""

    editor_id: int = Field(..., ge=1)
    due_at: datetime | None = None


class EditorInvitationRespondRequest(BaseModel):
    """Payload for an invited Handling Editor to accept or decline a pending invitation."""

    action: Literal["accept", "decline"]
    decline_reason: str | None = Field(default=None, max_length=2000)

    @field_validator("decline_reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class EditorInvitationResponse(BaseModel):
    """Frontend-ready Handling Editor invitation with flat manuscript preview fields."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    manuscript_id: int
    journal_id: int
    journal_title: str
    manuscript_title: str
    abstract: str
    keywords: list[str]
    manuscript_status: ManuscriptStatus
    technical_check_status: TechnicalCheckStatus | None
    plagiarism_status: PlagiarismStatus | None
    editor_id: int
    editor_name: str | None
    editor_email: str | None
    status: EditorInvitationStatus
    invited_by_id: int | None
    is_automated: bool
    due_at: datetime
    responded_at: datetime | None
    decline_reason: str | None
    created_at: datetime
    updated_at: datetime
