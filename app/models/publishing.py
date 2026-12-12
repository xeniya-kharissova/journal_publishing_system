"""Journal Volume and Issue ORM entities for scholarly article publishing."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.journal import Journal

if TYPE_CHECKING:
    from app.models.manuscript import Manuscript


def _utcnow() -> datetime:
    return datetime.now(UTC)


class IssueStatus(StrEnum):
    """Publication status of a journal issue."""

    DRAFT = "draft"
    PUBLISHED = "published"


class Volume(Base):
    """Annual or numbered journal volume grouping published issues."""

    __tablename__ = "volumes"
    __table_args__ = (
        UniqueConstraint(
            "journal_id",
            "number",
            name="uq_volumes_journal_number",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    journal_id: Mapped[int] = mapped_column(
        ForeignKey("journals.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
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

    journal: Mapped[Journal] = relationship("Journal", foreign_keys=[journal_id])
    issues: Mapped[list["Issue"]] = relationship(
        "Issue",
        back_populates="volume",
        cascade="all, delete-orphan",
        order_by="Issue.number.asc()",
    )


class Issue(Base):
    """Numbered issue within a journal volume holding published articles."""

    __tablename__ = "issues"
    __table_args__ = (
        UniqueConstraint(
            "volume_id",
            "number",
            name="uq_issues_volume_number",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    volume_id: Mapped[int] = mapped_column(
        ForeignKey("volumes.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        index=True,
        nullable=False,
        default=IssueStatus.DRAFT.value,
        server_default=IssueStatus.DRAFT.value,
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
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

    volume: Mapped[Volume] = relationship("Volume", back_populates="issues")
    manuscripts: Mapped[list["Manuscript"]] = relationship(
        "Manuscript",
        back_populates="issue",
        order_by="Manuscript.id.asc()",
    )
