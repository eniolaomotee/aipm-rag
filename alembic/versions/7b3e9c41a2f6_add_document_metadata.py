"""add document metadata

Adds title, source type, collection, approval and project ownership to
source_documents. Existing rows are backfilled as approved general documents.
No other table is touched.

Revision ID: 7b3e9c41a2f6
Revises: d164e5daa1ae
Create Date: 2026-12-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "7b3e9c41a2f6"
down_revision: Union[str, Sequence[str], None] = "d164e5daa1ae"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


TABLE = "source_documents"

# The title of an existing document is the file name from its stored path:
# everything up to the last "/" or "\" is removed, so no machine-specific
# directory is kept. A path with no usable file name falls back to the
# document ID, and a blank document ID to 'untitled'. Leading and trailing
# whitespace of every kind (spaces, tabs, newlines) is removed before each
# fallback is considered, so a whitespace-only name never becomes a title.
# Titles are cut to fit the column.
BACKFILL = r"""
    UPDATE source_documents
    SET title = left(
            COALESCE(
                NULLIF(
                    regexp_replace(
                        regexp_replace(source, '^.*[/\\]', ''),
                        '^\s+|\s+$', '', 'g'
                    ),
                    ''
                ),
                NULLIF(regexp_replace(document_id, '^\s+|\s+$', '', 'g'), ''),
                'untitled'
            ),
            255
        ),
        source_type = 'general',
        collection = 'general',
        approved = true
    WHERE title IS NULL
"""

CHECK_CONSTRAINTS = [
    # At least one non-whitespace character.
    ("ck_source_documents_title_not_blank", r"title ~ '\S'"),
    (
        "ck_source_documents_source_type",
        "source_type IN "
        "('school', 'general', 'template', 'approved_faq', 'project_file')",
    ),
    (
        "ck_source_documents_collection",
        "collection IS NULL OR collection IN ('school', 'general')",
    ),
    (
        "ck_source_documents_owner_pair",
        "(project_id IS NULL) = (user_id IS NULL)",
    ),
    (
        "ck_source_documents_owner_not_blank",
        "project_id <> '' AND user_id <> ''",
    ),
    (
        "ck_source_documents_project_file_owned",
        "(source_type = 'project_file') = (project_id IS NOT NULL)",
    ),
    (
        "ck_source_documents_collection_scope",
        "(collection IS NULL) = (project_id IS NOT NULL)",
    ),
]


def upgrade() -> None:
    """Upgrade schema."""
    # 1. Add the columns as nullable so existing rows are accepted.
    op.add_column(TABLE, sa.Column("title", sa.String(length=255), nullable=True))
    op.add_column(TABLE, sa.Column("source_type", sa.String(length=32), nullable=True))
    op.add_column(TABLE, sa.Column("collection", sa.String(length=32), nullable=True))
    op.add_column(TABLE, sa.Column("approved", sa.Boolean(), nullable=True))
    op.add_column(TABLE, sa.Column("project_id", sa.String(length=255), nullable=True))
    op.add_column(TABLE, sa.Column("user_id", sa.String(length=255), nullable=True))

    # 2. Backfill existing rows.
    op.execute(BACKFILL)

    # 3. Make the required columns NOT NULL, with no server default.
    op.alter_column(TABLE, "title", nullable=False)
    op.alter_column(TABLE, "source_type", nullable=False)
    op.alter_column(TABLE, "approved", nullable=False)

    # 4. Constraints and indexes.
    for name, condition in CHECK_CONSTRAINTS:
        op.create_check_constraint(name, TABLE, condition)

    op.create_index(
        "uq_source_documents_project_title",
        TABLE,
        ["user_id", "project_id", "title"],
        unique=True,
        postgresql_where=sa.text("project_id IS NOT NULL"),
    )
    op.create_index(
        "ix_source_documents_shared_filter",
        TABLE,
        ["collection", "source_type"],
        postgresql_where=sa.text("project_id IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema. The metadata values are discarded."""
    op.drop_index("ix_source_documents_shared_filter", table_name=TABLE)
    op.drop_index("uq_source_documents_project_title", table_name=TABLE)

    for name, _ in reversed(CHECK_CONSTRAINTS):
        op.drop_constraint(name, TABLE, type_="check")

    op.drop_column(TABLE, "user_id")
    op.drop_column(TABLE, "project_id")
    op.drop_column(TABLE, "approved")
    op.drop_column(TABLE, "collection")
    op.drop_column(TABLE, "source_type")
    op.drop_column(TABLE, "title")
