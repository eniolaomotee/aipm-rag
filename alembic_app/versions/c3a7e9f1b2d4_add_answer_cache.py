"""add answer cache

Answers to first questions, kept to be given again without a model call.
Keyed by a hash; neither the question nor who asked is stored.

Revision ID: c3a7e9f1b2d4
Revises: b2e1d4c3f5a6
Create Date: 2026-12-10

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3a7e9f1b2d4"
down_revision: Union[str, Sequence[str], None] = "b2e1d4c3f5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "answer_cache",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("answer", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hits", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_index("ix_answer_cache_expires", "answer_cache", ["expires_at"])
    # Which cache entry an answer is, or came from, so a thumbs-down can remove it.
    op.add_column("messages", sa.Column("cache_key", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "cache_key")
    op.drop_index("ix_answer_cache_expires", table_name="answer_cache")
    op.drop_table("answer_cache")
