"""Saved schedules: a user keeps a schedule's input under a name, opens it,
replaces it and deletes it, and can never reach anyone else's.

Sign-in is enforced, so "another user" is a different verified account.
Nothing here asks a model: the scripted one would fail the test if called.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from aipm_rag.api import create_app
from aipm_rag.app_models import SavedScheduleDB, UserDB
import test_app_database as unreachable
from test_app_database import unreachable_sessions
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE, BOB, TIMESTAMP
from test_schedule import TASKS
from test_workflows import serve  # noqa: F401

PLAN = {"name": "Capstone plan", "start_date": "2026-01-05", "tasks": TASKS}
# What an error must never show when the database cannot be reached.
CONNECTION_WORDS = (unreachable.SECRET_USER, unreachable.SECRET_PASSWORD, "127.0.0.1", "psycopg", "sqlalchemy")


def save(http, who=ALICE, **changes):
    response = http.post("/saved-schedules", json={**PLAN, **changes}, headers=who)
    assert response.status_code == 201, response.text

    return response.json()


def listed(http, who=ALICE):
    response = http.get("/saved-schedules", headers=who)
    assert response.status_code == 200, response.text

    return response.json()["saved_schedules"]


def test_a_schedule_is_saved_listed_and_opened(serve):
    http, model = serve()

    saved = save(http, holidays=["2026-01-20", "2026-01-07", "2026-01-07"])

    assert set(saved) == {"id", "name", "start_date", "tasks", "holidays", "created_at", "updated_at"}
    assert uuid.UUID(saved["id"])
    assert (saved["name"], saved["start_date"], saved["tasks"]) == ("Capstone plan", "2026-01-05", TASKS)
    # Each date once, in date order.
    assert saved["holidays"] == ["2026-01-07", "2026-01-20"]
    assert TIMESTAMP.match(saved["created_at"]) and saved["updated_at"] == saved["created_at"]

    assert listed(http) == [{
        "id": saved["id"], "name": "Capstone plan", "start_date": "2026-01-05", "task_count": 4,
        "created_at": saved["created_at"], "updated_at": saved["updated_at"],
    }]
    assert http.get(f"/saved-schedules/{saved['id']}", headers=ALICE).json() == saved
    assert model.calls == []


def test_what_was_saved_can_be_scheduled_as_it_is(serve):
    http, _ = serve()
    saved = save(http, holidays=["2026-01-07"])

    response = http.post(
        "/schedules", json={key: saved[key] for key in ("start_date", "tasks", "holidays")}, headers=ALICE
    )

    assert response.status_code == 200
    assert response.json()["schedule"]["finish_date"] == "2026-01-30"


def test_the_input_is_kept_as_given(serve):
    http, _ = serve()

    # A Saturday start is stored as given: the schedule moves it, not the save.
    saved = save(http, name="  Weekend start  ", start_date="2026-01-03",
                 tasks=[{"id": "A", "name": " Design ", "duration_days": 2}])

    assert saved["name"] == "Weekend start"
    assert saved["start_date"] == "2026-01-03"
    assert saved["tasks"] == [{"id": "A", "name": "Design", "duration_days": 2, "depends_on": []}]
    assert saved["holidays"] == []


def test_the_list_is_most_recently_updated_first(serve, app_sessions):
    http, _ = serve()
    first, second = save(http, name="First"), save(http, name="Second")

    # Timestamps are the transaction's time; make the order certain.
    with app_sessions.begin() as session:
        row = session.get(SavedScheduleDB, uuid.UUID(second["id"]))
        row.updated_at = row.updated_at.replace(year=2030)

    assert [entry["name"] for entry in listed(http)] == ["Second", "First"]

    replaced = http.put(f"/saved-schedules/{first['id']}", json={**PLAN, "name": "First again"}, headers=ALICE)
    assert replaced.status_code == 200

    with app_sessions.begin() as session:
        row = session.get(SavedScheduleDB, uuid.UUID(first["id"]))
        row.updated_at = row.updated_at.replace(year=2031)

    assert [entry["name"] for entry in listed(http)] == ["First again", "Second"]


def test_replacing_changes_everything_but_its_id_and_when_it_was_made(serve):
    http, _ = serve()
    saved = save(http, holidays=["2026-01-07"])
    smaller = {"name": "Smaller plan", "start_date": "2026-02-02", "tasks": TASKS[:1]}

    response = http.put(f"/saved-schedules/{saved['id']}", json=smaller, headers=ALICE)

    assert response.status_code == 200
    replaced = response.json()
    assert (replaced["id"], replaced["created_at"]) == (saved["id"], saved["created_at"])
    assert (replaced["name"], replaced["start_date"], replaced["tasks"]) == ("Smaller plan", "2026-02-02", TASKS[:1])
    # Left out means none: nothing of the old one stays.
    assert replaced["holidays"] == []
    assert replaced["updated_at"] >= saved["updated_at"]
    assert http.get(f"/saved-schedules/{saved['id']}", headers=ALICE).json() == replaced
    assert [entry["task_count"] for entry in listed(http)] == [1]


def test_deleting_removes_it_for_good(serve):
    http, _ = serve()
    saved, kept = save(http), save(http, name="Kept")

    assert http.delete(f"/saved-schedules/{saved['id']}", headers=ALICE).status_code == 204
    assert [entry["id"] for entry in listed(http)] == [kept["id"]]

    for method in ("GET", "DELETE"):
        gone = http.request(method, f"/saved-schedules/{saved['id']}", headers=ALICE)
        assert gone.status_code == 404
        assert gone.json()["error"]["code"] == "saved_schedule_not_found"

    assert http.put(f"/saved-schedules/{saved['id']}", json=PLAN, headers=ALICE).status_code == 404


# --- Only its owner ---------------------------------------------------------------------

def test_another_user_cannot_see_open_replace_or_delete_it(serve):
    http, _ = serve()
    saved = save(http)
    missing = http.get(f"/saved-schedules/{uuid.uuid4()}", headers=BOB)

    assert listed(http, BOB) == []

    for method, body in (("GET", None), ("PUT", {**PLAN, "name": "Bob's now"}), ("DELETE", None)):
        response = http.request(method, f"/saved-schedules/{saved['id']}", json=body, headers=BOB)

        # The same answer as for one that does not exist.
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "saved_schedule_not_found"
        assert response.json()["error"]["message"] == missing.json()["error"]["message"]
        assert "Capstone" not in response.text

    # Untouched for its owner.
    assert http.get(f"/saved-schedules/{saved['id']}", headers=ALICE).json() == saved


def test_each_user_has_their_own_list(serve):
    http, _ = serve()
    hers, his = save(http, name="Hers"), save(http, BOB, name="His")

    assert [entry["id"] for entry in listed(http)] == [hers["id"]]
    assert [entry["id"] for entry in listed(http, BOB)] == [his["id"]]


@pytest.mark.parametrize("identifier", ["1", "not-a-uuid", "A" * 36, "00000000-0000-0000-0000-000000000000"])
def test_an_identifier_that_names_nothing_is_not_found(serve, identifier):
    http, _ = serve()

    for method, body in (("GET", None), ("PUT", PLAN), ("DELETE", None)):
        response = http.request(method, f"/saved-schedules/{identifier}", json=body, headers=ALICE)

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "saved_schedule_not_found"


@pytest.mark.parametrize(("method", "path", "body"), [
    ("POST", "/saved-schedules", PLAN),
    ("GET", "/saved-schedules", None),
    ("GET", f"/saved-schedules/{uuid.uuid4()}", None),
    ("PUT", f"/saved-schedules/{uuid.uuid4()}", PLAN),
    ("DELETE", f"/saved-schedules/{uuid.uuid4()}", None),
])
def test_every_route_needs_sign_in(serve, app_sessions, method, path, body):
    http, _ = serve()

    response = http.request(method, path, json=body)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"

    with app_sessions() as session:
        assert session.scalar(select(func.count(SavedScheduleDB.id))) == 0


def test_removing_a_user_removes_their_saved_schedules(serve, app_sessions):
    http, _ = serve()
    save(http)
    kept = save(http, BOB, name="His")

    with app_sessions.begin() as session:
        session.execute(delete(UserDB).where(UserDB.email == "alice@school.example"))

    with app_sessions() as session:
        assert session.scalars(select(SavedScheduleDB.id)).all() == [uuid.UUID(kept["id"])]


# --- What is refused ---------------------------------------------------------------------

LOOP = [{"id": "A", "name": "a", "duration_days": 1, "depends_on": ["B"]},
        {"id": "B", "name": "b", "duration_days": 1, "depends_on": ["A"]}]


@pytest.mark.parametrize(("body", "message"), [
    ({**PLAN, "name": "   "}, "name: must not be blank and at most 120 characters"),
    ({**PLAN, "name": "n" * 121}, "name: must not be blank and at most 120 characters"),
    ({**PLAN, "name": 7}, "name: must not be blank and at most 120 characters"),
    ({"start_date": "2026-01-05", "tasks": TASKS}, "name: must not be blank and at most 120 characters"),
    ({**PLAN, "start_date": "soon"}, "start_date: must be a date in the form YYYY-MM-DD"),
    ({**PLAN, "tasks": []}, "Give between 1 and 60 tasks."),
    ({**PLAN, "tasks": LOOP}, 'Tasks "A" and "B" depend on each other, directly or through other tasks.'),
    ({**PLAN, "holidays": ["tomorrow"]}, "holidays.0: must be a date in the form YYYY-MM-DD"),
    ({**PLAN, "user_id": "someone"}, "Only name, start_date, tasks and holidays are accepted."),
    ({**PLAN, "id": str(uuid.uuid4())}, "Only name, start_date, tasks and holidays are accepted."),
    ([PLAN], "The request must be an object with name, start_date and tasks."),
])
def test_what_cannot_be_scheduled_is_not_saved_or_replaced(serve, body, message):
    http, _ = serve()
    saved = save(http)

    for response in (
        http.post("/saved-schedules", json=body, headers=ALICE),
        http.put(f"/saved-schedules/{saved['id']}", json=body, headers=ALICE),
    ):
        assert response.status_code == 422
        assert response.json()["error"] == {
            "code": "invalid_schedule", "message": message, "request_id": response.headers["x-request-id"],
        }

    assert len(listed(http)) == 1
    assert http.get(f"/saved-schedules/{saved['id']}", headers=ALICE).json() == saved


def test_a_name_of_exactly_120_characters_is_kept(serve):
    http, _ = serve()

    assert save(http, name="n" * 120)["name"] == "n" * 120


def test_a_body_that_is_not_json_is_refused(serve):
    http, _ = serve()

    response = http.post(
        "/saved-schedules", content=b"{not json", headers={**ALICE, "content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_schedule"


def test_one_user_keeps_at_most_the_limit(serve, monkeypatch):
    monkeypatch.setattr("aipm_rag.saved_schedule_store.MAX_SAVED_SCHEDULES", 2)
    http, _ = serve()
    first = save(http, name="One")
    save(http, name="Two")

    refused = http.post("/saved-schedules", json=PLAN, headers=ALICE)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "saved_schedule_limit"
    assert len(listed(http)) == 2
    # The limit is each user's own, replacing is not saving another, and deleting makes room.
    save(http, BOB)
    assert http.put(f"/saved-schedules/{first['id']}", json=PLAN, headers=ALICE).status_code == 200
    assert http.delete(f"/saved-schedules/{first['id']}", headers=ALICE).status_code == 204
    save(http, name="Three")


def test_the_limit_is_fifty():
    from aipm_rag.saved_schedule_store import MAX_SAVED_SCHEDULES

    assert MAX_SAVED_SCHEDULES == 50


@pytest.mark.parametrize(("method", "path", "body"), [
    ("POST", "/saved-schedules", PLAN),
    ("GET", "/saved-schedules", None),
    ("GET", f"/saved-schedules/{uuid.uuid4()}", None),
    ("PUT", f"/saved-schedules/{uuid.uuid4()}", PLAN),
    ("DELETE", f"/saved-schedules/{uuid.uuid4()}", None),
])
def test_when_the_application_database_is_down_the_answer_is_storage_unavailable(
    pipeline, method, path, body  # noqa: F811
):
    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG,
                   storage=unreachable_sessions(), auth=authenticator())
    )

    response = http.request(method, path, json=body, headers=ALICE)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "storage_unavailable"

    # Nothing of the connection: not its user, its credentials, its host or its driver.
    assert not [word for word in CONNECTION_WORDS if word in response.text]
