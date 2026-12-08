"""Handling Editor invitation lifecycle and read-only preview endpoints."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.api.deps import get_current_user, get_email_adapter
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.models.editor_invitation import EditorInvitationStatus
from app.models.user import User
from app.schemas.editor_invitation import (
    EditorInvitationCreateRequest,
    EditorInvitationRespondRequest,
    EditorInvitationResponse,
)
from app.services import editor_invitation_service

router = APIRouter(tags=["Editor Invitations"])


@router.get(
    "/editor-invitations/me",
    response_model=PaginatedResponse[EditorInvitationResponse],
    summary="List the authenticated Handling Editor's invitations with read-only manuscript previews",
)
def list_my_editor_invitations(
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    status_filter: EditorInvitationStatus | None = Query(
        default=None,
        alias="status",
        description="Optional filter by invitation status.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[EditorInvitationResponse]:
    """Return paginated editor invitations addressed to the current user including flat preview fields."""
    items, total = editor_invitation_service.list_my_editor_invitations_paginated(
        db,
        current_user=current_user,
        page=page,
        page_size=page_size,
        status_filter=status_filter,
    )
    return PaginatedResponse[EditorInvitationResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=items,
    )


@router.get(
    "/manuscripts/{manuscript_id}/editor-invitations",
    response_model=list[EditorInvitationResponse],
    summary="List Handling Editor invitation history for a manuscript (Chief Editor or System Admin)",
)
def list_manuscript_editor_invitations(
    manuscript_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[EditorInvitationResponse]:
    """Return chronological editor invitation history for a manuscript."""
    return editor_invitation_service.list_manuscript_editor_invitations(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
    )


@router.post(
    "/manuscripts/{manuscript_id}/editor-invitations",
    response_model=EditorInvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Manually invite an eligible Handling Editor to a manuscript",
)
def invite_handling_editor(
    manuscript_id: int,
    payload: EditorInvitationCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> EditorInvitationResponse:
    """Create a pending Handling Editor invitation enforcing role, active status, and 3-rule COI."""
    return editor_invitation_service.invite_handling_editor(
        db,
        manuscript_id=manuscript_id,
        payload=payload,
        current_user=current_user,
        email_adapter=email_adapter,
    )


@router.post(
    "/editor-invitations/{invitation_id}/respond",
    response_model=EditorInvitationResponse,
    summary="Accept or decline a pending Handling Editor invitation",
)
def respond_to_editor_invitation(
    invitation_id: int,
    payload: EditorInvitationRespondRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> EditorInvitationResponse:
    """Respond to a pending editor invitation; accept assigns ownership, decline triggers auto-fallback."""
    return editor_invitation_service.respond_to_editor_invitation(
        db,
        invitation_id=invitation_id,
        payload=payload,
        current_user=current_user,
        email_adapter=email_adapter,
    )


@router.post(
    "/editor-invitations/{invitation_id}/cancel",
    response_model=EditorInvitationResponse,
    summary="Cancel a pending Handling Editor invitation (Chief Editor or System Admin)",
)
def cancel_editor_invitation(
    invitation_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> EditorInvitationResponse:
    """Cancel a pending editor invitation."""
    return editor_invitation_service.cancel_editor_invitation(
        db,
        invitation_id=invitation_id,
        current_user=current_user,
    )
