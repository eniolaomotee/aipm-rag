"""allow repeated content across versions

A document could not have two versions with the same content, so a file
reverted to earlier content could never become the latest version again. The
unique rule on (document_id, content_hash) is removed. No rows are changed.

Revision ID: e2d94b6a17c3
Revises: c5a1f08d3b72
Create Date: 2026-12-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e2d94b6a17c3"
down_revision: Union[str, Sequence[str], None] = "c5a1f08d3b72"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


CONSTRAINT = "uq_document_content_hash"


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint(CONSTRAINT, "document_versions", type_="unique")


def downgrade() -> None:
    """Downgrade schema. Refused while a document repeats content."""
    repeated = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM ("
            "SELECT 1 FROM document_versions "
            "GROUP BY document_id, content_hash HAVING count(*) > 1"
            ") repeated"
        )
    )

    if repeated:
        raise RuntimeError(
            f"Cannot downgrade: {repeated} documents have more than one version "
            "with the same content. Delete those documents first."
        )

    op.create_unique_constraint(
        CONSTRAINT,
        "document_versions",
        ["document_id", "content_hash"],
    )
