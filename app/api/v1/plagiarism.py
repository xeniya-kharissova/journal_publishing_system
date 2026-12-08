"""Editorial plagiarism screening and report history endpoints."""

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.adapters.plagiarism import PlagiarismProvider
from app.api.deps import get_current_user, get_email_adapter, get_plagiarism_provider
from app.core.database import get_db
from app.models.user import User
from app.schemas.plagiarism import PlagiarismReportResponse
from app.services import plagiarism_service

router = APIRouter(tags=["Plagiarism Screening"])


@router.post(
    "/manuscripts/{manuscript_id}/versions/{version_number}/plagiarism-checks",
    response_model=PlagiarismReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Run a plagiarism screening check on a manuscript version",
)
def trigger_plagiarism_check(
    manuscript_id: int,
    version_number: int = Path(
        ...,
        ge=1,
        description="Target manuscript version number (1-based).",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    provider: PlagiarismProvider = Depends(get_plagiarism_provider),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> PlagiarismReportResponse:
    """Analyze manuscript version text against other non-draft manuscripts and persist a report."""
    report = plagiarism_service.run_plagiarism_check(
        db,
        manuscript_id=manuscript_id,
        version_number=version_number,
        current_user=current_user,
        provider=provider,
        email_adapter=email_adapter,
    )
    return plagiarism_service.serialize_plagiarism_report(report)


@router.get(
    "/manuscripts/{manuscript_id}/plagiarism-reports",
    response_model=list[PlagiarismReportResponse],
    summary="List plagiarism screening reports for a manuscript",
)
def list_manuscript_plagiarism_reports(
    manuscript_id: int,
    version_number: int | None = Query(
        default=None,
        ge=1,
        description="Optional filter for a specific manuscript version number.",
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[PlagiarismReportResponse]:
    """Return the manuscript's plagiarism report history newest-first."""
    reports = plagiarism_service.list_plagiarism_reports_for_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        version_number=version_number,
    )
    return [plagiarism_service.serialize_plagiarism_report(report) for report in reports]


@router.get(
    "/plagiarism-reports/{report_id}",
    response_model=PlagiarismReportResponse,
    summary="Inspect a single plagiarism screening report",
)
def get_plagiarism_report(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlagiarismReportResponse:
    """Return full plagiarism report detail including matched sources and double-submission flag."""
    report = plagiarism_service.get_plagiarism_report_for_user(
        db,
        report_id=report_id,
        current_user=current_user,
    )
    return plagiarism_service.serialize_plagiarism_report(report)
