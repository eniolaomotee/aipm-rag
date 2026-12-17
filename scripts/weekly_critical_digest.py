"""Write a draft of this week's critical tasks from a saved schedule.

    python -m scripts.weekly_critical_digest

Loads one saved schedule, asks `POST /schedules` to compute the dates, and
writes the critical tasks that are open this week (Monday to Sunday,
Europe/Lisbon). The draft is the email a person reviews. Nothing is sent.

The account, the token and the address of the API are not chosen here. Set
them where Hermes already keeps its own settings, `~/.hermes/.env`:

    AIPM_API_URL=https://the-api
    AIPM_API_EMAIL=the-account
    AIPM_API_PASSWORD=its-password
    AIPM_SAVED_SCHEDULE_ID=the-uuid

With an address and a password the script signs in on every run and signs
out when it is done. A session lasts 7 days and is not extended by use, so
a pasted `AIPM_API_TOKEN` (still accepted in place of the two) stops
working after a week. Use an account made for this job, not a person's.

`AIPM_DIGEST_WEEK=next` reports the week after the current one, for a
Friday run that looks ahead; the default is `this`. `AIPM_DIGEST_TIMEZONE`
names the zone a week is counted in (default Europe/Lisbon).

Values already in the environment win over that file. The token and the
password are never printed, and are sent only over https (or to this
machine). The draft is written to `AIPM_DIGEST_OUT` when that is set, and
always to stdout, so a scheduled run can deliver it locally.

`AIPM_DIGEST_HAND_IN=on` also hands the draft to the API (`POST /digests`),
where an admin reads it on the site. It is for a run on a server, where
nobody can open a file. The account above must then be the one the API
names in `AIPM_DIGEST_ACCOUNT`. The draft is still written here first.

Exit codes: 0 the draft was written, 2 a setting is missing, 1 the API
refused the call, the schedule could not be read, or the draft could not
be handed in.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LISBON = ZoneInfo("Europe/Lisbon")
DRAFT_LINE = "DRAFT — a person reviews this before it is sent."
SETTINGS = ("AIPM_API_URL", "AIPM_SAVED_SCHEDULE_ID")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
HAND_IN_SETTING = "AIPM_DIGEST_HAND_IN"
# The API takes at most this many characters in one digest.
HAND_IN_MAX = 20_000
CUT_NOTE = "\n(The rest of this draft was left out: it was too long to hand in.)\n"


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


def setting(name: str) -> str:
    return os.environ.get(name, "").strip()


def zone() -> ZoneInfo:
    """The zone a week is counted in. An unknown name is a setting to correct."""

    name = setting("AIPM_DIGEST_TIMEZONE")

    if not name:
        return LISBON

    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        raise RuntimeError("AIPM_DIGEST_TIMEZONE is not a time zone, for example Europe/Paris.") from None


def safe_address(url: str) -> bool:
    """https, or this machine: a password or a token goes to it."""

    parts = urllib.parse.urlsplit(url)

    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS)


def sign_in(base: str, fetch) -> tuple[str, bool]:
    """The token to use, and whether this run created it and must end it."""

    token = setting("AIPM_API_TOKEN")

    if token:
        return token, False

    reply = fetch(
        f"{base}/auth/password-sessions", "", "POST",
        {"email": setting("AIPM_API_EMAIL"), "password": os.environ.get("AIPM_API_PASSWORD", "")},
    )

    return reply["token"], True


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
            # No header at all without a token: signing in is the one call made without one.
            **({"Authorization": f"Bearer {token}"} if token else {}),
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
            return json.loads(raw) if raw.strip() else {}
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


def hand_in_wanted() -> bool:
    return setting(HAND_IN_SETTING).lower() == "on"


def fitted(text: str) -> str:
    """The draft as the API will take it: whole, or cut at the end of a
    line with a note saying so."""

    if len(text) <= HAND_IN_MAX:
        return text

    kept = text[: HAND_IN_MAX - len(CUT_NOTE)]

    return kept[: kept.rfind("\n") + 1] + CUT_NOTE


def hand_in(kind: str, text: str, fetch=None) -> bool:
    """Give the draft to the API, in a session of its own that is ended
    afterwards. False when it could not be done; what went wrong is said
    in fixed words, with nothing of the reply, the address or the password."""

    fetch = fetch or fetch_json
    base = setting("AIPM_API_URL").rstrip("/")

    if not base or not safe_address(base):
        print("To hand the draft in, AIPM_API_URL must start with https://", file=sys.stderr)
        return False

    if not setting("AIPM_API_TOKEN") and not (setting("AIPM_API_EMAIL") and os.environ.get("AIPM_API_PASSWORD")):
        print("To hand the draft in, set AIPM_API_EMAIL with AIPM_API_PASSWORD.", file=sys.stderr)
        return False

    token, ours = None, False

    try:
        token, ours = sign_in(base, fetch)
        fetch(f"{base}/digests", token, "POST", {"kind": kind, "text": fitted(text)})
    except (KeyError, TypeError, ValueError, RuntimeError, urllib.error.URLError):
        print("The draft could not be handed to the API.", file=sys.stderr)
        return False
    finally:
        if ours and token:
            try:
                fetch(f"{base}/auth/sessions/current", token, "DELETE")
            except (RuntimeError, urllib.error.URLError, ValueError):
                pass  # it expires by itself

    return True


def main(argv: list[str] | None = None, fetch=fetch_json, today: date | None = None) -> int:
    del argv  # settings come from the environment, not from arguments
    load_hermes_env()
    missing = [name for name in SETTINGS if not setting(name)]

    if not setting("AIPM_API_TOKEN") and not (setting("AIPM_API_EMAIL") and os.environ.get("AIPM_API_PASSWORD")):
        missing.append("AIPM_API_EMAIL with AIPM_API_PASSWORD (or AIPM_API_TOKEN)")

    if missing:
        print("Set " + ", ".join(missing) + " in ~/.hermes/.env", file=sys.stderr)
        return 2

    base = setting("AIPM_API_URL").rstrip("/")
    schedule_id = setting("AIPM_SAVED_SCHEDULE_ID")
    ahead = setting("AIPM_DIGEST_WEEK").lower() or "this"

    if not safe_address(base):
        print("AIPM_API_URL must start with https://", file=sys.stderr)
        return 2

    if ahead not in ("this", "next"):
        print("AIPM_DIGEST_WEEK is this or next", file=sys.stderr)
        return 2

    token, ours = None, False

    try:
        day = today or datetime.now(zone()).date()
        token, ours = sign_in(base, fetch)
        saved = fetch(f"{base}/saved-schedules/{schedule_id}", token, "GET")
        computed = fetch(f"{base}/schedules", token, "POST", schedule_body(saved))
        schedule = computed["schedule"]
        monday, sunday = week_containing(day + timedelta(days=7 if ahead == "next" else 0))
        text = draft(
            saved.get("name") or schedule_id,
            critical_this_week(schedule["tasks"], monday, sunday),
            monday,
            sunday,
        )
    except (KeyError, TypeError, ValueError, RuntimeError, urllib.error.URLError) as error:
        # A KeyError's text is only the missing field's name; nothing here carries the password.
        if isinstance(error, RuntimeError):
            print(str(error), file=sys.stderr)
        elif isinstance(error, urllib.error.URLError):
            print("The API could not be reached.", file=sys.stderr)
        else:
            print("The schedule could not be read.", file=sys.stderr)
        return 1
    finally:
        if ours and token:
            try:
                fetch(f"{base}/auth/sessions/current", token, "DELETE")
            except (RuntimeError, urllib.error.URLError, ValueError):
                pass  # it expires by itself; the draft is what matters

    write_draft(text, os.environ.get("AIPM_DIGEST_OUT"))

    if hand_in_wanted() and not hand_in("critical", text, fetch):
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
