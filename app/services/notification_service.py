"""Business logic for in-app notifications, email dispatch, audit logs, and per-journal templates."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
import logging
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.adapters.email import DatabaseEmailAdapter, EmailAdapter, EmailDispatchResult
from app.core.errors import BadRequestError, ForbiddenError, NotFoundError
from app.models.decision import EditorialDecision
from app.models.editor_invitation import EditorInvitation, EditorInvitationStatus
from app.models.journal import Journal, JournalMembership, JournalRole
from app.models.manuscript import Manuscript
from app.models.notification import (
    EmailLog,
    EmailLogStatus,
    EmailProvider,
    JournalEmailTemplate,
    Notification,
    NotificationEventType,
)
from app.models.plagiarism import PlagiarismReport
from app.models.review import (
    Review,
    ReviewInvitation,
    ReviewInvitationStatus,
    ReviewRecommendation,
)
from app.models.user import User
from app.schemas.notification import (
    JournalEmailTemplateResponse,
    JournalEmailTemplateUpsertRequest,
)
from app.services import journal_service, manuscript_service, user_service
from app.services.email_templates import (
    DEFAULT_EMAIL_TEMPLATES,
    SUPPORTED_EVENT_TYPES,
    DefaultEmailTemplate,
    render_template,
)

logger = logging.getLogger(__name__)

_MAX_NOTIFICATION_TITLE_LEN = 255
_MAX_EMAIL_SUBJECT_LEN = 500


def _resolve_event_type(raw_event_type: str) -> NotificationEventType:
    """Validate an event type string against the canonical 17-event catalog."""
    try:
        return NotificationEventType(raw_event_type.strip())
    except ValueError as exc:
        raise BadRequestError(
            f"Unsupported email template event type '{raw_event_type}'.",
            code="invalid_email_template_event_type",
            details={
                "event_type": raw_event_type,
                "supported_event_types": [event.value for event in SUPPORTED_EVENT_TYPES],
            },
        ) from exc


def _to_template_response(
    *,
    journal_id: int,
    default_tpl: DefaultEmailTemplate,
    override: JournalEmailTemplate | None,
) -> JournalEmailTemplateResponse:
    """Build an effective JournalEmailTemplateResponse from a default definition and optional DB override."""
    if override is not None:
        return JournalEmailTemplateResponse(
            journal_id=journal_id,
            event_type=default_tpl.event_type.value,
            subject_template=override.subject_template,
            body_template=override.body_template,
            is_active=override.is_active,
            customized=True,
            available_placeholders=list(default_tpl.available_placeholders),
            updated_at=override.updated_at,
        )
    return JournalEmailTemplateResponse(
        journal_id=journal_id,
        event_type=default_tpl.event_type.value,
        subject_template=default_tpl.subject_template,
        body_template=default_tpl.body_template,
        is_active=True,
        customized=False,
        available_placeholders=list(default_tpl.available_placeholders),
        updated_at=None,
    )


def _dedupe_active_users(users: Iterable[User | None]) -> list[User]:
    """Return unique active users preserving insertion order."""
    seen: set[int] = set()
    result: list[User] = []
    for user in users:
        if user is None or not user.is_active or user.id in seen:
            continue
        seen.add(user.id)
        result.append(user)
    return result


def get_coi_filtered_chief_editors(db: Session, *, manuscript: Manuscript) -> list[User]:
    """Return active journal Chief Editors who are NOT authors or co-authors of the manuscript."""
    chief_editors = list(
        db.scalars(
            select(User)
            .join(JournalMembership, JournalMembership.user_id == User.id)
            .where(
                JournalMembership.journal_id == manuscript.journal_id,
                JournalMembership.role == JournalRole.CHIEF_EDITOR.value,
                User.is_active.is_(True),
            )
            .order_by(User.id.asc())
        ).all()
    )
    return _dedupe_active_users(
        user
        for user in chief_editors
        if not manuscript_service.is_manuscript_author_or_coauthor(
            manuscript=manuscript,
            user=user,
        )
    )


def get_editorial_recipients(db: Session, *, manuscript: Manuscript) -> list[User]:
    """Return assigned Handling Editor (if active, COI-free, and still holding an editorial role), else COI-filtered Chief Editors."""
    if manuscript.assigned_editor_id is not None:
        assigned = db.get(User, manuscript.assigned_editor_id)
        if (
            assigned is not None
            and assigned.is_active
            and manuscript_service.has_editorial_access(
                db,
                manuscript=manuscript,
                user=assigned,
            )
        ):
            return [assigned]
    return get_coi_filtered_chief_editors(db, manuscript=manuscript)


def _resolve_effective_template(
    db: Session,
    *,
    journal_id: int,
    event_type: NotificationEventType,
) -> tuple[str, str, bool]:
    """Return (subject_template, body_template, email_enabled) for a journal event.

    When a custom journal override exists with is_active=False, automated email dispatch
    is disabled while in-app notifications fall back to the built-in default template.
    """
    default_tpl = DEFAULT_EMAIL_TEMPLATES[event_type]
    override = db.scalar(
        select(JournalEmailTemplate).where(
            JournalEmailTemplate.journal_id == journal_id,
            JournalEmailTemplate.event_type == event_type.value,
        )
    )
    if override is None:
        return default_tpl.subject_template, default_tpl.body_template, True
    if not override.is_active:
        return default_tpl.subject_template, default_tpl.body_template, False
    return override.subject_template, override.body_template, True


def persist_email_audit_log(
    db: Session,
    *,
    recipient_email: str,
    subject: str,
    body: str,
    result: EmailDispatchResult | None,
) -> None:
    """Persist an EmailLog row in the service layer when requested by the dispatch result."""
    if result is None or not getattr(result, "persist_audit_log", False):
        return
    provider_value = "unknown"
    try:
        status_value = (
            result.status.value if isinstance(result.status, EmailLogStatus) else str(result.status)
        )
        provider_value = (
            result.provider.value if isinstance(result.provider, EmailProvider) else str(result.provider)
        )
        log_entry = EmailLog(
            recipient_email=recipient_email,
            subject=subject[:_MAX_EMAIL_SUBJECT_LEN],
            body=body,
            status=status_value,
            provider=provider_value,
            error_message=result.error_message,
        )
        db.add(log_entry)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception(
            "Failed to persist email audit log for recipient=%s provider=%s: %s",
            recipient_email,
            provider_value,
            exc,
        )


def dispatch_workflow_event(
    db: Session,
    *,
    journal_id: int,
    event_type: NotificationEventType,
    recipients: Iterable[User | None],
    context: Mapping[str, Any],
    entity_type: str | None = None,
    entity_id: int | None = None,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Persist in-app notifications and dispatch emails (plus DB audit logs) for a workflow event.

    Email delivery errors are caught and logged so workflow HTTP endpoints never fail.
    """
    target_users = _dedupe_active_users(recipients)
    if not target_users:
        return []

    subject_tpl, body_tpl, email_enabled = _resolve_effective_template(
        db,
        journal_id=journal_id,
        event_type=event_type,
    )
    rendered_subject = " ".join(render_template(subject_tpl, context).splitlines()).strip()
    rendered_body = render_template(body_tpl, context).strip()

    notification_title = rendered_subject[:_MAX_NOTIFICATION_TITLE_LEN]
    email_subject = rendered_subject[:_MAX_EMAIL_SUBJECT_LEN]

    created_notifications: list[Notification] = []
    for recipient in target_users:
        notification = Notification(
            user_id=recipient.id,
            event_type=event_type.value,
            title=notification_title,
            body=rendered_body,
            entity_type=entity_type,
            entity_id=entity_id,
            is_read=False,
        )
        db.add(notification)
        created_notifications.append(notification)

    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "Failed to persist in-app notifications for event=%s journal_id=%s",
            event_type.value,
            journal_id,
        )
        return []

    if not email_enabled:
        return created_notifications

    adapter = email_adapter if email_adapter is not None else DatabaseEmailAdapter()
    for recipient in target_users:
        try:
            result = adapter.send_email(
                recipient_email=recipient.email,
                subject=email_subject,
                body=rendered_body,
            )
        except Exception as exc:
            logger.warning(
                "EmailAdapter raised unexpectedly for event=%s recipient=%s (non-fatal): %s",
                event_type.value,
                recipient.email,
                exc,
            )
            continue

        persist_email_audit_log(
            db,
            recipient_email=recipient.email,
            subject=email_subject,
            body=rendered_body,
            result=result,
        )

    return created_notifications


def _base_manuscript_context(db: Session, manuscript: Manuscript) -> dict[str, Any]:
    """Build strictly double-anonymous-safe base template context for a manuscript."""
    journal = db.get(Journal, manuscript.journal_id)
    journal_title = journal.title if journal is not None else f"Journal #{manuscript.journal_id}"
    return {
        "journal_title": journal_title,
        "manuscript_id": manuscript.id,
        "manuscript_title": manuscript.title,
    }


def notify_manuscript_submitted(
    db: Session,
    *,
    manuscript: Manuscript,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 1: manuscript_submitted -> COI-filtered journal Chief Editors."""
    recipients = get_coi_filtered_chief_editors(db, manuscript=manuscript)
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.MANUSCRIPT_SUBMITTED,
        recipients=recipients,
        context=_base_manuscript_context(db, manuscript),
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_editor_assigned(
    db: Session,
    *,
    manuscript: Manuscript,
    assigned_editor: User,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 2: editor_assigned -> newly assigned Handling Editor."""
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.EDITOR_ASSIGNED,
        recipients=[assigned_editor],
        context=_base_manuscript_context(db, manuscript),
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_desk_rejected(
    db: Session,
    *,
    manuscript: Manuscript,
    rationale: str,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 3: desk_rejected -> submitting Author."""
    author = db.get(User, manuscript.submitter_id)
    context = _base_manuscript_context(db, manuscript)
    context["rationale"] = rationale.strip()
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.DESK_REJECTED,
        recipients=[author],
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_reviewer_invited(
    db: Session,
    *,
    invitation: ReviewInvitation,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 4: reviewer_invited -> invited Reviewer (strictly double-anonymous safe)."""
    manuscript = invitation.manuscript
    reviewer = invitation.reviewer or db.get(User, invitation.reviewer_id)
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = invitation.review_round
    context["due_at"] = invitation.due_at.strftime("%Y-%m-%d")
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.REVIEWER_INVITED,
        recipients=[reviewer],
        context=context,
        entity_type="review_invitation",
        entity_id=invitation.id,
        email_adapter=email_adapter,
    )


def notify_invitation_responded(
    db: Session,
    *,
    invitation: ReviewInvitation,
    response_status: ReviewInvitationStatus,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 5: invitation_responded -> assigned Handling Editor (fallback: COI-filtered Chief Editors)."""
    manuscript = invitation.manuscript
    recipients = get_editorial_recipients(db, manuscript=manuscript)
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = invitation.review_round
    context["response_status"] = response_status.value
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.INVITATION_RESPONDED,
        recipients=recipients,
        context=context,
        entity_type="review_invitation",
        entity_id=invitation.id,
        email_adapter=email_adapter,
    )


def notify_invitation_cancelled(
    db: Session,
    *,
    invitation: ReviewInvitation,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 6: invitation_cancelled -> cancelled Reviewer (strictly double-anonymous safe)."""
    manuscript = invitation.manuscript
    reviewer = invitation.reviewer or db.get(User, invitation.reviewer_id)
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = invitation.review_round
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.INVITATION_CANCELLED,
        recipients=[reviewer],
        context=context,
        entity_type="review_invitation",
        entity_id=invitation.id,
        email_adapter=email_adapter,
    )


def notify_review_submitted(
    db: Session,
    *,
    manuscript: Manuscript,
    review_round: int,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 7: review_submitted -> assigned Handling Editor (fallback: COI-filtered Chief Editors)."""
    recipients = get_editorial_recipients(db, manuscript=manuscript)
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = review_round
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.REVIEW_SUBMITTED,
        recipients=recipients,
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_decision_issued(
    db: Session,
    *,
    manuscript: Manuscript,
    decision: EditorialDecision,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 8: decision_issued -> submitting Author (strictly double-anonymous safe)."""
    author = db.get(User, manuscript.submitter_id)
    context = _base_manuscript_context(db, manuscript)
    context["decision"] = decision.decision
    context["review_round"] = decision.review_round
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.DECISION_ISSUED,
        recipients=[author],
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_revision_submitted(
    db: Session,
    *,
    manuscript: Manuscript,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 9: revision_submitted -> assigned Handling Editor (fallback: COI-filtered Chief Editors)."""
    recipients = get_editorial_recipients(db, manuscript=manuscript)
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = manuscript.current_review_round
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.REVISION_SUBMITTED,
        recipients=recipients,
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_manuscript_withdrawn(
    db: Session,
    *,
    manuscript: Manuscript,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 10: manuscript_withdrawn -> assigned Handling Editor (fallback: COI-filtered Chief Editors)."""
    recipients = get_editorial_recipients(db, manuscript=manuscript)
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.MANUSCRIPT_WITHDRAWN,
        recipients=recipients,
        context=_base_manuscript_context(db, manuscript),
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_editor_invited(
    db: Session,
    *,
    invitation: EditorInvitation,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 11: editor_invited -> invited Handling Editor."""
    manuscript = invitation.manuscript
    editor = invitation.editor or db.get(User, invitation.editor_id)
    context = _base_manuscript_context(db, manuscript)
    context["due_at"] = invitation.due_at.strftime("%Y-%m-%d")
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.EDITOR_INVITED,
        recipients=[editor],
        context=context,
        entity_type="editor_invitation",
        entity_id=invitation.id,
        email_adapter=email_adapter,
    )


def notify_plagiarism_flagged(
    db: Session,
    *,
    manuscript: Manuscript,
    report: PlagiarismReport,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 12: plagiarism_flagged -> COI-filtered Chief Editors + assigned/invited Handling Editor."""
    recipients: list[User | None] = list(
        get_coi_filtered_chief_editors(db, manuscript=manuscript)
    )
    if manuscript.assigned_editor_id is not None:
        assigned = db.get(User, manuscript.assigned_editor_id)
        if (
            assigned is not None
            and assigned.is_active
            and not manuscript_service.is_manuscript_author_or_coauthor(
                manuscript=manuscript,
                user=assigned,
            )
        ):
            recipients.append(assigned)

    pending_invited_editors = list(
        db.scalars(
            select(User)
            .join(EditorInvitation, EditorInvitation.editor_id == User.id)
            .where(
                EditorInvitation.manuscript_id == manuscript.id,
                EditorInvitation.status == EditorInvitationStatus.PENDING.value,
                User.is_active.is_(True),
            )
            .order_by(User.id.asc())
        ).all()
    )
    for invited_editor in pending_invited_editors:
        if not manuscript_service.is_manuscript_author_or_coauthor(
            manuscript=manuscript,
            user=invited_editor,
        ):
            recipients.append(invited_editor)

    context = _base_manuscript_context(db, manuscript)
    context["version_number"] = report.version_number
    context["similarity_score"] = f"{report.similarity_score:.1f}"
    context["plagiarism_status"] = report.status
    context["potential_double_submission"] = "yes" if report.potential_double_submission else "no"
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.PLAGIARISM_FLAGGED,
        recipients=recipients,
        context=context,
        entity_type="plagiarism_report",
        entity_id=report.id,
        email_adapter=email_adapter,
    )


def notify_reviews_quorum_reached(
    db: Session,
    *,
    manuscript: Manuscript,
    review_round: int,
    min_reviewers: int,
    reviews: Sequence[Review],
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 13: reviews_quorum_reached -> assigned Handling Editor (fallback: COI-filtered Chief Editors)."""
    if not reviews:
        return []
    recipients = get_editorial_recipients(db, manuscript=manuscript)
    count = len(reviews)
    avg_orig = sum(r.originality_score for r in reviews) / count
    avg_meth = sum(r.methodology_score for r in reviews) / count
    avg_clar = sum(r.clarity_score for r in reviews) / count
    avg_sign = sum(r.significance_score for r in reviews) / count

    rec_counts = {
        rec.value: sum(1 for r in reviews if r.recommendation == rec.value)
        for rec in ReviewRecommendation
    }
    recommendations_summary = ", ".join(
        f"{rec.value}={rec_counts[rec.value]}" for rec in ReviewRecommendation
    )

    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = review_round
    context["completed_reviews"] = count
    context["min_reviewers"] = min_reviewers
    context["avg_originality"] = f"{avg_orig:.2f}"
    context["avg_methodology"] = f"{avg_meth:.2f}"
    context["avg_clarity"] = f"{avg_clar:.2f}"
    context["avg_significance"] = f"{avg_sign:.2f}"
    context["recommendations_summary"] = recommendations_summary
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.REVIEWS_QUORUM_REACHED,
        recipients=recipients,
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_editor_reminder(
    db: Session,
    *,
    manuscript: Manuscript,
    recipients: Iterable[User | None],
    due_at: datetime,
    days_overdue: float = 0.0,
    entity_type: str = "manuscript",
    entity_id: int | None = None,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 14: editor_reminder -> invited/assigned editor or Chief Editors."""
    context = _base_manuscript_context(db, manuscript)
    context["due_at"] = due_at.strftime("%Y-%m-%d")
    context["days_overdue"] = f"{max(0.0, float(days_overdue)):.1f}"
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.EDITOR_REMINDER,
        recipients=recipients,
        context=context,
        entity_type=entity_type,
        entity_id=entity_id if entity_id is not None else manuscript.id,
        email_adapter=email_adapter,
    )


def notify_reviewer_reminder(
    db: Session,
    *,
    invitation: ReviewInvitation,
    due_at: datetime | None = None,
    days_overdue: float = 0.0,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 15: reviewer_reminder -> invited/accepted reviewer (strictly double-anonymous safe)."""
    manuscript = invitation.manuscript
    reviewer = invitation.reviewer or db.get(User, invitation.reviewer_id)
    effective_due = due_at or invitation.due_at
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = invitation.review_round
    context["due_at"] = effective_due.strftime("%Y-%m-%d")
    context["days_overdue"] = f"{max(0.0, float(days_overdue)):.1f}"
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.REVIEWER_REMINDER,
        recipients=[reviewer],
        context=context,
        entity_type="review_invitation",
        entity_id=invitation.id,
        email_adapter=email_adapter,
    )


def notify_author_revision_reminder(
    db: Session,
    *,
    manuscript: Manuscript,
    due_at: datetime,
    days_overdue: float = 0.0,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 16: author_revision_reminder -> submitting author (strictly double-anonymous safe)."""
    author = db.get(User, manuscript.submitter_id)
    context = _base_manuscript_context(db, manuscript)
    context["review_round"] = manuscript.current_review_round
    context["due_at"] = due_at.strftime("%Y-%m-%d")
    context["days_overdue"] = f"{max(0.0, float(days_overdue)):.1f}"
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.AUTHOR_REVISION_REMINDER,
        recipients=[author],
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_manuscript_published(
    db: Session,
    *,
    manuscript: Manuscript,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Event 17: manuscript_published -> submitting author with newly minted DOI."""
    author = db.get(User, manuscript.submitter_id)
    context = _base_manuscript_context(db, manuscript)
    context["doi"] = manuscript.doi or ""
    return dispatch_workflow_event(
        db,
        journal_id=manuscript.journal_id,
        event_type=NotificationEventType.MANUSCRIPT_PUBLISHED,
        recipients=[author],
        context=context,
        entity_type="manuscript",
        entity_id=manuscript.id,
        email_adapter=email_adapter,
    )


def notify_manual_escalation(
    db: Session,
    *,
    manuscript: Manuscript,
    recipients: Iterable[User | None],
    title: str,
    body: str,
    email_adapter: EmailAdapter | None = None,
) -> list[Notification]:
    """Persist an in-app manual-escalation notification and dispatch an alert email."""
    target_users = _dedupe_active_users(recipients)
    if not target_users:
        return []

    notification_title = title.strip()[:_MAX_NOTIFICATION_TITLE_LEN]
    email_subject = title.strip()[:_MAX_EMAIL_SUBJECT_LEN]
    rendered_body = body.strip()

    created: list[Notification] = []
    for recipient in target_users:
        notif = Notification(
            user_id=recipient.id,
            event_type=NotificationEventType.EDITOR_REMINDER.value,
            title=notification_title,
            body=rendered_body,
            entity_type="manuscript",
            entity_id=manuscript.id,
            is_read=False,
        )
        db.add(notif)
        created.append(notif)

    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "Failed to persist manual escalation notifications for manuscript_id=%s",
            manuscript.id,
        )
        return []

    adapter = email_adapter if email_adapter is not None else DatabaseEmailAdapter()
    for recipient in target_users:
        try:
            result = adapter.send_email(
                recipient_email=recipient.email,
                subject=email_subject,
                body=rendered_body,
            )
        except Exception as exc:
            logger.warning(
                "EmailAdapter raised during manual escalation for recipient=%s (non-fatal): %s",
                recipient.email,
                exc,
            )
            continue
        persist_email_audit_log(
            db,
            recipient_email=recipient.email,
            subject=email_subject,
            body=rendered_body,
            result=result,
        )

    return created


# ---------------------------------------------------------------------------
# Notification Inbox API Queries & Mutations
# ---------------------------------------------------------------------------


def list_user_notifications_paginated(
    db: Session,
    *,
    current_user: User,
    unread_only: bool,
    page: int,
    page_size: int,
) -> tuple[list[Notification], int, int]:
    """Return (items, total_matching, total_unread_count) newest-first for the current user."""
    base_query = select(Notification).where(Notification.user_id == current_user.id)
    unread_count = (
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == current_user.id,
                Notification.is_read.is_(False),
            )
        )
        or 0
    )

    filtered_query = (
        base_query.where(Notification.is_read.is_(False)) if unread_only else base_query
    )
    total = db.scalar(select(func.count()).select_from(filtered_query.subquery())) or 0

    items = list(
        db.scalars(
            filtered_query.order_by(
                Notification.created_at.desc(),
                Notification.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return items, int(total), int(unread_count)


def mark_notification_read(
    db: Session,
    *,
    notification_id: int,
    current_user: User,
) -> Notification:
    """Mark a single notification owned by the current user as read."""
    notification = db.get(Notification, notification_id)
    if notification is None:
        raise NotFoundError(
            f"Notification {notification_id} was not found.",
            code="notification_not_found",
            details={"notification_id": notification_id},
        )
    if notification.user_id != current_user.id:
        raise ForbiddenError(
            "You do not have permission to modify another user's notification.",
            code="notification_access_forbidden",
            details={"notification_id": notification_id},
        )

    if not notification.is_read:
        notification.is_read = True
        db.add(notification)
        db.commit()
        db.refresh(notification)

    return notification


def mark_all_notifications_read(db: Session, *, current_user: User) -> int:
    """Mark all unread notifications for the current user as read and return updated count."""
    result = db.execute(
        update(Notification)
        .where(
            Notification.user_id == current_user.id,
            Notification.is_read.is_(False),
        )
        .values(is_read=True)
    )
    db.commit()
    return int(result.rowcount or 0)


# ---------------------------------------------------------------------------
# Admin Email Audit Logs API
# ---------------------------------------------------------------------------


def list_email_logs_paginated(
    db: Session,
    *,
    page: int,
    page_size: int,
    status_filter: EmailLogStatus | None = None,
    recipient_email: str | None = None,
) -> tuple[list[EmailLog], int]:
    """Return paginated email delivery audit logs newest-first (System Admin only)."""
    query = select(EmailLog)
    if status_filter is not None:
        query = query.where(EmailLog.status == status_filter.value)
    if recipient_email is not None and recipient_email.strip():
        escaped = user_service.escape_like_pattern(recipient_email.strip().lower())
        pattern = f"%{escaped}%"
        query = query.where(
            func.lower(EmailLog.recipient_email).like(pattern, escape="\\")
        )

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = list(
        db.scalars(
            query.order_by(EmailLog.created_at.desc(), EmailLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return items, int(total)


# ---------------------------------------------------------------------------
# Per-Journal Email Templates API
# ---------------------------------------------------------------------------


def list_journal_email_templates(
    db: Session,
    *,
    journal_id: int,
) -> list[JournalEmailTemplateResponse]:
    """Return all 17 effective templates for a journal, merging DB overrides over built-in defaults."""
    journal_service.get_journal_or_404(db, journal_id)
    overrides = {
        row.event_type: row
        for row in db.scalars(
            select(JournalEmailTemplate).where(
                JournalEmailTemplate.journal_id == journal_id
            )
        ).all()
    }
    return [
        _to_template_response(
            journal_id=journal_id,
            default_tpl=DEFAULT_EMAIL_TEMPLATES[event_type],
            override=overrides.get(event_type.value),
        )
        for event_type in SUPPORTED_EVENT_TYPES
    ]


def upsert_journal_email_template(
    db: Session,
    *,
    journal_id: int,
    raw_event_type: str,
    payload: JournalEmailTemplateUpsertRequest,
) -> JournalEmailTemplateResponse:
    """Validate event_type against the 17-template catalog and upsert a per-journal override."""
    journal_service.get_journal_or_404(db, journal_id)
    event_type = _resolve_event_type(raw_event_type)
    default_tpl = DEFAULT_EMAIL_TEMPLATES[event_type]

    existing = db.scalar(
        select(JournalEmailTemplate).where(
            JournalEmailTemplate.journal_id == journal_id,
            JournalEmailTemplate.event_type == event_type.value,
        )
    )
    now = datetime.now(UTC)
    if existing is None:
        record = JournalEmailTemplate(
            journal_id=journal_id,
            event_type=event_type.value,
            subject_template=payload.subject_template,
            body_template=payload.body_template,
            is_active=payload.is_active,
            updated_at=now,
        )
        db.add(record)
    else:
        record = existing
        record.subject_template = payload.subject_template
        record.body_template = payload.body_template
        record.is_active = payload.is_active
        record.updated_at = now
        db.add(record)

    db.commit()
    db.refresh(record)

    return _to_template_response(
        journal_id=journal_id,
        default_tpl=default_tpl,
        override=record,
    )
