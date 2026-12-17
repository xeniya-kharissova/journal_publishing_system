"""Create article_metric_events table for anonymous article view and download analytics.

Revision ID: 0015_create_article_metric_events
Revises: 0014_create_reference_validation_reports
Create Date: 2026-12-17 16:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0015_create_article_metric_events"
down_revision: str | Sequence[str] | None = "0014_create_reference_validation_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "article_metric_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("manuscript_id", sa.Integer(), nullable=False),
        sa.Column("journal_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["manuscript_id"],
            ["manuscripts.id"],
            name=op.f("fk_article_metric_events_manuscript_id_manuscripts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["journal_id"],
            ["journals.id"],
            name=op.f("fk_article_metric_events_journal_id_journals"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_article_metric_events")),
    )
    op.create_index(
        op.f("ix_article_metric_events_manuscript_id"),
        "article_metric_events",
        ["manuscript_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_article_metric_events_journal_id"),
        "article_metric_events",
        ["journal_id"],
        unique=False,
    )
    op.create_index(
        "ix_article_metric_events_manuscript_event_type",
        "article_metric_events",
        ["manuscript_id", "event_type"],
        unique=False,
    )
    op.create_index(
        "ix_article_metric_events_journal_event_created",
        "article_metric_events",
        ["journal_id", "event_type", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_article_metric_events_journal_event_created",
        table_name="article_metric_events",
    )
    op.drop_index(
        "ix_article_metric_events_manuscript_event_type",
        table_name="article_metric_events",
    )
    op.drop_index(
        op.f("ix_article_metric_events_journal_id"),
        table_name="article_metric_events",
    )
    op.drop_index(
        op.f("ix_article_metric_events_manuscript_id"),
        table_name="article_metric_events",
    )
    op.drop_table("article_metric_events")
