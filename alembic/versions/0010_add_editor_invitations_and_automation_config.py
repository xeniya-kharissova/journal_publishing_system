"""Add editor_invitations table and workflow automation config defaults.

Revision ID: 0010_add_editor_invitations_and_automation_config
Revises: 0009_add_quotas_availability_and_technical_checks
Create Date: 2026-12-08 14:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010_add_editor_invitations_and_automation_config"
down_revision: str | Sequence[str] | None = "0009_add_quotas_availability_and_technical_checks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "journal_workflow_configs",
        sa.Column(
            "auto_assign_editor",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.add_column(
        "journal_workflow_configs",
        sa.Column(
            "auto_invite_reviewers",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.add_column(
        "journal_workflow_configs",
        sa.Column(
            "auto_run_plagiarism_on_submit",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.add_column(
        "journal_workflow_configs",
        sa.Column(
            "editor_invitation_sla_days",
            sa.Integer(),
            server_default="7",
            nullable=False,
        ),
    )
    op.add_column(
        "journal_workflow_configs",
        sa.Column(
            "reviewer_invitation_response_days",
            sa.Integer(),
            server_default="7",
            nullable=False,
        ),
    )

    op.create_table(
        "editor_invitations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("manuscript_id", sa.Integer(), nullable=False),
        sa.Column("editor_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("invited_by_id", sa.Integer(), nullable=True),
        sa.Column(
            "is_automated",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decline_reason", sa.Text(), nullable=True),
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
            name=op.f("fk_editor_invitations_manuscript_id_manuscripts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["editor_id"],
            ["users.id"],
            name=op.f("fk_editor_invitations_editor_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by_id"],
            ["users.id"],
            name=op.f("fk_editor_invitations_invited_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_editor_invitations")),
    )
    op.create_index(
        op.f("ix_editor_invitations_manuscript_id"),
        "editor_invitations",
        ["manuscript_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_editor_invitations_editor_id"),
        "editor_invitations",
        ["editor_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_editor_invitations_status"),
        "editor_invitations",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_editor_invitations_editor_status",
        "editor_invitations",
        ["editor_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_editor_invitations_editor_status", table_name="editor_invitations")
    op.drop_index(op.f("ix_editor_invitations_status"), table_name="editor_invitations")
    op.drop_index(op.f("ix_editor_invitations_editor_id"), table_name="editor_invitations")
    op.drop_index(op.f("ix_editor_invitations_manuscript_id"), table_name="editor_invitations")
    op.drop_table("editor_invitations")

    with op.batch_alter_table("journal_workflow_configs") as batch_op:
        batch_op.drop_column("reviewer_invitation_response_days")
        batch_op.drop_column("editor_invitation_sla_days")
        batch_op.drop_column("auto_run_plagiarism_on_submit")
        batch_op.drop_column("auto_invite_reviewers")
        batch_op.drop_column("auto_assign_editor")
