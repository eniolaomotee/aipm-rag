"""add invites, sign-in links and sessions

What invite-only sign-in keeps in the application database. Links and
sessions are stored as SHA-256 hashes of their tokens, never the tokens.

Revision ID: b2e1d4c3f5a6
Revises: a1f0c3d2e4b5
Create Date: 2026-12-10

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2e1d4c3f5a6"
down_revision: Union[str, Sequence[str], None] = "a1f0c3d2e4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _timestamp(name: str, nullable: bool = False) -> sa.Column:
    if nullable:
        return sa.Column(name, sa.DateTime(timezone=True), nullable=True)

    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "invites",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        _timestamp("created_at"),
        _timestamp("revoked_at", nullable=True),
        _timestamp("last_sign_in_at", nullable=True),
        sa.CheckConstraint("email = lower(email)", name="ck_invites_email_lower"),
    )
    # At most one invite in force per address.
    op.create_index(
        "uq_invites_email_in_force", "invites", ["email"], unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("ix_invites_created", "invites", ["created_at", "id"])

    op.create_table(
        "sign_in_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _timestamp("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_sign_in_links_token_hash"),
        sa.CheckConstraint("email = lower(email)", name="ck_sign_in_links_email_lower"),
    )
    op.create_index("ix_sign_in_links_email", "sign_in_links", ["email"])

    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _timestamp("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_index("ix_sessions_user", "sessions", ["user_id"])


def downgrade() -> None:
    op.drop_table("sessions")
    op.drop_table("sign_in_links")
    op.drop_table("invites")
