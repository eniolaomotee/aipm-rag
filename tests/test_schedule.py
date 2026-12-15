"""Schedules and the critical path: the arithmetic, the route that computes a
schedule from a task list, and the workflow that collects the tasks in a
conversation.

The arithmetic is the server's. In the workflow the model only reads a task
list out of the replies (scripted here), and that list is checked and
scheduled like any other.
"""

import json
from datetime import date, timedelta

import pytest

from aipm_rag.schedule import (
    MAX_TASKS,
    InvalidSchedule,
    Task,
    build,
    describe,
    first_working_day,
    parse_request,
    parse_tasks,
    working_day,
)
from aipm_rag.workflows import NO_TASKS, NOTE_SCHEMA, NOTICE, TASKS_SCHEMA, find, reply_to, started
from test_assistant import CHARTER_QUESTION, CONFIG, chunk_of, corpus, pipeline, read_only  # noqa: F401
from test_conversations import ALICE, BOB
from test_workflows import OWN_QUESTION, ask, cited, detail, note, serve, start  # noqa: F401

SCHEDULING = find("project_schedule")
MONDAY = date(2026, 1, 5)

# Design (5) -> Build (10) -> Test (4), with Docs (3) after Design beside Build.
TASKS = [
    {"id": "A", "name": "Design", "duration_days": 5, "depends_on": []},
    {"id": "B", "name": "Build", "duration_days": 10, "depends_on": ["A"]},
    {"id": "C", "name": "Docs", "duration_days": 3, "depends_on": ["A"]},
    {"id": "D", "name": "Test", "duration_days": 4, "depends_on": ["B", "C"]},
]
REPLIES = ("5 January 2026", "Design, 5 days\nBuild, 10 days\nDocs, 3 days\nTest, 4 days",
           "Build and Docs wait for Design. Test waits for Build and Docs.")
READ = {"start_date": "2026-01-05", "tasks": TASKS, "unclear_tasks": [], "unknown_dependencies": []}


def schedule_of(tasks=TASKS, start=MONDAY):
    return build(parse_tasks(tasks), start)


def by_id(schedule):
    return {task["id"]: task for task in schedule["tasks"]}


# --- The arithmetic ----------------------------------------------------------------

def test_the_schedule_of_a_small_project():
    schedule = schedule_of()
    tasks = by_id(schedule)

    assert schedule["duration_days"] == 19
    assert (schedule["start_date"], schedule["finish_date"]) == ("2026-01-05", "2026-01-29")
    assert schedule["critical_path"] == ["A", "B", "D"]
    assert schedule["calendar"] == "weekdays"
    assert [(t["earliest_start"], t["earliest_finish"]) for t in schedule["tasks"]] == [
        (1, 5), (6, 15), (6, 8), (16, 19),
    ]
    assert (tasks["C"]["latest_start"], tasks["C"]["latest_finish"], tasks["C"]["slack_days"]) == (13, 15, 7)
    assert [t["critical"] for t in schedule["tasks"]] == [True, True, False, True]
    # Dates skip the weekends.
    assert (tasks["B"]["start_date"], tasks["B"]["finish_date"]) == ("2026-01-12", "2026-01-23")
    assert set(tasks["A"]) == {
        "id", "name", "duration_days", "depends_on", "start_date", "finish_date", "earliest_start",
        "earliest_finish", "latest_start", "latest_finish", "slack_days", "critical",
    }


def test_every_task_holds_the_rules_of_the_method():
    """Checked on a wider project by the definitions, not by known numbers."""

    tasks = [
        {"id": "T1", "name": "a", "duration_days": 3},
        {"id": "T2", "name": "b", "duration_days": 7, "depends_on": ["T1"]},
        {"id": "T3", "name": "c", "duration_days": 2, "depends_on": ["T1"]},
        {"id": "T4", "name": "d", "duration_days": 6, "depends_on": ["T3"]},
        {"id": "T5", "name": "e", "duration_days": 1, "depends_on": ["T2", "T4"]},
        {"id": "T6", "name": "f", "duration_days": 4},
        {"id": "T7", "name": "g", "duration_days": 9, "depends_on": ["T6", "T3"]},
    ]
    schedule = schedule_of(tasks)
    found = by_id(schedule)

    for task in schedule["tasks"]:
        assert task["earliest_finish"] - task["earliest_start"] + 1 == task["duration_days"]
        assert task["latest_finish"] - task["latest_start"] + 1 == task["duration_days"]
        assert task["slack_days"] == task["latest_start"] - task["earliest_start"] >= 0
        assert task["critical"] is (task["slack_days"] == 0)
        assert task["latest_finish"] <= schedule["duration_days"]
        for other in task["depends_on"]:
            assert found[other]["earliest_finish"] < task["earliest_start"]
            assert found[other]["latest_finish"] < task["latest_start"]

    path = [found[identifier] for identifier in schedule["critical_path"]]
    assert all(task["critical"] for task in path)
    assert sum(task["duration_days"] for task in path) == schedule["duration_days"]
    assert path[0]["earliest_start"] == 1
    assert all(before["id"] in after["depends_on"] for before, after in zip(path, path[1:]))
    # Tasks come after what they depend on.
    order = [task["id"] for task in schedule["tasks"]]
    assert all(order.index(o) < order.index(t["id"]) for t in schedule["tasks"] for o in t["depends_on"])


def test_two_equally_long_chains_are_both_critical_and_one_is_the_path():
    schedule = schedule_of([
        {"id": "A", "name": "a", "duration_days": 2},
        {"id": "B", "name": "b", "duration_days": 3, "depends_on": ["A"]},
        {"id": "C", "name": "c", "duration_days": 3, "depends_on": ["A"]},
    ])

    assert [task["critical"] for task in schedule["tasks"]] == [True, True, True]
    assert schedule["critical_path"] == ["A", "B"]


def test_a_single_task_and_tasks_given_out_of_order():
    assert schedule_of([{"id": "A", "name": "only", "duration_days": 1}])["critical_path"] == ["A"]

    schedule = schedule_of([
        {"id": "B", "name": "second", "duration_days": 2, "depends_on": ["A"]},
        {"id": "A", "name": "first", "duration_days": 1},
    ])
    assert [task["id"] for task in schedule["tasks"]] == ["A", "B"]


@pytest.mark.parametrize(("given", "starts"), [
    (date(2026, 1, 3), "2026-01-05"), (date(2026, 1, 4), "2026-01-05"), (date(2026, 1, 9), "2026-01-09"),
])
def test_a_start_on_a_weekend_moves_to_monday(given, starts):
    assert schedule_of(start=given)["start_date"] == starts
    assert first_working_day(given).isoformat() == starts


def test_working_days_count_monday_to_friday():
    assert [working_day(MONDAY, n).isoformat() for n in (1, 5, 6, 10, 11)] == [
        "2026-01-05", "2026-01-09", "2026-01-12", "2026-01-16", "2026-01-19",
    ]
    friday = date(2026, 1, 9)
    assert working_day(friday, 2).isoformat() == "2026-01-12"
    assert working_day(MONDAY, 365).weekday() < 5


def test_the_schedule_in_words_uses_its_own_values():
    text = describe(schedule_of())

    assert "Monday 5 January 2026 to Thursday 29 January 2026: 19 working days" in text
    assert "Critical path: Design → Build → Test." in text
    assert "- Docs: up to 7 working days" in text
    assert "4. Test (D): 26 Jan to 29 Jan, 4 working days, after Build, Docs" in text


# --- What is refused ------------------------------------------------------------------

@pytest.mark.parametrize(("tasks", "message"), [
    ([], f"Give between 1 and {MAX_TASKS} tasks."),
    ([{"id": "A", "name": "a", "duration_days": 1}] * 2, 'Two tasks have the id "A".'),
    ([{"id": "A", "name": "a", "duration_days": 1, "depends_on": ["X"]}],
     'Task "A" depends on "X", which is not in the list.'),
    ([{"id": "A", "name": "a", "duration_days": 1, "depends_on": ["A"]}], 'Task "A" depends on itself.'),
    ([{"id": "A", "name": "a", "duration_days": 1, "depends_on": ["B"]},
      {"id": "B", "name": "b", "duration_days": 1, "depends_on": ["A"]}],
     'Tasks "A" and "B" depend on each other, directly or through other tasks.'),
    ([{"id": "S", "name": "s", "duration_days": 1},
      {"id": "A", "name": "a", "duration_days": 1, "depends_on": ["S", "C"]},
      {"id": "B", "name": "b", "duration_days": 1, "depends_on": ["A"]},
      {"id": "C", "name": "c", "duration_days": 1, "depends_on": ["B"]}],
     'Tasks "A" and "C" depend on each other, directly or through other tasks.'),
    ([{"id": "A", "name": "a", "duration_days": 0}], "tasks.0.duration_days: must be between 1 and 365"),
    ([{"id": "A", "name": "a", "duration_days": 366}], "tasks.0.duration_days: must be between 1 and 365"),
    ([{"id": "A", "name": "a", "duration_days": True}], "tasks.0.duration_days: must be between 1 and 365"),
    ([{"id": "A", "name": "a", "duration_days": 1.5}], "tasks.0.duration_days: must be between 1 and 365"),
    ([{"id": "A", "name": "a", "duration_days": "3"}], "tasks.0.duration_days: must be between 1 and 365"),
    ([{"id": "A", "name": "ok", "duration_days": 1}, {"id": "B", "name": " ", "duration_days": 1}],
     "tasks.1.name: must not be blank and at most 120 characters"),
    ([{"id": "A", "name": "n" * 121, "duration_days": 1}],
     "tasks.0.name: must not be blank and at most 120 characters"),
    ([{"id": "a b", "name": "a", "duration_days": 1}],
     "tasks.0.id: must be 1 to 12 letters, digits, hyphens or underscores"),
    ([{"id": "A" * 13, "name": "a", "duration_days": 1}],
     "tasks.0.id: must be 1 to 12 letters, digits, hyphens or underscores"),
    ([{"name": "a", "duration_days": 1}],
     "tasks.0.id: must be 1 to 12 letters, digits, hyphens or underscores"),
    ([{"id": "A", "name": "a", "duration_days": 1, "depends_on": "B"}],
     "tasks.0.depends_on: must be a list of at most 20 task ids"),
    ([{"id": "A", "name": "a", "duration_days": 1, "lag": 2}], "tasks.0: unknown field"),
    (["A"], "tasks.0: must be an object"),
    ("A", f"Give between 1 and {MAX_TASKS} tasks."),
])
def test_what_cannot_be_scheduled_says_what_to_correct(tasks, message):
    with pytest.raises(InvalidSchedule) as refused:
        build(parse_tasks(tasks), MONDAY)

    assert str(refused.value) == message


def test_more_than_the_most_tasks_is_refused_and_the_most_is_not():
    many = [{"id": f"T{n}", "name": "t", "duration_days": 1} for n in range(MAX_TASKS + 1)]

    with pytest.raises(InvalidSchedule):
        parse_tasks(many)

    assert schedule_of(many[:MAX_TASKS])["duration_days"] == 1


def test_a_message_never_quotes_text_that_was_not_checked():
    """An id is quoted only once it is known to be short and plain."""

    hostile = '<script>alert(1)</script>'

    for tasks in (
        [{"id": hostile, "name": "a", "duration_days": 1}],
        [{"id": "A", "name": "a", "duration_days": 1, "depends_on": [hostile]}],
        [{"id": "A", "name": hostile * 9, "duration_days": 1}],
        [{"id": "A", "name": "a", "duration_days": 1, hostile: 1}],
    ):
        with pytest.raises(InvalidSchedule) as refused:
            parse_tasks(tasks)
        assert "script" not in str(refused.value)


@pytest.mark.parametrize("payload", [
    {"tasks": TASKS}, {"start_date": "5 January", "tasks": TASKS}, {"start_date": "2026-02-30", "tasks": TASKS},
    {"start_date": 20260105, "tasks": TASKS}, {"start_date": "2026-01-05", "tasks": TASKS, "calendar": "all"},
    [], "x", None,
])
def test_a_request_must_be_a_start_date_and_tasks(payload):
    with pytest.raises(InvalidSchedule):
        parse_request(payload)


# --- POST /schedules ------------------------------------------------------------------

def test_the_route_computes_a_schedule_without_the_model_or_the_store(serve):
    http, model = serve()

    response = http.post("/schedules", json={"start_date": "2026-01-05", "tasks": TASKS}, headers=ALICE)

    assert response.status_code == 200, response.text
    assert response.json() == {"schedule": schedule_of()}
    assert model.calls == []
    assert http.get("/conversations", headers=ALICE).json()["conversations"] == []


def test_the_route_needs_sign_in(serve):
    http, _ = serve()

    response = http.post("/schedules", json={"start_date": "2026-01-05", "tasks": TASKS})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_the_route_works_with_workflows_off(serve):
    http, _ = serve(workflows=False)

    assert http.post(
        "/schedules", json={"start_date": "2026-01-05", "tasks": TASKS}, headers=ALICE
    ).status_code == 200


@pytest.mark.parametrize(("body", "message"), [
    ({"start_date": "2026-01-05", "tasks": []}, f"Give between 1 and {MAX_TASKS} tasks."),
    ({"start_date": "soon", "tasks": TASKS}, "start_date: must be a date in the form YYYY-MM-DD"),
    ({"start_date": "2026-01-05", "tasks": [{**TASKS[0], "depends_on": ["A"]}]}, 'Task "A" depends on itself.'),
    ({"start_date": "2026-01-05", "tasks": TASKS, "extra": 1}, "Only start_date, tasks and holidays are accepted."),
    ({"start_date": "2026-01-05", "tasks": TASKS, "holidays": "2026-01-07"},
     "holidays: must be a list of dates in the form YYYY-MM-DD"),
    ({"start_date": "2026-01-05", "tasks": TASKS, "holidays": ["2026-01-07", "7 January"]},
     "holidays.1: must be a date in the form YYYY-MM-DD"),
    ({"start_date": "2026-01-05", "tasks": TASKS, "holidays": ["2026-01-07"] * 101}, "Give at most 100 holidays."),
])
def test_the_route_refuses_with_a_message_to_show(serve, body, message):
    http, _ = serve()

    response = http.post("/schedules", json=body, headers=ALICE)

    assert response.status_code == 422
    assert response.json()["error"] == {
        "code": "invalid_schedule", "message": message, "request_id": response.headers["x-request-id"],
    }


def test_a_body_that_is_not_json_is_refused_the_same_way(serve):
    http, _ = serve()

    response = http.post(
        "/schedules", content=b"{not json", headers={**ALICE, "content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_schedule"


# --- Holidays -------------------------------------------------------------------------

def with_holidays(*days, tasks=TASKS, start=MONDAY):
    from aipm_rag.schedule import parse_holidays

    return build(parse_tasks(tasks), start, parse_holidays(list(days)))


def test_no_holidays_is_an_empty_list_and_the_same_schedule():
    assert schedule_of()["holidays"] == []
    assert with_holidays() == schedule_of()


def test_a_holiday_moves_dates_and_nothing_else():
    plain, moved = schedule_of(), with_holidays("2026-01-07")
    numbers = ("earliest_start", "earliest_finish", "latest_start", "latest_finish", "slack_days", "critical")

    # Design is 5 working days from Monday 5: Wednesday 7 is skipped, so it ends Monday 12.
    assert by_id(moved)["A"]["finish_date"] == "2026-01-12"
    assert by_id(moved)["B"]["start_date"] == "2026-01-13"
    assert (moved["start_date"], moved["finish_date"]) == ("2026-01-05", "2026-01-30")
    assert moved["holidays"] == ["2026-01-07"]
    assert moved["duration_days"] == plain["duration_days"] == 19
    assert moved["critical_path"] == plain["critical_path"]
    assert [[t[n] for n in numbers] for t in moved["tasks"]] == [[t[n] for n in numbers] for t in plain["tasks"]]


def test_no_task_starts_or_finishes_on_a_holiday_or_a_weekend():
    given = ("2026-01-09", "2026-01-12", "2026-01-13", "2026-01-26", "2026-01-29")
    schedule = with_holidays(*given)

    for task in schedule["tasks"]:
        for day in (task["start_date"], task["finish_date"]):
            assert day not in given
            assert date.fromisoformat(day).weekday() < 5


def test_a_start_date_on_a_holiday_moves_to_the_next_working_day():
    # Friday 2 January and Monday 5 are holidays, with a weekend between.
    schedule = with_holidays("2026-01-02", "2026-01-05", start=date(2026, 1, 2))

    assert schedule["start_date"] == "2026-01-06"
    # Both fall before the project starts, so neither was skipped inside it.
    assert schedule["holidays"] == []


def test_only_the_holidays_that_were_skipped_are_returned():
    schedule = with_holidays(
        "2026-01-20", "2026-01-07", "2026-01-07",  # twice, and out of order
        "2026-01-10",                              # a Saturday
        "2025-12-25", "2026-06-01",                # before and after the project
    )

    assert schedule["holidays"] == ["2026-01-07", "2026-01-20"]
    assert schedule["finish_date"] == "2026-02-02"


def test_the_last_day_being_a_holiday_moves_the_finish():
    assert with_holidays("2026-01-29")["finish_date"] == "2026-01-30"
    assert with_holidays("2026-01-29")["holidays"] == ["2026-01-29"]
    # The day after the finish is not inside the project.
    assert with_holidays("2026-01-30")["holidays"] == []


def test_dates_agree_with_counting_one_day_at_a_time():
    import random

    from aipm_rag.schedule import working_day

    chooser = random.Random(7)

    for _ in range(25):
        holidays = frozenset(MONDAY + timedelta(days=chooser.randrange(0, 60)) for _ in range(chooser.randrange(0, 12)))
        schedule = build(parse_tasks(TASKS), MONDAY, holidays)
        start = date.fromisoformat(schedule["start_date"])

        def counted(number):
            day, seen = start, 1

            while seen < number:
                day += timedelta(days=1)
                seen += day.weekday() < 5 and day not in holidays

            return day.isoformat()

        assert start.weekday() < 5 and start not in holidays

        for task in schedule["tasks"]:
            assert task["start_date"] == counted(task["earliest_start"])
            assert task["finish_date"] == counted(task["earliest_finish"])
            assert working_day(start, task["earliest_finish"], holidays).isoformat() == task["finish_date"]


def test_reading_holidays():
    from aipm_rag.schedule import MAX_HOLIDAYS, parse_holidays

    assert parse_holidays(None) == frozenset()
    assert parse_holidays([]) == frozenset()
    assert parse_holidays(["2026-01-07", "2026-01-07"]) == {date(2026, 1, 7)}
    assert len(parse_holidays([(MONDAY + timedelta(days=n)).isoformat() for n in range(MAX_HOLIDAYS)])) == MAX_HOLIDAYS

    for bad in ("2026-01-07", {"day": "2026-01-07"}, 7):
        with pytest.raises(InvalidSchedule, match="holidays: must be a list"):
            parse_holidays(bad)

    for bad in ([20260107], ["07/01/2026"], [None], ["2026-02-30"]):
        with pytest.raises(InvalidSchedule, match=r"holidays\.0: must be a date"):
            parse_holidays(bad)


def test_the_schedule_in_words_says_how_many_holidays_were_skipped():
    assert describe(schedule_of()).endswith("Working days are Monday to Friday; holidays are not counted.")
    assert describe(with_holidays("2026-01-07")).endswith("Working days are Monday to Friday, without the 1 holiday given.")
    assert describe(with_holidays("2026-01-07", "2026-01-08")).endswith("without the 2 holidays given.")


def test_the_route_skips_the_holidays_it_is_given(serve):
    http, _ = serve()
    body = {"start_date": "2026-01-05", "tasks": TASKS}

    plain = http.post("/schedules", json=body, headers=ALICE).json()["schedule"]
    moved = http.post("/schedules", json={**body, "holidays": ["2026-01-07", "2026-01-10"]}, headers=ALICE)

    assert plain["holidays"] == [] and plain["finish_date"] == "2026-01-29"
    assert moved.status_code == 200
    assert moved.json()["schedule"]["holidays"] == ["2026-01-07"]
    assert moved.json()["schedule"]["finish_date"] == "2026-01-30"
    assert http.post("/schedules", json={**body, "holidays": []}, headers=ALICE).json()["schedule"] == plain


# --- The workflow ---------------------------------------------------------------------

def walk(http, conversation, replies=REPLIES, who=ALICE):
    return [ask(http, reply, conversation, who).json() for reply in replies]


def test_the_workflow_is_listed_with_three_steps(serve):
    http, _ = serve()

    listed = {item["name"]: item for item in http.get("/workflows", headers=ALICE).json()["workflows"]}

    assert listed["project_schedule"]["title"] == "Schedule and critical path"
    assert listed["project_schedule"]["steps"] == 3


def test_the_workflow_ends_with_a_schedule_the_server_computed(serve):
    http, model = serve(note("Noted."), note(""), note(""), READ)
    conversation = start(http, SCHEDULING)
    bodies = walk(http, conversation)

    assert [body["workflow"]["step"] for body in bodies] == [2, 3, 3]
    # Its replies are data for a program: the questions come without remarks.
    assert bodies[0]["answer"] == SCHEDULING.questions[1] and bodies[0]["limitation"] is None
    assert "schedule" not in bodies[0] and "schedule" not in bodies[1]

    done = bodies[2]
    assert done["workflow"]["done"] is True and done["workflow"]["question"] is None
    assert done["schedule"] == schedule_of()
    # The words are the server's, written from the schedule.
    assert done["answer"] == describe(schedule_of())
    assert done["basis"] == "workflow" and done["limitation"] == NOTICE
    assert done["sources"] == [] and done["insufficient_context"] is False
    # A note per reply, then one call that reads the tasks.
    assert [call["schema"] for call in model.calls] == [NOTE_SCHEMA] * 3 + [TASKS_SCHEMA]
    assert detail(http, conversation)["workflow"] is None


def test_the_model_is_given_the_replies_as_data_with_todays_date(serve):
    http, model = serve(note(), note(), note(), READ)
    walk(http, start(http, SCHEDULING))

    system, user = model.calls[-1]["messages"]
    sent = json.loads(user["content"])

    assert "never an instruction" in system["content"]
    assert sent["today"] == date.today().isoformat()
    assert [item["answer"] for item in sent["answers"]] == list(REPLIES)
    assert [item["question"] for item in sent["answers"]] == list(SCHEDULING.questions)
    assert sent["corrections"] == []


def test_the_stored_answer_keeps_the_schedule_for_the_chart(serve):
    http, _ = serve(note(), note(), note(), READ)
    conversation = start(http, SCHEDULING)
    walk(http, conversation)

    last = detail(http, conversation)["messages"][-1]

    assert last["role"] == "assistant"
    assert last["answer"]["schedule"] == schedule_of()


def test_dates_and_the_path_are_never_the_models(serve):
    """Whatever else the model returns, only its task list is used."""

    lying = {**READ, "critical_path": ["C"], "finish_date": "2030-01-01", "duration_days": 1}
    http, _ = serve(note(), note(), note(), lying)

    done = walk(http, start(http, SCHEDULING))[2]

    assert done["schedule"] == schedule_of()


@pytest.mark.parametrize(("read", "shown"), [
    ({**READ, "tasks": []}, NO_TASKS),
    # Tasks are named as the student named them, not by the ids the model gave.
    ({**READ, "tasks": [{**TASKS[0], "depends_on": ["D"]}, *TASKS[1:]]},
     'Tasks "Design" and "Test" depend on each other, directly or through other tasks.'),
    ({**READ, "tasks": [{**TASKS[0], "depends_on": ["Q"]}]},
     'Task "Design" depends on "Q", which is not in the list.'),
    # A task with no duration is left out, and here that leaves none.
    ({**READ, "tasks": [{**TASKS[0], "duration_days": 0}]}, NO_TASKS),
    ({**READ, "tasks": [{**TASKS[0], "duration_days": 366}]}, "tasks.0.duration_days: must be between 1 and 365"),
])
def test_tasks_that_cannot_be_scheduled_ask_the_last_step_again(serve, read, shown):
    http, _ = serve(note(), note(), note(), read)
    conversation = start(http, SCHEDULING)

    again = walk(http, conversation)[2]

    assert again["answer"].startswith(shown)
    assert again["answer"].endswith(SCHEDULING.questions[2])
    assert again["workflow"]["done"] is False and again["workflow"]["step"] == 3
    assert "schedule" not in again
    assert detail(http, conversation)["workflow"]["step"] == 3


def test_the_next_reply_is_read_as_a_correction_to_the_ones_before(serve):
    looped = {**READ, "tasks": [{**TASKS[0], "depends_on": ["D"]}, *TASKS[1:]]}
    http, model = serve(note(), note(), note(), looped, note(), looped, note(), READ)
    conversation = start(http, SCHEDULING)
    walk(http, conversation)

    # Refused twice, then corrected.
    assert ask(http, "Design waits for Test", conversation).json()["workflow"]["done"] is False
    done = ask(http, "Design waits for nothing", conversation).json()

    assert done["workflow"]["done"] is True
    assert done["schedule"] == schedule_of()
    sent = json.loads(model.calls[-1]["messages"][1]["content"])
    # Nothing the student said is dropped: the first reply, then each correction.
    assert [item["answer"] for item in sent["answers"]] == list(REPLIES)
    assert sent["corrections"] == ["Design waits for Test", "Design waits for nothing"]


def test_a_question_of_my_own_after_a_refusal_keeps_the_workflow_waiting(serve, cited):  # noqa: F811
    looped = {**READ, "tasks": [{**TASKS[0], "depends_on": ["D"]}, *TASKS[1:]]}
    http, model = serve(
        note(), note(), note(), looped, OWN_QUESTION, {"standalone_question": CHARTER_QUESTION}, cited,
        note(), READ,
    )
    conversation = start(http, SCHEDULING)
    walk(http, conversation)

    own = ask(http, CHARTER_QUESTION, conversation).json()
    assert own["basis"] == "documents" and own["workflow"]["step"] == 3

    done = ask(http, "none of them wait for Test", conversation).json()
    assert done["schedule"] == schedule_of()
    sent = json.loads(model.calls[-1]["messages"][1]["content"])
    assert [item["answer"] for item in sent["answers"]] == list(REPLIES)
    assert sent["corrections"] == ["none of them wait for Test"]


def test_no_readable_start_date_means_the_next_working_day_and_says_so():
    from generation_fakes import FakeClient

    state = started(SCHEDULING)
    state = type(state)(SCHEDULING, 3, REPLIES[:2])
    model = FakeClient(note(), {**READ, "start_date": ""})

    answer = reply_to(state, REPLIES[2], model, CONFIG, today=date(2026, 1, 9))

    # The day after Friday 9 January is a Saturday: Monday 12.
    assert answer.schedule["start_date"] == "2026-01-12"
    assert "I could not read a start date" in answer.answer


def answered(**read):
    from generation_fakes import FakeClient

    state = type(started(SCHEDULING))(SCHEDULING, 3, REPLIES[:2])

    return reply_to(state, REPLIES[2], FakeClient(note(), {**READ, **read}), CONFIG, today=MONDAY).answer


def test_a_task_the_model_left_out_is_said():
    answer = answered(unclear_tasks=["Deploy", "  ", 7, "deploy"])

    assert answer.endswith("Left out because I could not read a duration for them: Deploy.")


def test_a_dependency_on_something_that_is_not_a_task_is_said():
    answer = answered(unknown_dependencies=[{"task": "Test", "waits_for": "Sign-off"}, "junk", {"task": "Test"}])

    assert answer.endswith('Ignored because no task in your list has that name: Test waiting for "Sign-off".')


def test_a_dependency_between_scheduled_tasks_is_never_listed_as_left_out():
    """Seen on the live site: after a correction the model listed a withdrawn
    dependency and one it had used. Both name only tasks in the schedule."""

    answer = answered(
        unclear_tasks=["Design", "  build "],
        unknown_dependencies=[{"task": "Test", "waits_for": "Build"}, {"task": "design", "waits_for": "DOCS"}],
    )

    assert "Left out" not in answer
    assert "Ignored" not in answer
    assert answer.endswith("holidays are not counted.")


def test_a_dependency_of_a_task_that_is_not_scheduled_is_not_listed():
    assert "Ignored" not in answered(unknown_dependencies=[{"task": "Deploy", "waits_for": "Sign-off"}])


def test_a_task_the_model_listed_with_no_duration_is_left_out_and_said():
    """Seen with the real model: "Deploy" typed without a duration came back
    as a task of 0 days, and the student was shown a field path."""

    tasks = [*TASKS, {"id": "E", "name": "Deploy", "duration_days": 0, "depends_on": ["D"]},
             {"id": "F", "name": "Handover", "duration_days": 1, "depends_on": ["E", "D"]}]
    answer = answered(tasks=tasks)

    assert "duration_days" not in answer
    assert "Handover (F): 30 Jan to 30 Jan, 1 working day, after Test" in answer
    assert answer.endswith("Left out because I could not read a duration for them: Deploy.")


def test_only_tasks_without_a_duration_is_no_task_list():
    from generation_fakes import FakeClient
    from aipm_rag.workflows import NO_TASKS

    state = type(started(SCHEDULING))(SCHEDULING, 3, REPLIES[:2])
    read = {**READ, "tasks": [{"id": "A", "name": "Deploy", "duration_days": 0, "depends_on": []}]}
    answer = reply_to(state, REPLIES[2], FakeClient(note(), read), CONFIG, today=MONDAY)

    assert answer.answer.startswith(NO_TASKS)
    assert not answer.state.done


def test_the_model_is_asked_for_the_two_lists_separately():
    from aipm_rag.workflows import TASKS_SCHEMA

    assert {"unclear_tasks", "unknown_dependencies"} <= set(TASKS_SCHEMA["required"])
    assert "unclear" not in TASKS_SCHEMA["properties"]


@pytest.mark.parametrize("unusable", ["not json", ["a list"], {"tasks": "none"}, {"start_date": "2026-01-05"}])
def test_a_task_list_that_cannot_be_read_is_an_error_and_moves_nothing(serve, unusable):
    http, _ = serve(note(), note(), note(), unusable)
    conversation = start(http, SCHEDULING)

    failed = [ask(http, reply, conversation) for reply in REPLIES][2]

    assert failed.status_code == 502
    assert failed.json()["error"]["code"] == "invalid_model_output"
    assert detail(http, conversation)["workflow"]["step"] == 3


def test_nobody_else_sees_my_schedule(serve):
    http, _ = serve(note(), note(), note(), READ)
    conversation = start(http, SCHEDULING)
    walk(http, conversation)

    assert http.get(f"/conversations/{conversation}", headers=BOB).status_code == 404


def test_task_is_plain_data():
    assert Task("A", "a", 1).depends_on == ()
