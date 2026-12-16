"""google calendar connects with sign-in

Google Calendar is connected on Google's own sign-in page from now on.
Credentials stored before this (a pasted OAuth client and refresh token)
are deleted, and the pending actions that would have used them are
cancelled: those users connect again. No table changes.

Revision ID: d5e7f9a1b2c4
Revises: c4d6e8f0a1b3
Create Date: 2026-12-16

"""
from typing import Sequence, Union

from alembic import op

revision: str = "d5e7f9a1b2c4"
down_revision: Union[str, Sequence[str], None] = "c4d6e8f0a1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE connector_actions SET status = 'cancelled', updated_at = now() "
        "WHERE connector = 'google_calendar' AND status = 'pending'"
    )
    op.execute("DELETE FROM connector_credentials WHERE connector = 'google_calendar'")


def downgrade() -> None:
    # What was deleted cannot be brought back; nothing else changed.
    pass
