"""Write a draft of this week's critical tasks from a saved schedule.

    python -m scripts.weekly_critical_digest

Loads one saved schedule, asks `POST /schedules` to compute the dates, and
writes the critical tasks that are open this week (Monday to Sunday,
Europe/Lisbon). The draft is the email a person reviews. Nothing is sent.

The account, the token and the address of the API are not chosen here. Set
them where Hermes already keeps its own settings, `~/.hermes/.env`:

    AIPM_API_URL=https://the-api
    AIPM_API_TOKEN=the-bearer-token
    AIPM_SAVED_SCHEDULE_ID=the-uuid

Values already in the environment win over that file. The token is never
printed. The draft is written to `AIPM_DIGEST_OUT` when that is set, and
always to stdout, so a scheduled run can deliver it locally.

Exit codes: 0 the draft was written, 2 a setting is missing, 1 the API
refused the call or the schedule could not be read.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LISBON = ZoneInfo("Europe/Lisbon")
DRAFT_LINE = "DRAFT — a person reviews this before it is sent."
SETTINGS = ("AIPM_API_URL", "AIPM_API_TOKEN", "AIPM_SAVED_SCHEDULE_ID")


def load_hermes_env(path: Path | None = None) -> None:
    """Fill any missing setting from `~/.hermes/.env`. Never overrides the environment."""

    path = path or Path.home() / ".hermes" / ".env"
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        os.environ.setdefault(key, value.strip().strip('"').strip("'"))


def week_containing(day: date) -> tuple[date, date]:
    """Monday and Sunday of the week that contains `day`."""

    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


def schedule_body(saved: dict) -> dict:
    """The `POST /schedules` body: the saved input, and nothing else."""

    body = {
        "start_date": saved["start_date"],
        "tasks": [
            {
                "id": task["id"],
                "name": task["name"],
                "duration_days": task["duration_days"],
                "depends_on": list(task.get("depends_on") or []),
            }
            for task in saved["tasks"]
        ],
    }
    holidays = list(saved.get("holidays") or [])
    if holidays:
        body["holidays"] = holidays
    return body


def critical_this_week(tasks: list[dict], monday: date, sunday: date) -> list[dict]:
    """Critical tasks whose dates overlap this week, in the schedule's order."""

    chosen = []
    for task in tasks:
        if not task.get("critical"):
            continue
        start = date.fromisoformat(task["start_date"])
        finish = date.fromisoformat(task["finish_date"])
        if finish < monday or start > sunday:
            continue
        chosen.append(task)
    return chosen


def draft(name: str, tasks: list[dict], monday: date, sunday: date) -> str:
    """The email a person reviews. It names the week and each critical task."""

    lines = [
        DRAFT_LINE,
        "",
        "This week's critical tasks",
        f"Schedule: {name}",
        f"Week of {monday.isoformat()} to {sunday.isoformat()}",
        "",
    ]
    if not tasks:
        lines.append("No critical task is open this week.")
    else:
        lines.append("Slipping one of these delays the project.")
        lines.append("")
        for task in tasks:
            lines.append(
                f"- {task['name']} ({task['id']}), {task['start_date']} to {task['finish_date']}"
            )
    lines.append("")
    return "\n".join(lines)


def fetch_json(url: str, token: str, method: str, body: dict | None = None) -> dict:
    """One API call. The token goes out on the request and is not kept in an error."""

    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            payload = json.load(error)
            problem = payload.get("error") or {}
            detail = problem.get("message") or problem.get("code") or ""
        except (json.JSONDecodeError, AttributeError, UnicodeError):
            detail = ""
        raise RuntimeError(f"{method} {url.split('?')[0]} answered {error.code}. {detail}".rstrip()) from None


def write_draft(text: str, destination: str | None) -> None:
    sys.stdout.write(text)
    if not destination:
        return
    path = Path(destination).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def main(argv: list[str] | None = None, fetch=fetch_json, today: date | None = None) -> int:
    del argv  # settings come from the environment, not from arguments
    load_hermes_env()
    missing = [name for name in SETTINGS if not os.environ.get(name, "").strip()]
    if missing:
        print("Set " + ", ".join(missing) + " in ~/.hermes/.env", file=sys.stderr)
        return 2

    base = os.environ["AIPM_API_URL"].rstrip("/")
    token = os.environ["AIPM_API_TOKEN"].strip()
    schedule_id = os.environ["AIPM_SAVED_SCHEDULE_ID"].strip()
    try:
        saved = fetch(f"{base}/saved-schedules/{schedule_id}", token, "GET")
        computed = fetch(f"{base}/schedules", token, "POST", schedule_body(saved))
        schedule = computed["schedule"]
        day = today or datetime.now(LISBON).date()
        monday, sunday = week_containing(day)
        text = draft(
            saved.get("name") or schedule_id,
            critical_this_week(schedule["tasks"], monday, sunday),
            monday,
            sunday,
        )
    except (KeyError, TypeError, ValueError, RuntimeError, urllib.error.URLError) as error:
        print(str(error) or "The schedule could not be read.", file=sys.stderr)
        return 1

    write_draft(text, os.environ.get("AIPM_DIGEST_OUT"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
