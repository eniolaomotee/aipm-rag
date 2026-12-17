"""Digests in the application database: drafts handed in by the scheduled
jobs (docs/hermes.md), kept so that an admin can read them.

A digest belongs to no user. Who may hand one in and who may read them is
decided by the routes (`aipm_rag.api_digests`); nothing here checks it.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import DigestDB
from aipm_rag.app_store import StorageUnavailable, _sessions

# How many of each kind are kept; handing in one more deletes the oldest.
KEPT_PER_KIND = 30
# How many `list_digests` returns at most.
LISTED = 20


@dataclass(frozen=True)
class StoredDigest:
    id: uuid.UUID
    kind: str
    text: str
    created_at: datetime


def _stored(row: DigestDB) -> StoredDigest:
    return StoredDigest(id=row.id, kind=row.kind, text=row.text, created_at=row.created_at)


def add_digest(SessionLocal: sessionmaker | None, kind: str, body: str) -> StoredDigest:
    """Store a draft, then delete all but the newest `KEPT_PER_KIND` of its kind."""

    newest = (
        select(DigestDB.id)
        .where(DigestDB.kind == kind)
        .order_by(DigestDB.created_at.desc(), DigestDB.id.desc())
        .limit(KEPT_PER_KIND)
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            # One hand-in of a kind at a time, so two at once cannot both
            # count the same rows and leave one too many.
            session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"digests:{kind}"})
            row = session.scalars(
                insert(DigestDB).values(id=uuid.uuid4(), kind=kind, text=body).returning(DigestDB)
            ).one()
            stored = _stored(row)
            session.execute(delete(DigestDB).where(DigestDB.kind == kind, DigestDB.id.not_in(newest)))

            return stored
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def list_digests(SessionLocal: sessionmaker | None, kind: str | None = None) -> list[StoredDigest]:
    """The newest digests, most recent first; of one kind when `kind` is given."""

    statement = select(DigestDB).order_by(DigestDB.created_at.desc(), DigestDB.id.desc()).limit(LISTED)

    if kind is not None:
        statement = statement.where(DigestDB.kind == kind)

    try:
        with _sessions(SessionLocal)() as session:
            return [_stored(row) for row in session.scalars(statement)]
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error
