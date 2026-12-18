"""Multi-journal directory, administration, per-journal RBAC, and workflow config endpoints."""

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import require_journal_roles, require_system_admin
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.models.journal import JournalRole
from app.models.manuscript import ManuscriptStatus
from app.models.user import User
from app.schemas.analytics import JournalAnalyticsResponse, JournalReviewerStatsResponse
from app.schemas.journal import (
    JournalCreateRequest,
    JournalMemberAssignRequest,
    JournalMemberResponse,
    JournalResponse,
    JournalUpdateRequest,
    JournalWorkflowConfigResponse,
    JournalWorkflowConfigUpdateRequest,
)
from app.schemas.manuscript import ManuscriptResponse
from app.schemas.matching import JournalRecommendationItem, JournalRecommendationRequest
from app.schemas.notification import (
    JournalEmailTemplateResponse,
    JournalEmailTemplateUpsertRequest,
)
from app.schemas.sla import WorkflowDelaySeverity, WorkflowDelaysResponse
from app.services import (
    analytics_service,
    journal_service,
    matching_service,
    notification_service,
    sla_service,
    workflow_service,
)

router = APIRouter(prefix="/journals", tags=["Journals & RBAC"])


@router.get(
    "",
    response_model=PaginatedResponse[JournalResponse],
    summary="Browse active journals (public directory)",
)
def list_journals(
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    search: str | None = Query(
        default=None,
        description="Optional case-insensitive filter by title, slug, or description.",
    ),
    db: Session = Depends(get_db),
) -> PaginatedResponse[JournalResponse]:
    """Return a paginated directory of active scholarly journals and their policies."""
    items, total = journal_service.list_journals_paginated(
        db,
        page=page,
        page_size=page_size,
        is_active=True,
        search=search,
    )
    return PaginatedResponse[JournalResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=[JournalResponse.model_validate(j) for j in items],
    )


@router.post(
    "/recommend",
    response_model=list[JournalRecommendationItem],
    summary="Recommend matching scholarly journals for a manuscript draft (AI TF-IDF matching)",
)
def recommend_journals(
    payload: JournalRecommendationRequest,
    db: Session = Depends(get_db),
) -> list[JournalRecommendationItem]:
    """Rank active journals by deterministic TF-IDF cosine similarity and scope keyword overlap."""
    return matching_service.recommend_journals(db, payload=payload)


@router.get(
    "/{journal_id}",
    response_model=JournalResponse,
    summary="Inspect a journal's public metadata and policies",
)
def get_journal(
    journal_id: int,
    db: Session = Depends(get_db),
) -> JournalResponse:
    """Return public metadata and editorial workflow policies for a journal."""
    journal = journal_service.get_journal_or_404(db, journal_id)
    return JournalResponse.model_validate(journal)


@router.post(
    "",
    response_model=JournalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new journal (System Admin only)",
)
def create_journal(
    payload: JournalCreateRequest,
    _admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> JournalResponse:
    """Create a scholarly journal and initialize its default workflow configuration."""
    journal = journal_service.create_journal(db, payload)
    return JournalResponse.model_validate(journal)


@router.patch(
    "/{journal_id}",
    response_model=JournalResponse,
    summary="Update or deactivate a journal (System Admin only)",
)
def update_journal(
    journal_id: int,
    payload: JournalUpdateRequest,
    _admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> JournalResponse:
    """Update journal metadata, APC settings, DOI prefix, or active status."""
    journal = journal_service.update_journal(db, journal_id, payload)
    return JournalResponse.model_validate(journal)


@router.get(
    "/{journal_id}/workflow-config",
    response_model=JournalWorkflowConfigResponse,
    summary="View journal workflow configuration (Chief Editor or System Admin)",
)
def get_workflow_config(
    journal_id: int,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> JournalWorkflowConfigResponse:
    """Retrieve a journal's editorial workflow rules and SLA deadlines."""
    config = journal_service.get_workflow_config(db, journal_id)
    return JournalWorkflowConfigResponse.model_validate(config)


@router.patch(
    "/{journal_id}/workflow-config",
    response_model=JournalWorkflowConfigResponse,
    summary="Update journal workflow configuration (Chief Editor or System Admin)",
)
def update_workflow_config(
    journal_id: int,
    payload: JournalWorkflowConfigUpdateRequest,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> JournalWorkflowConfigResponse:
    """Update anonymity mode, minimum reviewers, stage gates, and SLA deadlines."""
    config = journal_service.update_workflow_config(db, journal_id, payload)
    return JournalWorkflowConfigResponse.model_validate(config)


@router.get(
    "/{journal_id}/members",
    response_model=PaginatedResponse[JournalMemberResponse],
    summary="List journal members (Chief Editor, Handling Editor, or System Admin)",
)
def list_journal_members(
    journal_id: int,
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    role: JournalRole | None = Query(
        default=None,
        description="Optional filter by per-journal role.",
    ),
    _actor: User = Depends(
        require_journal_roles(JournalRole.CHIEF_EDITOR, JournalRole.HANDLING_EDITOR)
    ),
    db: Session = Depends(get_db),
) -> PaginatedResponse[JournalMemberResponse]:
    """List role assignments for a specific journal, optionally filtered by role."""
    items, total = journal_service.list_journal_members_paginated(
        db,
        journal_id=journal_id,
        page=page,
        page_size=page_size,
        role=role,
    )
    return PaginatedResponse[JournalMemberResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=[JournalMemberResponse.model_validate(m) for m in items],
    )


@router.post(
    "/{journal_id}/members",
    response_model=JournalMemberResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Assign a per-journal role (Chief Editor or System Admin)",
)
def assign_journal_member(
    journal_id: int,
    payload: JournalMemberAssignRequest,
    actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> JournalMemberResponse:
    """Grant a user a role within this specific journal."""
    membership = journal_service.assign_journal_member(
        db,
        journal_id=journal_id,
        payload=payload,
        acting_user=actor,
    )
    return JournalMemberResponse.model_validate(membership)


@router.delete(
    "/{journal_id}/members/{membership_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a per-journal role (Chief Editor or System Admin)",
)
def revoke_journal_member(
    journal_id: int,
    membership_id: int,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> Response:
    """Revoke a specific role assignment within this journal."""
    journal_service.revoke_journal_member(
        db,
        journal_id=journal_id,
        membership_id=membership_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{journal_id}/manuscripts",
    response_model=PaginatedResponse[ManuscriptResponse],
    summary="View journal editorial manuscript queue (Chief Editor, Handling Editor, or System Admin)",
)
def list_journal_manuscripts(
    journal_id: int,
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    status_filter: ManuscriptStatus | None = Query(
        default=None,
        alias="status",
        description="Optional filter by workflow status.",
    ),
    assigned_editor_id: int | None = Query(
        default=None,
        ge=1,
        description="Optional filter by assigned Handling Editor ID (Chief Editor / System Admin only).",
    ),
    unassigned_only: bool = Query(
        default=False,
        description="Optional filter returning only manuscripts with no assigned editor (cannot be combined with assigned_editor_id).",
    ),
    actor: User = Depends(
        require_journal_roles(JournalRole.CHIEF_EDITOR, JournalRole.HANDLING_EDITOR)
    ),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ManuscriptResponse]:
    """Return a paginated editorial queue of submitted manuscripts in this journal.

    Chief Editors and System Admins see all non-draft manuscripts in the journal;
    Handling Editors automatically see only manuscripts assigned to themselves.
    """
    items, total = workflow_service.list_journal_manuscripts_paginated(
        db,
        journal_id=journal_id,
        current_user=actor,
        page=page,
        page_size=page_size,
        status_filter=status_filter,
        assigned_editor_id=assigned_editor_id,
        unassigned_only=unassigned_only,
    )
    return PaginatedResponse[ManuscriptResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=[ManuscriptResponse.model_validate(m) for m in items],
    )


@router.get(
    "/{journal_id}/email-templates",
    response_model=list[JournalEmailTemplateResponse],
    summary="List effective journal email templates (Chief Editor or System Admin)",
)
def list_journal_email_templates(
    journal_id: int,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> list[JournalEmailTemplateResponse]:
    """Return all 15 supported email templates for a journal, indicating customized vs default."""
    return notification_service.list_journal_email_templates(db, journal_id=journal_id)


@router.put(
    "/{journal_id}/email-templates/{event_type}",
    response_model=JournalEmailTemplateResponse,
    summary="Customize a per-journal email template (Chief Editor or System Admin)",
)
def upsert_journal_email_template(
    journal_id: int,
    event_type: str,
    payload: JournalEmailTemplateUpsertRequest,
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> JournalEmailTemplateResponse:
    """Validate event_type against the 15-template catalog and upsert the journal's custom template."""
    return notification_service.upsert_journal_email_template(
        db,
        journal_id=journal_id,
        raw_event_type=event_type,
        payload=payload,
    )


@router.get(
    "/{journal_id}/workflow-delays",
    response_model=WorkflowDelaysResponse,
    summary="Monitor SLA workflow delays (Chief Editor, Handling Editor, or System Admin)",
)
def get_journal_workflow_delays(
    journal_id: int,
    severity: WorkflowDelaySeverity | None = Query(
        default=None,
        description="Optional severity filter ('warning' for >=75% SLA, 'overdue' for >100% SLA).",
    ),
    actor: User = Depends(
        require_journal_roles(JournalRole.CHIEF_EDITOR, JournalRole.HANDLING_EDITOR)
    ),
    db: Session = Depends(get_db),
) -> WorkflowDelaysResponse:
    """Return active manuscripts and open invitations classified as warning or overdue against SLA thresholds.

    Chief Editors and System Admins view all delays in the journal; Handling Editors are scoped
    to manuscripts assigned to themselves. Summary counts reflect all scoped warnings/overdue items.
    """
    return sla_service.get_journal_workflow_delays(
        db,
        journal_id=journal_id,
        current_user=actor,
        severity_filter=severity,
    )


@router.get(
    "/{journal_id}/analytics",
    response_model=JournalAnalyticsResponse,
    summary="View journal submission & article analytics (Chief Editor or System Admin)",
)
def get_journal_analytics(
    journal_id: int,
    top_limit: int = Query(
        default=10,
        ge=1,
        le=50,
        description="Maximum number of top published articles to return.",
    ),
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> JournalAnalyticsResponse:
    """Return submission funnel counts, acceptance/rejection rates, turnaround times, and top articles."""
    return analytics_service.get_journal_analytics(
        db,
        journal_id=journal_id,
        top_limit=top_limit,
    )


@router.get(
    "/{journal_id}/reviewer-stats",
    response_model=JournalReviewerStatsResponse,
    summary="View per-reviewer workload and reliability statistics (Chief Editor, Handling Editor, or System Admin)",
)
def get_journal_reviewer_stats(
    journal_id: int,
    _actor: User = Depends(
        require_journal_roles(JournalRole.CHIEF_EDITOR, JournalRole.HANDLING_EDITOR)
    ),
    db: Session = Depends(get_db),
) -> JournalReviewerStatsResponse:
    """Return per-reviewer invitation counts, completion rates, turnaround times, and workload for this journal."""
    return analytics_service.get_journal_reviewer_stats(
        db,
        journal_id=journal_id,
    )
