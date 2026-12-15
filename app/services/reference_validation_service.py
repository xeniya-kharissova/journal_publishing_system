"""Business logic for automated citation consistency and Crossref reference validation."""

import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.citation_parser import CitationParseResult, parse_citations_and_references
from app.adapters.reference_verification import (
    CrossrefReferenceVerificationClient,
    ReferenceVerificationClient,
)
from app.core.errors import ForbiddenError, NotFoundError
from app.models.manuscript import Manuscript, ManuscriptVersion
from app.models.reference_validation import (
    ReferenceValidationReport,
    ReferenceValidationStatus,
)
from app.models.user import User
from app.schemas.reference_validation import (
    DoiVerificationResponse,
    FormatMismatchResponse,
    ReferenceValidationReportDetail,
    ReferenceValidationReportResponse,
    UncitedReferenceResponse,
)
from app.services import manuscript_service

logger = logging.getLogger(__name__)


def _require_editorial_access(
    db: Session,
    *,
    manuscript: Manuscript,
    current_user: User,
) -> None:
    """Enforce editorial RBAC (assigned Handling Editor, non-COI Chief Editor, or System Admin)."""
    if not manuscript_service.has_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only the assigned Handling Editor, non-conflicted journal Chief Editor, or System Admin can access reference validation for this manuscript.",
            code="reference_validation_access_forbidden",
            details={
                "manuscript_id": manuscript.id,
                "journal_id": manuscript.journal_id,
            },
        )


def _classify_validation_status(
    *,
    parse_result: CitationParseResult,
    doi_verifications: list[DoiVerificationResponse],
) -> ReferenceValidationStatus:
    """Classify overall reference validation outcome into clean, warnings, or issues_found."""
    has_missing_section = any(
        m.code == "missing_references_section" for m in parse_result.format_mismatches
    )
    has_invalid_doi = any(item.doi_valid is False for item in doi_verifications)
    has_metadata_mismatch = any(
        bool(item.metadata_mismatches) for item in doi_verifications
    )

    if (
        parse_result.unmatched_in_text_citations
        or has_missing_section
        or has_invalid_doi
        or has_metadata_mismatch
    ):
        return ReferenceValidationStatus.ISSUES_FOUND

    has_online_fallback_failure = any(
        (not item.verified_online) and item.fallback_reason not in (None, "lookup_disabled")
        for item in doi_verifications
    )
    if (
        parse_result.uncited_references
        or parse_result.format_mismatches
        or has_online_fallback_failure
    ):
        return ReferenceValidationStatus.WARNINGS

    return ReferenceValidationStatus.CLEAN


def _execute_reference_validation(
    db: Session,
    *,
    manuscript: Manuscript,
    version: ManuscriptVersion,
    checked_by_id: int | None,
    verification_client: ReferenceVerificationClient | None = None,
) -> ReferenceValidationReport:
    """Parse citations/bibliography, verify DOIs via adapter, and persist a historical report."""
    parse_result = parse_citations_and_references(version.extracted_text or "")
    client = verification_client or CrossrefReferenceVerificationClient(enabled=False)

    doi_verifications: list[DoiVerificationResponse] = []
    for ref in parse_result.references:
        if not ref.doi:
            continue
        try:
            verified = client.verify_doi(
                ref.doi,
                title_hint=ref.title_hint,
                year_hint=ref.year,
                first_author_hint=ref.first_author,
                journal_hint=ref.journal_hint,
            )
            doi_verifications.append(
                DoiVerificationResponse(
                    reference_index=ref.index,
                    reference_label=ref.label,
                    doi=verified.doi,
                    doi_valid=verified.doi_valid,
                    verified_online=verified.verified_online,
                    crossref_title=verified.crossref_title,
                    crossref_year=verified.crossref_year,
                    crossref_first_author=verified.crossref_first_author,
                    crossref_journal=verified.crossref_journal,
                    metadata_checks=dict(verified.metadata_checks),
                    metadata_mismatches=list(verified.metadata_mismatches),
                    fallback_reason=verified.fallback_reason,
                )
            )
        except Exception:  # pragma: no cover - defensive guard so adapter errors never crash production
            logger.exception("Reference DOI verification failed for DOI %s", ref.doi)
            doi_verifications.append(
                DoiVerificationResponse(
                    reference_index=ref.index,
                    reference_label=ref.label,
                    doi=ref.doi,
                    doi_valid=None,
                    verified_online=False,
                    fallback_reason="adapter_error",
                )
            )

    status = _classify_validation_status(
        parse_result=parse_result,
        doi_verifications=doi_verifications,
    )

    detail = ReferenceValidationReportDetail(
        detected_style=parse_result.detected_style,
        has_references_section=parse_result.has_references_section,
        unmatched_in_text_citations=list(parse_result.unmatched_in_text_citations),
        uncited_references=[
            UncitedReferenceResponse(
                index=item.index,
                label=item.label,
                raw_text=item.raw_text,
            )
            for item in parse_result.uncited_references
        ],
        format_mismatches=[
            FormatMismatchResponse(
                code=item.code,
                message=item.message,
                details=dict(item.details),
            )
            for item in parse_result.format_mismatches
        ],
        doi_verifications=doi_verifications,
    )

    report = ReferenceValidationReport(
        manuscript_id=manuscript.id,
        manuscript_version_id=version.id,
        version_number=version.version_number,
        status=status.value,
        in_text_citations_count=len(parse_result.in_text_citations),
        references_count=len(parse_result.references),
        report_json=json.dumps(detail.model_dump(mode="json"), ensure_ascii=False),
        checked_by_id=checked_by_id,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def _get_manuscript_version(
    db: Session,
    *,
    manuscript_id: int,
    version_number: int,
) -> ManuscriptVersion | None:
    """Return a specific ManuscriptVersion by (manuscript_id, version_number), or None."""
    return db.scalar(
        select(ManuscriptVersion).where(
            ManuscriptVersion.manuscript_id == manuscript_id,
            ManuscriptVersion.version_number == version_number,
        )
    )


def run_automated_reference_validation(
    db: Session,
    *,
    manuscript: Manuscript,
    version_number: int,
    verification_client: ReferenceVerificationClient | None = None,
) -> ReferenceValidationReport | None:
    """Run automated reference validation when entering production without ever blocking the workflow."""
    if version_number < 1:
        return None
    version = _get_manuscript_version(
        db,
        manuscript_id=manuscript.id,
        version_number=version_number,
    )
    if version is None:
        return None

    try:
        return _execute_reference_validation(
            db,
            manuscript=manuscript,
            version=version,
            checked_by_id=None,
            verification_client=verification_client,
        )
    except Exception:  # pragma: no cover - defensive non-blocking production guarantee
        logger.exception(
            "Automated reference validation failed for manuscript %s v%s",
            manuscript.id,
            version_number,
        )
        db.rollback()
        return None


def run_reference_validation(
    db: Session,
    *,
    manuscript_id: int,
    version_number: int,
    current_user: User,
    verification_client: ReferenceVerificationClient | None = None,
) -> ReferenceValidationReport:
    """Run an on-demand citation & reference validation check for a specific manuscript version."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_editorial_access(db, manuscript=manuscript, current_user=current_user)

    version = _get_manuscript_version(
        db,
        manuscript_id=manuscript.id,
        version_number=version_number,
    )
    if version is None:
        raise NotFoundError(
            f"Version v{version_number} was not found for manuscript {manuscript_id}.",
            code="manuscript_version_not_found",
            details={"manuscript_id": manuscript_id, "version_number": version_number},
        )

    return _execute_reference_validation(
        db,
        manuscript=manuscript,
        version=version,
        checked_by_id=current_user.id,
        verification_client=verification_client,
    )


def list_reference_validation_reports(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    version_number: int | None = None,
) -> list[ReferenceValidationReport]:
    """Return citation and reference validation report history newest-first."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_editorial_access(db, manuscript=manuscript, current_user=current_user)

    query = select(ReferenceValidationReport).where(
        ReferenceValidationReport.manuscript_id == manuscript.id
    )
    if version_number is not None:
        query = query.where(ReferenceValidationReport.version_number == version_number)

    return list(
        db.scalars(
            query.order_by(
                ReferenceValidationReport.created_at.desc(),
                ReferenceValidationReport.id.desc(),
            )
        ).all()
    )


def serialize_reference_validation_report(
    report: ReferenceValidationReport,
) -> ReferenceValidationReportResponse:
    """Deserialize persisted report_json into a typed ReferenceValidationReportResponse."""
    try:
        raw_detail = json.loads(report.report_json or "{}")
    except json.JSONDecodeError:
        raw_detail = {}

    detail = ReferenceValidationReportDetail.model_validate(
        raw_detail if isinstance(raw_detail, dict) else {}
    )
    return ReferenceValidationReportResponse(
        id=report.id,
        manuscript_id=report.manuscript_id,
        manuscript_version_id=report.manuscript_version_id,
        version_number=report.version_number,
        status=ReferenceValidationStatus(report.status),
        in_text_citations_count=report.in_text_citations_count,
        references_count=report.references_count,
        report=detail,
        checked_by_id=report.checked_by_id,
        created_at=report.created_at,
    )
