"""Centralized editorial workflow state machine, audit history, editor assignment, and desk review."""

from datetime import UTC, datetime

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.adapters.email import EmailAdapter
from app.adapters.plagiarism import PlagiarismProvider
from app.adapters.storage import StorageAdapter
from app.core.config import Settings
from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models.journal import JournalMembership, JournalRole, JournalWorkflowConfig
from app.models.manuscript import (
    Manuscript,
    ManuscriptAuthor,
    ManuscriptStatus,
    ManuscriptStatusHistory,
)
from app.models.technical_check import TechnicalCheckStatus
from app.models.user import User
from app.schemas.manuscript import ManuscriptStatusHistoryResponse
from app.services import (
    editor_invitation_service,
    journal_service,
    manuscript_service,
    notification_service,
    plagiarism_service,
    review_service,
    technical_check_service,
)

_TERMINAL_STATUSES: frozenset[ManuscriptStatus] = frozenset(
    {
        ManuscriptStatus.REJECTED,
        ManuscriptStatus.WITHDRAWN,
        ManuscriptStatus.PUBLISHED,
    }
)

_BASE_TRANSITIONS: dict[ManuscriptStatus, frozenset[ManuscriptStatus]] = {
    ManuscriptStatus.DRAFT: frozenset({ManuscriptStatus.SUBMITTED, ManuscriptStatus.WITHDRAWN}),
    ManuscriptStatus.SUBMITTED: frozenset(
        {ManuscriptStatus.DESK_REVIEW, ManuscriptStatus.WITHDRAWN}
    ),
    ManuscriptStatus.DESK_REVIEW: frozenset(
        {ManuscriptStatus.UNDER_REVIEW, ManuscriptStatus.REJECTED, ManuscriptStatus.WITHDRAWN}
    ),
    ManuscriptStatus.UNDER_REVIEW: frozenset(
        {
            ManuscriptStatus.REVISION_REQUESTED,
            ManuscriptStatus.ACCEPTED,
            ManuscriptStatus.REJECTED,
            ManuscriptStatus.WITHDRAWN,
        }
    ),
    ManuscriptStatus.REVISION_REQUESTED: frozenset(
        {ManuscriptStatus.UNDER_REVIEW, ManuscriptStatus.WITHDRAWN}
    ),
    ManuscriptStatus.ACCEPTED: frozenset(
        {ManuscriptStatus.PRODUCTION, ManuscriptStatus.WITHDRAWN}
    ),
    ManuscriptStatus.PRODUCTION: frozenset({ManuscriptStatus.PUBLISHED}),
    ManuscriptStatus.REJECTED: frozenset(),
    ManuscriptStatus.WITHDRAWN: frozenset(),
    ManuscriptStatus.PUBLISHED: frozenset(),
}


def get_allowed_transitions(
    from_status: ManuscriptStatus,
    *,
    require_desk_review: bool,
) -> frozenset[ManuscriptStatus]:
    """Return all valid target states for a manuscript given its journal workflow config."""
    allowed = _BASE_TRANSITIONS[from_status]
    if from_status == ManuscriptStatus.SUBMITTED and not require_desk_review:
        return allowed | frozenset({ManuscriptStatus.UNDER_REVIEW})
    return allowed


def transition_manuscript_status(
    db: Session,
    *,
    manuscript: Manuscript,
    to_status: ManuscriptStatus,
    actor: User,
    note: str | None = None,
    workflow_config: JournalWorkflowConfig | None = None,
) -> ManuscriptStatusHistory:
    """Validate and apply a status transition, appending an immutable audit history entry."""
    config = workflow_config or journal_service.get_workflow_config(db, manuscript.journal_id)
    current_status = ManuscriptStatus(manuscript.status)
    allowed = get_allowed_transitions(
        current_status,
        require_desk_review=config.require_desk_review,
    )

    if to_status not in allowed:
        if (
            current_status == ManuscriptStatus.SUBMITTED
            and to_status == ManuscriptStatus.UNDER_REVIEW
            and config.require_desk_review
        ):
            raise ConflictError(
                "Journal policy requires desk review before advancing a submitted manuscript to peer review.",
                code="invalid_status_transition",
                details={
                    "manuscript_id": manuscript.id,
                    "from_status": current_status.value,
                    "to_status": to_status.value,
                    "allowed_transitions": sorted(s.value for s in allowed),
                },
            )
        raise ConflictError(
            f"Cannot transition manuscript from '{current_status.value}' to '{to_status.value}'.",
            code="invalid_status_transition",
            details={
                "manuscript_id": manuscript.id,
                "from_status": current_status.value,
                "to_status": to_status.value,
                "allowed_transitions": sorted(s.value for s in allowed),
            },
        )

    now = datetime.now(UTC)
    manuscript.status = to_status.value
    manuscript.stage_entered_at = now
    manuscript.last_reminder_sent_at = None

    if to_status == ManuscriptStatus.SUBMITTED and manuscript.submitted_at is None:
        manuscript.submitted_at = now
    elif to_status == ManuscriptStatus.UNDER_REVIEW:
        if current_status == ManuscriptStatus.REVISION_REQUESTED:
            manuscript.current_review_round += 1
        elif manuscript.current_review_round == 0:
            manuscript.current_review_round = 1
    elif to_status in {
        ManuscriptStatus.ACCEPTED,
        ManuscriptStatus.REVISION_REQUESTED,
        ManuscriptStatus.REJECTED,
    }:
        manuscript.decided_at = now
    elif to_status == ManuscriptStatus.PUBLISHED:
        manuscript.published_at = now

    cleaned_note = note.strip() if note and note.strip() else None
    history_entry = ManuscriptStatusHistory(
        manuscript_id=manuscript.id,
        from_status=current_status.value,
        to_status=to_status.value,
        changed_by_id=actor.id,
        note=cleaned_note,
        created_at=now,
    )
    db.add(manuscript)
    db.add(history_entry)
    return history_entry


def _require_chief_editor(db: Session, *, manuscript: Manuscript, user: User) -> None:
    if manuscript_service.has_chief_editorial_access(db, manuscript=manuscript, user=user):
        return
    raise ForbiddenError(
        "Only a non-conflicted Chief Editor of this journal or a System Admin can perform this action.",
        code="chief_editor_required",
        details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
    )


def _require_assigned_or_chief_editor(db: Session, *, manuscript: Manuscript, user: User) -> None:
    if manuscript_service.has_editorial_access(db, manuscript=manuscript, user=user):
        return
    raise ForbiddenError(
        "Only the assigned Handling Editor, journal Chief Editor, or System Admin can perform this action.",
        code="editorial_permission_required",
        details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
    )


def submit_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    note: str | None = None,
    settings: Settings | None = None,
    email_adapter: EmailAdapter | None = None,
    storage: StorageAdapter | None = None,
    plagiarism_provider: PlagiarismProvider | None = None,
) -> Manuscript:
    """Formally submit a draft manuscript once at least one PDF version has been uploaded."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if manuscript.submitter_id != current_user.id:
        raise ForbiddenError(
            "Only the submitting author can submit this manuscript.",
            code="manuscript_submit_forbidden",
            details={"manuscript_id": manuscript_id},
        )

    if (
        settings is not None
        and settings.require_email_verification
        and not current_user.is_system_admin
        and not current_user.is_email_verified
    ):
        raise ForbiddenError(
            "Please verify your email address before submitting a manuscript.",
            code="email_not_verified",
            details={"manuscript_id": manuscript_id},
        )

    if manuscript.status != ManuscriptStatus.DRAFT.value:
        # Delegate to state machine so invalid transitions consistently raise 409 Conflict.
        transition_manuscript_status(
            db,
            manuscript=manuscript,
            to_status=ManuscriptStatus.SUBMITTED,
            actor=current_user,
            note=note,
        )

    if manuscript.current_version_number < 1:
        raise BadRequestError(
            "At least one manuscript PDF version (v1) must be uploaded before submitting.",
            code="manuscript_version_required",
            details={"manuscript_id": manuscript_id},
        )

    if not manuscript.abstract or not manuscript.abstract.strip():
        raise BadRequestError(
            "A non-empty abstract is required before submitting a manuscript.",
            code="abstract_required_for_submission",
            details={"manuscript_id": manuscript_id},
        )

    transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.SUBMITTED,
        actor=current_user,
        note=note,
    )
    technical_check_service.run_technical_check_for_manuscript(
        db,
        manuscript=manuscript,
        storage=storage,
        commit=False,
    )
    db.commit()
    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    notification_service.notify_manuscript_submitted(
        db,
        manuscript=refreshed,
        email_adapter=email_adapter,
    )

    config = journal_service.get_workflow_config(db, refreshed.journal_id)
    if config.auto_assign_editor:
        editor_invitation_service.auto_invite_next_editor(
            db,
            manuscript=refreshed,
            email_adapter=email_adapter,
        )
    if config.auto_run_plagiarism_on_submit:
        plagiarism_service.run_automated_plagiarism_check(
            db,
            manuscript=refreshed,
            version_number=refreshed.current_version_number,
            provider=plagiarism_provider,
            email_adapter=email_adapter,
        )
    return manuscript_service.get_manuscript_or_404(db, manuscript.id)


def withdraw_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    note: str | None = None,
    email_adapter: EmailAdapter | None = None,
) -> Manuscript:
    """Withdraw a non-published, non-rejected manuscript by its submitting author."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if manuscript.submitter_id != current_user.id:
        raise ForbiddenError(
            "Only the submitting author can withdraw this manuscript.",
            code="manuscript_withdraw_forbidden",
            details={"manuscript_id": manuscript_id},
        )

    previous_status = ManuscriptStatus(manuscript.status)
    transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.WITHDRAWN,
        actor=current_user,
        note=note,
    )
    review_service.cancel_open_invitations(
        db,
        manuscript_id=manuscript.id,
    )
    editor_invitation_service.cancel_pending_editor_invitations(
        db,
        manuscript_id=manuscript.id,
    )
    db.commit()
    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    if previous_status != ManuscriptStatus.DRAFT:
        notification_service.notify_manuscript_withdrawn(
            db,
            manuscript=refreshed,
            email_adapter=email_adapter,
        )
    return refreshed


def list_status_history_responses_for_user(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
) -> list[ManuscriptStatusHistoryResponse]:
    """Return anonymity-enforced status transition audit history for an authorized user."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if not manuscript_service.can_access_manuscript(db, manuscript=manuscript, user=current_user):
        raise ForbiddenError(
            "You do not have permission to view this manuscript's status history.",
            code="manuscript_access_forbidden",
            details={"manuscript_id": manuscript.id},
        )

    entries = list(
        db.scalars(
            select(ManuscriptStatusHistory)
            .options(selectinload(ManuscriptStatusHistory.changed_by))
            .where(ManuscriptStatusHistory.manuscript_id == manuscript.id)
            .order_by(ManuscriptStatusHistory.id.asc())
        ).all()
    )
    responses = [ManuscriptStatusHistoryResponse.model_validate(e) for e in entries]
    if manuscript_service.should_mask_author_identity(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        return [
            item.model_copy(
                update={"changed_by_id": None, "changed_by_name": None, "note": None}
            )
            for item in responses
        ]
    return responses


def list_journal_manuscripts_paginated(
    db: Session,
    *,
    journal_id: int,
    current_user: User,
    page: int,
    page_size: int,
    status_filter: ManuscriptStatus | None = None,
    assigned_editor_id: int | None = None,
    unassigned_only: bool = False,
) -> tuple[list[Manuscript], int]:
    """Return a journal's editorial manuscript queue (excluding private drafts).

    Handling Editors who are not Chief Editors/System Admins are automatically scoped
    to manuscripts where assigned_editor_id == current_user.id.
    """
    journal_service.get_journal_or_404(db, journal_id)

    if unassigned_only and assigned_editor_id is not None:
        raise BadRequestError(
            "Cannot combine 'unassigned_only=true' with 'assigned_editor_id'.",
            code="conflicting_queue_filters",
            details={
                "unassigned_only": True,
                "assigned_editor_id": assigned_editor_id,
            },
        )

    is_chief_or_admin = current_user.is_system_admin or journal_service.has_journal_role(
        db,
        user=current_user,
        journal_id=journal_id,
        allowed_roles=[JournalRole.CHIEF_EDITOR],
    )
    if unassigned_only and not is_chief_or_admin:
        return [], 0

    effective_assigned_editor_id = (
        assigned_editor_id if is_chief_or_admin else current_user.id
    )

    query = select(Manuscript).where(
        Manuscript.journal_id == journal_id,
        Manuscript.status != ManuscriptStatus.DRAFT.value,
    )
    if not current_user.is_system_admin:
        user_email_lower = current_user.email.strip().lower()
        co_author_conflict = select(ManuscriptAuthor.id).where(
            ManuscriptAuthor.manuscript_id == Manuscript.id,
            or_(
                ManuscriptAuthor.user_id == current_user.id,
                func.lower(ManuscriptAuthor.email) == user_email_lower,
            ),
        )
        query = query.where(
            Manuscript.submitter_id != current_user.id,
            ~exists(co_author_conflict),
        )
    if status_filter is not None:
        query = query.where(Manuscript.status == status_filter.value)
    if unassigned_only:
        query = query.where(Manuscript.assigned_editor_id.is_(None))
    elif effective_assigned_editor_id is not None:
        query = query.where(Manuscript.assigned_editor_id == effective_assigned_editor_id)

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = list(
        db.scalars(
            query.options(
                selectinload(Manuscript.co_authors),
                selectinload(Manuscript.assigned_editor),
            )
            .order_by(Manuscript.submitted_at.desc(), Manuscript.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return items, int(total)


def assign_handling_editor(
    db: Session,
    *,
    manuscript_id: int,
    editor_id: int,
    current_user: User,
    email_adapter: EmailAdapter | None = None,
) -> Manuscript:
    """Assign a user holding handling_editor or chief_editor role in the same journal."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_chief_editor(db, manuscript=manuscript, user=current_user)

    current_status = ManuscriptStatus(manuscript.status)
    if current_status == ManuscriptStatus.DRAFT or current_status in _TERMINAL_STATUSES:
        raise ConflictError(
            f"Cannot assign a Handling Editor while manuscript is in '{current_status.value}' status.",
            code="manuscript_not_assignable",
            details={"manuscript_id": manuscript.id, "status": current_status.value},
        )

    candidate = db.get(User, editor_id)
    if candidate is None:
        raise NotFoundError(
            f"User {editor_id} was not found.",
            code="user_not_found",
            details={"user_id": editor_id},
        )
    if not candidate.is_active:
        raise BadRequestError(
            f"User {editor_id} is deactivated and cannot be assigned as Handling Editor.",
            code="editor_inactive",
            details={"editor_id": editor_id},
        )

    editor_membership = db.scalar(
        select(JournalMembership.id).where(
            JournalMembership.journal_id == manuscript.journal_id,
            JournalMembership.user_id == editor_id,
            JournalMembership.role.in_(
                [JournalRole.HANDLING_EDITOR.value, JournalRole.CHIEF_EDITOR.value]
            ),
        )
    )
    if editor_membership is None:
        raise BadRequestError(
            f"User {editor_id} does not hold a handling_editor or chief_editor role in journal {manuscript.journal_id}.",
            code="invalid_handling_editor",
            details={"journal_id": manuscript.journal_id, "editor_id": editor_id},
        )

    if manuscript_service.is_manuscript_author_or_coauthor(
        manuscript=manuscript,
        user=candidate,
    ):
        raise ConflictError(
            "Cannot assign an author or co-author of this manuscript as its Handling Editor.",
            code="editor_conflict_of_interest",
            details={"manuscript_id": manuscript.id, "editor_id": candidate.id},
        )

    if review_service.has_active_or_completed_review_on_manuscript(
        db,
        manuscript_id=manuscript.id,
        user_id=candidate.id,
    ):
        raise ConflictError(
            "Cannot assign a user who already has a review invitation or submitted review on this manuscript as its Handling Editor.",
            code="editor_conflict_of_interest",
            details={"manuscript_id": manuscript.id, "editor_id": candidate.id},
        )

    manuscript.assigned_editor_id = candidate.id
    manuscript.assigned_editor = candidate
    editor_invitation_service.cancel_pending_editor_invitations(
        db,
        manuscript_id=manuscript.id,
    )
    db.add(manuscript)
    db.commit()
    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    notification_service.notify_editor_assigned(
        db,
        manuscript=refreshed,
        assigned_editor=candidate,
        email_adapter=email_adapter,
    )
    return refreshed


def start_desk_review(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    note: str | None = None,
) -> Manuscript:
    """Move a submitted manuscript into desk_review."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_assigned_or_chief_editor(db, manuscript=manuscript, user=current_user)

    transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.DESK_REVIEW,
        actor=current_user,
        note=note,
    )
    db.commit()
    return manuscript_service.get_manuscript_or_404(db, manuscript.id)


def desk_reject_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    rationale: str,
    email_adapter: EmailAdapter | None = None,
) -> Manuscript:
    """Desk-reject a manuscript currently in desk_review with a documented rationale."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_assigned_or_chief_editor(db, manuscript=manuscript, user=current_user)

    if manuscript.status != ManuscriptStatus.DESK_REVIEW.value:
        raise ConflictError(
            f"Desk rejection is only allowed from 'desk_review' status (current: '{manuscript.status}').",
            code="invalid_status_transition",
            details={
                "manuscript_id": manuscript.id,
                "from_status": manuscript.status,
                "to_status": ManuscriptStatus.REJECTED.value,
            },
        )

    transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.REJECTED,
        actor=current_user,
        note=rationale,
    )
    db.commit()
    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    notification_service.notify_desk_rejected(
        db,
        manuscript=refreshed,
        rationale=rationale,
        email_adapter=email_adapter,
    )
    return refreshed


def advance_to_under_review(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    note: str | None = None,
    override_reason: str | None = None,
    email_adapter: EmailAdapter | None = None,
) -> Manuscript:
    """Advance a manuscript into under_review (from desk_review, or submitted if desk review is disabled)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    _require_assigned_or_chief_editor(db, manuscript=manuscript, user=current_user)

    cleaned_override = override_reason.strip() if override_reason and override_reason.strip() else None
    is_chief_or_admin = manuscript_service.has_chief_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    )
    if cleaned_override is not None and not is_chief_or_admin:
        raise ForbiddenError(
            "Only a non-conflicted journal Chief Editor or System Admin can override technical check gates.",
            code="quality_gate_override_forbidden",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )

    config = journal_service.get_workflow_config(db, manuscript.journal_id)
    effective_note = note
    if config.require_technical_check_pass:
        latest_report = technical_check_service.get_latest_technical_check_report_for_version(
            db,
            manuscript_id=manuscript.id,
            version_number=manuscript.current_version_number,
        )
        if latest_report is None or latest_report.status != TechnicalCheckStatus.PASSED.value:
            if cleaned_override is None:
                raise ConflictError(
                    "Technical check has not passed for the current manuscript version.",
                    code="technical_check_failed",
                    details={
                        "manuscript_id": manuscript.id,
                        "version_number": manuscript.current_version_number,
                        "report_id": latest_report.id if latest_report is not None else None,
                        "status": latest_report.status if latest_report is not None else None,
                    },
                )
            override_note = f"Technical check gate overridden by Chief Editor: {cleaned_override}"
            effective_note = f"{note.strip()} | {override_note}" if note and note.strip() else override_note

    transition_manuscript_status(
        db,
        manuscript=manuscript,
        to_status=ManuscriptStatus.UNDER_REVIEW,
        actor=current_user,
        note=effective_note,
        workflow_config=config,
    )
    db.commit()
    refreshed = manuscript_service.get_manuscript_or_404(db, manuscript.id)
    if config.auto_invite_reviewers:
        review_service.auto_invite_reviewers_for_manuscript(
            db,
            manuscript=refreshed,
            email_adapter=email_adapter,
        )
    return refreshed
