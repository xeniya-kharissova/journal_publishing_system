"""Create revoked_tokens table for server-side JWT refresh token revocation.

Revision ID: 0018_create_revoked_tokens
Revises: 0017_add_email_verification
Create Date: 2026-12-17 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0018_create_revoked_tokens"
down_revision: str | Sequence[str] | None = "0017_add_email_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "revoked_tokens",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("jti", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_revoked_tokens_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_revoked_tokens")),
    )
    op.create_index(
        op.f("ix_revoked_tokens_jti"),
        "revoked_tokens",
        ["jti"],
        unique=True,
    )
    op.create_index(
        op.f("ix_revoked_tokens_user_id"),
        "revoked_tokens",
        ["user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_revoked_tokens_user_id"),
        table_name="revoked_tokens",
    )
    op.drop_index(
        op.f("ix_revoked_tokens_jti"),
        table_name="revoked_tokens",
    )
    op.drop_table("revoked_tokens")
