"""Business logic for anonymous article metric events and Chief Editor journal analytics."""

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.analytics import ArticleMetricEvent, ArticleMetricEventType
from app.models.decision import EditorialDecision
from app.models.manuscript import Manuscript, ManuscriptStatus, ManuscriptStatusHistory
from app.schemas.analytics import JournalAnalyticsResponse, TopArticleMetricItem
from app.services import journal_service

_SUBMISSION_STATUSES: tuple[ManuscriptStatus, ...] = (
    ManuscriptStatus.SUBMITTED,
    ManuscriptStatus.DESK_REVIEW,
    ManuscriptStatus.UNDER_REVIEW,
    ManuscriptStatus.REVISION_REQUESTED,
    ManuscriptStatus.ACCEPTED,
    ManuscriptStatus.PRODUCTION,
    ManuscriptStatus.PUBLISHED,
    ManuscriptStatus.REJECTED,
    ManuscriptStatus.WITHDRAWN,
)

_ACCEPTED_OUTCOME_STATUSES: frozenset[str] = frozenset(
    {
        ManuscriptStatus.ACCEPTED.value,
        ManuscriptStatus.PRODUCTION.value,
        ManuscriptStatus.PUBLISHED.value,
    }
)

_DECISION_HISTORY_STATUSES: tuple[str, ...] = (
    ManuscriptStatus.ACCEPTED.value,
    ManuscriptStatus.REVISION_REQUESTED.value,
    ManuscriptStatus.REJECTED.value,
)


def _ensure_utc(value: datetime) -> datetime:
    """Normalize SQLite naive timestamps and timezone-aware timestamps to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def record_article_metric_event(
    db: Session,
    *,
    manuscript: Manuscript,
    event_type: ArticleMetricEventType,
) -> ArticleMetricEvent:
    """Persist an anonymous public HTML view or PDF download event for a published article."""
    event = ArticleMetricEvent(
        manuscript_id=manuscript.id,
        journal_id=manuscript.journal_id,
        event_type=event_type.value,
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


def get_article_metric_counts_map(
    db: Session,
    *,
    manuscript_ids: Sequence[int],
) -> dict[int, tuple[int, int]]:
    """Return a batch mapping of manuscript_id -> (view_count, download_count)."""
    unique_ids = list(dict.fromkeys(manuscript_ids))
    if not unique_ids:
        return {}

    counts: dict[int, list[int]] = {mid: [0, 0] for mid in unique_ids}
    rows = db.execute(
        select(
            ArticleMetricEvent.manuscript_id,
            ArticleMetricEvent.event_type,
            func.count(ArticleMetricEvent.id),
        )
        .where(ArticleMetricEvent.manuscript_id.in_(unique_ids))
        .group_by(ArticleMetricEvent.manuscript_id, ArticleMetricEvent.event_type)
    ).all()

    for manuscript_id, event_type, count_val in rows:
        bucket = counts.get(int(manuscript_id))
        if bucket is None:
            continue
        if event_type == ArticleMetricEventType.VIEW.value:
            bucket[0] = int(count_val)
        elif event_type == ArticleMetricEventType.DOWNLOAD.value:
            bucket[1] = int(count_val)

    return {mid: (pair[0], pair[1]) for mid, pair in counts.items()}


def get_journal_analytics(
    db: Session,
    *,
    journal_id: int,
    top_limit: int = 10,
) -> JournalAnalyticsResponse:
    """Compute submission funnel, acceptance/rejection rates, turnaround times, and top articles."""
    journal = journal_service.get_journal_or_404(db, journal_id)

    submissions = list(
        db.scalars(
            select(Manuscript).where(
                Manuscript.journal_id == journal.id,
                Manuscript.status != ManuscriptStatus.DRAFT.value,
            )
        ).all()
    )

    submissions_by_status: dict[str, int] = {status.value: 0 for status in _SUBMISSION_STATUSES}
    for manuscript in submissions:
        if manuscript.status in submissions_by_status:
            submissions_by_status[manuscript.status] += 1
        else:
            submissions_by_status[manuscript.status] = (
                submissions_by_status.get(manuscript.status, 0) + 1
            )

    total_submissions = len(submissions)
    accepted_count = sum(
        submissions_by_status.get(status_val, 0) for status_val in _ACCEPTED_OUTCOME_STATUSES
    )
    rejected_count = submissions_by_status.get(ManuscriptStatus.REJECTED.value, 0)
    decided_count = accepted_count + rejected_count

    if decided_count > 0:
        acceptance_rate = round(accepted_count / decided_count, 4)
        rejection_rate = round(rejected_count / decided_count, 4)
    else:
        acceptance_rate = 0.0
        rejection_rate = 0.0

    # Turnaround times (zero-division safe)
    submitted_manuscripts = [m for m in submissions if m.submitted_at is not None]
    submitted_ids = [m.id for m in submitted_manuscripts]

    first_decision_by_ed: dict[int, datetime] = {}
    first_decision_by_history: dict[int, datetime] = {}
    if submitted_ids:
        ed_rows = db.execute(
            select(
                EditorialDecision.manuscript_id,
                func.min(EditorialDecision.created_at),
            )
            .where(EditorialDecision.manuscript_id.in_(submitted_ids))
            .group_by(EditorialDecision.manuscript_id)
        ).all()
        first_decision_by_ed = {
            int(mid): dt for mid, dt in ed_rows if dt is not None
        }

        history_rows = db.execute(
            select(
                ManuscriptStatusHistory.manuscript_id,
                func.min(ManuscriptStatusHistory.created_at),
            )
            .where(
                ManuscriptStatusHistory.manuscript_id.in_(submitted_ids),
                ManuscriptStatusHistory.to_status.in_(_DECISION_HISTORY_STATUSES),
            )
            .group_by(ManuscriptStatusHistory.manuscript_id)
        ).all()
        first_decision_by_history = {
            int(mid): dt for mid, dt in history_rows if dt is not None
        }

    decision_deltas_days: list[float] = []
    publication_deltas_days: list[float] = []

    for manuscript in submitted_manuscripts:
        assert manuscript.submitted_at is not None
        submitted_utc = _ensure_utc(manuscript.submitted_at)

        decision_candidates: list[datetime] = []
        if manuscript.id in first_decision_by_ed:
            decision_candidates.append(_ensure_utc(first_decision_by_ed[manuscript.id]))
        if manuscript.id in first_decision_by_history:
            decision_candidates.append(_ensure_utc(first_decision_by_history[manuscript.id]))
        if not decision_candidates and manuscript.decided_at is not None:
            decision_candidates.append(_ensure_utc(manuscript.decided_at))

        if decision_candidates:
            first_decision_utc = min(decision_candidates)
            delta_days = max(0.0, (first_decision_utc - submitted_utc).total_seconds() / 86400.0)
            decision_deltas_days.append(delta_days)

        if (
            manuscript.status == ManuscriptStatus.PUBLISHED.value
            and manuscript.published_at is not None
        ):
            published_utc = _ensure_utc(manuscript.published_at)
            pub_delta_days = max(0.0, (published_utc - submitted_utc).total_seconds() / 86400.0)
            publication_deltas_days.append(pub_delta_days)

    avg_days_to_first_decision = (
        round(sum(decision_deltas_days) / len(decision_deltas_days), 2)
        if decision_deltas_days
        else None
    )
    avg_days_to_publication = (
        round(sum(publication_deltas_days) / len(publication_deltas_days), 2)
        if publication_deltas_days
        else None
    )

    # Published article engagement metrics
    published_manuscripts = [
        m for m in submissions if m.status == ManuscriptStatus.PUBLISHED.value
    ]
    published_ids = [m.id for m in published_manuscripts]
    metric_counts = get_article_metric_counts_map(db, manuscript_ids=published_ids)

    total_views = 0
    total_downloads = 0
    ranked_items: list[TopArticleMetricItem] = []

    for manuscript in published_manuscripts:
        views, downloads = metric_counts.get(manuscript.id, (0, 0))
        total_views += views
        total_downloads += downloads
        ranked_items.append(
            TopArticleMetricItem(
                manuscript_id=manuscript.id,
                title=manuscript.title,
                doi=manuscript.doi,
                published_at=manuscript.published_at,
                view_count=views,
                download_count=downloads,
                total_engagement=views + downloads,
            )
        )

    ranked_items.sort(
        key=lambda item: (
            -item.total_engagement,
            -item.download_count,
            -item.view_count,
            item.manuscript_id,
        )
    )

    return JournalAnalyticsResponse(
        journal_id=journal.id,
        journal_slug=journal.slug,
        journal_title=journal.title,
        total_submissions=total_submissions,
        submissions_by_status=submissions_by_status,
        decided_count=decided_count,
        accepted_count=accepted_count,
        rejected_count=rejected_count,
        acceptance_rate=acceptance_rate,
        rejection_rate=rejection_rate,
        avg_days_to_first_decision=avg_days_to_first_decision,
        avg_days_to_publication=avg_days_to_publication,
        total_views=total_views,
        total_downloads=total_downloads,
        top_articles=ranked_items[:top_limit],
    )
