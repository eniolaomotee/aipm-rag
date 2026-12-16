"""slack connects with sign-in

Slack is connected on Slack's own sign-in page from now on. Slack tokens
stored before this (pasted into the page) are deleted, and the pending
actions that would have used them are cancelled: those users connect
again. No table changes.

Revision ID: c4d6e8f0a1b3
Revises: b3e5f7a9c1d2
Create Date: 2026-12-16

"""
from typing import Sequence, Union

from alembic import op

revision: str = "c4d6e8f0a1b3"
down_revision: Union[str, Sequence[str], None] = "b3e5f7a9c1d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE connector_actions SET status = 'cancelled', updated_at = now() "
        "WHERE connector = 'slack' AND status = 'pending'"
    )
    op.execute("DELETE FROM connector_credentials WHERE connector = 'slack'")


def downgrade() -> None:
    # What was deleted cannot be brought back; nothing else changed.
    pass
