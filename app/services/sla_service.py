"""Idempotent SLA automation sweep engine and workflow-delay monitoring service."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.adapters.email import EmailAdapter
from app.core.errors import ForbiddenError
from app.models.editor_invitation import EditorInvitation, EditorInvitationStatus
from app.models.journal import JournalRole, JournalWorkflowConfig
from app.models.manuscript import Manuscript, ManuscriptAuthor, ManuscriptStatus
from app.models.review import Review, ReviewInvitation, ReviewInvitationStatus
from app.models.user import User
from app.schemas.sla import (
    SlaSweepSummaryResponse,
    WorkflowDelayItem,
    WorkflowDelaySeverity,
    WorkflowDelaysResponse,
    WorkflowDelayTargetType,
)
from app.services import (
    editor_invitation_service,
    journal_service,
    manuscript_service,
    notification_service,
    review_service,
)

_ACTIVE_SLA_STATUSES: tuple[str, ...] = (
    ManuscriptStatus.SUBMITTED.value,
    ManuscriptStatus.DESK_REVIEW.value,
    ManuscriptStatus.UNDER_REVIEW.value,
    ManuscriptStatus.REVISION_REQUESTED.value,
)

_NON_ASSIGNABLE_STATUSES: frozenset[str] = frozenset(
    {
        ManuscriptStatus.DRAFT.value,
        ManuscriptStatus.REJECTED.value,
        ManuscriptStatus.WITHDRAWN.value,
        ManuscriptStatus.PUBLISHED.value,
    }
)

_ACTIVE_REVIEW_INVITATION_STATUSES: tuple[str, ...] = (
    ReviewInvitationStatus.PENDING.value,
    ReviewInvitationStatus.ACCEPTED.value,
    ReviewInvitationStatus.COMPLETED.value,
)

_REMINDER_THRESHOLD_RATIO = 0.75


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _review_invitation_response_deadline(
    invitation: ReviewInvitation,
    config: JournalWorkflowConfig,
) -> datetime:
    """Return the response deadline for a pending ReviewInvitation (capped at due_at)."""
    created_at = _normalize_utc(invitation.created_at)
    due_at = _normalize_utc(invitation.due_at)
    response_cutoff = created_at + timedelta(days=config.reviewer_invitation_response_days)
    return min(response_cutoff, due_at)


def _completed_reviews_in_current_round(db: Session, manuscript: Manuscript) -> int:
    if manuscript.current_review_round < 1:
        return 0
    return int(
        db.scalar(
            select(func.count(Review.id)).where(
                Review.manuscript_id == manuscript.id,
                Review.review_round == manuscript.current_review_round,
            )
        )
        or 0
    )


def _manuscript_stage_sla_days(
    db: Session,
    manuscript: Manuscript,
    config: JournalWorkflowConfig,
) -> tuple[int, bool]:
    """Return (sla_days, quorum_reached) for an active non-terminal manuscript."""
    status = manuscript.status
    if status == ManuscriptStatus.SUBMITTED.value:
        return config.editor_invitation_sla_days, False
    if status == ManuscriptStatus.DESK_REVIEW.value:
        return config.desk_review_sla_days, False
    if status == ManuscriptStatus.UNDER_REVIEW.value:
        completed = _completed_reviews_in_current_round(db, manuscript)
        if completed >= config.min_reviewers:
            return config.decision_sla_days, True
        return config.review_sla_days, False
    if status == ManuscriptStatus.REVISION_REQUESTED.value:
        return config.revision_sla_days, False
    return config.desk_review_sla_days, False


def _active_review_invitations_count(
    db: Session,
    *,
    manuscript_id: int,
    review_round: int,
) -> int:
    return int(
        db.scalar(
            select(func.count(ReviewInvitation.id)).where(
                ReviewInvitation.manuscript_id == manuscript_id,
                ReviewInvitation.review_round == review_round,
                ReviewInvitation.status.in_(_ACTIVE_REVIEW_INVITATION_STATUSES),
            )
        )
        or 0
    )


def _get_config_cached(
    db: Session,
    cache: dict[int, JournalWorkflowConfig],
    journal_id: int,
) -> JournalWorkflowConfig:
    if journal_id not in cache:
        cache[journal_id] = journal_service.get_workflow_config(db, journal_id)
    return cache[journal_id]


def run_sla_sweep(
    db: Session,
    *,
    email_adapter: EmailAdapter | None = None,
    journal_id: int | None = None,
    now: datetime | None = None,
) -> SlaSweepSummaryResponse:
    """Execute one idempotent SLA automation pass globally or for a single journal.

    Performs four operational actions without auto-making any academic decision:
    1. Auto-expires overdue pending EditorInvitations and invites the next ranked
       COI-free Handling Editor (or escalates to Chief Editors if the pool is exhausted).
    2. Auto-expires overdue pending ReviewInvitations and invites replacement reviewers
       up to min_reviewers (or escalates to the Handling Editor if exhausted).
    3. Emits deduplicated approaching-deadline reminders (>= 75% SLA elapsed, not expired).
    4. Emits deduplicated escalation alerts for overdue active stages/reviews (> 100% SLA).
    """
    current_time = _normalize_utc(now) if now is not None else datetime.now(UTC)
    config_cache: dict[int, JournalWorkflowConfig] = {}

    reminders_sent = 0
    editor_invitations_expired = 0
    editor_reassignments_created = 0
    review_invitations_expired = 0
    reviewer_reassignments_created = 0
    escalations_sent = 0

    # ------------------------------------------------------------------
    # 1. Auto-expire & auto-reassign unanswered EditorInvitations
    # ------------------------------------------------------------------
    editor_inv_query = (
        select(EditorInvitation)
        .join(Manuscript, Manuscript.id == EditorInvitation.manuscript_id)
        .options(
            selectinload(EditorInvitation.manuscript).selectinload(Manuscript.co_authors),
            selectinload(EditorInvitation.editor),
        )
        .where(EditorInvitation.status == EditorInvitationStatus.PENDING.value)
        .order_by(EditorInvitation.id.asc())
    )
    if journal_id is not None:
        editor_inv_query = editor_inv_query.where(Manuscript.journal_id == journal_id)

    pending_editor_invitations = list(db.scalars(editor_inv_query).all())
    for inv in pending_editor_invitations:
        due_at = _normalize_utc(inv.due_at)
        if current_time <= due_at:
            continue

        inv.status = EditorInvitationStatus.EXPIRED.value
        inv.updated_at = current_time
        db.add(inv)
        db.commit()
        editor_invitations_expired += 1

        ms = inv.manuscript
        config = _get_config_cached(db, config_cache, ms.journal_id)
        if (
            config.auto_assign_editor
            and ms.assigned_editor_id is None
            and ms.status not in _NON_ASSIGNABLE_STATUSES
        ):
            refreshed_ms = manuscript_service.get_manuscript_or_404(db, ms.id)
            next_inv = editor_invitation_service.auto_invite_next_editor(
                db,
                manuscript=refreshed_ms,
                email_adapter=email_adapter,
            )
            if next_inv is not None:
                editor_reassignments_created += 1
            else:
                escalations_sent += 1

    # ------------------------------------------------------------------
    # 2. Auto-expire & auto-reassign unanswered ReviewInvitations
    # ------------------------------------------------------------------
    review_inv_query = (
        select(ReviewInvitation)
        .join(Manuscript, Manuscript.id == ReviewInvitation.manuscript_id)
        .options(
            selectinload(ReviewInvitation.manuscript).selectinload(Manuscript.co_authors),
            selectinload(ReviewInvitation.reviewer),
        )
        .where(ReviewInvitation.status == ReviewInvitationStatus.PENDING.value)
        .order_by(ReviewInvitation.id.asc())
    )
    if journal_id is not None:
        review_inv_query = review_inv_query.where(Manuscript.journal_id == journal_id)

    pending_review_invitations = list(db.scalars(review_inv_query).all())
    affected_review_manuscript_ids: list[int] = []
    seen_review_ms_ids: set[int] = set()

    for inv in pending_review_invitations:
        ms = inv.manuscript
        config = _get_config_cached(db, config_cache, ms.journal_id)
        response_deadline = _review_invitation_response_deadline(inv, config)
        if current_time <= response_deadline:
            continue

        inv.status = ReviewInvitationStatus.EXPIRED.value
        inv.updated_at = current_time
        db.add(inv)
        review_invitations_expired += 1

        if (
            config.auto_invite_reviewers
            and ms.status == ManuscriptStatus.UNDER_REVIEW.value
            and inv.review_round == ms.current_review_round
            and ms.id not in seen_review_ms_ids
        ):
            seen_review_ms_ids.add(ms.id)
            affected_review_manuscript_ids.append(ms.id)

    if review_invitations_expired > 0:
        db.commit()

    for ms_id in affected_review_manuscript_ids:
        refreshed_ms = manuscript_service.get_manuscript_or_404(db, ms_id)
        config = _get_config_cached(db, config_cache, refreshed_ms.journal_id)
        created_invs = review_service.auto_invite_reviewers_for_manuscript(
            db,
            manuscript=refreshed_ms,
            email_adapter=email_adapter,
        )
        reviewer_reassignments_created += len(created_invs)
        active_total = _active_review_invitations_count(
            db,
            manuscript_id=refreshed_ms.id,
            review_round=refreshed_ms.current_review_round,
        )
        if active_total < config.min_reviewers:
            escalations_sent += 1

    # ------------------------------------------------------------------
    # 3. Deduplicated Reminders (>= 75% SLA elapsed, not yet expired)
    # ------------------------------------------------------------------
    # 3a. Remaining pending EditorInvitations
    rem_editor_query = (
        select(EditorInvitation)
        .join(Manuscript, Manuscript.id == EditorInvitation.manuscript_id)
        .options(
            selectinload(EditorInvitation.manuscript),
            selectinload(EditorInvitation.editor),
        )
        .where(
            EditorInvitation.status == EditorInvitationStatus.PENDING.value,
            EditorInvitation.reminder_sent_at.is_(None),
            Manuscript.status.in_(_ACTIVE_SLA_STATUSES),
        )
        .order_by(EditorInvitation.id.asc())
    )
    if journal_id is not None:
        rem_editor_query = rem_editor_query.where(Manuscript.journal_id == journal_id)

    for inv in db.scalars(rem_editor_query).all():
        created_at = _normalize_utc(inv.created_at)
        due_at = _normalize_utc(inv.due_at)
        if current_time > due_at:
            continue
        window_seconds = max((due_at - created_at).total_seconds(), 1.0)
        elapsed_seconds = (current_time - created_at).total_seconds()
        if elapsed_seconds / window_seconds >= _REMINDER_THRESHOLD_RATIO:
            sent = notification_service.notify_editor_reminder(
                db,
                manuscript=inv.manuscript,
                recipients=[inv.editor],
                due_at=due_at,
                days_overdue=0.0,
                entity_type="editor_invitation",
                entity_id=inv.id,
                email_adapter=email_adapter,
            )
            inv.reminder_sent_at = current_time
            db.add(inv)
            db.commit()
            if sent:
                reminders_sent += 1

    # 3b. Active (pending or accepted) ReviewInvitations approaching deadline
    rem_review_query = (
        select(ReviewInvitation)
        .join(Manuscript, Manuscript.id == ReviewInvitation.manuscript_id)
        .options(
            selectinload(ReviewInvitation.manuscript),
            selectinload(ReviewInvitation.reviewer),
        )
        .where(
            ReviewInvitation.status.in_(
                (
                    ReviewInvitationStatus.PENDING.value,
                    ReviewInvitationStatus.ACCEPTED.value,
                )
            ),
            ReviewInvitation.reminder_sent_at.is_(None),
            Manuscript.status == ManuscriptStatus.UNDER_REVIEW.value,
        )
        .order_by(ReviewInvitation.id.asc())
    )
    if journal_id is not None:
        rem_review_query = rem_review_query.where(Manuscript.journal_id == journal_id)

    for inv in db.scalars(rem_review_query).all():
        ms = inv.manuscript
        config = _get_config_cached(db, config_cache, ms.journal_id)
        created_at = _normalize_utc(inv.created_at)
        deadline = (
            _review_invitation_response_deadline(inv, config)
            if inv.status == ReviewInvitationStatus.PENDING.value
            else _normalize_utc(inv.due_at)
        )
        if current_time > deadline:
            continue
        window_seconds = max((deadline - created_at).total_seconds(), 1.0)
        elapsed_seconds = (current_time - created_at).total_seconds()
        if elapsed_seconds / window_seconds >= _REMINDER_THRESHOLD_RATIO:
            sent = notification_service.notify_reviewer_reminder(
                db,
                invitation=inv,
                due_at=deadline,
                days_overdue=0.0,
                email_adapter=email_adapter,
            )
            inv.reminder_sent_at = current_time
            db.add(inv)
            db.commit()
            if sent:
                reminders_sent += 1

    # 3c. Active non-terminal Manuscripts approaching stage SLA
    active_ms_query = (
        select(Manuscript)
        .options(
            selectinload(Manuscript.co_authors),
            selectinload(Manuscript.assigned_editor),
            selectinload(Manuscript.submitter),
        )
        .where(Manuscript.status.in_(_ACTIVE_SLA_STATUSES))
        .order_by(Manuscript.id.asc())
    )
    if journal_id is not None:
        active_ms_query = active_ms_query.where(Manuscript.journal_id == journal_id)

    active_manuscripts = list(db.scalars(active_ms_query).all())
    for ms in active_manuscripts:
        config = _get_config_cached(db, config_cache, ms.journal_id)
        sla_days, _quorum_reached = _manuscript_stage_sla_days(db, ms, config)
        stage_entered = _normalize_utc(ms.stage_entered_at)
        stage_due_at = stage_entered + timedelta(days=sla_days)
        elapsed_days = (current_time - stage_entered).total_seconds() / 86400.0

        if (
            ms.last_reminder_sent_at is None
            and elapsed_days >= _REMINDER_THRESHOLD_RATIO * sla_days
            and current_time <= stage_due_at
        ):
            if ms.status == ManuscriptStatus.REVISION_REQUESTED.value:
                sent = notification_service.notify_author_revision_reminder(
                    db,
                    manuscript=ms,
                    due_at=stage_due_at,
                    days_overdue=0.0,
                    email_adapter=email_adapter,
                )
            else:
                recipients = notification_service.get_editorial_recipients(
                    db,
                    manuscript=ms,
                )
                sent = notification_service.notify_editor_reminder(
                    db,
                    manuscript=ms,
                    recipients=recipients,
                    due_at=stage_due_at,
                    days_overdue=0.0,
                    entity_type="manuscript",
                    entity_id=ms.id,
                    email_adapter=email_adapter,
                )
            ms.last_reminder_sent_at = current_time
            db.add(ms)
            db.commit()
            if sent:
                reminders_sent += 1

    # ------------------------------------------------------------------
    # 4. Overdue Stage Escalation (> 100% SLA elapsed; never auto-decides)
    # ------------------------------------------------------------------
    # 4a. Overdue accepted ReviewInvitations
    overdue_accepted_query = (
        select(ReviewInvitation)
        .join(Manuscript, Manuscript.id == ReviewInvitation.manuscript_id)
        .options(
            selectinload(ReviewInvitation.manuscript).selectinload(Manuscript.co_authors),
            selectinload(ReviewInvitation.reviewer),
        )
        .where(
            ReviewInvitation.status == ReviewInvitationStatus.ACCEPTED.value,
            Manuscript.status == ManuscriptStatus.UNDER_REVIEW.value,
        )
        .order_by(ReviewInvitation.id.asc())
    )
    if journal_id is not None:
        overdue_accepted_query = overdue_accepted_query.where(Manuscript.journal_id == journal_id)

    for inv in db.scalars(overdue_accepted_query).all():
        due_at = _normalize_utc(inv.due_at)
        if current_time <= due_at:
            continue
        if inv.reminder_sent_at is not None and _normalize_utc(inv.reminder_sent_at) >= due_at:
            continue

        days_overdue = round((current_time - due_at).total_seconds() / 86400.0, 2)
        notification_service.notify_reviewer_reminder(
            db,
            invitation=inv,
            due_at=due_at,
            days_overdue=days_overdue,
            email_adapter=email_adapter,
        )
        editorial_recipients = notification_service.get_editorial_recipients(
            db,
            manuscript=inv.manuscript,
        )
        notification_service.notify_manual_escalation(
            db,
            manuscript=inv.manuscript,
            recipients=editorial_recipients,
            title=(
                f"Overdue Peer Review Escalation for Manuscript #{inv.manuscript_id} "
                f"(Round {inv.review_round})"
            ),
            body=(
                f"An accepted peer review for manuscript #{inv.manuscript_id} "
                f"(\"{inv.manuscript.title}\", Round {inv.review_round}) is {days_overdue:.1f} day(s) "
                f"past its due date ({due_at.strftime('%Y-%m-%d')}). "
                f"Please follow up with the reviewer or invite an additional reviewer."
            ),
            email_adapter=email_adapter,
        )
        inv.reminder_sent_at = current_time
        db.add(inv)
        db.commit()
        escalations_sent += 1

    # 4b. Overdue active Manuscripts
    for ms in active_manuscripts:
        config = _get_config_cached(db, config_cache, ms.journal_id)
        sla_days, quorum_reached = _manuscript_stage_sla_days(db, ms, config)
        stage_entered = _normalize_utc(ms.stage_entered_at)
        stage_due_at = stage_entered + timedelta(days=sla_days)
        if current_time <= stage_due_at:
            continue
        if (
            ms.last_reminder_sent_at is not None
            and _normalize_utc(ms.last_reminder_sent_at) >= stage_due_at
        ):
            continue

        days_overdue = round((current_time - stage_due_at).total_seconds() / 86400.0, 2)
        if ms.status == ManuscriptStatus.REVISION_REQUESTED.value:
            notification_service.notify_author_revision_reminder(
                db,
                manuscript=ms,
                due_at=stage_due_at,
                days_overdue=days_overdue,
                email_adapter=email_adapter,
            )
            editorial_recipients = notification_service.get_editorial_recipients(
                db,
                manuscript=ms,
            )
            notification_service.notify_manual_escalation(
                db,
                manuscript=ms,
                recipients=editorial_recipients,
                title=f"Overdue Author Revision Escalation (#{ms.id})",
                body=(
                    f"Manuscript #{ms.id} (\"{ms.title}\") has been in 'revision_requested' "
                    f"for {days_overdue:.1f} day(s) past its {sla_days}-day revision SLA. "
                    f"No automated academic decision has been made; please follow up with the author."
                ),
                email_adapter=email_adapter,
            )
        else:
            stage_label = (
                "decision_pending"
                if (ms.status == ManuscriptStatus.UNDER_REVIEW.value and quorum_reached)
                else ms.status
            )
            chief_editors = notification_service.get_coi_filtered_chief_editors(
                db,
                manuscript=ms,
            )
            editorial_recipients = notification_service.get_editorial_recipients(
                db,
                manuscript=ms,
            )
            notification_service.notify_manual_escalation(
                db,
                manuscript=ms,
                recipients=[*chief_editors, *editorial_recipients],
                title=f"Overdue Editorial Stage Escalation: {stage_label} (#{ms.id})",
                body=(
                    f"Manuscript #{ms.id} (\"{ms.title}\") in stage '{stage_label}' is "
                    f"{days_overdue:.1f} day(s) past its {sla_days}-day SLA deadline "
                    f"({stage_due_at.strftime('%Y-%m-%d')}). "
                    f"No automated academic decision has been made; manual editorial action is required."
                ),
                email_adapter=email_adapter,
            )

        ms.last_reminder_sent_at = current_time
        db.add(ms)
        db.commit()
        escalations_sent += 1

    return SlaSweepSummaryResponse(
        journal_id=journal_id,
        ran_at=current_time,
        reminders_sent=reminders_sent,
        editor_invitations_expired=editor_invitations_expired,
        editor_reassignments_created=editor_reassignments_created,
        review_invitations_expired=review_invitations_expired,
        reviewer_reassignments_created=reviewer_reassignments_created,
        escalations_sent=escalations_sent,
    )


def run_sla_sweep_for_user(
    db: Session,
    *,
    current_user: User,
    email_adapter: EmailAdapter | None = None,
    journal_id: int | None = None,
) -> SlaSweepSummaryResponse:
    """Enforce RBAC and execute an on-demand SLA sweep (System Admin or journal Chief Editor)."""
    if current_user.is_system_admin:
        if journal_id is not None:
            journal_service.get_journal_or_404(db, journal_id)
        return run_sla_sweep(db, email_adapter=email_adapter, journal_id=journal_id)

    if journal_id is None:
        raise ForbiddenError(
            "Only System Administrators can trigger a global SLA sweep; Chief Editors must specify journal_id.",
            code="global_sweep_forbidden",
        )

    journal_service.get_journal_or_404(db, journal_id)
    if not journal_service.has_journal_role(
        db,
        user=current_user,
        journal_id=journal_id,
        allowed_roles=(JournalRole.CHIEF_EDITOR,),
    ):
        raise ForbiddenError(
            "Only a Chief Editor of this journal or a System Administrator can run an SLA sweep.",
            code="sla_sweep_forbidden",
            details={"journal_id": journal_id},
        )

    return run_sla_sweep(db, email_adapter=email_adapter, journal_id=journal_id)


def get_journal_workflow_delays(
    db: Session,
    *,
    journal_id: int,
    current_user: User,
    severity_filter: WorkflowDelaySeverity | None = None,
    now: datetime | None = None,
) -> WorkflowDelaysResponse:
    """Evaluate active manuscripts and open invitations in a journal against SLA thresholds.

    Chief Editors and System Admins see the entire journal; Handling Editors are scoped
    strictly to manuscripts assigned to them. Non-admin users never see manuscripts where
    they are the submitter or a listed co-author (Self-COI protection). On-track and
    terminal manuscripts are omitted.
    """
    current_time = _normalize_utc(now) if now is not None else datetime.now(UTC)
    journal_service.get_journal_or_404(db, journal_id)
    config = journal_service.get_workflow_config(db, journal_id)

    has_journal_wide_access = current_user.is_system_admin or journal_service.has_journal_role(
        db,
        user=current_user,
        journal_id=journal_id,
        allowed_roles=(JournalRole.CHIEF_EDITOR,),
    )

    # 1. Active non-terminal manuscripts
    ms_query = (
        select(Manuscript)
        .options(
            selectinload(Manuscript.assigned_editor),
            selectinload(Manuscript.submitter),
        )
        .where(
            Manuscript.journal_id == journal_id,
            Manuscript.status.in_(_ACTIVE_SLA_STATUSES),
        )
        .order_by(Manuscript.id.asc())
    )
    if not has_journal_wide_access:
        ms_query = ms_query.where(Manuscript.assigned_editor_id == current_user.id)
    if not current_user.is_system_admin:
        user_email_lower = current_user.email.strip().lower()
        co_author_conflict = select(ManuscriptAuthor.id).where(
            ManuscriptAuthor.manuscript_id == Manuscript.id,
            or_(
                ManuscriptAuthor.user_id == current_user.id,
                func.lower(ManuscriptAuthor.email) == user_email_lower,
            ),
        )
        ms_query = ms_query.where(
            Manuscript.submitter_id != current_user.id,
            ~exists(co_author_conflict),
        )

    manuscripts = list(db.scalars(ms_query).all())
    visible_manuscript_ids = {ms.id for ms in manuscripts}

    items: list[WorkflowDelayItem] = []

    for ms in manuscripts:
        sla_days, quorum_reached = _manuscript_stage_sla_days(db, ms, config)
        stage_entered = _normalize_utc(ms.stage_entered_at)
        days_elapsed = max(0.0, (current_time - stage_entered).total_seconds() / 86400.0)
        ratio = days_elapsed / max(sla_days, 1)

        if ratio > 1.0:
            severity = WorkflowDelaySeverity.OVERDUE
            days_overdue = days_elapsed - sla_days
        elif ratio >= _REMINDER_THRESHOLD_RATIO:
            severity = WorkflowDelaySeverity.WARNING
            days_overdue = 0.0
        else:
            continue

        if ms.status == ManuscriptStatus.REVISION_REQUESTED.value:
            assignee_name = ms.submitter.full_name if ms.submitter is not None else None
            suggested_actions = ["send_author_reminder"]
        elif ms.status == ManuscriptStatus.SUBMITTED.value:
            assignee_name = ms.assigned_editor_name
            suggested_actions = ["assign_editor", "send_reminder"]
        elif ms.status == ManuscriptStatus.DESK_REVIEW.value:
            assignee_name = ms.assigned_editor_name
            suggested_actions = ["send_reminder", "reassign_editor"]
        else:
            assignee_name = ms.assigned_editor_name
            suggested_actions = (
                ["send_reminder", "issue_decision"]
                if quorum_reached
                else ["send_reminder", "invite_additional_reviewer"]
            )

        items.append(
            WorkflowDelayItem(
                manuscript_id=ms.id,
                manuscript_title=ms.title,
                stage_or_status=ms.status,
                assignee_name=assignee_name,
                days_elapsed=round(days_elapsed, 2),
                sla_days=sla_days,
                days_overdue=round(days_overdue, 2),
                severity=severity,
                target_type=WorkflowDelayTargetType.MANUSCRIPT,
                target_id=ms.id,
                suggested_actions=suggested_actions,
            )
        )

    # 2. Active (pending) EditorInvitations
    if visible_manuscript_ids:
        editor_invs = list(
            db.scalars(
                select(EditorInvitation)
                .options(
                    selectinload(EditorInvitation.manuscript),
                    selectinload(EditorInvitation.editor),
                )
                .where(
                    EditorInvitation.manuscript_id.in_(visible_manuscript_ids),
                    EditorInvitation.status == EditorInvitationStatus.PENDING.value,
                )
                .order_by(EditorInvitation.id.asc())
            ).all()
        )
        for inv in editor_invs:
            created_at = _normalize_utc(inv.created_at)
            due_at = _normalize_utc(inv.due_at)
            window_days = max((due_at - created_at).total_seconds() / 86400.0, 1e-6)
            days_elapsed = max(0.0, (current_time - created_at).total_seconds() / 86400.0)
            sla_days = max(1, int(round(window_days)))

            if current_time > due_at:
                severity = WorkflowDelaySeverity.OVERDUE
                days_overdue = (current_time - due_at).total_seconds() / 86400.0
                suggested_actions = ["expire_and_reassign_editor", "send_reminder"]
            elif days_elapsed / window_days >= _REMINDER_THRESHOLD_RATIO:
                severity = WorkflowDelaySeverity.WARNING
                days_overdue = 0.0
                suggested_actions = ["send_reminder", "reassign_editor"]
            else:
                continue

            items.append(
                WorkflowDelayItem(
                    manuscript_id=inv.manuscript_id,
                    manuscript_title=inv.manuscript.title,
                    stage_or_status="editor_invitation_pending",
                    assignee_name=inv.editor.full_name if inv.editor is not None else None,
                    days_elapsed=round(days_elapsed, 2),
                    sla_days=sla_days,
                    days_overdue=round(days_overdue, 2),
                    severity=severity,
                    target_type=WorkflowDelayTargetType.EDITOR_INVITATION,
                    target_id=inv.id,
                    suggested_actions=suggested_actions,
                )
            )

        # 3. Active (pending or accepted) ReviewInvitations
        review_invs = list(
            db.scalars(
                select(ReviewInvitation)
                .options(
                    selectinload(ReviewInvitation.manuscript),
                    selectinload(ReviewInvitation.reviewer),
                )
                .where(
                    ReviewInvitation.manuscript_id.in_(visible_manuscript_ids),
                    ReviewInvitation.status.in_(
                        (
                            ReviewInvitationStatus.PENDING.value,
                            ReviewInvitationStatus.ACCEPTED.value,
                        )
                    ),
                )
                .order_by(ReviewInvitation.id.asc())
            ).all()
        )
        for inv in review_invs:
            created_at = _normalize_utc(inv.created_at)
            is_pending = inv.status == ReviewInvitationStatus.PENDING.value
            deadline = (
                _review_invitation_response_deadline(inv, config)
                if is_pending
                else _normalize_utc(inv.due_at)
            )
            window_days = max((deadline - created_at).total_seconds() / 86400.0, 1e-6)
            days_elapsed = max(0.0, (current_time - created_at).total_seconds() / 86400.0)
            sla_days = max(1, int(round(window_days)))

            if current_time > deadline:
                severity = WorkflowDelaySeverity.OVERDUE
                days_overdue = (current_time - deadline).total_seconds() / 86400.0
                suggested_actions = (
                    ["expire_and_reassign_reviewer", "send_reminder"]
                    if is_pending
                    else ["send_reminder", "reassign_reviewer"]
                )
            elif days_elapsed / window_days >= _REMINDER_THRESHOLD_RATIO:
                severity = WorkflowDelaySeverity.WARNING
                days_overdue = 0.0
                suggested_actions = ["send_reminder", "reassign_reviewer"]
            else:
                continue

            items.append(
                WorkflowDelayItem(
                    manuscript_id=inv.manuscript_id,
                    manuscript_title=inv.manuscript.title,
                    stage_or_status=(
                        "review_invitation_pending" if is_pending else "review_in_progress"
                    ),
                    assignee_name=inv.reviewer.full_name if inv.reviewer is not None else None,
                    days_elapsed=round(days_elapsed, 2),
                    sla_days=sla_days,
                    days_overdue=round(days_overdue, 2),
                    severity=severity,
                    target_type=WorkflowDelayTargetType.REVIEW_INVITATION,
                    target_id=inv.id,
                    suggested_actions=suggested_actions,
                )
            )

    items.sort(
        key=lambda item: (
            0 if item.severity == WorkflowDelaySeverity.OVERDUE else 1,
            -item.days_overdue,
            -item.days_elapsed,
            item.manuscript_id,
            item.target_id,
        )
    )

    total_warnings = sum(1 for item in items if item.severity == WorkflowDelaySeverity.WARNING)
    total_overdue = sum(1 for item in items if item.severity == WorkflowDelaySeverity.OVERDUE)

    if severity_filter is not None:
        items = [item for item in items if item.severity == severity_filter]

    return WorkflowDelaysResponse(
        journal_id=journal_id,
        total_warnings=total_warnings,
        total_overdue=total_overdue,
        items=items,
    )
