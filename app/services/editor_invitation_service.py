"""Business logic for Handling Editor invitations, automated assignment, and decline fallback."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.adapters.email import EmailAdapter
from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models.editor_invitation import EditorInvitation, EditorInvitationStatus
from app.models.journal import Journal, JournalMembership, JournalRole
from app.models.manuscript import Manuscript, ManuscriptStatus
from app.models.plagiarism import PlagiarismStatus
from app.models.technical_check import TechnicalCheckStatus
from app.models.user import User
from app.schemas.editor_invitation import (
    EditorInvitationCreateRequest,
    EditorInvitationRespondRequest,
    EditorInvitationResponse,
)
from app.services import (
    journal_service,
    manuscript_service,
    matching_service,
    notification_service,
    plagiarism_service,
    review_service,
    technical_check_service,
)

_NON_ASSIGNABLE_STATUSES: frozenset[str] = frozenset(
    {
        ManuscriptStatus.DRAFT.value,
        ManuscriptStatus.REJECTED.value,
        ManuscriptStatus.WITHDRAWN.value,
        ManuscriptStatus.PUBLISHED.value,
    }
)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _get_invitation_or_404(db: Session, invitation_id: int) -> EditorInvitation:
    invitation = db.scalar(
        select(EditorInvitation)
        .options(
            selectinload(EditorInvitation.manuscript).selectinload(Manuscript.co_authors),
            selectinload(EditorInvitation.manuscript).selectinload(Manuscript.journal),
            selectinload(EditorInvitation.editor),
        )
        .where(EditorInvitation.id == invitation_id)
    )
    if invitation is None:
        raise NotFoundError(
            f"Editor invitation {invitation_id} was not found.",
            code="editor_invitation_not_found",
            details={"invitation_id": invitation_id},
        )
    return invitation


def _to_response(db: Session, invitation: EditorInvitation) -> EditorInvitationResponse:
    """Serialize an EditorInvitation with flat read-only manuscript preview fields."""
    manuscript = invitation.manuscript
    journal = manuscript.journal or db.get(Journal, manuscript.journal_id)
    journal_title = journal.title if journal is not None else f"Journal #{manuscript.journal_id}"

    tech_report = (
        technical_check_service.get_latest_technical_check_report_for_version(
            db,
            manuscript_id=manuscript.id,
            version_number=manuscript.current_version_number,
        )
        if manuscript.current_version_number > 0
        else None
    )
    plag_report = (
        plagiarism_service.get_latest_plagiarism_report_for_version(
            db,
            manuscript_id=manuscript.id,
            version_number=manuscript.current_version_number,
        )
        if manuscript.current_version_number > 0
        else None
    )

    return EditorInvitationResponse(
        id=invitation.id,
        manuscript_id=invitation.manuscript_id,
        journal_id=manuscript.journal_id,
        journal_title=journal_title,
        manuscript_title=manuscript.title,
        abstract=manuscript.abstract,
        keywords=list(manuscript.keywords or []),
        manuscript_status=ManuscriptStatus(manuscript.status),
        technical_check_status=(
            TechnicalCheckStatus(tech_report.status) if tech_report is not None else None
        ),
        plagiarism_status=(
            PlagiarismStatus(plag_report.status) if plag_report is not None else None
        ),
        editor_id=invitation.editor_id,
        editor_name=invitation.editor.full_name if invitation.editor else None,
        editor_email=invitation.editor.email if invitation.editor else None,
        status=EditorInvitationStatus(invitation.status),
        invited_by_id=invitation.invited_by_id,
        is_automated=invitation.is_automated,
        due_at=invitation.due_at,
        responded_at=invitation.responded_at,
        decline_reason=invitation.decline_reason,
        created_at=invitation.created_at,
        updated_at=invitation.updated_at,
    )


def cancel_pending_editor_invitations(
    db: Session,
    *,
    manuscript_id: int,
    exclude_invitation_id: int | None = None,
) -> int:
    """Cancel all pending EditorInvitations for a manuscript in the current transaction."""
    stmt = (
        update(EditorInvitation)
        .where(
            EditorInvitation.manuscript_id == manuscript_id,
            EditorInvitation.status == EditorInvitationStatus.PENDING.value,
        )
        .values(
            status=EditorInvitationStatus.CANCELLED.value,
            updated_at=datetime.now(UTC),
        )
    )
    if exclude_invitation_id is not None:
        stmt = stmt.where(EditorInvitation.id != exclude_invitation_id)
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def list_my_editor_invitations_paginated(
    db: Session,
    *,
    current_user: User,
    page: int,
    page_size: int,
    status_filter: EditorInvitationStatus | None = None,
) -> tuple[list[EditorInvitationResponse], int]:
    """Return paginated Handling Editor invitations addressed to the authenticated user."""
    query = select(EditorInvitation).where(EditorInvitation.editor_id == current_user.id)
    if status_filter is not None:
        query = query.where(EditorInvitation.status == status_filter.value)

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    invitations = list(
        db.scalars(
            query.options(
                selectinload(EditorInvitation.manuscript).selectinload(Manuscript.journal),
                selectinload(EditorInvitation.editor),
            )
            .order_by(EditorInvitation.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return [_to_response(db, inv) for inv in invitations], int(total)


def list_manuscript_editor_invitations(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
) -> list[EditorInvitationResponse]:
    """Return chronological editor invitation history for a manuscript (Chief Editor or Admin)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted Chief Editor of this journal or a System Admin can view editor invitations.",
            code="chief_editor_required",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )

    invitations = list(
        db.scalars(
            select(EditorInvitation)
            .options(
                selectinload(EditorInvitation.manuscript).selectinload(Manuscript.journal),
                selectinload(EditorInvitation.editor),
            )
            .where(EditorInvitation.manuscript_id == manuscript.id)
            .order_by(EditorInvitation.id.asc())
        ).all()
    )
    return [_to_response(db, inv) for inv in invitations]


def invite_handling_editor(
    db: Session,
    *,
    manuscript_id: int,
    payload: EditorInvitationCreateRequest,
    current_user: User,
    email_adapter: EmailAdapter | None = None,
) -> EditorInvitationResponse:
    """Manually invite an eligible Handling Editor to a manuscript (Chief Editor or Admin)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted Chief Editor of this journal or a System Admin can invite a Handling Editor.",
            code="chief_editor_required",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )

    if manuscript.status in _NON_ASSIGNABLE_STATUSES:
        raise ConflictError(
            f"Cannot invite a Handling Editor while manuscript is in '{manuscript.status}' status.",
            code="manuscript_not_assignable",
            details={"manuscript_id": manuscript.id, "status": manuscript.status},
        )

    candidate = db.get(User, payload.editor_id)
    if candidate is None:
        raise NotFoundError(
            f"User {payload.editor_id} was not found.",
            code="user_not_found",
            details={"user_id": payload.editor_id},
        )
    if not candidate.is_active:
        raise BadRequestError(
            f"User {payload.editor_id} is deactivated and cannot be invited as Handling Editor.",
            code="editor_inactive",
            details={"editor_id": payload.editor_id},
        )

    editor_membership = db.scalar(
        select(JournalMembership.id).where(
            JournalMembership.journal_id == manuscript.journal_id,
            JournalMembership.user_id == candidate.id,
            JournalMembership.role.in_(
                [JournalRole.HANDLING_EDITOR.value, JournalRole.CHIEF_EDITOR.value]
            ),
        )
    )
    if editor_membership is None:
        raise BadRequestError(
            f"User {candidate.id} does not hold a handling_editor or chief_editor role in journal {manuscript.journal_id}.",
            code="invalid_handling_editor",
            details={"journal_id": manuscript.journal_id, "editor_id": candidate.id},
        )

    coi_map = matching_service.evaluate_coi_for_candidates(
        db,
        manuscript=manuscript,
        candidates=[candidate],
    )
    coi_flags = coi_map.get(candidate.id, [])
    if coi_flags or manuscript_service.is_manuscript_author_or_coauthor(
        manuscript=manuscript,
        user=candidate,
    ):
        raise ConflictError(
            "Cannot invite a conflicted user as Handling Editor for this manuscript.",
            code="editor_conflict_of_interest",
            details={
                "manuscript_id": manuscript.id,
                "editor_id": candidate.id,
                "coi_flags": [flag.value for flag in coi_flags],
            },
        )

    if review_service.has_active_or_completed_review_on_manuscript(
        db,
        manuscript_id=manuscript.id,
        user_id=candidate.id,
    ):
        raise ConflictError(
            "Cannot invite a user who already has a review invitation or submitted review on this manuscript as its Handling Editor.",
            code="editor_conflict_of_interest",
            details={"manuscript_id": manuscript.id, "editor_id": candidate.id},
        )

    existing_pending = db.scalar(
        select(EditorInvitation.id).where(
            EditorInvitation.manuscript_id == manuscript.id,
            EditorInvitation.editor_id == candidate.id,
            EditorInvitation.status == EditorInvitationStatus.PENDING.value,
        )
    )
    if existing_pending is not None:
        raise ConflictError(
            f"Editor {candidate.id} already has a pending invitation for manuscript {manuscript.id}.",
            code="duplicate_editor_invitation",
            details={"manuscript_id": manuscript.id, "editor_id": candidate.id},
        )

    now = datetime.now(UTC)
    if payload.due_at is None:
        config = journal_service.get_workflow_config(db, manuscript.journal_id)
        due_at = now + timedelta(days=config.editor_invitation_sla_days)
    else:
        due_at = _normalize_utc(payload.due_at)
        if due_at <= now:
            raise BadRequestError(
                "Editor invitation due_at must be in the future.",
                code="invalid_due_date",
                details={"due_at": due_at.isoformat()},
            )

    invitation = EditorInvitation(
        manuscript_id=manuscript.id,
        editor_id=candidate.id,
        status=EditorInvitationStatus.PENDING.value,
        invited_by_id=current_user.id,
        is_automated=False,
        due_at=due_at,
    )
    db.add(invitation)
    db.commit()

    loaded = _get_invitation_or_404(db, invitation.id)
    notification_service.notify_editor_invited(
        db,
        invitation=loaded,
        email_adapter=email_adapter,
    )
    return _to_response(db, loaded)


def auto_invite_next_editor(
    db: Session,
    *,
    manuscript: Manuscript,
    email_adapter: EmailAdapter | None = None,
) -> EditorInvitation | None:
    """Automatically invite the #1 eligible COI-free Handling Editor, or escalate to Chief Editors."""
    if manuscript.status in _NON_ASSIGNABLE_STATUSES:
        return None
    if manuscript.assigned_editor_id is not None:
        return None

    previously_invited_ids = set(
        db.scalars(
            select(EditorInvitation.editor_id).where(
                EditorInvitation.manuscript_id == manuscript.id
            )
        ).all()
    )

    ranked_candidates = matching_service.rank_editor_candidates(
        db,
        manuscript=manuscript,
        include_conflicted=False,
    )
    selected = next(
        (cand for cand in ranked_candidates if cand.user_id not in previously_invited_ids),
        None,
    )

    if selected is None:
        chief_editors = notification_service.get_coi_filtered_chief_editors(
            db,
            manuscript=manuscript,
        )
        notification_service.notify_manual_escalation(
            db,
            manuscript=manuscript,
            recipients=chief_editors,
            title=f"Manual Editor Assignment Required for Manuscript #{manuscript.id}",
            body=(
                f"No eligible, COI-free Handling Editor candidates remain for manuscript "
                f"#{manuscript.id} (\"{manuscript.title}\"). Please assign a Handling Editor manually."
            ),
            email_adapter=email_adapter,
        )
        return None

    config = journal_service.get_workflow_config(db, manuscript.journal_id)
    now = datetime.now(UTC)
    invitation = EditorInvitation(
        manuscript_id=manuscript.id,
        editor_id=selected.user_id,
        status=EditorInvitationStatus.PENDING.value,
        invited_by_id=None,
        is_automated=True,
        due_at=now + timedelta(days=config.editor_invitation_sla_days),
    )
    db.add(invitation)
    db.commit()

    loaded = _get_invitation_or_404(db, invitation.id)
    notification_service.notify_editor_invited(
        db,
        invitation=loaded,
        email_adapter=email_adapter,
    )
    return loaded


def respond_to_editor_invitation(
    db: Session,
    *,
    invitation_id: int,
    payload: EditorInvitationRespondRequest,
    current_user: User,
    email_adapter: EmailAdapter | None = None,
) -> EditorInvitationResponse:
    """Accept or decline a pending Handling Editor invitation."""
    from app.services import workflow_service

    invitation = _get_invitation_or_404(db, invitation_id)
    if invitation.editor_id != current_user.id:
        raise ForbiddenError(
            "Only the invited Handling Editor can respond to this invitation.",
            code="editor_invitation_response_forbidden",
            details={"invitation_id": invitation_id},
        )
    if invitation.status != EditorInvitationStatus.PENDING.value:
        raise ConflictError(
            f"Editor invitation cannot be responded to while in '{invitation.status}' status.",
            code="editor_invitation_not_pending",
            details={"invitation_id": invitation_id, "status": invitation.status},
        )

    manuscript = invitation.manuscript
    if manuscript.status in _NON_ASSIGNABLE_STATUSES:
        raise ConflictError(
            f"Cannot respond to editor invitation because manuscript is in '{manuscript.status}' status.",
            code="manuscript_not_assignable",
            details={"manuscript_id": manuscript.id, "status": manuscript.status},
        )

    now = datetime.now(UTC)
    config = journal_service.get_workflow_config(db, manuscript.journal_id)

    if payload.action == "accept":
        if manuscript_service.is_manuscript_author_or_coauthor(
            manuscript=manuscript,
            user=current_user,
        ):
            raise ConflictError(
                "Cannot accept an editor invitation for a manuscript where you are an author or co-author.",
                code="editor_conflict_of_interest",
                details={"manuscript_id": manuscript.id, "editor_id": current_user.id},
            )

        if review_service.has_active_or_completed_review_on_manuscript(
            db,
            manuscript_id=manuscript.id,
            user_id=current_user.id,
        ):
            raise ConflictError(
                "Cannot accept an editor invitation for a manuscript where you have an active or completed review.",
                code="editor_conflict_of_interest",
                details={"manuscript_id": manuscript.id, "editor_id": current_user.id},
            )

        invitation.status = EditorInvitationStatus.ACCEPTED.value
        invitation.responded_at = now
        manuscript.assigned_editor_id = current_user.id
        db.add(invitation)
        db.add(manuscript)

        cancel_pending_editor_invitations(
            db,
            manuscript_id=manuscript.id,
            exclude_invitation_id=invitation.id,
        )

        advanced_to_under_review = False
        if manuscript.status == ManuscriptStatus.SUBMITTED.value:
            if config.require_desk_review:
                workflow_service.transition_manuscript_status(
                    db,
                    manuscript=manuscript,
                    to_status=ManuscriptStatus.DESK_REVIEW,
                    actor=current_user,
                    note="Handling Editor accepted invitation; moved to desk review.",
                    workflow_config=config,
                )
            else:
                tech_gate_ok = True
                if config.require_technical_check_pass:
                    latest_tech = (
                        technical_check_service.get_latest_technical_check_report_for_version(
                            db,
                            manuscript_id=manuscript.id,
                            version_number=manuscript.current_version_number,
                        )
                    )
                    tech_gate_ok = (
                        latest_tech is not None
                        and latest_tech.status == TechnicalCheckStatus.PASSED.value
                    )
                if tech_gate_ok:
                    workflow_service.transition_manuscript_status(
                        db,
                        manuscript=manuscript,
                        to_status=ManuscriptStatus.UNDER_REVIEW,
                        actor=current_user,
                        note="Handling Editor accepted invitation; desk review disabled, advancing directly to peer review.",
                        workflow_config=config,
                    )
                    advanced_to_under_review = True

        db.commit()

        if advanced_to_under_review and config.auto_invite_reviewers:
            refreshed_ms = manuscript_service.get_manuscript_or_404(db, manuscript.id)
            review_service.auto_invite_reviewers_for_manuscript(
                db,
                manuscript=refreshed_ms,
                email_adapter=email_adapter,
            )

        loaded = _get_invitation_or_404(db, invitation.id)
        return _to_response(db, loaded)

    # Decline path
    invitation.status = EditorInvitationStatus.DECLINED.value
    invitation.responded_at = now
    invitation.decline_reason = payload.decline_reason
    db.add(invitation)
    db.commit()

    if config.auto_assign_editor and manuscript.assigned_editor_id is None:
        refreshed_ms = manuscript_service.get_manuscript_or_404(db, manuscript.id)
        auto_invite_next_editor(
            db,
            manuscript=refreshed_ms,
            email_adapter=email_adapter,
        )

    loaded = _get_invitation_or_404(db, invitation.id)
    return _to_response(db, loaded)


def cancel_editor_invitation(
    db: Session,
    *,
    invitation_id: int,
    current_user: User,
) -> EditorInvitationResponse:
    """Cancel a pending Handling Editor invitation (Chief Editor or System Admin)."""
    invitation = _get_invitation_or_404(db, invitation_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=invitation.manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted Chief Editor of this journal or a System Admin can cancel an editor invitation.",
            code="chief_editor_required",
            details={
                "journal_id": invitation.manuscript.journal_id,
                "manuscript_id": invitation.manuscript_id,
            },
        )
    if invitation.status != EditorInvitationStatus.PENDING.value:
        raise ConflictError(
            f"Editor invitation cannot be cancelled while in '{invitation.status}' status.",
            code="editor_invitation_not_cancellable",
            details={"invitation_id": invitation_id, "status": invitation.status},
        )

    invitation.status = EditorInvitationStatus.CANCELLED.value
    db.add(invitation)
    db.commit()

    loaded = _get_invitation_or_404(db, invitation.id)
    return _to_response(db, loaded)
