"""Schedules: when each task of a project can start and finish, and which
tasks cannot slip, computed by the critical path method.

Everything here is arithmetic on what the caller sent. No model is asked and
nothing is stored. The model is used elsewhere (`workflows`) only to turn what
a user typed into a task list, which is then checked and scheduled here like
any other.

Days are working days, Monday to Friday, numbered from 1 on the project's
first day; holidays are not known. Every dependency is finish-to-start with no
lag: a task starts on the working day after the last task it depends on
finishes.

Messages of `InvalidSchedule` are shown to the caller. They are written here
from task ids, which are checked to be short and plain before any is quoted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

MAX_TASKS = 60
MAX_NAME_CHARACTERS = 120
MAX_DURATION_DAYS = 365
MAX_DEPENDENCIES = 20
CALENDAR = "weekdays"

_ID = re.compile(r"[A-Za-z0-9_-]{1,12}")
_TASK_KEYS = {"id", "name", "duration_days", "depends_on"}
_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class InvalidSchedule(ValueError):
    """The tasks cannot be scheduled. The message says what to correct."""


@dataclass(frozen=True)
class Task:
    id: str
    name: str
    duration_days: int
    depends_on: tuple[str, ...] = ()


def parse_date(value: object, field: str = "start_date") -> date:
    if not isinstance(value, str):
        raise InvalidSchedule(f"{field}: must be a date in the form YYYY-MM-DD")

    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise InvalidSchedule(f"{field}: must be a date in the form YYYY-MM-DD") from None


def parse_tasks(value: object) -> list[Task]:
    """The tasks of a request, checked one field at a time. Positions in a
    message are counted from 0, as in `invalid_request`."""

    if not isinstance(value, list) or not 1 <= len(value) <= MAX_TASKS:
        raise InvalidSchedule(f"Give between 1 and {MAX_TASKS} tasks.")

    tasks = []

    for position, item in enumerate(value):
        where = f"tasks.{position}"

        if not isinstance(item, dict):
            raise InvalidSchedule(f"{where}: must be an object")

        unknown = sorted(str(key)[:20] for key in set(item) - _TASK_KEYS)

        if unknown:
            raise InvalidSchedule(f"{where}: unknown field")

        identifier, name, duration = item.get("id"), item.get("name"), item.get("duration_days")
        depends_on = item.get("depends_on", [])

        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            raise InvalidSchedule(
                f"{where}.id: must be 1 to 12 letters, digits, hyphens or underscores"
            )

        if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME_CHARACTERS:
            raise InvalidSchedule(
                f"{where}.name: must not be blank and at most {MAX_NAME_CHARACTERS} characters"
            )

        if type(duration) is not int or not 1 <= duration <= MAX_DURATION_DAYS:
            raise InvalidSchedule(
                f"{where}.duration_days: must be between 1 and {MAX_DURATION_DAYS}"
            )

        if (
            not isinstance(depends_on, list)
            or len(depends_on) > MAX_DEPENDENCIES
            or not all(isinstance(other, str) and _ID.fullmatch(other) for other in depends_on)
        ):
            raise InvalidSchedule(
                f"{where}.depends_on: must be a list of at most {MAX_DEPENDENCIES} task ids"
            )

        tasks.append(Task(identifier, name.strip(), duration, tuple(dict.fromkeys(depends_on))))

    return tasks


def parse_request(payload: object) -> tuple[date, list[Task]]:
    """`{"start_date": ..., "tasks": [...]}` and nothing else."""

    if not isinstance(payload, dict):
        raise InvalidSchedule("The request must be an object with start_date and tasks.")

    if set(payload) - {"start_date", "tasks"}:
        raise InvalidSchedule("Only start_date and tasks are accepted.")

    return parse_date(payload.get("start_date")), parse_tasks(payload.get("tasks"))


def first_working_day(day: date) -> date:
    """`day`, or the Monday after it when it falls on a weekend."""

    while day.weekday() >= 5:
        day += timedelta(days=1)

    return day


def working_day(start: date, number: int) -> date:
    """The date of working day `number`, `start` (a working day) being 1."""

    weeks, rest = divmod(number - 1, 5)
    day = start + timedelta(weeks=weeks)

    while rest:
        day += timedelta(days=1)

        if day.weekday() < 5:
            rest -= 1

    return day


def _ordered(tasks: list[Task]) -> list[Task]:
    """The tasks with each after those it depends on, otherwise in the order
    given. Raises InvalidSchedule for a duplicate id, a dependency on no
    task, or a loop."""

    by_id: dict[str, Task] = {}

    for task in tasks:
        if task.id in by_id:
            raise InvalidSchedule(f'Two tasks have the id "{task.id}".')
        by_id[task.id] = task

    for task in tasks:
        for other in task.depends_on:
            if other == task.id:
                raise InvalidSchedule(f'Task "{task.id}" depends on itself.')
            if other not in by_id:
                raise InvalidSchedule(
                    f'Task "{task.id}" depends on "{other}", which is not in the list.'
                )

    placed: dict[str, Task] = {}
    waiting = list(tasks)

    while waiting:
        ready = [task for task in waiting if all(other in placed for other in task.depends_on)]

        if not ready:
            first, second = _loop(waiting, by_id)
            raise InvalidSchedule(
                f'Tasks "{first}" and "{second}" depend on each other, directly or through '
                "other tasks."
            )

        for task in ready:
            placed[task.id] = task

        waiting = [task for task in waiting if task.id not in placed]

    return list(placed.values())


def _loop(waiting: list[Task], by_id: dict[str, Task]) -> tuple[str, str]:
    """Two tasks of one loop among `waiting`, none of which can be placed."""

    stuck = {task.id for task in waiting}
    current = waiting[0].id
    seen: list[str] = []

    # Every stuck task depends on a stuck task, so this walk must come back
    # to a task it has seen: that stretch is a loop.
    while current not in seen:
        seen.append(current)
        current = next(other for other in by_id[current].depends_on if other in stuck)

    loop = seen[seen.index(current):]

    return loop[0], loop[1] if len(loop) > 1 else loop[0]


def build(tasks: list[Task], start: date) -> dict:
    """The schedule of `tasks` from `start`, in the shape the API returns."""

    if not 1 <= len(tasks) <= MAX_TASKS:
        raise InvalidSchedule(f"Give between 1 and {MAX_TASKS} tasks.")

    ordered = _ordered(tasks)
    start = first_working_day(start)
    earliest: dict[str, tuple[int, int]] = {}

    for task in ordered:
        begins = max((earliest[other][1] for other in task.depends_on), default=0) + 1
        earliest[task.id] = (begins, begins + task.duration_days - 1)

    length = max(finish for _, finish in earliest.values())
    followers: dict[str, list[str]] = {task.id: [] for task in ordered}

    for task in ordered:
        for other in task.depends_on:
            followers[other].append(task.id)

    latest: dict[str, tuple[int, int]] = {}

    for task in reversed(ordered):
        ends = min((latest[other][0] for other in followers[task.id]), default=length + 1) - 1
        latest[task.id] = (ends - task.duration_days + 1, ends)

    scheduled = []

    for task in ordered:
        (earliest_start, earliest_finish), (latest_start, latest_finish) = (
            earliest[task.id], latest[task.id],
        )
        scheduled.append({
            "id": task.id,
            "name": task.name,
            "duration_days": task.duration_days,
            "depends_on": list(task.depends_on),
            "start_date": working_day(start, earliest_start).isoformat(),
            "finish_date": working_day(start, earliest_finish).isoformat(),
            "earliest_start": earliest_start,
            "earliest_finish": earliest_finish,
            "latest_start": latest_start,
            "latest_finish": latest_finish,
            "slack_days": latest_start - earliest_start,
            "critical": latest_start == earliest_start,
        })

    return {
        "start_date": start.isoformat(),
        "finish_date": working_day(start, length).isoformat(),
        "duration_days": length,
        "tasks": scheduled,
        "critical_path": _critical_path(scheduled, length),
        "calendar": CALENDAR,
    }


def _critical_path(scheduled: list[dict], length: int) -> list[str]:
    """One longest chain, from a first task to a last: where two are equally
    long, the one whose tasks come first in the list."""

    by_id = {task["id"]: task for task in scheduled}
    current = next(task for task in scheduled if task["critical"] and task["earliest_finish"] == length)
    path = [current["id"]]

    while current["earliest_start"] > 1:
        current = next(
            by_id[other] for other in current["depends_on"]
            if by_id[other]["earliest_finish"] == current["earliest_start"] - 1
        )
        path.insert(0, current["id"])

    return path


def _long_date(iso: str) -> str:
    day = date.fromisoformat(iso)

    return f"{_WEEKDAYS[day.weekday()]} {day.day} {_MONTHS[day.month - 1]} {day.year}"


def _short_date(iso: str) -> str:
    day = date.fromisoformat(iso)

    return f"{day.day} {_MONTHS[day.month - 1][:3]}"


def _days(number: int) -> str:
    return f"{number} working day{'' if number == 1 else 's'}"


def describe(schedule: dict) -> str:
    """The schedule in words. Fixed sentences around its own values."""

    tasks = schedule["tasks"]
    names = {task["id"]: task["name"] for task in tasks}
    lines = [
        f"Your project runs from {_long_date(schedule['start_date'])} to "
        f"{_long_date(schedule['finish_date'])}: {_days(schedule['duration_days'])}.",
        "",
        "Critical path: " + " → ".join(names[identifier] for identifier in schedule["critical_path"])
        + ". A delay to any of these delays the finish by the same amount.",
    ]
    others = [task for task in tasks if task["critical"] and task["id"] not in schedule["critical_path"]]

    if others:
        lines.append(
            "Also with no room to slip: " + ", ".join(task["name"] for task in others) + "."
        )

    loose = [task for task in tasks if not task["critical"]]
    lines.append("")

    if loose:
        lines.append("Tasks that can slip without delaying the finish:")
        lines.extend(f"- {task['name']}: up to {_days(task['slack_days'])}" for task in loose)
    else:
        lines.append("No task has room to slip: every one is on a longest chain.")

    lines.extend(["", "Tasks:"])
    lines.extend(
        f"{position}. {task['name']} ({task['id']}): {_short_date(task['start_date'])} to "
        f"{_short_date(task['finish_date'])}, {_days(task['duration_days'])}"
        + (
            ", after " + ", ".join(names[other] for other in task["depends_on"])
            if task["depends_on"] else ""
        )
        for position, task in enumerate(tasks, start=1)
    )
    lines.extend(["", "Working days are Monday to Friday; holidays are not counted."])

    return "\n".join(lines)
