"""Manuscript draft, ordered co-author, and versioned PDF upload/download endpoints."""

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.adapters.metadata_extractor import DocumentMetadataExtractor
from app.adapters.plagiarism import PlagiarismProvider
from app.adapters.reference_verification import ReferenceVerificationClient
from app.adapters.storage import StorageAdapter
from app.api.deps import (
    get_current_user,
    get_email_adapter,
    get_metadata_extractor,
    get_plagiarism_provider,
    get_reference_verification_client,
    get_storage_adapter,
)
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.models.manuscript import ManuscriptStatus
from app.models.user import User
from app.schemas.manuscript import (
    AdvanceToReviewRequest,
    AssignEditorRequest,
    DeskRejectRequest,
    ExtractedManuscriptMetadataResponse,
    ManuscriptCreateRequest,
    ManuscriptResponse,
    ManuscriptStatusHistoryResponse,
    ManuscriptUpdateRequest,
    ManuscriptVersionResponse,
    WorkflowNoteRequest,
)
from app.schemas.matching import CandidateRecommendationItem
from app.schemas.publishing import (
    ProductionStartRequest,
    ProductionUpdateRequest,
    PublishManuscriptRequest,
)
from app.schemas.technical_check import TechnicalCheckReportResponse
from app.services import (
    manuscript_service,
    matching_service,
    publishing_service,
    technical_check_service,
    workflow_service,
)

router = APIRouter(prefix="/manuscripts", tags=["Manuscripts & Files"])


@router.post(
    "",
    response_model=ManuscriptResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new manuscript draft",
)
def create_manuscript_draft(
    payload: ManuscriptCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ManuscriptResponse:
    """Create a manuscript draft with ordered co-authors in an active journal."""
    manuscript = manuscript_service.create_manuscript_draft(
        db,
        payload=payload,
        current_user=current_user,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.get(
    "",
    response_model=PaginatedResponse[ManuscriptResponse],
    summary="List the authenticated author's submissions and co-authored manuscripts",
)
@router.get(
    "/me",
    response_model=PaginatedResponse[ManuscriptResponse],
    summary="List the authenticated author's submissions and co-authored manuscripts",
)
def list_my_manuscripts(
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    journal_id: int | None = Query(default=None, ge=1, description="Optional filter by journal."),
    status_filter: ManuscriptStatus | None = Query(
        default=None,
        alias="status",
        description="Optional filter by workflow status.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ManuscriptResponse]:
    """Return a paginated list of submissions created or co-authored by the authenticated user."""
    items, total = manuscript_service.list_my_manuscripts_paginated(
        db,
        current_user=current_user,
        page=page,
        page_size=page_size,
        journal_id=journal_id,
        status_filter=status_filter,
    )
    return PaginatedResponse[ManuscriptResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=[ManuscriptResponse.model_validate(m) for m in items],
    )


@router.post(
    "/extract-metadata",
    response_model=ExtractedManuscriptMetadataResponse,
    summary="Statelessly validate a PDF and extract bibliographic metadata",
)
def extract_manuscript_metadata(
    file: UploadFile = File(..., description="Searchable manuscript PDF file."),
    _current_user: User = Depends(get_current_user),
    metadata_extractor: DocumentMetadataExtractor = Depends(get_metadata_extractor),
    settings: Settings = Depends(get_settings),
) -> ExtractedManuscriptMetadataResponse:
    """Run PDF Preflight Validation and extract title, abstract, and keywords without writing to disk or DB."""
    return manuscript_service.extract_manuscript_metadata(
        file=file,
        settings=settings,
        metadata_extractor=metadata_extractor,
    )


@router.get(
    "/{manuscript_id}",
    response_model=ManuscriptResponse,
    summary="Inspect manuscript details",
)
def get_manuscript(
    manuscript_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ManuscriptResponse:
    """Return anonymity-enforced manuscript metadata and co-authors for authorized stakeholders."""
    return manuscript_service.get_manuscript_response_for_user(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
    )


@router.patch(
    "/{manuscript_id}",
    response_model=ManuscriptResponse,
    summary="Update a manuscript draft",
)
def update_manuscript_draft(
    manuscript_id: int,
    payload: ManuscriptUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ManuscriptResponse:
    """Update metadata and ordered co-authors of a manuscript while in draft status."""
    manuscript = manuscript_service.update_manuscript_draft(
        db,
        manuscript_id=manuscript_id,
        payload=payload,
        current_user=current_user,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.post(
    "/{manuscript_id}/versions",
    response_model=ManuscriptVersionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a new manuscript PDF version",
)
def upload_manuscript_version(
    manuscript_id: int,
    file: UploadFile = File(..., description="Manuscript PDF file."),
    response_to_reviewers: str | None = Form(
        default=None,
        description="Optional response-to-reviewers letter for revised uploads.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: StorageAdapter = Depends(get_storage_adapter),
    metadata_extractor: DocumentMetadataExtractor = Depends(get_metadata_extractor),
    settings: Settings = Depends(get_settings),
) -> ManuscriptVersionResponse:
    """Upload a validated PDF as the next sequential version, extract text/metadata, and auto-fill blank draft fields."""
    return manuscript_service.upload_manuscript_version(
        db,
        manuscript_id=manuscript_id,
        file=file,
        current_user=current_user,
        storage=storage,
        settings=settings,
        response_to_reviewers=response_to_reviewers,
        metadata_extractor=metadata_extractor,
    )


@router.get(
    "/{manuscript_id}/versions",
    response_model=list[ManuscriptVersionResponse],
    summary="List manuscript version history",
)
def list_manuscript_versions(
    manuscript_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ManuscriptVersionResponse]:
    """Return the ordered version history for an authorized manuscript."""
    return manuscript_service.list_manuscript_version_responses_for_user(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
    )


@router.get(
    "/{manuscript_id}/versions/{version_number}/download",
    summary="Download a specific manuscript version PDF",
    responses={
        200: {
            "content": {"application/pdf": {}},
            "description": "Raw PDF file stream for the requested manuscript version.",
        }
    },
)
def download_manuscript_version(
    manuscript_id: int,
    version_number: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: StorageAdapter = Depends(get_storage_adapter),
) -> Response:
    """Stream a manuscript version PDF to authorized stakeholders only."""
    version, pdf_bytes, download_filename = manuscript_service.download_manuscript_version_for_user(
        db,
        manuscript_id=manuscript_id,
        version_number=version_number,
        current_user=current_user,
        storage=storage,
    )
    return Response(
        content=pdf_bytes,
        media_type=version.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{download_filename}"',
        },
    )


@router.post(
    "/{manuscript_id}/submit",
    response_model=ManuscriptResponse,
    summary="Submit a completed draft manuscript into editorial workflow",
)
def submit_manuscript(
    manuscript_id: int,
    payload: WorkflowNoteRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
    storage: StorageAdapter = Depends(get_storage_adapter),
    plagiarism_provider: PlagiarismProvider = Depends(get_plagiarism_provider),
) -> ManuscriptResponse:
    """Transition a draft manuscript with an uploaded PDF to submitted status and run automated screening."""
    manuscript = workflow_service.submit_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        note=payload.note if payload else None,
        settings=settings,
        email_adapter=email_adapter,
        storage=storage,
        plagiarism_provider=plagiarism_provider,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.post(
    "/{manuscript_id}/withdraw",
    response_model=ManuscriptResponse,
    summary="Withdraw own manuscript prior to publication",
)
def withdraw_manuscript(
    manuscript_id: int,
    payload: WorkflowNoteRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> ManuscriptResponse:
    """Transition an author's non-published, non-rejected manuscript to withdrawn."""
    manuscript = workflow_service.withdraw_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        note=payload.note if payload else None,
        email_adapter=email_adapter,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.get(
    "/{manuscript_id}/status-history",
    response_model=list[ManuscriptStatusHistoryResponse],
    summary="View immutable status transition audit history",
)
def list_manuscript_status_history(
    manuscript_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ManuscriptStatusHistoryResponse]:
    """Return chronological status transitions for an authorized manuscript."""
    return workflow_service.list_status_history_responses_for_user(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
    )


@router.post(
    "/{manuscript_id}/assign-editor",
    response_model=ManuscriptResponse,
    summary="Assign a Handling Editor (Chief Editor or System Admin)",
)
def assign_handling_editor(
    manuscript_id: int,
    payload: AssignEditorRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> ManuscriptResponse:
    """Assign a journal editor (handling_editor or chief_editor) to handle this manuscript."""
    manuscript = workflow_service.assign_handling_editor(
        db,
        manuscript_id=manuscript_id,
        editor_id=payload.editor_id,
        current_user=current_user,
        email_adapter=email_adapter,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.post(
    "/{manuscript_id}/desk-review",
    response_model=ManuscriptResponse,
    summary="Move submitted manuscript into desk review",
)
def start_desk_review(
    manuscript_id: int,
    payload: WorkflowNoteRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ManuscriptResponse:
    """Transition a submitted manuscript to desk_review (assigned Handling Editor or Chief Editor)."""
    manuscript = workflow_service.start_desk_review(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        note=payload.note if payload else None,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.post(
    "/{manuscript_id}/desk-reject",
    response_model=ManuscriptResponse,
    summary="Desk-reject a manuscript with a documented rationale",
)
def desk_reject_manuscript(
    manuscript_id: int,
    payload: DeskRejectRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> ManuscriptResponse:
    """Transition a manuscript in desk_review to rejected with a logged rationale."""
    manuscript = workflow_service.desk_reject_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        rationale=payload.rationale,
        email_adapter=email_adapter,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.post(
    "/{manuscript_id}/advance-to-review",
    response_model=ManuscriptResponse,
    summary="Advance manuscript to peer review (under_review)",
)
def advance_to_under_review(
    manuscript_id: int,
    payload: AdvanceToReviewRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> ManuscriptResponse:
    """Advance manuscript into under_review, enforcing technical check gate and auto-inviting reviewers when configured."""
    manuscript = workflow_service.advance_to_under_review(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        note=payload.note if payload else None,
        override_reason=payload.override_reason if payload else None,
        email_adapter=email_adapter,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.get(
    "/{manuscript_id}/technical-checks",
    response_model=list[TechnicalCheckReportResponse],
    summary="List automated technical check reports for a manuscript",
)
def list_manuscript_technical_checks(
    manuscript_id: int,
    version_number: int | None = Query(
        default=None,
        ge=1,
        description="Optional filter for a specific manuscript version number.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TechnicalCheckReportResponse]:
    """Return automated technical check reports newest-first for authorized stakeholders."""
    reports = technical_check_service.list_technical_check_reports_for_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        version_number=version_number,
    )
    return [technical_check_service.serialize_technical_check_report(r) for r in reports]


@router.get(
    "/{manuscript_id}/recommended-editors",
    response_model=list[CandidateRecommendationItem],
    summary="Recommend ranked Handling Editors for a manuscript (Chief Editor or System Admin)",
)
def recommend_editors(
    manuscript_id: int,
    include_conflicted: bool = Query(
        default=False,
        description="Include conflicted, unavailable, or quota-exhausted candidates with explicit disqualification reasons.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[CandidateRecommendationItem]:
    """Rank active journal Handling Editors using TF-IDF similarity, workload/quotas, reliability, and 3-rule COI."""
    return matching_service.recommend_editors_for_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        include_conflicted=include_conflicted,
    )


@router.get(
    "/{manuscript_id}/recommended-reviewers",
    response_model=list[CandidateRecommendationItem],
    summary="Recommend ranked Reviewers for a manuscript (Handling Editor, Chief Editor, or System Admin)",
)
def recommend_reviewers(
    manuscript_id: int,
    include_conflicted: bool = Query(
        default=False,
        description="Include conflicted, unavailable, or quota-exhausted candidates with explicit disqualification reasons.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[CandidateRecommendationItem]:
    """Rank active journal Reviewers using TF-IDF similarity, workload/quotas, reliability, and 3-rule COI."""
    return matching_service.recommend_reviewers_for_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        include_conflicted=include_conflicted,
    )


@router.post(
    "/{manuscript_id}/production",
    response_model=ManuscriptResponse,
    summary="Move an accepted manuscript into production",
)
def start_manuscript_production(
    manuscript_id: int,
    payload: ProductionStartRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    verification_client: ReferenceVerificationClient = Depends(
        get_reference_verification_client
    ),
) -> ManuscriptResponse:
    """Transition an accepted manuscript to production and optionally assign its issue and page range."""
    manuscript = publishing_service.start_production(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        payload=payload,
        verification_client=verification_client,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.patch(
    "/{manuscript_id}/production",
    response_model=ManuscriptResponse,
    summary="Assign or update issue and page range during production",
)
def update_manuscript_production(
    manuscript_id: int,
    payload: ProductionUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ManuscriptResponse:
    """Update issue assignment and optional page range for an accepted or in-production manuscript."""
    manuscript = publishing_service.update_production_metadata(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        payload=payload,
    )
    return ManuscriptResponse.model_validate(manuscript)


@router.post(
    "/{manuscript_id}/publish",
    response_model=ManuscriptResponse,
    summary="Publish a manuscript from production, minting a unique DOI",
)
def publish_manuscript(
    manuscript_id: int,
    payload: PublishManuscriptRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> ManuscriptResponse:
    """Explicitly publish a manuscript (production -> published), mint its DOI, and notify the submitting author."""
    manuscript = publishing_service.publish_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        payload=payload,
        email_adapter=email_adapter,
    )
    return ManuscriptResponse.model_validate(manuscript)
