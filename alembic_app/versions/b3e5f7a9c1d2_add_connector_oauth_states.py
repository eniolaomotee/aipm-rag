"""add connector oauth states

The one-time `state` of a connection made on the service's own sign-in
page: stored as a hash, bound to the user and the connector, used once.

Jira credentials stored before this (a pasted API token) are deleted, and
the pending actions that would have used them are cancelled: those users
connect again through Atlassian's page.

Revision ID: b3e5f7a9c1d2
Revises: a8d2c4e6f1b3
Create Date: 2026-12-16

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b3e5f7a9c1d2"
down_revision: Union[str, Sequence[str], None] = "a8d2c4e6f1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "connector_oauth_states",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connector", sa.String(32), nullable=False),
        sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("return_to", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_connector_oauth_states_expires", "connector_oauth_states", ["expires_at"])
    op.execute(
        "UPDATE connector_actions SET status = 'cancelled', updated_at = now() "
        "WHERE connector = 'jira' AND status = 'pending'"
    )
    op.execute("DELETE FROM connector_credentials WHERE connector = 'jira'")


def downgrade() -> None:
    op.drop_index("ix_connector_oauth_states_expires", table_name="connector_oauth_states")
    op.drop_table("connector_oauth_states")
