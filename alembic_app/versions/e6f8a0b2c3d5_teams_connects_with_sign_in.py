"""teams connects with sign-in

Microsoft Teams is connected on Microsoft's own sign-in page and used
through Microsoft Graph from now on. Workflow addresses stored before this
are deleted, and the pending actions that would have used them are
cancelled, since a post to a workflow has other arguments: those users
connect again. No table changes.

Revision ID: e6f8a0b2c3d5
Revises: d5e7f9a1b2c4
Create Date: 2026-12-16

"""
from typing import Sequence, Union

from alembic import op

revision: str = "e6f8a0b2c3d5"
down_revision: Union[str, Sequence[str], None] = "d5e7f9a1b2c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE connector_actions SET status = 'cancelled', updated_at = now() "
        "WHERE connector = 'teams' AND status = 'pending'"
    )
    op.execute("DELETE FROM connector_credentials WHERE connector = 'teams'")


def downgrade() -> None:
    # What was deleted cannot be brought back; nothing else changed.
    pass
