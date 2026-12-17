"""Anonymous public article metric event ORM entity (HTML views & PDF downloads)."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.journal import Journal
    from app.models.manuscript import Manuscript


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ArticleMetricEventType(StrEnum):
    """Supported anonymous public engagement event types."""

    VIEW = "view"
    DOWNLOAD = "download"


class ArticleMetricEvent(Base):
    """Anonymous public article view or PDF download event."""

    __tablename__ = "article_metric_events"
    __table_args__ = (
        Index(
            "ix_article_metric_events_manuscript_event_type",
            "manuscript_id",
            "event_type",
        ),
        Index(
            "ix_article_metric_events_journal_event_created",
            "journal_id",
            "event_type",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    manuscript_id: Mapped[int] = mapped_column(
        ForeignKey("manuscripts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    journal_id: Mapped[int] = mapped_column(
        ForeignKey("journals.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    manuscript: Mapped["Manuscript"] = relationship(
        "Manuscript",
        back_populates="metric_events",
    )
    journal: Mapped["Journal"] = relationship("Journal", foreign_keys=[journal_id])
