"""Built-in 17-event journal email template catalog and safe placeholder renderer."""

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Any

from app.models.notification import NotificationEventType

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


@dataclass(frozen=True)
class DefaultEmailTemplate:
    """Built-in fallback email template definition for a supported event type."""

    event_type: NotificationEventType
    subject_template: str
    body_template: str
    available_placeholders: tuple[str, ...]


DEFAULT_EMAIL_TEMPLATES: dict[NotificationEventType, DefaultEmailTemplate] = {
    NotificationEventType.MANUSCRIPT_SUBMITTED: DefaultEmailTemplate(
        event_type=NotificationEventType.MANUSCRIPT_SUBMITTED,
        subject_template="[{journal_title}] New Manuscript Submitted (#{manuscript_id})",
        body_template=(
            "A new manuscript (#{manuscript_id}: \"{manuscript_title}\") has been submitted "
            "to {journal_title} and is awaiting editorial assignment."
        ),
        available_placeholders=("journal_title", "manuscript_id", "manuscript_title"),
    ),
    NotificationEventType.EDITOR_ASSIGNED: DefaultEmailTemplate(
        event_type=NotificationEventType.EDITOR_ASSIGNED,
        subject_template="[{journal_title}] Handling Editor Assignment (#{manuscript_id})",
        body_template=(
            "You have been assigned as Handling Editor for manuscript #{manuscript_id} "
            "(\"{manuscript_title}\") in {journal_title}."
        ),
        available_placeholders=("journal_title", "manuscript_id", "manuscript_title"),
    ),
    NotificationEventType.DESK_REJECTED: DefaultEmailTemplate(
        event_type=NotificationEventType.DESK_REJECTED,
        subject_template="[{journal_title}] Desk Review Decision for Manuscript #{manuscript_id}",
        body_template=(
            "Your manuscript #{manuscript_id} (\"{manuscript_title}\") submitted to "
            "{journal_title} was not selected for external peer review. "
            "Editorial rationale: {rationale}"
        ),
        available_placeholders=("journal_title", "manuscript_id", "manuscript_title", "rationale"),
    ),
    NotificationEventType.REVIEWER_INVITED: DefaultEmailTemplate(
        event_type=NotificationEventType.REVIEWER_INVITED,
        subject_template=(
            "[{journal_title}] Peer Review Invitation for Manuscript #{manuscript_id} "
            "(Round {review_round})"
        ),
        body_template=(
            "You are invited to review manuscript #{manuscript_id} (\"{manuscript_title}\") "
            "for {journal_title} (Round {review_round}). "
            "Please respond and submit your evaluation by {due_at}."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
            "due_at",
        ),
    ),
    NotificationEventType.INVITATION_RESPONDED: DefaultEmailTemplate(
        event_type=NotificationEventType.INVITATION_RESPONDED,
        subject_template=(
            "[{journal_title}] Review Invitation {response_status} (#{manuscript_id})"
        ),
        body_template=(
            "A reviewer has {response_status} the peer-review invitation for manuscript "
            "#{manuscript_id} (\"{manuscript_title}\") in {journal_title} "
            "(Round {review_round})."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
            "response_status",
        ),
    ),
    NotificationEventType.INVITATION_CANCELLED: DefaultEmailTemplate(
        event_type=NotificationEventType.INVITATION_CANCELLED,
        subject_template="[{journal_title}] Review Invitation Cancelled (#{manuscript_id})",
        body_template=(
            "Your peer-review invitation for manuscript #{manuscript_id} "
            "(\"{manuscript_title}\") in {journal_title} (Round {review_round}) "
            "has been cancelled by the editorial office. No further action is required."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
        ),
    ),
    NotificationEventType.REVIEW_SUBMITTED: DefaultEmailTemplate(
        event_type=NotificationEventType.REVIEW_SUBMITTED,
        subject_template=(
            "[{journal_title}] Peer Review Submitted (#{manuscript_id}, Round {review_round})"
        ),
        body_template=(
            "A completed peer review has been submitted for manuscript #{manuscript_id} "
            "(\"{manuscript_title}\") in {journal_title} (Round {review_round})."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
        ),
    ),
    NotificationEventType.DECISION_ISSUED: DefaultEmailTemplate(
        event_type=NotificationEventType.DECISION_ISSUED,
        subject_template=(
            "[{journal_title}] Editorial Decision ({decision}) for Manuscript #{manuscript_id}"
        ),
        body_template=(
            "An editorial decision of \"{decision}\" has been issued for your manuscript "
            "#{manuscript_id} (\"{manuscript_title}\") in {journal_title} "
            "(Round {review_round}). Please sign in to read the full decision letter."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "decision",
            "review_round",
        ),
    ),
    NotificationEventType.REVISION_SUBMITTED: DefaultEmailTemplate(
        event_type=NotificationEventType.REVISION_SUBMITTED,
        subject_template=(
            "[{journal_title}] Revised Manuscript Submitted (#{manuscript_id}, Round {review_round})"
        ),
        body_template=(
            "A revised version of manuscript #{manuscript_id} (\"{manuscript_title}\") "
            "has been submitted to {journal_title} for review round {review_round}."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
        ),
    ),
    NotificationEventType.MANUSCRIPT_WITHDRAWN: DefaultEmailTemplate(
        event_type=NotificationEventType.MANUSCRIPT_WITHDRAWN,
        subject_template="[{journal_title}] Manuscript Withdrawn (#{manuscript_id})",
        body_template=(
            "Manuscript #{manuscript_id} (\"{manuscript_title}\") has been withdrawn "
            "from {journal_title} by the submitting author."
        ),
        available_placeholders=("journal_title", "manuscript_id", "manuscript_title"),
    ),
    # Automation & publishing templates (wired by tickets 10b, 10c, and 11)
    NotificationEventType.EDITOR_INVITED: DefaultEmailTemplate(
        event_type=NotificationEventType.EDITOR_INVITED,
        subject_template="[{journal_title}] Invitation to Handle Manuscript #{manuscript_id}",
        body_template=(
            "You have been invited to serve as Handling Editor for manuscript "
            "#{manuscript_id} (\"{manuscript_title}\") in {journal_title}. "
            "Please respond by {due_at}."
        ),
        available_placeholders=("journal_title", "manuscript_id", "manuscript_title", "due_at"),
    ),
    NotificationEventType.PLAGIARISM_FLAGGED: DefaultEmailTemplate(
        event_type=NotificationEventType.PLAGIARISM_FLAGGED,
        subject_template=(
            "[{journal_title}] Plagiarism Screening Alert for Manuscript #{manuscript_id} "
            "({plagiarism_status})"
        ),
        body_template=(
            "Plagiarism screening flagged manuscript #{manuscript_id} (\"{manuscript_title}\") "
            "v{version_number} in {journal_title} with {similarity_score}% similarity "
            "(status: {plagiarism_status}, potential_double_submission: {potential_double_submission}). "
            "Please inspect the plagiarism report before advancing."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "version_number",
            "similarity_score",
            "plagiarism_status",
            "potential_double_submission",
        ),
    ),
    NotificationEventType.REVIEWS_QUORUM_REACHED: DefaultEmailTemplate(
        event_type=NotificationEventType.REVIEWS_QUORUM_REACHED,
        subject_template=(
            "[{journal_title}] Reviews Quorum Reached for Manuscript #{manuscript_id} "
            "(Round {review_round})"
        ),
        body_template=(
            "Manuscript #{manuscript_id} (\"{manuscript_title}\") in {journal_title} "
            "(Round {review_round}) has reached peer-review quorum "
            "({completed_reviews}/{min_reviewers} completed reviews). "
            "Mean scores: originality={avg_originality}, methodology={avg_methodology}, "
            "clarity={avg_clarity}, significance={avg_significance}. "
            "Recommendations: {recommendations_summary}. "
            "Please review the evaluations and issue a formal editorial decision."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
            "completed_reviews",
            "min_reviewers",
            "avg_originality",
            "avg_methodology",
            "avg_clarity",
            "avg_significance",
            "recommendations_summary",
        ),
    ),
    NotificationEventType.EDITOR_REMINDER: DefaultEmailTemplate(
        event_type=NotificationEventType.EDITOR_REMINDER,
        subject_template="[{journal_title}] Editorial Action Reminder (#{manuscript_id})",
        body_template=(
            "This is a reminder regarding manuscript #{manuscript_id} "
            "(\"{manuscript_title}\") in {journal_title} "
            "(due: {due_at}, days overdue: {days_overdue})."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "due_at",
            "days_overdue",
        ),
    ),
    NotificationEventType.REVIEWER_REMINDER: DefaultEmailTemplate(
        event_type=NotificationEventType.REVIEWER_REMINDER,
        subject_template="[{journal_title}] Peer Review Deadline Reminder (#{manuscript_id})",
        body_template=(
            "This is a reminder to complete your peer review for manuscript "
            "#{manuscript_id} (\"{manuscript_title}\") in {journal_title} "
            "(Round {review_round}, due: {due_at}, days overdue: {days_overdue})."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
            "due_at",
            "days_overdue",
        ),
    ),
    NotificationEventType.AUTHOR_REVISION_REMINDER: DefaultEmailTemplate(
        event_type=NotificationEventType.AUTHOR_REVISION_REMINDER,
        subject_template="[{journal_title}] Revision Submission Reminder (#{manuscript_id})",
        body_template=(
            "This is a reminder to submit your requested revision for manuscript "
            "#{manuscript_id} (\"{manuscript_title}\") in {journal_title} "
            "(Round {review_round}, due: {due_at}, days overdue: {days_overdue})."
        ),
        available_placeholders=(
            "journal_title",
            "manuscript_id",
            "manuscript_title",
            "review_round",
            "due_at",
            "days_overdue",
        ),
    ),
    NotificationEventType.MANUSCRIPT_PUBLISHED: DefaultEmailTemplate(
        event_type=NotificationEventType.MANUSCRIPT_PUBLISHED,
        subject_template="[{journal_title}] Manuscript Published (#{manuscript_id})",
        body_template=(
            "Congratulations! Your manuscript #{manuscript_id} (\"{manuscript_title}\") "
            "has been published in {journal_title} with DOI {doi}."
        ),
        available_placeholders=("journal_title", "manuscript_id", "manuscript_title", "doi"),
    ),
}

SUPPORTED_EVENT_TYPES: tuple[NotificationEventType, ...] = tuple(DEFAULT_EMAIL_TEMPLATES.keys())


def render_template(template: str, context: Mapping[str, Any]) -> str:
    """Safely substitute {key} placeholders while leaving unknown placeholders untouched.

    Avoids str.format() so malformed braces, unknown keys, or attribute-access
    expressions never raise KeyError/ValueError or leak internal Python attributes.
    """

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in context and context[key] is not None:
            return str(context[key])
        return match.group(0)

    return _PLACEHOLDER_RE.sub(_replace, template)
