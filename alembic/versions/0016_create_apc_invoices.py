"""Create apc_invoices table for optional Article Processing Charge invoicing and waivers.

Revision ID: 0016_create_apc_invoices
Revises: 0015_create_article_metric_events
Create Date: 2026-12-17 17:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016_create_apc_invoices"
down_revision: str | Sequence[str] | None = "0015_create_article_metric_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "apc_invoices",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("invoice_number", sa.String(length=64), nullable=False),
        sa.Column("manuscript_id", sa.Integer(), nullable=False),
        sa.Column("journal_id", sa.Integer(), nullable=False),
        sa.Column("payer_user_id", sa.Integer(), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "waiver_requested",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("waiver_request_reason", sa.Text(), nullable=True),
        sa.Column("waiver_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("waiver_reason", sa.Text(), nullable=True),
        sa.Column("waived_by_id", sa.Integer(), nullable=True),
        sa.Column("waived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_by_id", sa.Integer(), nullable=True),
        sa.Column("receipt_number", sa.String(length=64), nullable=True),
        sa.Column("refund_reason", sa.Text(), nullable=True),
        sa.Column("refunded_by_id", sa.Integer(), nullable=True),
        sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["manuscript_id"],
            ["manuscripts.id"],
            name=op.f("fk_apc_invoices_manuscript_id_manuscripts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["journal_id"],
            ["journals.id"],
            name=op.f("fk_apc_invoices_journal_id_journals"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["payer_user_id"],
            ["users.id"],
            name=op.f("fk_apc_invoices_payer_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["waived_by_id"],
            ["users.id"],
            name=op.f("fk_apc_invoices_waived_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["paid_by_id"],
            ["users.id"],
            name=op.f("fk_apc_invoices_paid_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["refunded_by_id"],
            ["users.id"],
            name=op.f("fk_apc_invoices_refunded_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_apc_invoices")),
        sa.UniqueConstraint("invoice_number", name=op.f("uq_apc_invoices_invoice_number")),
        sa.UniqueConstraint("manuscript_id", name=op.f("uq_apc_invoices_manuscript_id")),
        sa.UniqueConstraint("receipt_number", name=op.f("uq_apc_invoices_receipt_number")),
    )
    op.create_index(
        op.f("ix_apc_invoices_invoice_number"),
        "apc_invoices",
        ["invoice_number"],
        unique=True,
    )
    op.create_index(
        op.f("ix_apc_invoices_manuscript_id"),
        "apc_invoices",
        ["manuscript_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_apc_invoices_journal_id"),
        "apc_invoices",
        ["journal_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_apc_invoices_payer_user_id"),
        "apc_invoices",
        ["payer_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_apc_invoices_journal_status",
        "apc_invoices",
        ["journal_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_apc_invoices_journal_status", table_name="apc_invoices")
    op.drop_index(op.f("ix_apc_invoices_payer_user_id"), table_name="apc_invoices")
    op.drop_index(op.f("ix_apc_invoices_journal_id"), table_name="apc_invoices")
    op.drop_index(op.f("ix_apc_invoices_manuscript_id"), table_name="apc_invoices")
    op.drop_index(op.f("ix_apc_invoices_invoice_number"), table_name="apc_invoices")
    op.drop_table("apc_invoices")
