"""add digests

Drafts handed in by the scheduled digest jobs (docs/hermes.md), kept so
that an admin can read them on the site. They belong to no user.

Revision ID: f7a9b1c3d5e7
Revises: e6f8a0b2c3d5
Create Date: 2026-12-17

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f7a9b1c3d5e7"
down_revision: Union[str, Sequence[str], None] = "e6f8a0b2c3d5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "digests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_digests_kind_created", "digests", ["kind", "created_at", "id"])
    op.create_index("ix_digests_created", "digests", ["created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_digests_created", table_name="digests")
    op.drop_index("ix_digests_kind_created", table_name="digests")
    op.drop_table("digests")
