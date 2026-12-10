"""add shared queue and limits

The question queue and the counted attempts behind every limit, so that
several API workers share them. Keys are hashes, never addresses.

Revision ID: d5b8f0a2c3e6
Revises: c3a7e9f1b2d4
Create Date: 2026-12-10

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d5b8f0a2c3e6"
down_revision: Union[str, Sequence[str], None] = "c3a7e9f1b2d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "queue_tickets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_key", sa.String(64), nullable=True),
        sa.Column("conversation_key", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "seen_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False
        ),
    )
    op.create_index("ix_queue_tickets_seq", "queue_tickets", ["seq"], unique=True)

    op.create_table(
        "limit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("scope", sa.String(32), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
    )
    op.create_index("ix_limit_events_scope_key_at", "limit_events", ["scope", "key", "at"])
    op.create_index("ix_limit_events_at", "limit_events", ["at"])


def downgrade() -> None:
    op.drop_index("ix_limit_events_at", table_name="limit_events")
    op.drop_index("ix_limit_events_scope_key_at", table_name="limit_events")
    op.drop_table("limit_events")
    op.drop_index("ix_queue_tickets_seq", table_name="queue_tickets")
    op.drop_table("queue_tickets")
