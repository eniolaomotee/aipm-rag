"""Saved schedules in the application database.

Every function takes the owner and puts it in the query, so a saved
schedule that is someone else's is simply not found. What is stored has
already been checked by `aipm_rag.schedule`; nothing here computes dates.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import SavedScheduleDB, UserDB
from aipm_rag.app_store import StorageUnavailable, _sessions

MAX_SAVED_SCHEDULES = 50


class SavedScheduleNotFound(Exception):
    """No such saved schedule, or it is not this user's."""


class SavedScheduleLimit(Exception):
    """The user already has as many as one user may keep."""


@dataclass(frozen=True)
class StoredSchedule:
    id: uuid.UUID
    name: str
    start_date: date
    created_at: datetime
    updated_at: datetime
    task_count: int
    # Filled when one is read or written, not when they are listed.
    tasks: list | None = None
    holidays: list | None = None


def _stored(row: SavedScheduleDB) -> StoredSchedule:
    return StoredSchedule(
        id=row.id, name=row.name, start_date=row.start_date, created_at=row.created_at,
        updated_at=row.updated_at, task_count=len(row.tasks), tasks=row.tasks, holidays=row.holidays,
    )


def create_saved_schedule(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, name: str, start: date, tasks: list, holidays: list
) -> StoredSchedule:
    try:
        with _sessions(SessionLocal).begin() as session:
            # The user's row is locked while counting, so two saves at once
            # cannot both be the fiftieth.
            session.execute(select(UserDB.id).where(UserDB.id == user_id).with_for_update())
            kept = session.scalar(
                select(func.count(SavedScheduleDB.id)).where(SavedScheduleDB.user_id == user_id)
            )

            if kept >= MAX_SAVED_SCHEDULES:
                raise SavedScheduleLimit()

            row = session.scalars(
                insert(SavedScheduleDB)
                .values(id=uuid.uuid4(), user_id=user_id, name=name, start_date=start, tasks=tasks, holidays=holidays)
                .returning(SavedScheduleDB)
            ).one()

            return _stored(row)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def list_saved_schedules(SessionLocal: sessionmaker | None, user_id: uuid.UUID) -> list[StoredSchedule]:
    """The user's saved schedules without their tasks, most recently
    updated first."""

    statement = (
        select(
            SavedScheduleDB.id, SavedScheduleDB.name, SavedScheduleDB.start_date,
            SavedScheduleDB.created_at, SavedScheduleDB.updated_at,
            func.jsonb_array_length(SavedScheduleDB.tasks).label("task_count"),
        )
        .where(SavedScheduleDB.user_id == user_id)
        .order_by(SavedScheduleDB.updated_at.desc(), SavedScheduleDB.id.desc())
        .limit(MAX_SAVED_SCHEDULES)
    )

    try:
        with _sessions(SessionLocal)() as session:
            return [
                StoredSchedule(
                    id=row.id, name=row.name, start_date=row.start_date, created_at=row.created_at,
                    updated_at=row.updated_at, task_count=row.task_count,
                )
                for row in session.execute(statement)
            ]
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def get_saved_schedule(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, schedule_id: uuid.UUID
) -> StoredSchedule:
    statement = select(SavedScheduleDB).where(
        SavedScheduleDB.id == schedule_id, SavedScheduleDB.user_id == user_id
    )

    try:
        with _sessions(SessionLocal)() as session:
            row = session.scalars(statement).one_or_none()

            if row is None:
                raise SavedScheduleNotFound()

            return _stored(row)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def replace_saved_schedule(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, schedule_id: uuid.UUID,
    name: str, start: date, tasks: list, holidays: list,
) -> StoredSchedule:
    """Everything but its id, its owner and when it was created."""

    statement = (
        update(SavedScheduleDB)
        .where(SavedScheduleDB.id == schedule_id, SavedScheduleDB.user_id == user_id)
        .values(name=name, start_date=start, tasks=tasks, holidays=holidays, updated_at=func.now())
        .returning(SavedScheduleDB)
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            row = session.scalars(statement).one_or_none()

            if row is None:
                raise SavedScheduleNotFound()

            return _stored(row)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def delete_saved_schedule(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, schedule_id: uuid.UUID
) -> None:
    statement = delete(SavedScheduleDB).where(
        SavedScheduleDB.id == schedule_id, SavedScheduleDB.user_id == user_id
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            deleted = session.execute(statement).rowcount
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if not deleted:
        raise SavedScheduleNotFound()
