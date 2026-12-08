"""In-app notification, email audit log, and per-journal email template ORM entities."""

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.journal import Journal
from app.models.user import User


def _utcnow() -> datetime:
    return datetime.now(UTC)


class NotificationEventType(StrEnum):
    """Canonical catalog of 17 supported journal workflow notification & email event types."""

    # 10 active Sprint 2 editorial workflow events
    MANUSCRIPT_SUBMITTED = "manuscript_submitted"
    EDITOR_ASSIGNED = "editor_assigned"
    DESK_REJECTED = "desk_rejected"
    REVIEWER_INVITED = "reviewer_invited"
    INVITATION_RESPONDED = "invitation_responded"
    INVITATION_CANCELLED = "invitation_cancelled"
    REVIEW_SUBMITTED = "review_submitted"
    DECISION_ISSUED = "decision_issued"
    REVISION_SUBMITTED = "revision_submitted"
    MANUSCRIPT_WITHDRAWN = "manuscript_withdrawn"

    # Automation & publishing events (wired in tickets 10b, 10c, 11)
    EDITOR_INVITED = "editor_invited"
    PLAGIARISM_FLAGGED = "plagiarism_flagged"
    REVIEWS_QUORUM_REACHED = "reviews_quorum_reached"
    EDITOR_REMINDER = "editor_reminder"
    REVIEWER_REMINDER = "reviewer_reminder"
    AUTHOR_REVISION_REMINDER = "author_revision_reminder"
    MANUSCRIPT_PUBLISHED = "manuscript_published"


class EmailLogStatus(StrEnum):
    """Delivery audit status recorded for each dispatched email."""

    LOGGED = "logged"
    SENT = "sent"
    FAILED = "failed"


class EmailProvider(StrEnum):
    """Email transport provider identifiers."""

    DATABASE = "database"
    SMTP = "smtp"


class Notification(Base):
    """Persistent in-app notification addressed to a specific platform user."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index(
            "ix_notifications_user_read_created",
            "user_id",
            "is_read",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_read: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])


class EmailLog(Base):
    """Audit record of every outgoing notification email processed by EmailAdapter."""

    __tablename__ = "email_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    recipient_email: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )


class JournalEmailTemplate(Base):
    """Per-journal customizable email template overriding a built-in default."""

    __tablename__ = "journal_email_templates"
    __table_args__ = (
        UniqueConstraint(
            "journal_id",
            "event_type",
            name="uq_journal_email_templates_journal_event",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    journal_id: Mapped[int] = mapped_column(
        ForeignKey("journals.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_template: Mapped[str] = mapped_column(String(500), nullable=False)
    body_template: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    journal: Mapped[Journal] = relationship("Journal", foreign_keys=[journal_id])
