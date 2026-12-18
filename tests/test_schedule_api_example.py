"""The example client for the scheduler API (scripts/schedule_api_example.py),
run against a stand-in for urlopen that answers with the real scheduler."""

import io
import json
import os
import urllib.error

from aipm_rag import schedule as scheduling
from scripts import schedule_api_example as example


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def server(seen: list, token: str):
    """A urlopen that signs in, computes the schedule with the real code and signs out."""

    def fetch(request, timeout=None):
        method, path = request.get_method(), request.full_url.split("/api", 1)[1]
        body = json.loads(request.data) if request.data else None
        seen.append((method, path, request.get_header("Authorization")))

        if (method, path) == ("POST", "/auth/password-sessions"):
            return Reply(json.dumps({"token": token}).encode())

        if (method, path) == ("POST", "/schedules"):
            start, tasks, holidays = scheduling.parse_request(body)
            return Reply(json.dumps({"schedule": scheduling.build(tasks, start, holidays)}).encode())

        return Reply(b"")

    return fetch


def test_it_signs_in_asks_for_the_schedule_prints_it_and_signs_out():
    token, password = os.urandom(8).hex(), os.urandom(8).hex()
    seen, said = [], []
    settings = {"AIPM_API_URL": "https://x/api", "AIPM_API_EMAIL": "a@example.com", "AIPM_API_PASSWORD": password}

    assert example.main(environ=settings, out=said.append, fetch=server(seen, token)) == 0
    assert seen == [
        ("POST", "/auth/password-sessions", None),
        ("POST", "/schedules", f"Bearer {token}"),
        ("DELETE", "/auth/sessions/current", f"Bearer {token}"),
    ]
    assert said[0] == "2027-01-04 to 2027-02-04: 24 working days (32 calendar days)"
    assert said[1] == "Critical path: REQ -> DES -> BUILD -> TEST -> HAND"
    assert "Write the test plan" in said[2] and "10 days of slack" in said[2]
    assert password not in "".join(said) and token not in "".join(said)


def test_the_chart_marks_critical_tasks_and_shows_slack():
    schedule = {
        "duration_days": 4,
        "tasks": [
            {"name": "Design", "earliest_start": 1, "earliest_finish": 2, "critical": True, "slack_days": 0,
             "start_date": "2027-01-04", "finish_date": "2027-01-05"},
            {"name": "Docs", "earliest_start": 3, "earliest_finish": 3, "critical": False, "slack_days": 1,
             "start_date": "2027-01-06", "finish_date": "2027-01-06"},
            {"name": "Build", "earliest_start": 3, "earliest_finish": 4, "critical": True, "slack_days": 0,
             "start_date": "2027-01-06", "finish_date": "2027-01-07"},
        ],
    }

    assert example.text_chart(schedule).splitlines() == [
        "Design  |##  |  2027-01-04 to 2027-01-05, critical",
        "Docs    |  = |  2027-01-06 to 2027-01-06, 1 days of slack",
        "Build   |  ##|  2027-01-06 to 2027-01-07, critical",
    ]


def test_a_missing_setting_is_named_and_nothing_is_called():
    said = []

    assert example.main(environ={"AIPM_API_URL": "https://x/api"}, out=said.append, fetch=lambda *a, **k: 1 / 0) == 2
    assert "AIPM_API_EMAIL" in said[0]


def test_an_error_from_the_api_is_reported_without_a_traceback():
    def refuse(request, timeout=None):
        body = json.dumps({"error": {"code": "invalid_credentials", "message": "The address or password is wrong."}})
        raise urllib.error.HTTPError(request.full_url, 401, "", None, io.BytesIO(body.encode()))

    said = []
    settings = {"AIPM_API_URL": "https://x/api", "AIPM_API_EMAIL": "a@example.com", "AIPM_API_PASSWORD": os.urandom(8).hex()}

    assert example.main(environ=settings, out=said.append, fetch=refuse) == 1
    assert said == ["The API refused: 401 invalid_credentials: The address or password is wrong."]
