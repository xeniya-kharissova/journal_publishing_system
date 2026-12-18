"""Article Processing Charge (APC) invoice ORM entity and lifecycle statuses."""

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
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.journal import Journal
from app.models.manuscript import Manuscript
from app.models.user import User


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ApcInvoiceStatus(StrEnum):
    """Lifecycle states of an Article Processing Charge (APC) invoice."""

    PENDING = "pending"
    PAID = "paid"
    WAIVED = "waived"
    REFUNDED = "refunded"


class ApcInvoice(Base):
    """Optional Article Processing Charge (APC) invoice tied to an accepted manuscript."""

    __tablename__ = "apc_invoices"
    __table_args__ = (
        Index(
            "ix_apc_invoices_journal_status",
            "journal_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_number: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    manuscript_id: Mapped[int] = mapped_column(
        ForeignKey("manuscripts.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    journal_id: Mapped[int] = mapped_column(
        ForeignKey("journals.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    payer_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ApcInvoiceStatus.PENDING.value,
        server_default=ApcInvoiceStatus.PENDING.value,
    )
    waiver_requested: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    waiver_request_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    waiver_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    waiver_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    waived_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    waived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    paid_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    receipt_number: Mapped[str | None] = mapped_column(
        String(64),
        unique=True,
        nullable=True,
    )
    refund_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    refunded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    refunded_at: Mapped[datetime | None] = mapped_column(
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

    manuscript: Mapped[Manuscript] = relationship("Manuscript", foreign_keys=[manuscript_id])
    journal: Mapped[Journal] = relationship("Journal", foreign_keys=[journal_id])
    payer: Mapped[User] = relationship("User", foreign_keys=[payer_user_id])
    paid_by: Mapped[User | None] = relationship("User", foreign_keys=[paid_by_id])
    waived_by: Mapped[User | None] = relationship("User", foreign_keys=[waived_by_id])
    refunded_by: Mapped[User | None] = relationship("User", foreign_keys=[refunded_by_id])
