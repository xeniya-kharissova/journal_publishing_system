"""Automated citation and reference validation report ORM entity and status enum."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.user import User

if TYPE_CHECKING:
    from app.models.manuscript import Manuscript, ManuscriptVersion


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ReferenceValidationStatus(StrEnum):
    """Overall outcome of an automated citation and bibliography validation run."""

    CLEAN = "clean"
    WARNINGS = "warnings"
    ISSUES_FOUND = "issues_found"


class ReferenceValidationReport(Base):
    """Persisted historical citation and reference validation report for a manuscript version."""

    __tablename__ = "reference_validation_reports"
    __table_args__ = (
        Index(
            "ix_reference_validation_reports_manuscript_version_created",
            "manuscript_id",
            "version_number",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    manuscript_id: Mapped[int] = mapped_column(
        ForeignKey("manuscripts.id", ondelete="CASCADE"),
        nullable=False,
    )
    manuscript_version_id: Mapped[int] = mapped_column(
        ForeignKey("manuscript_versions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    in_text_citations_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    references_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    report_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default="{}",
    )
    checked_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    manuscript: Mapped["Manuscript"] = relationship(
        "Manuscript",
        back_populates="reference_validation_reports",
    )
    manuscript_version: Mapped["ManuscriptVersion"] = relationship(
        "ManuscriptVersion",
        foreign_keys=[manuscript_version_id],
    )
    checked_by: Mapped[User | None] = relationship(
        "User",
        foreign_keys=[checked_by_id],
    )
