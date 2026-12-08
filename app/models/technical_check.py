"""Automated technical and anonymity screening report ORM entity."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.manuscript import Manuscript, ManuscriptVersion


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TechnicalCheckStatus(StrEnum):
    """Overall outcome of an automated manuscript technical check."""

    PASSED = "passed"
    FAILED = "failed"


class TechnicalCheckReport(Base):
    """Persisted pre-review technical and anonymity check report for a manuscript version."""

    __tablename__ = "technical_check_reports"
    __table_args__ = (
        Index(
            "ix_technical_check_reports_manuscript_version_created",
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
    checks_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default="[]",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    manuscript: Mapped["Manuscript"] = relationship(
        "Manuscript",
        back_populates="technical_check_reports",
    )
    manuscript_version: Mapped["ManuscriptVersion"] = relationship(
        "ManuscriptVersion",
        foreign_keys=[manuscript_version_id],
    )
