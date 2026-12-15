"""The weekly critical-task draft. No API and no token: the calls are stood in."""

from datetime import date

from scripts.weekly_critical_digest import (
    critical_this_week,
    draft,
    main,
    schedule_body,
    week_containing,
)

MONDAY = date(2026, 12, 14)
SUNDAY = date(2026, 12, 20)

SAVED = {
    "id": "saved-1",
    "name": "Capstone plan",
    "start_date": "2026-12-01",
    "tasks": [
        {"id": "A", "name": "Finish the sign-in form", "duration_days": 3, "depends_on": []},
        {"id": "B", "name": "Write the test plan", "duration_days": 2, "depends_on": ["A"]},
    ],
    "holidays": ["2026-12-25"],
}

TASKS = [
    {"id": "A", "name": "Finish the sign-in form", "critical": True,
     "start_date": "2026-12-15", "finish_date": "2026-12-17"},
    {"id": "B", "name": "Write the test plan", "critical": False,
     "start_date": "2026-12-18", "finish_date": "2026-12-19"},
    {"id": "C", "name": "Sketch the columns", "critical": True,
     "start_date": "2026-12-21", "finish_date": "2026-12-22"},
    {"id": "D", "name": "Draft the sprint goal", "critical": True,
     "start_date": "2026-12-08", "finish_date": "2026-12-11"},
]


def test_the_week_runs_monday_to_sunday():
    assert week_containing(date(2026, 12, 15)) == (MONDAY, SUNDAY)
    assert week_containing(MONDAY) == (MONDAY, SUNDAY)
    assert week_containing(SUNDAY) == (MONDAY, SUNDAY)


def test_only_critical_tasks_open_this_week_are_kept():
    chosen = critical_this_week(TASKS, MONDAY, SUNDAY)

    assert [task["id"] for task in chosen] == ["A"]


def test_the_draft_names_the_schedule_and_the_task_and_is_not_sent():
    text = draft("Capstone plan", critical_this_week(TASKS, MONDAY, SUNDAY), MONDAY, SUNDAY)

    assert text.startswith("DRAFT — a person reviews this before it is sent.")
    assert "This week's critical tasks" in text
    assert "Capstone plan" in text
    assert "Finish the sign-in form (A), 2026-12-15 to 2026-12-17" in text
    assert "Write the test plan" not in text
    assert "Sketch the columns" not in text


def test_an_empty_week_still_writes_the_draft():
    text = draft("Capstone plan", [], MONDAY, SUNDAY)

    assert "No critical task is open this week." in text


def test_the_request_is_the_saved_input():
    assert schedule_body(SAVED) == {
        "start_date": "2026-12-01",
        "tasks": SAVED["tasks"],
        "holidays": ["2026-12-25"],
    }


def test_the_script_loads_the_saved_schedule_and_posts_it(monkeypatch, capsys, tmp_path):
    seen = []

    def fetch(url, token, method, body=None):
        seen.append((url, token, method, body))
        if method == "GET":
            return SAVED
        return {"schedule": {"tasks": TASKS}}

    monkeypatch.setenv("AIPM_API_URL", "https://api.example")
    monkeypatch.setenv("AIPM_API_TOKEN", "secret-token")
    monkeypatch.setenv("AIPM_SAVED_SCHEDULE_ID", "saved-1")
    monkeypatch.setenv("AIPM_DIGEST_OUT", str(tmp_path / "weekly-critical.md"))

    assert main(fetch=fetch, today=date(2026, 12, 15)) == 0

    assert seen[0][0] == "https://api.example/saved-schedules/saved-1"
    assert seen[0][2] == "GET"
    assert seen[1][0] == "https://api.example/schedules"
    assert seen[1][1] == "secret-token"
    assert seen[1][3]["start_date"] == "2026-12-01"
    text = (tmp_path / "weekly-critical.md").read_text()
    assert text == capsys.readouterr().out
    assert "secret-token" not in text


def test_a_missing_setting_is_refused_before_any_call(monkeypatch, capsys):
    monkeypatch.delenv("AIPM_API_URL", raising=False)
    monkeypatch.delenv("AIPM_API_TOKEN", raising=False)
    monkeypatch.delenv("AIPM_SAVED_SCHEDULE_ID", raising=False)

    def fetch(*_args, **_kwargs):
        raise AssertionError("no call")

    assert main(fetch=fetch, today=date(2026, 12, 15)) == 2
    assert "AIPM_API_TOKEN" in capsys.readouterr().err
