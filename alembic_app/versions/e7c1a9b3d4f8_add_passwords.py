"""add passwords

A password beside the emailed link: the salted hash of each address's
password, and how each session was started.

Revision ID: e7c1a9b3d4f8
Revises: d5b8f0a2c3e6
Create Date: 2026-12-11

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e7c1a9b3d4f8"
down_revision: Union[str, Sequence[str], None] = "d5b8f0a2c3e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "passwords",
        sa.Column("email", sa.String(320), primary_key=True),
        sa.Column("password_hash", sa.String(160), nullable=False),
        sa.Column("confirm_token_hash", sa.String(64), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    # Every session that exists was started by a link.
    op.add_column(
        "sessions",
        sa.Column("started_by", sa.String(16), nullable=False, server_default="link"),
    )


def downgrade() -> None:
    op.drop_column("sessions", "started_by")
    op.drop_table("passwords")
