"""Business logic for journal Volumes, Issues, Production, Publication, DOI minting, and Public Reader."""

from datetime import UTC, datetime
import html
import re

from sqlalchemy import Select, Text, cast, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.adapters.email import EmailAdapter
from app.adapters.reference_verification import ReferenceVerificationClient
from app.adapters.storage import StorageAdapter
from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models.analytics import ArticleMetricEventType
from app.models.journal import Journal
from app.models.manuscript import Manuscript, ManuscriptStatus, ManuscriptVersion
from app.models.publishing import Issue, IssueStatus, Volume
from app.models.user import User
from app.schemas.publishing import (
    IssueCreateRequest,
    IssueUpdateRequest,
    ProductionStartRequest,
    ProductionUpdateRequest,
    PublicArticleAuthorResponse,
    PublicArticleDetailResponse,
    PublicArticleSummaryResponse,
    PublicIssueDetailResponse,
    PublicIssueSummaryResponse,
    PublicVolumeResponse,
    PublishManuscriptRequest,
    VolumeCreateRequest,
    VolumeUpdateRequest,
)
from app.services import (
    analytics_service,
    apc_service,
    journal_service,
    manuscript_service,
    notification_service,
    reference_validation_service,
    user_service,
    workflow_service,
)


def get_volume_or_404(db: Session, *, journal_id: int, volume_id: int) -> Volume:
    """Return a Volume scoped to a journal or raise 404."""
    volume = db.scalar(
        select(Volume)
        .options(selectinload(Volume.issues))
        .where(Volume.id == volume_id, Volume.journal_id == journal_id)
    )
    if volume is None:
        raise NotFoundError(
            f"Volume {volume_id} was not found in journal {journal_id}.",
            code="volume_not_found",
            details={"journal_id": journal_id, "volume_id": volume_id},
        )
    return volume


def get_issue_or_404(db: Session, *, journal_id: int, issue_id: int) -> Issue:
    """Return an Issue scoped to a journal (via its Volume) or raise 404."""
    issue = db.scalar(
        select(Issue)
        .join(Volume, Volume.id == Issue.volume_id)
        .options(selectinload(Issue.volume))
        .where(Issue.id == issue_id, Volume.journal_id == journal_id)
    )
    if issue is None:
        raise NotFoundError(
            f"Issue {issue_id} was not found in journal {journal_id}.",
            code="issue_not_found",
            details={"journal_id": journal_id, "issue_id": issue_id},
        )
    return issue


def create_volume(
    db: Session,
    *,
    journal_id: int,
    payload: VolumeCreateRequest,
) -> Volume:
    """Create a unique numbered Volume within a journal."""
    journal_service.get_journal_or_404(db, journal_id)

    existing = db.scalar(
        select(Volume.id).where(
            Volume.journal_id == journal_id,
            Volume.number == payload.number,
        )
    )
    if existing is not None:
        raise ConflictError(
            f"Volume number {payload.number} already exists in journal {journal_id}.",
            code="duplicate_volume_number",
            details={"journal_id": journal_id, "number": payload.number},
        )

    volume = Volume(
        journal_id=journal_id,
        number=payload.number,
        year=payload.year,
        title=payload.title,
    )
    db.add(volume)
    db.commit()
    db.refresh(volume)
    return volume


def list_volumes(db: Session, *, journal_id: int) -> list[Volume]:
    """List all Volumes for a journal ordered newest-first."""
    journal_service.get_journal_or_404(db, journal_id)
    return list(
        db.scalars(
            select(Volume)
            .where(Volume.journal_id == journal_id)
            .order_by(Volume.year.desc(), Volume.number.desc(), Volume.id.desc())
        ).all()
    )


def update_volume(
    db: Session,
    *,
    journal_id: int,
    volume_id: int,
    payload: VolumeUpdateRequest,
) -> Volume:
    """Update a journal Volume's number, year, or title."""
    volume = get_volume_or_404(db, journal_id=journal_id, volume_id=volume_id)
    provided = payload.model_fields_set

    if "number" in provided:
        if payload.number is None:
            raise BadRequestError("Volume number cannot be null.", code="invalid_volume_number")
        if payload.number != volume.number:
            dup = db.scalar(
                select(Volume.id).where(
                    Volume.journal_id == journal_id,
                    Volume.number == payload.number,
                    Volume.id != volume.id,
                )
            )
            if dup is not None:
                raise ConflictError(
                    f"Volume number {payload.number} already exists in journal {journal_id}.",
                    code="duplicate_volume_number",
                    details={"journal_id": journal_id, "number": payload.number},
                )
            volume.number = payload.number

    if "year" in provided:
        if payload.year is None:
            raise BadRequestError("Volume year cannot be null.", code="invalid_volume_year")
        volume.year = payload.year

    if "title" in provided:
        volume.title = payload.title

    db.add(volume)
    db.commit()
    db.refresh(volume)
    return volume


def create_issue(
    db: Session,
    *,
    journal_id: int,
    volume_id: int,
    payload: IssueCreateRequest,
) -> Issue:
    """Create a unique numbered Issue within a journal Volume."""
    volume = get_volume_or_404(db, journal_id=journal_id, volume_id=volume_id)

    existing = db.scalar(
        select(Issue.id).where(
            Issue.volume_id == volume.id,
            Issue.number == payload.number,
        )
    )
    if existing is not None:
        raise ConflictError(
            f"Issue number {payload.number} already exists in volume {volume.id}.",
            code="duplicate_issue_number",
            details={"volume_id": volume.id, "number": payload.number},
        )

    published_at = datetime.now(UTC) if payload.status == IssueStatus.PUBLISHED else None
    issue = Issue(
        volume_id=volume.id,
        number=payload.number,
        title=payload.title,
        status=payload.status.value,
        published_at=published_at,
    )
    db.add(issue)
    db.commit()
    db.refresh(issue)
    return issue


def list_issues(db: Session, *, journal_id: int, volume_id: int) -> list[Issue]:
    """List all Issues belonging to a journal Volume ordered by issue number ascending."""
    volume = get_volume_or_404(db, journal_id=journal_id, volume_id=volume_id)
    return list(
        db.scalars(
            select(Issue)
            .where(Issue.volume_id == volume.id)
            .order_by(Issue.number.asc(), Issue.id.asc())
        ).all()
    )


def update_issue(
    db: Session,
    *,
    journal_id: int,
    issue_id: int,
    payload: IssueUpdateRequest,
) -> Issue:
    """Update an Issue's number, title, or publication status (draft|published)."""
    issue = get_issue_or_404(db, journal_id=journal_id, issue_id=issue_id)
    provided = payload.model_fields_set

    if "number" in provided:
        if payload.number is None:
            raise BadRequestError("Issue number cannot be null.", code="invalid_issue_number")
        if payload.number != issue.number:
            dup = db.scalar(
                select(Issue.id).where(
                    Issue.volume_id == issue.volume_id,
                    Issue.number == payload.number,
                    Issue.id != issue.id,
                )
            )
            if dup is not None:
                raise ConflictError(
                    f"Issue number {payload.number} already exists in volume {issue.volume_id}.",
                    code="duplicate_issue_number",
                    details={"volume_id": issue.volume_id, "number": payload.number},
                )
            issue.number = payload.number

    if "title" in provided:
        issue.title = payload.title

    if "status" in provided:
        if payload.status is None:
            raise BadRequestError("Issue status cannot be null.", code="invalid_issue_status")
        if payload.status == IssueStatus.PUBLISHED:
            if issue.status != IssueStatus.PUBLISHED.value or issue.published_at is None:
                issue.published_at = datetime.now(UTC)
            issue.status = IssueStatus.PUBLISHED.value
        elif payload.status == IssueStatus.DRAFT:
            has_published = db.scalar(
                select(Manuscript.id).where(
                    Manuscript.issue_id == issue.id,
                    Manuscript.status == ManuscriptStatus.PUBLISHED.value,
                )
            )
            if has_published is not None:
                raise ConflictError(
                    "Cannot revert an issue to draft while it contains published articles.",
                    code="issue_has_published_articles",
                    details={"issue_id": issue.id},
                )
            issue.status = IssueStatus.DRAFT.value
            issue.published_at = None

    db.add(issue)
    db.commit()
    db.refresh(issue)
    return issue


def _require_editorial_access(db: Session, *, manuscript: Manuscript, user: User) -> None:
    if manuscript_service.has_editorial_access(db, manuscript=manuscript, user=user):
        return
    raise ForbiddenError(
        "Only the assigned Handling Editor, journal Chief Editor, or System Admin can perform this action.",
        code="editorial_permission_required",
        details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
    )


def _resolve_issue_for_manuscript(db: Session, *, manuscript: Manuscript, issue_id: int) -> Issue:
    """Ensure the requested issue exists and belongs to the manuscript's journal."""
    issue = db.scalar(
        select(Issue)
        .options(selectinload(Issue.volume))
        .where(Issue.id == issue_id)
    )
    if issue is None:
        raise NotFoundError(
            f"Issue {issue_id} was not found.",
            code="issue_not_found",
            details={"issue_id": issue_id},
        )
    if issue.volume.journal_id != manuscript.journal_id:
        raise BadRequestError(
            f"Issue {issue_id} does not belong to journal {manuscript.journal_id}.",
            code="issue_journal_mismatch",
            details={
                "manuscript_id": manuscript.id,
                "journal_id": manuscript.journal_id,
                "issue_id": issue_id,
                "issue_journal_id": issue.volume.journal_id,
            },
        )
    return issue


def _apply_production_assignment(
    db: Session,
    *,
    manuscript: Manuscript,
    payload: ProductionStartRequest | None,
) -> None:
    """Optionally assign a validated same-journal issue and page_range onto a manuscript."""
    if payload is None:
        return
    if payload.issue_id is not None:
        issue = _resolve_issue_for_manuscript(
            db,
            manuscript=manuscript,
            issue_id=payload.issue_id,
        )
        manuscript.issue_id = issue.id
    if payload.page_range is not None:
        manuscript.page_range = payload.page_range


def start_production(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    payload: ProductionStartRequest | None = None,
    verification_client: ReferenceVerificationClient | None = None,
) -> Manuscript:
    """Transition an accepted manuscript into production, optionally assigning issue and page_range."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_editorial_access(db, manuscript=manuscript, user=current_user)

    # Validate state machine transition first so terminal/invalid states consistently yield 409 Conflict.
    if manuscript.status != ManuscriptStatus.ACCEPTED.value:
        workflow_service.transition_manuscript_status(
            db,
            manuscript=manuscript,
            to_status=ManuscriptStatus.PRODUCTION,
            actor=current_user,
            note=payload.note if payload else None,
        )

    _apply_production_assignment(db, manuscript=manuscript, payload=payload)

    workflow_service.transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.PRODUCTION,
        actor=current_user,
        note=payload.note if payload else None,
    )
    db.commit()
    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    reference_validation_service.run_automated_reference_validation(
        db,
        manuscript=refreshed,
        version_number=refreshed.current_version_number,
        verification_client=verification_client,
    )
    return manuscript_service.get_manuscript_or_404(db, manuscript.id)


def update_production_metadata(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    payload: ProductionUpdateRequest,
) -> Manuscript:
    """Assign or update issue_id and page_range for an accepted or in-production manuscript."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_editorial_access(db, manuscript=manuscript, user=current_user)

    if manuscript.status not in {
        ManuscriptStatus.ACCEPTED.value,
        ManuscriptStatus.PRODUCTION.value,
    }:
        raise ConflictError(
            f"Production metadata can only be updated while in 'accepted' or 'production' status (current: '{manuscript.status}').",
            code="manuscript_not_in_production",
            details={"manuscript_id": manuscript.id, "status": manuscript.status},
        )

    provided = payload.model_fields_set
    if "issue_id" in provided:
        if payload.issue_id is None:
            manuscript.issue_id = None
        else:
            issue = _resolve_issue_for_manuscript(
                db,
                manuscript=manuscript,
                issue_id=payload.issue_id,
            )
            manuscript.issue_id = issue.id

    if "page_range" in provided:
        manuscript.page_range = payload.page_range

    db.add(manuscript)
    db.commit()
    return manuscript_service.get_manuscript_or_404(db, manuscript.id)


def mint_doi(*, journal: Journal, manuscript_id: int, publication_year: int) -> str:
    """Build deterministic validly formatted DOI: {doi_prefix}/{slug}.{year}.{manuscript_id}."""
    prefix = (journal.doi_prefix or "10.9999").strip().rstrip("/")
    slug = journal.slug.strip().lower()
    return f"{prefix}/{slug}.{publication_year}.{manuscript_id}"


def publish_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    payload: PublishManuscriptRequest | None = None,
    email_adapter: EmailAdapter | None = None,
) -> Manuscript:
    """Explicitly publish a manuscript (production -> published), mint DOI, and notify author."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_editorial_access(db, manuscript=manuscript, user=current_user)

    # Validate state machine transition first so invalid states consistently yield 409 Conflict
    if manuscript.status != ManuscriptStatus.PRODUCTION.value:
        workflow_service.transition_manuscript_status(
            db,
            manuscript=manuscript,
            to_status=ManuscriptStatus.PUBLISHED,
            actor=current_user,
            note=payload.note if payload else None,
        )

    _apply_production_assignment(db, manuscript=manuscript, payload=payload)

    if manuscript.issue_id is None:
        raise BadRequestError(
            "Manuscript must be assigned to a journal issue before publication.",
            code="issue_required_for_publication",
            details={"manuscript_id": manuscript.id},
        )

    if manuscript.current_version_number < 1:
        raise BadRequestError(
            "Manuscript must have at least one uploaded PDF version before publication.",
            code="manuscript_version_required",
            details={"manuscript_id": manuscript.id},
        )

    journal = journal_service.get_journal_or_404(db, manuscript.journal_id)

    override_reason = payload.override_reason if payload is not None else None
    is_chief_or_admin = manuscript_service.has_chief_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    )
    if override_reason is not None and not is_chief_or_admin:
        raise ForbiddenError(
            "Only a non-conflicted journal Chief Editor or System Admin can override publication quality gates.",
            code="quality_gate_override_forbidden",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )

    effective_override_reason: str | None = None
    apc_satisfied, apc_invoice = apc_service.is_apc_publication_gate_satisfied(
        db,
        manuscript=manuscript,
        journal=journal,
    )
    if not apc_satisfied:
        if override_reason is None:
            raise ConflictError(
                "APC invoice must be paid or waived before publishing in an APC-enabled journal.",
                code="apc_payment_required",
                details={
                    "manuscript_id": manuscript.id,
                    "journal_id": journal.id,
                    "invoice_id": apc_invoice.id if apc_invoice is not None else None,
                    "invoice_status": apc_invoice.status if apc_invoice is not None else None,
                },
            )
        effective_override_reason = override_reason

    base_note = payload.note if payload is not None else None
    if effective_override_reason is not None:
        override_tag = f"APC quality gate override: {effective_override_reason}"
        history_note = f"{base_note} ({override_tag})" if base_note else override_tag
    else:
        history_note = base_note

    workflow_service.transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.PUBLISHED,
        actor=current_user,
        note=history_note,
    )

    pub_year = (manuscript.published_at or datetime.now(UTC)).year
    minted_doi = mint_doi(
        journal=journal,
        manuscript_id=manuscript.id,
        publication_year=pub_year,
    )
    existing_doi = db.scalar(
        select(Manuscript.id).where(
            Manuscript.doi == minted_doi,
            Manuscript.id != manuscript.id,
        )
    )
    if existing_doi is not None:
        raise ConflictError(
            f"DOI '{minted_doi}' is already assigned to another manuscript.",
            code="duplicate_doi",
            details={"doi": minted_doi, "manuscript_id": manuscript.id},
        )

    manuscript.doi = minted_doi
    db.add(manuscript)
    db.commit()

    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    notification_service.notify_manuscript_published(
        db,
        manuscript=refreshed,
        email_adapter=email_adapter,
    )
    return refreshed


# ---------------------------------------------------------------------------
# Open-Access Public Reader, Auto-Generated HTML & Search
# ---------------------------------------------------------------------------

_HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+[A-Z].{1,120}|(?:Abstract|Introduction|Background|Methods|Methodology|Results|Discussion|Conclusion|Conclusions|References|Acknowledgments|Acknowledgements))$",
    re.IGNORECASE,
)


def _get_active_journal_by_slug_or_404(db: Session, *, journal_slug: str) -> Journal:
    normalized = journal_slug.strip().lower()
    journal = db.scalar(
        select(Journal).where(
            Journal.slug == normalized,
            Journal.is_active.is_(True),
        )
    )
    if journal is None:
        raise NotFoundError(
            f"Active journal '{journal_slug}' was not found.",
            code="journal_not_found",
            details={"journal_slug": journal_slug},
        )
    return journal


def build_public_published_articles_query() -> Select[tuple[Manuscript]]:
    """Return the canonical base query for publicly visible published articles."""
    return (
        select(Manuscript)
        .join(Journal, Journal.id == Manuscript.journal_id)
        .outerjoin(Issue, Issue.id == Manuscript.issue_id)
        .where(
            Manuscript.status == ManuscriptStatus.PUBLISHED.value,
            Journal.is_active.is_(True),
            or_(
                Manuscript.issue_id.is_(None),
                Issue.status == IssueStatus.PUBLISHED.value,
            ),
        )
    )


def get_published_manuscript_or_404(db: Session, *, manuscript_id: int) -> Manuscript:
    """Return a publicly visible published manuscript (active journal, non-draft issue) or raise 404."""
    manuscript = db.scalar(
        build_public_published_articles_query()
        .options(
            selectinload(Manuscript.journal),
            selectinload(Manuscript.co_authors),
            selectinload(Manuscript.issue).selectinload(Issue.volume),
        )
        .where(Manuscript.id == manuscript_id)
    )
    if manuscript is None:
        raise NotFoundError(
            f"Published article {manuscript_id} was not found.",
            code="article_not_found",
            details={"manuscript_id": manuscript_id},
        )
    return manuscript


def _serialize_public_article_summary(
    manuscript: Manuscript,
    *,
    view_count: int = 0,
    download_count: int = 0,
) -> PublicArticleSummaryResponse:
    issue = manuscript.issue
    volume = issue.volume if issue is not None else None
    authors = [
        PublicArticleAuthorResponse(
            author_order=author.author_order,
            full_name=author.full_name,
            affiliation=author.affiliation,
            orcid=author.orcid,
            is_corresponding=author.is_corresponding,
        )
        for author in manuscript.co_authors
    ]
    return PublicArticleSummaryResponse(
        id=manuscript.id,
        journal_id=manuscript.journal_id,
        journal_slug=manuscript.journal.slug,
        journal_title=manuscript.journal.title,
        title=manuscript.title,
        abstract=manuscript.abstract,
        keywords=list(manuscript.keywords or []),
        subject_area=manuscript.subject_area,
        doi=manuscript.doi,
        published_at=manuscript.published_at,
        page_range=manuscript.page_range,
        issue_id=issue.id if issue is not None else None,
        issue_number=issue.number if issue is not None else None,
        volume_number=volume.number if volume is not None else None,
        volume_year=volume.year if volume is not None else None,
        authors=authors,
        html_url=f"/api/v1/public/articles/{manuscript.id}/html",
        pdf_url=f"/api/v1/public/articles/{manuscript.id}/pdf",
        view_count=view_count,
        download_count=download_count,
    )


def _serialize_public_article_detail(
    manuscript: Manuscript,
    *,
    view_count: int = 0,
    download_count: int = 0,
) -> PublicArticleDetailResponse:
    summary = _serialize_public_article_summary(
        manuscript,
        view_count=view_count,
        download_count=download_count,
    )
    issue = manuscript.issue
    volume = issue.volume if issue is not None else None
    return PublicArticleDetailResponse(
        **summary.model_dump(),
        journal_issn=manuscript.journal.issn,
        journal_publisher_name=manuscript.journal.publisher_name,
        issue_title=issue.title if issue is not None else None,
        volume_id=volume.id if volume is not None else None,
        volume_title=volume.title if volume is not None else None,
    )


def list_public_volumes_for_journal(
    db: Session,
    *,
    journal_slug: str,
) -> list[PublicVolumeResponse]:
    """Return volumes containing at least one published issue for an active journal."""
    journal = _get_active_journal_by_slug_or_404(db, journal_slug=journal_slug)
    volumes = list(
        db.scalars(
            select(Volume)
            .options(selectinload(Volume.issues))
            .where(Volume.journal_id == journal.id)
            .order_by(Volume.year.desc(), Volume.number.desc(), Volume.id.desc())
        ).all()
    )
    results: list[PublicVolumeResponse] = []
    for volume in volumes:
        published_issues = [
            PublicIssueSummaryResponse.model_validate(issue)
            for issue in volume.issues
            if issue.status == IssueStatus.PUBLISHED.value
        ]
        if not published_issues:
            continue
        results.append(
            PublicVolumeResponse(
                id=volume.id,
                journal_id=volume.journal_id,
                number=volume.number,
                year=volume.year,
                title=volume.title,
                issues=published_issues,
            )
        )
    return results


def get_public_issue_toc(
    db: Session,
    *,
    journal_slug: str,
    issue_id: int,
) -> PublicIssueDetailResponse:
    """Return a published issue and its table of contents (published articles only)."""
    journal = _get_active_journal_by_slug_or_404(db, journal_slug=journal_slug)
    issue = db.scalar(
        select(Issue)
        .join(Volume, Volume.id == Issue.volume_id)
        .options(selectinload(Issue.volume))
        .where(
            Issue.id == issue_id,
            Volume.journal_id == journal.id,
            Issue.status == IssueStatus.PUBLISHED.value,
        )
    )
    if issue is None:
        raise NotFoundError(
            f"Published issue {issue_id} was not found in journal '{journal_slug}'.",
            code="issue_not_found",
            details={"journal_slug": journal_slug, "issue_id": issue_id},
        )

    articles = list(
        db.scalars(
            select(Manuscript)
            .options(
                selectinload(Manuscript.journal),
                selectinload(Manuscript.co_authors),
                selectinload(Manuscript.issue).selectinload(Issue.volume),
            )
            .where(
                Manuscript.issue_id == issue.id,
                Manuscript.status == ManuscriptStatus.PUBLISHED.value,
            )
            .order_by(Manuscript.published_at.asc(), Manuscript.id.asc())
        ).all()
    )

    counts_map = analytics_service.get_article_metric_counts_map(
        db,
        manuscript_ids=[article.id for article in articles],
    )

    return PublicIssueDetailResponse(
        id=issue.id,
        volume_id=issue.volume_id,
        volume_number=issue.volume.number,
        volume_year=issue.volume.year,
        volume_title=issue.volume.title,
        journal_id=journal.id,
        journal_slug=journal.slug,
        journal_title=journal.title,
        number=issue.number,
        title=issue.title,
        status=IssueStatus(issue.status),
        published_at=issue.published_at,
        articles=[
            _serialize_public_article_summary(
                article,
                view_count=counts_map.get(article.id, (0, 0))[0],
                download_count=counts_map.get(article.id, (0, 0))[1],
            )
            for article in articles
        ],
    )


def search_public_articles_paginated(
    db: Session,
    *,
    q: str | None = None,
    journal_slug: str | None = None,
    year: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[PublicArticleSummaryResponse], int]:
    """Search published articles across active journals by title, abstract, keywords, or DOI."""
    query = build_public_published_articles_query()

    if journal_slug is not None and journal_slug.strip():
        query = query.where(Journal.slug == journal_slug.strip().lower())

    if year is not None:
        start_dt = datetime(year, 1, 1, tzinfo=UTC)
        end_dt = datetime(year + 1, 1, 1, tzinfo=UTC)
        query = query.where(
            Manuscript.published_at.is_not(None),
            Manuscript.published_at >= start_dt,
            Manuscript.published_at < end_dt,
        )

    if q is not None and q.strip():
        escaped = user_service.escape_like_pattern(q.strip().lower())
        pattern = f"%{escaped}%"
        query = query.where(
            or_(
                func.lower(Manuscript.title).like(pattern, escape="\\"),
                func.lower(Manuscript.abstract).like(pattern, escape="\\"),
                func.lower(func.coalesce(Manuscript.doi, "")).like(pattern, escape="\\"),
                func.lower(cast(Manuscript.keywords, Text)).like(pattern, escape="\\"),
            )
        )

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.scalars(
            query.options(
                selectinload(Manuscript.journal),
                selectinload(Manuscript.co_authors),
                selectinload(Manuscript.issue).selectinload(Issue.volume),
            )
            .order_by(Manuscript.published_at.desc(), Manuscript.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    counts_map = analytics_service.get_article_metric_counts_map(
        db,
        manuscript_ids=[m.id for m in rows],
    )
    return [
        _serialize_public_article_summary(
            m,
            view_count=counts_map.get(m.id, (0, 0))[0],
            download_count=counts_map.get(m.id, (0, 0))[1],
        )
        for m in rows
    ], int(total)


def get_public_article_detail(
    db: Session,
    *,
    manuscript_id: int,
) -> PublicArticleDetailResponse:
    """Return full public bibliographic metadata for a published article."""
    manuscript = get_published_manuscript_or_404(db, manuscript_id=manuscript_id)
    counts_map = analytics_service.get_article_metric_counts_map(
        db,
        manuscript_ids=[manuscript.id],
    )
    views, downloads = counts_map.get(manuscript.id, (0, 0))
    return _serialize_public_article_detail(
        manuscript,
        view_count=views,
        download_count=downloads,
    )


def _get_latest_version_or_404(db: Session, *, manuscript: Manuscript) -> ManuscriptVersion:
    version = db.scalar(
        select(ManuscriptVersion)
        .where(
            ManuscriptVersion.manuscript_id == manuscript.id,
            ManuscriptVersion.version_number == manuscript.current_version_number,
        )
    )
    if version is None:
        version = db.scalar(
            select(ManuscriptVersion)
            .where(ManuscriptVersion.manuscript_id == manuscript.id)
            .order_by(ManuscriptVersion.version_number.desc())
        )
    if version is None:
        raise NotFoundError(
            f"Published PDF version was not found for article {manuscript.id}.",
            code="manuscript_version_not_found",
            details={"manuscript_id": manuscript.id},
        )
    return version


def _format_extracted_text_as_html(extracted_text: str) -> str:
    """Convert extracted plain text into clean, escaped semantic HTML paragraphs and headings."""
    normalized = (extracted_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return "<p>Full text is available in the downloadable PDF.</p>"

    blocks = [block.strip() for block in re.split(r"\n{2,}", normalized) if block.strip()]
    if len(blocks) == 1:
        # Single-page PDFs often separate lines with single newlines; group into readable lines/headings
        lines = [line.strip() for line in blocks[0].split("\n") if line.strip()]
        html_parts: list[str] = []
        current_para: list[str] = []
        for line in lines:
            if _HEADING_RE.match(line):
                if current_para:
                    html_parts.append(f"<p>{html.escape(' '.join(current_para))}</p>")
                    current_para = []
                html_parts.append(f"<h3>{html.escape(line)}</h3>")
            else:
                current_para.append(line)
        if current_para:
            html_parts.append(f"<p>{html.escape(' '.join(current_para))}</p>")
        return "\n".join(html_parts)

    parts: list[str] = []
    for block in blocks:
        collapsed = " ".join(line.strip() for line in block.split("\n") if line.strip())
        if not collapsed:
            continue
        if _HEADING_RE.match(collapsed):
            parts.append(f"<h3>{html.escape(collapsed)}</h3>")
        else:
            parts.append(f"<p>{html.escape(collapsed)}</p>")
    return "\n".join(parts) or "<p>Full text is available in the downloadable PDF.</p>"


def render_public_article_html(db: Session, *, manuscript_id: int) -> str:
    """Auto-generate a clean, XSS-safe server-rendered HTML5 view for a published article."""
    manuscript = get_published_manuscript_or_404(db, manuscript_id=manuscript_id)
    version = _get_latest_version_or_404(db, manuscript=manuscript)

    escaped_title = html.escape(manuscript.title)
    escaped_journal = html.escape(manuscript.journal.title)
    escaped_abstract = html.escape(manuscript.abstract)
    escaped_doi = html.escape(manuscript.doi or "")

    issue_meta_parts: list[str] = [escaped_journal]
    if manuscript.journal.issn:
        issue_meta_parts.append(f"ISSN {html.escape(manuscript.journal.issn)}")
    if manuscript.issue is not None and manuscript.issue.volume is not None:
        vol = manuscript.issue.volume
        issue_meta_parts.append(f"Vol. {vol.number} ({vol.year}), Issue {manuscript.issue.number}")
    if manuscript.page_range:
        issue_meta_parts.append(f"pp. {html.escape(manuscript.page_range)}")
    if manuscript.published_at is not None:
        issue_meta_parts.append(f"Published {manuscript.published_at.strftime('%Y-%m-%d')}")

    author_items: list[str] = []
    for author in manuscript.co_authors:
        name_html = html.escape(author.full_name)
        if author.is_corresponding:
            name_html += "<sup>*</sup>"
        details: list[str] = []
        if author.affiliation:
            details.append(html.escape(author.affiliation))
        if author.orcid:
            orcid_esc = html.escape(author.orcid)
            details.append(
                f'<a href="https://orcid.org/{orcid_esc}" rel="noopener noreferrer">ORCID: {orcid_esc}</a>'
            )
        suffix = f" <span class=\"author-meta\">({' — '.join(details)})</span>" if details else ""
        author_items.append(f"<li>{name_html}{suffix}</li>")

    authors_html = (
        "<ul class=\"authors\">" + "".join(author_items) + "</ul>"
        if author_items
        else ""
    )

    keywords_html = ""
    if manuscript.keywords:
        badges = "".join(
            f"<span class=\"keyword\">{html.escape(kw)}</span>"
            for kw in manuscript.keywords
        )
        keywords_html = f'<section class="keywords"><h2>Keywords</h2><div>{badges}</div></section>'

    doi_html = (
        f'<p class="doi"><strong>DOI:</strong> <a href="https://doi.org/{escaped_doi}" rel="noopener noreferrer">{escaped_doi}</a></p>'
        if escaped_doi
        else ""
    )
    pdf_url = f"/api/v1/public/articles/{manuscript.id}/pdf"
    body_html = _format_extracted_text_as_html(version.extracted_text)

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{escaped_title} — {escaped_journal}</title>
  <style>
    body {{ font-family: Georgia, "Times New Roman", serif; line-height: 1.65; color: #1f2937; max-width: 820px; margin: 2rem auto; padding: 0 1.25rem; }}
    header {{ border-bottom: 1px solid #d1d5db; padding-bottom: 1.25rem; margin-bottom: 1.5rem; }}
    .meta {{ font-family: system-ui, -apple-system, sans-serif; font-size: 0.9rem; color: #4b5563; margin-bottom: 0.5rem; }}
    h1 {{ font-size: 1.9rem; line-height: 1.25; margin: 0.5rem 0 1rem; color: #111827; }}
    h2 {{ font-family: system-ui, -apple-system, sans-serif; font-size: 1.1rem; text-transform: uppercase; letter-spacing: 0.04em; color: #374151; margin-top: 1.75rem; }}
    h3 {{ font-size: 1.15rem; margin-top: 1.35rem; color: #111827; }}
    .authors {{ list-style: none; padding: 0; margin: 0.75rem 0; font-family: system-ui, -apple-system, sans-serif; font-size: 0.95rem; }}
    .authors li {{ margin-bottom: 0.35rem; }}
    .author-meta {{ color: #6b7280; font-size: 0.88rem; }}
    .doi {{ font-family: system-ui, -apple-system, sans-serif; font-size: 0.92rem; }}
    .actions {{ margin-top: 1rem; }}
    .pdf-link {{ display: inline-block; font-family: system-ui, -apple-system, sans-serif; background: #1d4ed8; color: #ffffff; text-decoration: none; padding: 0.5rem 1rem; border-radius: 0.375rem; font-size: 0.9rem; }}
    .abstract {{ background: #f9fafb; border-left: 3px solid #1d4ed8; padding: 1rem 1.25rem; margin: 1.5rem 0; }}
    .keyword {{ display: inline-block; font-family: system-ui, -apple-system, sans-serif; font-size: 0.82rem; background: #e5e7eb; color: #1f2937; padding: 0.2rem 0.6rem; border-radius: 9999px; margin: 0 0.4rem 0.4rem 0; }}
    article p {{ margin: 0.85rem 0; }}
  </style>
</head>
<body>
  <header>
    <div class="meta">{' &middot; '.join(issue_meta_parts)}</div>
    <h1>{escaped_title}</h1>
    {authors_html}
    {doi_html}
    <div class="actions">
      <a class="pdf-link" href="{pdf_url}">Download Published PDF</a>
    </div>
  </header>
  <main>
    <section class="abstract">
      <h2>Abstract</h2>
      <p>{escaped_abstract}</p>
    </section>
    {keywords_html}
    <article class="article-body">
      <h2>Article Text</h2>
      {body_html}
    </article>
  </main>
</body>
</html>
"""
    analytics_service.record_article_metric_event(
        db,
        manuscript=manuscript,
        event_type=ArticleMetricEventType.VIEW,
    )
    return html_content


def download_public_article_pdf(
    db: Session,
    *,
    manuscript_id: int,
    storage: StorageAdapter,
) -> tuple[bytes, str]:
    """Return the latest published PDF bytes and download filename for an open-access article."""
    manuscript = get_published_manuscript_or_404(db, manuscript_id=manuscript_id)
    version = _get_latest_version_or_404(db, manuscript=manuscript)
    try:
        pdf_bytes = storage.read_file(version.file_key)
    except FileNotFoundError as exc:
        raise NotFoundError(
            f"Published PDF file for article {manuscript.id} is missing.",
            code="manuscript_file_missing",
            details={"manuscript_id": manuscript.id, "version_number": version.version_number},
        ) from exc

    analytics_service.record_article_metric_event(
        db,
        manuscript=manuscript,
        event_type=ArticleMetricEventType.DOWNLOAD,
    )
    download_filename = f"{manuscript.journal.slug}_{manuscript.id}.pdf"
    return pdf_bytes, download_filename
