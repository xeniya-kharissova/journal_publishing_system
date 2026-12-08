"""Business logic for plagiarism screening, corpus construction, privacy masking, and report history."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.adapters.plagiarism import (
    LocalPlagiarismProvider,
    PlagiarismCorpusDocument,
    PlagiarismProvider,
    PlagiarismSourceMatch,
)
from app.adapters.similarity import clamp_similarity_percentage, tokenize_raw_words
from app.core.errors import ForbiddenError, NotFoundError
from app.models.manuscript import Manuscript, ManuscriptStatus, ManuscriptVersion
from app.models.plagiarism import (
    PlagiarismReport,
    PlagiarismSourceScope,
    PlagiarismStatus,
)
from app.models.user import User
from app.schemas.plagiarism import (
    PlagiarismMatchedSourceResponse,
    PlagiarismReportResponse,
)
from app.services import manuscript_service, notification_service

MIN_EXTRACTED_TEXT_WORDS = 15
MIN_EXTRACTED_TEXT_CHARS = 80

FLAGGED_SIMILARITY_THRESHOLD = 15.0
HIGH_SIMILARITY_THRESHOLD = 30.0
DOUBLE_SUBMISSION_THRESHOLD = 30.0
MIN_REPORTED_SOURCE_SCORE = 5.0
MAX_REPORTED_SOURCES = 10
CONFIDENTIAL_CROSS_JOURNAL_TITLE = "Confidential manuscript in another journal"


@dataclass(frozen=True)
class _CorpusEntryMetadata:
    """Internal non-PII metadata for a corpus manuscript used strictly inside the service layer."""

    manuscript_id: int
    version_number: int
    journal_id: int
    title: str
    status: ManuscriptStatus


def classify_similarity_status(similarity_score: float) -> PlagiarismStatus:
    """Classify a 0.0-100.0 similarity percentage into clean, flagged, or high_similarity."""
    if similarity_score >= HIGH_SIMILARITY_THRESHOLD:
        return PlagiarismStatus.HIGH_SIMILARITY
    if similarity_score >= FLAGGED_SIMILARITY_THRESHOLD:
        return PlagiarismStatus.FLAGGED
    return PlagiarismStatus.CLEAN


def build_manuscript_comparison_text(
    manuscript: Manuscript,
    version: ManuscriptVersion,
) -> str:
    """Return extracted PDF text, automatically falling back to title + abstract + keywords when sparse."""
    extracted = (version.extracted_text or "").strip()
    if (
        len(extracted) >= MIN_EXTRACTED_TEXT_CHARS
        and len(tokenize_raw_words(extracted)) >= MIN_EXTRACTED_TEXT_WORDS
    ):
        return extracted

    parts: list[str] = []
    if manuscript.title and manuscript.title.strip():
        parts.append(manuscript.title.strip())
    if manuscript.abstract and manuscript.abstract.strip():
        parts.append(manuscript.abstract.strip())
    if manuscript.keywords:
        keyword_line = " ".join(str(k).strip() for k in manuscript.keywords if str(k).strip())
        if keyword_line:
            parts.append(keyword_line)
    if not parts and extracted:
        return extracted
    return "\n\n".join(parts).strip()


def _require_plagiarism_editorial_access(
    db: Session,
    *,
    manuscript: Manuscript,
    current_user: User,
) -> None:
    """Enforce editorial access (assigned Handling Editor, non-COI Chief Editor, or System Admin)."""
    if not manuscript_service.has_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only the assigned Handling Editor, non-conflicted journal Chief Editor, or System Admin can access plagiarism screening for this manuscript.",
            code="plagiarism_access_forbidden",
            details={
                "manuscript_id": manuscript.id,
                "journal_id": manuscript.journal_id,
            },
        )


def _require_plagiarism_read_access(
    db: Session,
    *,
    manuscript: Manuscript,
    current_user: User,
) -> None:
    """Enforce read-only plagiarism report access (editorial access or pending invited Handling Editor)."""
    if manuscript_service.has_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ) or manuscript_service.has_pending_editor_invitation(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        return
    raise ForbiddenError(
        "Only the assigned Handling Editor, a pending invited Handling Editor, non-conflicted journal Chief Editor, or System Admin can view plagiarism reports for this manuscript.",
        code="plagiarism_access_forbidden",
        details={
            "manuscript_id": manuscript.id,
            "journal_id": manuscript.journal_id,
        },
    )


def _load_comparison_corpus(
    db: Session,
    *,
    exclude_manuscript_id: int,
) -> tuple[list[PlagiarismCorpusDocument], dict[int, _CorpusEntryMetadata]]:
    """Load the latest version of every other non-draft manuscript for similarity comparison.

    Returns domain-agnostic adapter documents (ID + text only) separately from the service-side
    metadata map so cross-journal titles, journal IDs, and statuses never leave the service layer.
    """
    rows = db.execute(
        select(Manuscript, ManuscriptVersion)
        .join(
            ManuscriptVersion,
            (ManuscriptVersion.manuscript_id == Manuscript.id)
            & (ManuscriptVersion.version_number == Manuscript.current_version_number),
        )
        .where(
            Manuscript.id != exclude_manuscript_id,
            Manuscript.status != ManuscriptStatus.DRAFT.value,
            Manuscript.current_version_number > 0,
        )
        .order_by(Manuscript.id.asc())
    ).all()

    adapter_docs: list[PlagiarismCorpusDocument] = []
    metadata_by_id: dict[int, _CorpusEntryMetadata] = {}
    for other_manuscript, latest_version in rows:
        adapter_docs.append(
            PlagiarismCorpusDocument(
                document_id=other_manuscript.id,
                text=build_manuscript_comparison_text(other_manuscript, latest_version),
            )
        )
        metadata_by_id[other_manuscript.id] = _CorpusEntryMetadata(
            manuscript_id=other_manuscript.id,
            version_number=latest_version.version_number,
            journal_id=other_manuscript.journal_id,
            title=other_manuscript.title,
            status=ManuscriptStatus(other_manuscript.status),
        )
    return adapter_docs, metadata_by_id


def _classify_source_scope(
    *,
    target_journal_id: int,
    candidate: _CorpusEntryMetadata,
) -> PlagiarismSourceScope:
    """Determine tenant visibility scope for a matched corpus manuscript."""
    if candidate.status == ManuscriptStatus.PUBLISHED:
        return PlagiarismSourceScope.PUBLISHED_REPOSITORY
    if candidate.journal_id == target_journal_id:
        return PlagiarismSourceScope.SAME_JOURNAL
    return PlagiarismSourceScope.CROSS_JOURNAL_UNPUBLISHED


@dataclass(frozen=True)
class _ProjectedMatchedSource:
    """Typed service-layer projection for deterministic sorting and privacy-safe serialization."""

    response: PlagiarismMatchedSourceResponse
    sort_id: int
    sort_title: str
    is_double_submission_trigger: bool


def _is_double_submission_trigger(
    scope: PlagiarismSourceScope,
    similarity_score: float,
) -> bool:
    """Return True when a match against another journal's unpublished manuscript hits >= 30%."""
    return (
        scope == PlagiarismSourceScope.CROSS_JOURNAL_UNPUBLISHED
        and similarity_score >= DOUBLE_SUBMISSION_THRESHOLD
    )


def _project_matched_sources(
    *,
    target_manuscript: Manuscript,
    metadata_by_id: Mapping[int, _CorpusEntryMetadata],
    provider_matches: Sequence[PlagiarismSourceMatch],
) -> tuple[list[dict[str, object]], bool, float]:
    """Enforce multi-tenant privacy masking and double-submission rules in the service layer.

    Applies identically regardless of which PlagiarismProvider implementation was injected.
    """
    projected: list[_ProjectedMatchedSource] = []
    potential_double_submission = False
    max_match_score = 0.0

    for match in provider_matches:
        if match.document_id == target_manuscript.id:
            continue
        candidate = metadata_by_id.get(match.document_id)
        if candidate is None:
            continue

        pair_score = clamp_similarity_percentage(match.similarity_score)
        if pair_score > max_match_score:
            max_match_score = pair_score

        scope = _classify_source_scope(
            target_journal_id=target_manuscript.journal_id,
            candidate=candidate,
        )
        is_trigger = _is_double_submission_trigger(scope, pair_score)
        if is_trigger:
            potential_double_submission = True

        if pair_score < MIN_REPORTED_SOURCE_SCORE and not is_trigger:
            continue

        if scope == PlagiarismSourceScope.CROSS_JOURNAL_UNPUBLISHED:
            response = PlagiarismMatchedSourceResponse(
                source_scope=scope,
                matched_manuscript_id=None,
                matched_version_number=None,
                journal_id=None,
                title=CONFIDENTIAL_CROSS_JOURNAL_TITLE,
                similarity_score=pair_score,
                matched_excerpts=[],
            )
            sort_id = 0
            sort_title = CONFIDENTIAL_CROSS_JOURNAL_TITLE
        else:
            response = PlagiarismMatchedSourceResponse(
                source_scope=scope,
                matched_manuscript_id=candidate.manuscript_id,
                matched_version_number=candidate.version_number,
                journal_id=candidate.journal_id,
                title=candidate.title,
                similarity_score=pair_score,
                matched_excerpts=list(match.matched_excerpts),
            )
            sort_id = candidate.manuscript_id
            sort_title = candidate.title

        projected.append(
            _ProjectedMatchedSource(
                response=response,
                sort_id=sort_id,
                sort_title=sort_title,
                is_double_submission_trigger=is_trigger,
            )
        )

    projected.sort(
        key=lambda item: (
            -item.response.similarity_score,
            item.response.source_scope.value,
            item.sort_id,
            item.sort_title,
        )
    )

    selected = list(projected[:MAX_REPORTED_SOURCES])
    # Ensure any cross-journal double-submission trigger is never dropped by top-N truncation.
    if len(projected) > MAX_REPORTED_SOURCES:
        selected.extend(
            item
            for item in projected[MAX_REPORTED_SOURCES:]
            if item.is_double_submission_trigger
        )

    serialized = [item.response.model_dump(mode="json") for item in selected]
    return serialized, potential_double_submission, max_match_score


def serialize_plagiarism_report(report: PlagiarismReport) -> PlagiarismReportResponse:
    """Deserialize persisted matched_sources_json into a typed PlagiarismReportResponse."""
    try:
        raw_sources = json.loads(report.matched_sources_json or "[]")
    except json.JSONDecodeError:
        raw_sources = []

    matched_sources = [
        PlagiarismMatchedSourceResponse.model_validate(item)
        for item in raw_sources
        if isinstance(item, dict)
    ]
    return PlagiarismReportResponse(
        id=report.id,
        manuscript_id=report.manuscript_id,
        manuscript_version_id=report.manuscript_version_id,
        version_number=report.version_number,
        similarity_score=report.similarity_score,
        status=PlagiarismStatus(report.status),
        potential_double_submission=report.potential_double_submission,
        matched_sources=matched_sources,
        checked_by_id=report.checked_by_id,
        created_at=report.created_at,
    )


def _execute_plagiarism_check(
    db: Session,
    *,
    manuscript: Manuscript,
    version: ManuscriptVersion,
    checked_by_id: int | None,
    provider: PlagiarismProvider | None = None,
    email_adapter: EmailAdapter | None = None,
) -> PlagiarismReport:
    """Execute similarity screening, persist report, and emit plagiarism_flagged alert when triggered."""
    target_text = build_manuscript_comparison_text(manuscript, version)
    adapter_docs, metadata_by_id = _load_comparison_corpus(
        db,
        exclude_manuscript_id=manuscript.id,
    )

    active_provider = provider or LocalPlagiarismProvider()
    provider_result = active_provider.check_similarity(
        target_document_id=manuscript.id,
        target_text=target_text,
        corpus=adapter_docs,
    )

    serialized_sources, potential_double_submission, max_match_score = (
        _project_matched_sources(
            target_manuscript=manuscript,
            metadata_by_id=metadata_by_id,
            provider_matches=provider_result.matches,
        )
    )

    if not adapter_docs:
        overall_score = 0.0
    else:
        raw_overall = max(float(provider_result.similarity_score), max_match_score)
        overall_score = clamp_similarity_percentage(raw_overall)

    status = classify_similarity_status(overall_score)

    report = PlagiarismReport(
        manuscript_id=manuscript.id,
        manuscript_version_id=version.id,
        version_number=version.version_number,
        similarity_score=overall_score,
        status=status.value,
        potential_double_submission=potential_double_submission,
        matched_sources_json=json.dumps(serialized_sources, ensure_ascii=False),
        checked_by_id=checked_by_id,
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    if (
        status == PlagiarismStatus.HIGH_SIMILARITY
        or potential_double_submission
    ):
        notification_service.notify_plagiarism_flagged(
            db,
            manuscript=manuscript,
            report=report,
            email_adapter=email_adapter,
        )

    return report


def run_automated_plagiarism_check(
    db: Session,
    *,
    manuscript: Manuscript,
    version_number: int,
    provider: PlagiarismProvider | None = None,
    email_adapter: EmailAdapter | None = None,
) -> PlagiarismReport | None:
    """Run an automated plagiarism screening check on a manuscript version without HTTP RBAC."""
    version = db.scalar(
        select(ManuscriptVersion).where(
            ManuscriptVersion.manuscript_id == manuscript.id,
            ManuscriptVersion.version_number == version_number,
        )
    )
    if version is None:
        return None
    return _execute_plagiarism_check(
        db,
        manuscript=manuscript,
        version=version,
        checked_by_id=None,
        provider=provider,
        email_adapter=email_adapter,
    )


def run_plagiarism_check(
    db: Session,
    *,
    manuscript_id: int,
    version_number: int,
    current_user: User,
    provider: PlagiarismProvider | None = None,
    email_adapter: EmailAdapter | None = None,
) -> PlagiarismReport:
    """Run a plagiarism check on a manuscript version and persist a new historical report."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_plagiarism_editorial_access(
        db,
        manuscript=manuscript,
        current_user=current_user,
    )

    version = db.scalar(
        select(ManuscriptVersion).where(
            ManuscriptVersion.manuscript_id == manuscript.id,
            ManuscriptVersion.version_number == version_number,
        )
    )
    if version is None:
        raise NotFoundError(
            f"Version v{version_number} was not found for manuscript {manuscript_id}.",
            code="manuscript_version_not_found",
            details={"manuscript_id": manuscript_id, "version_number": version_number},
        )

    return _execute_plagiarism_check(
        db,
        manuscript=manuscript,
        version=version,
        checked_by_id=current_user.id,
        provider=provider,
        email_adapter=email_adapter,
    )


def list_plagiarism_reports_for_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    version_number: int | None = None,
) -> list[PlagiarismReport]:
    """List a manuscript's plagiarism report history newest-first (optionally filtered by version)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_plagiarism_read_access(
        db,
        manuscript=manuscript,
        current_user=current_user,
    )

    query = select(PlagiarismReport).where(
        PlagiarismReport.manuscript_id == manuscript.id
    )
    if version_number is not None:
        query = query.where(PlagiarismReport.version_number == version_number)

    return list(
        db.scalars(
            query.order_by(
                PlagiarismReport.created_at.desc(),
                PlagiarismReport.id.desc(),
            )
        ).all()
    )


def get_plagiarism_report_for_user(
    db: Session,
    *,
    report_id: int,
    current_user: User,
) -> PlagiarismReport:
    """Return a single plagiarism report if the caller has editorial or pending-preview access."""
    report = db.get(PlagiarismReport, report_id)
    if report is None:
        raise NotFoundError(
            f"Plagiarism report {report_id} was not found.",
            code="plagiarism_report_not_found",
            details={"report_id": report_id},
        )

    manuscript = manuscript_service.get_manuscript_or_404(db, report.manuscript_id)
    _require_plagiarism_read_access(
        db,
        manuscript=manuscript,
        current_user=current_user,
    )
    return report


def get_latest_plagiarism_report_for_version(
    db: Session,
    *,
    manuscript_id: int,
    version_number: int,
) -> PlagiarismReport | None:
    """Return the most recent plagiarism report for a specific manuscript version, or None."""
    return db.scalar(
        select(PlagiarismReport)
        .where(
            PlagiarismReport.manuscript_id == manuscript_id,
            PlagiarismReport.version_number == version_number,
        )
        .order_by(
            PlagiarismReport.created_at.desc(),
            PlagiarismReport.id.desc(),
        )
        .limit(1)
    )
