"""Editorial citation and reference validation endpoints."""

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.adapters.reference_verification import ReferenceVerificationClient
from app.api.deps import get_current_user, get_reference_verification_client
from app.core.database import get_db
from app.models.user import User
from app.schemas.reference_validation import ReferenceValidationReportResponse
from app.services import reference_validation_service

router = APIRouter(tags=["Reference Validation"])


@router.post(
    "/manuscripts/{manuscript_id}/versions/{version_number}/reference-checks",
    response_model=ReferenceValidationReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Run citation and reference validation on a manuscript version",
)
def trigger_reference_validation(
    manuscript_id: int,
    version_number: int = Path(
        ...,
        ge=1,
        description="Target manuscript version number (1-based).",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    verification_client: ReferenceVerificationClient = Depends(
        get_reference_verification_client
    ),
) -> ReferenceValidationReportResponse:
    """Validate in-text citations, bibliography entries, and extracted DOIs for a manuscript version."""
    report = reference_validation_service.run_reference_validation(
        db,
        manuscript_id=manuscript_id,
        version_number=version_number,
        current_user=current_user,
        verification_client=verification_client,
    )
    return reference_validation_service.serialize_reference_validation_report(report)


@router.get(
    "/manuscripts/{manuscript_id}/reference-checks",
    response_model=list[ReferenceValidationReportResponse],
    summary="List citation and reference validation reports for a manuscript",
)
def list_manuscript_reference_checks(
    manuscript_id: int,
    version_number: int | None = Query(
        default=None,
        ge=1,
        description="Optional filter for a specific manuscript version number.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ReferenceValidationReportResponse]:
    """Return the manuscript's citation and reference validation history newest-first."""
    reports = reference_validation_service.list_reference_validation_reports(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        version_number=version_number,
    )
    return [
        reference_validation_service.serialize_reference_validation_report(report)
        for report in reports
    ]
