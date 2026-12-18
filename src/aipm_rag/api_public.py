"""The scheduler without sign-in: `POST /public/schedules`.

For another developer's program or page. It is `POST /schedules` and nothing
more: arithmetic on the task list in the request. No model is asked, nothing
is stored, no account or document is read, so there is nothing here to steal
and the only thing a caller can spend is this server's time. That is bounded
three ways: the body's size, the scheduler's own limits (60 tasks), and a
number of requests per calling address.

Off unless `AIPM_PUBLIC_SCHEDULES=on`. See docs/developer-api.md.
"""

from __future__ import annotations

import json
import os

from fastapi import FastAPI, Request
from starlette.responses import Response

from aipm_rag.api_sign_in import AttemptLimiter, admit, client_of
from aipm_rag.schedule import InvalidSchedule
from aipm_rag.schedule import build as build_schedule
from aipm_rag.schedule import parse_request as parse_schedule_request

SETTING = "AIPM_PUBLIC_SCHEDULES"
PATH = "/public/schedules"

# One calling address, in any minute.
REQUESTS_PER_MINUTE = 60
MAX_BODY_BYTES = 64 * 1024

# Any page may call it: it reads no cookie and takes no token, so there is
# nothing of a signed-in user's that another origin could reach through it.
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "600",
}

EXAMPLE = {
    "start_date": "2027-01-04",
    "tasks": [
        {"id": "A", "name": "Design", "duration_days": 5, "depends_on": []},
        {"id": "B", "name": "Build", "duration_days": 10, "depends_on": ["A"]},
        {"id": "C", "name": "Docs", "duration_days": 3, "depends_on": ["A"]},
        {"id": "D", "name": "Test", "duration_days": 4, "depends_on": ["B", "C"]},
    ],
    "holidays": [],
}


class PublicSchedulesConfigurationError(RuntimeError):
    """The setting is neither on nor off. Names the setting, not its value."""


def enabled(environ=os.environ) -> bool:
    """Whether the open scheduler is switched on. Off unless the setting says so."""

    value = environ.get(SETTING, "").strip().lower()

    if value in ("", "off", "0", "false", "no"):
        return False

    if value in ("on", "1", "true", "yes"):
        return True

    raise PublicSchedulesConfigurationError(f"{SETTING} must be on or off.")


def register(app: FastAPI, limiter: AttemptLimiter | None = None) -> None:
    limiter = limiter or AttemptLimiter(REQUESTS_PER_MINUTE, period_s=60)

    @app.get(PATH)
    def describe_public_schedules():
        """What to send, for someone who opens the address in a browser."""

        return {
            "use": f"POST a JSON body to this address. No sign-in. At most {REQUESTS_PER_MINUTE} requests a minute.",
            "request": {
                "start_date": "YYYY-MM-DD",
                "tasks": "1 to 60 of {id, name, duration_days (working days, 1 to 365), depends_on (ids)}",
                "holidays": "optional list of YYYY-MM-DD",
            },
            "response": "{schedule: {start_date, finish_date, duration_days, critical_path, tasks}}",
            "example_request": EXAMPLE,
        }

    @app.post(PATH)
    async def compute_public_schedule(request: Request):
        """A schedule with its critical path, computed from a task list.
        The same answer as `POST /schedules`, without a session."""

        admit((limiter, client_of(request)))

        declared = request.headers.get("content-length", "")

        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            raise InvalidSchedule("The request is too large.")

        body = await request.body()

        if len(body) > MAX_BODY_BYTES:
            raise InvalidSchedule("The request is too large.")

        try:
            payload = json.loads(body)
        except ValueError:
            raise InvalidSchedule("The request must be JSON with start_date and tasks.") from None

        start, tasks, holidays = parse_schedule_request(payload)

        return {"schedule": build_schedule(tasks, start, holidays)}

    @app.middleware("http")
    async def open_to_any_page(request: Request, call_next):
        # Added last, so it runs first: a browser's preflight for this one
        # path is answered here, before the site's own CORS rule, which
        # allows only the site's page.
        if request.url.path != PATH:
            return await call_next(request)

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=CORS_HEADERS)

        response = await call_next(request)
        response.headers.update(CORS_HEADERS)

        return response
