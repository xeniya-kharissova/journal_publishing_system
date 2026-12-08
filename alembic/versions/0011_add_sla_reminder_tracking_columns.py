"""Add SLA reminder tracking timestamps to manuscripts, editor_invitations, and review_invitations.

Revision ID: 0011_add_sla_reminder_tracking_columns
Revises: 0010_add_editor_invitations_and_automation_config
Create Date: 2026-12-08 17:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011_add_sla_reminder_tracking_columns"
down_revision: str | Sequence[str] | None = "0010_add_editor_invitations_and_automation_config"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "manuscripts",
        sa.Column("last_reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "editor_invitations",
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "review_invitations",
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("review_invitations") as batch_op:
        batch_op.drop_column("reminder_sent_at")

    with op.batch_alter_table("editor_invitations") as batch_op:
        batch_op.drop_column("reminder_sent_at")

    with op.batch_alter_table("manuscripts") as batch_op:
        batch_op.drop_column("last_reminder_sent_at")
