"""Handling Editor invitation ORM entity and lifecycle status enum."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.user import User

if TYPE_CHECKING:
    from app.models.manuscript import Manuscript


def _utcnow() -> datetime:
    return datetime.now(UTC)


class EditorInvitationStatus(StrEnum):
    """Lifecycle states of a Handling Editor invitation."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class EditorInvitation(Base):
    """Automated or manual invitation asking an eligible Handling Editor to take manuscript ownership."""

    __tablename__ = "editor_invitations"
    __table_args__ = (
        Index(
            "ix_editor_invitations_editor_status",
            "editor_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    manuscript_id: Mapped[int] = mapped_column(
        ForeignKey("manuscripts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    editor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        index=True,
        nullable=False,
        default=EditorInvitationStatus.PENDING.value,
        server_default=EditorInvitationStatus.PENDING.value,
    )
    invited_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_automated: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    due_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    responded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    decline_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    manuscript: Mapped["Manuscript"] = relationship(
        "Manuscript",
        back_populates="editor_invitations",
    )
    editor: Mapped[User] = relationship("User", foreign_keys=[editor_id])
    invited_by: Mapped[User | None] = relationship("User", foreign_keys=[invited_by_id])
