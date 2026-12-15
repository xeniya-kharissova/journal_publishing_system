"""Create volumes and issues tables and add issue_id FK to manuscripts.

Revision ID: 0013_create_volumes_and_issues
Revises: 0012_create_password_reset_tokens
Create Date: 2026-12-12 17:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013_create_volumes_and_issues"
down_revision: str | Sequence[str] | None = "0012_create_password_reset_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "volumes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("journal_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=True),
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
            ["journal_id"],
            ["journals.id"],
            name=op.f("fk_volumes_journal_id_journals"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_volumes")),
        sa.UniqueConstraint("journal_id", "number", name="uq_volumes_journal_number"),
    )
    op.create_index(op.f("ix_volumes_journal_id"), "volumes", ["journal_id"], unique=False)

    op.create_table(
        "issues",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("volume_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="draft",
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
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
            ["volume_id"],
            ["volumes.id"],
            name=op.f("fk_issues_volume_id_volumes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issues")),
        sa.UniqueConstraint("volume_id", "number", name="uq_issues_volume_number"),
    )
    op.create_index(op.f("ix_issues_volume_id"), "issues", ["volume_id"], unique=False)
    op.create_index(op.f("ix_issues_status"), "issues", ["status"], unique=False)

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # Add column + FK in-place on SQLite to avoid batch table recreation cascading deletes under PRAGMA foreign_keys=ON.
        op.execute(
            sa.text(
                "ALTER TABLE manuscripts ADD COLUMN issue_id INTEGER REFERENCES issues(id) ON DELETE SET NULL"
            )
        )
        op.create_index(op.f("ix_manuscripts_issue_id"), "manuscripts", ["issue_id"], unique=False)
    else:
        op.add_column("manuscripts", sa.Column("issue_id", sa.Integer(), nullable=True))
        op.create_index(op.f("ix_manuscripts_issue_id"), "manuscripts", ["issue_id"], unique=False)
        op.create_foreign_key(
            op.f("fk_manuscripts_issue_id_issues"),
            "manuscripts",
            "issues",
            ["issue_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index(op.f("ix_manuscripts_issue_id"), table_name="manuscripts")
    if bind.dialect.name == "sqlite":
        op.execute(sa.text("ALTER TABLE manuscripts DROP COLUMN issue_id"))
    else:
        op.drop_constraint(
            op.f("fk_manuscripts_issue_id_issues"),
            "manuscripts",
            type_="foreignkey",
        )
        op.drop_column("manuscripts", "issue_id")

    op.drop_index(op.f("ix_issues_status"), table_name="issues")
    op.drop_index(op.f("ix_issues_volume_id"), table_name="issues")
    op.drop_table("issues")

    op.drop_index(op.f("ix_volumes_journal_id"), table_name="volumes")
    op.drop_table("volumes")
