"""What the API reads and writes in the application database.

Every function takes the application's own session factory (see
`aipm_rag.app_database`) and nothing else that could reach a database. A
failure of the database is raised as `StorageUnavailable`, without the
driver's message, which can name a host and a user.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import UserDB
from aipm_rag.auth import Identity


class StorageUnavailable(Exception):
    """The application database could not be read or written."""


@dataclass(frozen=True)
class StoredUser:
    id: uuid.UUID
    email: str
    name: str | None


def remember_user(SessionLocal: sessionmaker | None, identity: Identity) -> StoredUser:
    """The stored user for a verified identity, created at first sight.

    A user is the Microsoft account (tenant and object ID), not the address:
    an address that changes keeps its user, and its latest value is kept.
    One statement, so two first requests at once make one user.
    """

    if SessionLocal is None:
        raise StorageUnavailable()

    statement = (
        insert(UserDB)
        .values(
            id=uuid.uuid4(),
            tenant_id=identity.tenant_id,
            object_id=identity.object_id,
            email=identity.email,
            name=identity.name,
        )
        .on_conflict_do_update(
            constraint="uq_users_identity",
            set_={"email": identity.email, "name": identity.name, "last_seen_at": func.now()},
        )
        .returning(UserDB.id, UserDB.email, UserDB.name)
    )

    try:
        with SessionLocal.begin() as session:
            row = session.execute(statement).one()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return StoredUser(id=row.id, email=row.email, name=row.name)
