"""Call the scheduler API from your own code: sign in, send a task list, print
the dates, the critical path and a text Gantt chart.

    AIPM_API_URL=https://<host>/api AIPM_API_EMAIL=you@example.com \
    AIPM_API_PASSWORD=... python -m scripts.schedule_api_example

Standard library only, so it can be copied into any project. See
docs/developer-api.md.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date

EXAMPLE = {
    "start_date": "2027-01-04",
    "tasks": [
        {"id": "REQ", "name": "Gather requirements", "duration_days": 5, "depends_on": []},
        {"id": "DES", "name": "Design the solution", "duration_days": 5, "depends_on": ["REQ"]},
        {"id": "PLAN", "name": "Write the test plan", "duration_days": 3, "depends_on": ["REQ"]},
        {"id": "BUILD", "name": "Build the first release", "duration_days": 8, "depends_on": ["DES"]},
        {"id": "TEST", "name": "Test and fix", "duration_days": 4, "depends_on": ["BUILD", "PLAN"]},
        {"id": "HAND", "name": "Hand over and present", "duration_days": 2, "depends_on": ["TEST"]},
    ],
    "holidays": [],
}


class ApiError(RuntimeError):
    """The API answered with an error. Carries its status, code and message."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code = status, code


def call(base: str, method: str, path: str, body: dict | None = None, token: str | None = None, fetch=None):
    """One JSON request. -> the decoded body, or None for an empty one."""

    headers = {"Accept": "application/json"}

    if body is not None:
        headers["Content-Type"] = "application/json"

    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(
        base.rstrip("/") + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers=headers,
        method=method,
    )

    try:
        with (fetch or urllib.request.urlopen)(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        try:
            problem = json.loads(error.read()).get("error", {})
        except ValueError:
            problem = {}

        raise ApiError(error.code, str(problem.get("code", "error")), str(problem.get("message", ""))) from None

    return json.loads(raw) if raw else None


def text_chart(schedule: dict, width: int = 48) -> str:
    """The schedule as a text Gantt chart: one row per task, one column per
    working day (scaled to `width`), `#` for a critical task, `=` otherwise."""

    total = schedule["duration_days"]
    scale = min(1.0, width / total)
    label = max(len(task["name"]) for task in schedule["tasks"])
    rows = []

    for task in schedule["tasks"]:
        first = int((task["earliest_start"] - 1) * scale)
        last = max(first + 1, int(task["earliest_finish"] * scale))
        bar = " " * first + ("#" if task["critical"] else "=") * (last - first)
        slack = "critical" if task["critical"] else f"{task['slack_days']} days of slack"
        rows.append(f"{task['name']:<{label}}  |{bar:<{int(total * scale)}}|  {task['start_date']} to {task['finish_date']}, {slack}")

    return "\n".join(rows)


def main(environ=os.environ, out=print, fetch=None) -> int:
    try:
        base, email, password = (environ[name] for name in ("AIPM_API_URL", "AIPM_API_EMAIL", "AIPM_API_PASSWORD"))
    except KeyError as missing:
        out(f"Set {missing.args[0]}. See docs/developer-api.md.")
        return 2

    try:
        session = call(base, "POST", "/auth/password-sessions", {"email": email, "password": password}, fetch=fetch)
        token = session["token"]

        try:
            schedule = call(base, "POST", "/schedules", EXAMPLE, token=token, fetch=fetch)["schedule"]
        finally:
            call(base, "DELETE", "/auth/sessions/current", token=token, fetch=fetch)
    except ApiError as error:
        out(f"The API refused: {error}")
        return 1

    days = (date.fromisoformat(schedule["finish_date"]) - date.fromisoformat(schedule["start_date"])).days + 1
    out(f"{schedule['start_date']} to {schedule['finish_date']}: {schedule['duration_days']} working days ({days} calendar days)")
    out("Critical path: " + " -> ".join(schedule["critical_path"]))
    out(text_chart(schedule))

    return 0


if __name__ == "__main__":
    sys.exit(main())
