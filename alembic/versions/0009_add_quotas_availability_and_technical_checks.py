"""Add user quotas/availability, require_technical_check_pass, and technical_check_reports.

Revision ID: 0009_add_quotas_availability_and_technical_checks
Revises: 0008_create_plagiarism_reports
Create Date: 2026-12-08 14:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009_add_quotas_availability_and_technical_checks"
down_revision: str | Sequence[str] | None = "0008_create_plagiarism_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("max_active_edits", sa.Integer(), server_default="10", nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("annual_edit_quota", sa.Integer(), server_default="50", nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("annual_review_quota", sa.Integer(), server_default="24", nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("is_available", sa.Boolean(), server_default=sa.true(), nullable=False),
    )

    op.add_column(
        "journal_workflow_configs",
        sa.Column(
            "require_technical_check_pass",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )

    op.create_table(
        "technical_check_reports",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("manuscript_id", sa.Integer(), nullable=False),
        sa.Column("manuscript_version_id", sa.Integer(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("checks_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["manuscript_id"],
            ["manuscripts.id"],
            name=op.f("fk_technical_check_reports_manuscript_id_manuscripts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["manuscript_version_id"],
            ["manuscript_versions.id"],
            name=op.f("fk_technical_check_reports_manuscript_version_id_manuscript_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_technical_check_reports")),
    )
    op.create_index(
        "ix_technical_check_reports_manuscript_version_created",
        "technical_check_reports",
        ["manuscript_id", "version_number", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_technical_check_reports_manuscript_version_id"),
        "technical_check_reports",
        ["manuscript_version_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_technical_check_reports_manuscript_version_id"),
        table_name="technical_check_reports",
    )
    op.drop_index(
        "ix_technical_check_reports_manuscript_version_created",
        table_name="technical_check_reports",
    )
    op.drop_table("technical_check_reports")

    with op.batch_alter_table("journal_workflow_configs") as batch_op:
        batch_op.drop_column("require_technical_check_pass")

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("is_available")
        batch_op.drop_column("annual_review_quota")
        batch_op.drop_column("annual_edit_quota")
        batch_op.drop_column("max_active_edits")
