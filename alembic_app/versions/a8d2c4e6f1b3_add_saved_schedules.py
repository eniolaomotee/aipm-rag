"""add saved schedules

The input of a schedule (name, start date, tasks, holidays) kept in the
account of the user who saved it. Deleted with the user.

Revision ID: a8d2c4e6f1b3
Revises: f4b6d8e0a2c7
Create Date: 2026-12-15

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a8d2c4e6f1b3"
down_revision: Union[str, Sequence[str], None] = "f4b6d8e0a2c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "saved_schedules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("tasks", postgresql.JSONB(), nullable=False),
        sa.Column("holidays", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_saved_schedules_user_updated", "saved_schedules", ["user_id", "updated_at", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_saved_schedules_user_updated", table_name="saved_schedules")
    op.drop_table("saved_schedules")
