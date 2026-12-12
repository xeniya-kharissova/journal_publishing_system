"""Create reference_validation_reports table for automated citation and reference checks.

Revision ID: 0014_create_reference_validation_reports
Revises: 0013_create_volumes_and_issues
Create Date: 2026-12-12 19:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014_create_reference_validation_reports"
down_revision: str | Sequence[str] | None = "0013_create_volumes_and_issues"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reference_validation_reports",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("manuscript_id", sa.Integer(), nullable=False),
        sa.Column("manuscript_version_id", sa.Integer(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "in_text_citations_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "references_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "report_json",
            sa.Text(),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("checked_by_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["manuscript_id"],
            ["manuscripts.id"],
            name=op.f("fk_reference_validation_reports_manuscript_id_manuscripts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["manuscript_version_id"],
            ["manuscript_versions.id"],
            name=op.f(
                "fk_reference_validation_reports_manuscript_version_id_manuscript_versions"
            ),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["checked_by_id"],
            ["users.id"],
            name=op.f("fk_reference_validation_reports_checked_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference_validation_reports")),
    )
    op.create_index(
        op.f("ix_reference_validation_reports_manuscript_version_id"),
        "reference_validation_reports",
        ["manuscript_version_id"],
        unique=False,
    )
    op.create_index(
        "ix_reference_validation_reports_manuscript_version_created",
        "reference_validation_reports",
        ["manuscript_id", "version_number", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_reference_validation_reports_manuscript_version_created",
        table_name="reference_validation_reports",
    )
    op.drop_index(
        op.f("ix_reference_validation_reports_manuscript_version_id"),
        table_name="reference_validation_reports",
    )
    op.drop_table("reference_validation_reports")
