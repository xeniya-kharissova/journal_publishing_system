"""Editorial Volume & Issue management endpoints."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_journal_roles
from app.core.database import get_db
from app.models.journal import JournalRole
from app.models.user import User
from app.schemas.publishing import (
    IssueCreateRequest,
    IssueResponse,
    IssueUpdateRequest,
    VolumeCreateRequest,
    VolumeResponse,
    VolumeUpdateRequest,
)
from app.services import publishing_service

router = APIRouter(prefix="/journals/{journal_id}", tags=["Volumes, Issues & Publishing"])


@router.post(
    "/volumes",
    response_model=VolumeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a journal Volume (Chief Editor or System Admin)",
)
def create_volume(
    journal_id: int,
    payload: VolumeCreateRequest,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> VolumeResponse:
    """Create a numbered Volume for a journal."""
    volume = publishing_service.create_volume(db, journal_id=journal_id, payload=payload)
    return VolumeResponse.model_validate(volume)


@router.get(
    "/volumes",
    response_model=list[VolumeResponse],
    summary="List journal Volumes (Chief Editor, Handling Editor, or System Admin)",
)
def list_volumes(
    journal_id: int,
    _actor: User = Depends(
        require_journal_roles(JournalRole.CHIEF_EDITOR, JournalRole.HANDLING_EDITOR)
    ),
    db: Session = Depends(get_db),
) -> list[VolumeResponse]:
    """List all Volumes in a journal ordered newest-first."""
    volumes = publishing_service.list_volumes(db, journal_id=journal_id)
    return [VolumeResponse.model_validate(v) for v in volumes]


@router.patch(
    "/volumes/{volume_id}",
    response_model=VolumeResponse,
    summary="Update a journal Volume (Chief Editor or System Admin)",
)
def update_volume(
    journal_id: int,
    volume_id: int,
    payload: VolumeUpdateRequest,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> VolumeResponse:
    """Update a Volume's number, publication year, or title."""
    volume = publishing_service.update_volume(
        db,
        journal_id=journal_id,
        volume_id=volume_id,
        payload=payload,
    )
    return VolumeResponse.model_validate(volume)


@router.post(
    "/volumes/{volume_id}/issues",
    response_model=IssueResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an Issue within a Volume (Chief Editor or System Admin)",
)
def create_issue(
    journal_id: int,
    volume_id: int,
    payload: IssueCreateRequest,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> IssueResponse:
    """Create a numbered Issue within a journal Volume."""
    issue = publishing_service.create_issue(
        db,
        journal_id=journal_id,
        volume_id=volume_id,
        payload=payload,
    )
    return IssueResponse.model_validate(issue)


@router.get(
    "/volumes/{volume_id}/issues",
    response_model=list[IssueResponse],
    summary="List Issues within a Volume (Chief Editor, Handling Editor, or System Admin)",
)
def list_issues(
    journal_id: int,
    volume_id: int,
    _actor: User = Depends(
        require_journal_roles(JournalRole.CHIEF_EDITOR, JournalRole.HANDLING_EDITOR)
    ),
    db: Session = Depends(get_db),
) -> list[IssueResponse]:
    """List all Issues (draft and published) within a journal Volume."""
    issues = publishing_service.list_issues(db, journal_id=journal_id, volume_id=volume_id)
    return [IssueResponse.model_validate(i) for i in issues]


@router.patch(
    "/issues/{issue_id}",
    response_model=IssueResponse,
    summary="Update an Issue or publish it (Chief Editor or System Admin)",
)
def update_issue(
    journal_id: int,
    issue_id: int,
    payload: IssueUpdateRequest,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> IssueResponse:
    """Update an Issue's number, title, or publication status."""
    issue = publishing_service.update_issue(
        db,
        journal_id=journal_id,
        issue_id=issue_id,
        payload=payload,
    )
    return IssueResponse.model_validate(issue)
