"""allow chunks without a page

Word files have no fixed pages, so chunks.page becomes nullable. The unique
constraint on a chunk's position is recreated so that two chunks with no page
still count as duplicates. No rows are changed.

Requires PostgreSQL 15 or newer (NULLS NOT DISTINCT).

Revision ID: c5a1f08d3b72
Revises: 7b3e9c41a2f6
Create Date: 2026-12-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c5a1f08d3b72"
down_revision: Union[str, Sequence[str], None] = "7b3e9c41a2f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


CONSTRAINT = "uq_version_page_chunk"
COLUMNS = ["version_id", "page", "chunk_index"]


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column("chunks", "page", existing_type=sa.Integer(), nullable=True)

    op.drop_constraint(CONSTRAINT, "chunks", type_="unique")
    op.create_unique_constraint(
        CONSTRAINT,
        "chunks",
        COLUMNS,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    """Downgrade schema. Refused while any chunk has no page."""
    chunks_without_page = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM chunks WHERE page IS NULL")
    )

    if chunks_without_page:
        raise RuntimeError(
            f"Cannot downgrade: {chunks_without_page} chunks have no page. "
            "Delete the documents they belong to first."
        )

    op.drop_constraint(CONSTRAINT, "chunks", type_="unique")
    op.create_unique_constraint(CONSTRAINT, "chunks", COLUMNS)

    op.alter_column("chunks", "page", existing_type=sa.Integer(), nullable=False)
