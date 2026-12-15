"""The saved-schedule routes: keep, list, open, replace and delete one's own.

A saved schedule is a schedule's input under a name. It is accepted only
if `aipm_rag.schedule` can schedule it, so one that was saved can always be
opened. The owner comes from the verified token and from nowhere else.

Failures are raised and turned into the API's error shape by the handlers in
`aipm_rag.api`.
"""

from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool

from aipm_rag.api_conversations import current_user, timestamp
from aipm_rag.app_models import SAVED_SCHEDULE_NAME_MAX_LENGTH
from aipm_rag.app_store import as_uuid
from aipm_rag.saved_schedule_store import (
    SavedScheduleNotFound,
    StoredSchedule,
    create_saved_schedule,
    delete_saved_schedule,
    get_saved_schedule,
    list_saved_schedules,
    replace_saved_schedule,
)
from aipm_rag.schedule import InvalidSchedule, build, parse_date, parse_holidays, parse_tasks

_FIELDS = {"name", "start_date", "tasks", "holidays"}


def parse_saved(payload: object) -> tuple[str, object, list, list]:
    """The name, start date, tasks and holidays to store, checked: what
    comes back can be scheduled."""

    if not isinstance(payload, dict):
        raise InvalidSchedule("The request must be an object with name, start_date and tasks.")

    if set(payload) - _FIELDS:
        raise InvalidSchedule("Only name, start_date, tasks and holidays are accepted.")

    name = payload.get("name")

    if not isinstance(name, str) or not name.strip() or len(name.strip()) > SAVED_SCHEDULE_NAME_MAX_LENGTH:
        raise InvalidSchedule(
            f"name: must not be blank and at most {SAVED_SCHEDULE_NAME_MAX_LENGTH} characters"
        )

    start = parse_date(payload.get("start_date"))
    tasks = parse_tasks(payload.get("tasks"))
    holidays = parse_holidays(payload.get("holidays"))
    # Refuses a loop, an unknown dependency and a list of the wrong size.
    build(tasks, start, holidays)

    return (
        name.strip(),
        start,
        [
            {"id": task.id, "name": task.name, "duration_days": task.duration_days,
             "depends_on": list(task.depends_on)}
            for task in tasks
        ],
        sorted(day.isoformat() for day in holidays),
    )


def summary_body(saved: StoredSchedule) -> dict:
    return {
        "id": str(saved.id),
        "name": saved.name,
        "start_date": saved.start_date.isoformat(),
        "task_count": saved.task_count,
        "created_at": timestamp(saved.created_at),
        "updated_at": timestamp(saved.updated_at),
    }


def saved_body(saved: StoredSchedule) -> dict:
    return {
        "id": str(saved.id),
        "name": saved.name,
        "start_date": saved.start_date.isoformat(),
        "tasks": saved.tasks,
        "holidays": saved.holidays,
        "created_at": timestamp(saved.created_at),
        "updated_at": timestamp(saved.updated_at),
    }


def _id_of(value: str):
    """An identifier that is not a UUID names nothing: the route's 404."""

    identifier = as_uuid(value)

    if identifier is None:
        raise SavedScheduleNotFound()

    return identifier


async def _payload(request: Request) -> object:
    try:
        return await request.json()
    except ValueError:
        raise InvalidSchedule("The request must be JSON with name, start_date and tasks.") from None


def register(app: FastAPI) -> None:
    """Add the saved-schedule routes to `app`, directly on the application
    like the conversation routes."""

    @app.post("/saved-schedules", status_code=201)
    async def save(request: Request):
        """Keep a schedule's input in the caller's account."""

        name, start, tasks, holidays = parse_saved(await _payload(request))

        def store():
            user = current_user(request)

            return create_saved_schedule(request.app.state.storage, user.id, name, start, tasks, holidays)

        return saved_body(await run_in_threadpool(store))


    @app.get("/saved-schedules")
    def list_own(request: Request):
        """The caller's saved schedules, most recently updated first."""

        user = current_user(request)

        return {
            "saved_schedules": [
                summary_body(saved) for saved in list_saved_schedules(request.app.state.storage, user.id)
            ]
        }


    @app.get("/saved-schedules/{schedule_id}")
    def read(schedule_id: str, request: Request):
        identifier = _id_of(schedule_id)
        user = current_user(request)

        return saved_body(get_saved_schedule(request.app.state.storage, user.id, identifier))


    @app.put("/saved-schedules/{schedule_id}")
    async def replace(schedule_id: str, request: Request):
        """Replace the name, start date, tasks and holidays of one."""

        identifier = _id_of(schedule_id)
        name, start, tasks, holidays = parse_saved(await _payload(request))

        def store():
            user = current_user(request)

            return replace_saved_schedule(
                request.app.state.storage, user.id, identifier, name, start, tasks, holidays
            )

        return saved_body(await run_in_threadpool(store))


    @app.delete("/saved-schedules/{schedule_id}", status_code=204)
    def remove(schedule_id: str, request: Request):
        identifier = _id_of(schedule_id)
        user = current_user(request)

        delete_saved_schedule(request.app.state.storage, user.id, identifier)

        return Response(status_code=204)
