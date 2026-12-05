"""add attribution and usage conditions

Adds two nullable text columns to source_documents so a document's ownership
notice and usage terms are stored with it. Purely additive: existing rows keep
NULL in both, and no other table is touched.

Revision ID: f3a8c2d51e90
Revises: e2d94b6a17c3
Create Date: 2026-12-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f3a8c2d51e90"
down_revision: Union[str, Sequence[str], None] = "e2d94b6a17c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("source_documents", sa.Column("attribution", sa.Text(), nullable=True))
    op.add_column(
        "source_documents", sa.Column("usage_conditions", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema. The recorded attribution and conditions are discarded."""
    op.drop_column("source_documents", "usage_conditions")
    op.drop_column("source_documents", "attribution")
