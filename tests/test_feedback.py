"""Feedback: a student rates their own answers; only an admin reads the
ratings, and without who gave them.

Sign-in is enforced, with the stand-in sessions of test_auth.
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from aipm_rag.app_models import ConversationDB, FeedbackDB, MessageDB
from test_app_database import unreachable_sessions
from test_assistant import corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import http as answering_http  # noqa: F401  (the API with a scripted model)
from test_conversations import ALICE, ANSWER, BOB, TEACHER, TIMESTAMP, add_turn, create, http  # noqa: F401
from test_knowledge_evaluation import table_checksums

STUDENT_WORDS = "It left out the stakeholders."


@pytest.fixture
def answer(http, app_sessions):  # noqa: F811
    """An answer in a conversation of Alice's. Returns its message ID."""

    return add_turn(app_sessions, create(http, ALICE)["id"])


def rate(http, who, message_id, **body):  # noqa: F811
    return http.put(f"/messages/{message_id}/feedback", json=body, headers=who)


def stored(app_sessions) -> list[tuple]:
    with app_sessions() as session:
        return [(str(row.message_id), row.rating, row.reason) for row in session.query(FeedbackDB)]


def set_created(app_sessions, message_id: str, at: datetime) -> None:
    with app_sessions.begin() as session:
        session.query(FeedbackDB).filter_by(message_id=uuid.UUID(message_id)).update({"created_at": at})


def admin_list(http, who=TEACHER, **params):  # noqa: F811
    return http.get("/admin/feedback", params=params, headers=who)


# --- Rating ---------------------------------------------------------------------


def test_a_student_rates_their_own_answer(http, answer, app_sessions):
    response = rate(http, ALICE, answer, rating="down", reason=f"  {STUDENT_WORDS}  ")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"message_id", "rating", "reason", "created_at", "updated_at"}
    assert (body["message_id"], body["rating"], body["reason"]) == (answer, "down", STUDENT_WORDS)
    assert TIMESTAMP.match(body["created_at"]) and TIMESTAMP.match(body["updated_at"])
    assert stored(app_sessions) == [(answer, "down", STUDENT_WORDS)]


def test_a_reason_is_optional(http, answer, app_sessions):
    assert rate(http, ALICE, answer, rating="up").json()["reason"] is None
    assert rate(http, ALICE, answer, rating="up", reason=None).json()["reason"] is None
    assert stored(app_sessions) == [(answer, "up", None)]


def test_a_second_rating_replaces_the_first_and_clears_its_reason(http, answer, app_sessions):
    first = rate(http, ALICE, answer, rating="down", reason=STUDENT_WORDS).json()
    set_created(app_sessions, answer, datetime.now(timezone.utc) - timedelta(hours=1))

    second = rate(http, ALICE, answer, rating="up")

    assert second.status_code == 200
    assert (second.json()["rating"], second.json()["reason"]) == ("up", None)
    # One rating per answer, first given an hour ago and changed now.
    assert stored(app_sessions) == [(answer, "up", None)]
    assert second.json()["created_at"] < second.json()["updated_at"]
    assert first["message_id"] == second.json()["message_id"]


def test_the_rating_is_shown_with_the_conversation(http, app_sessions):
    conversation = create(http, ALICE)
    answer_id = add_turn(app_sessions, conversation["id"])
    rate(http, ALICE, answer_id, rating="down", reason=STUDENT_WORDS)

    question, reply = http.get(f"/conversations/{conversation['id']}", headers=ALICE).json()["messages"]

    assert question["feedback"] is None
    assert (reply["feedback"]["rating"], reply["feedback"]["reason"]) == ("down", STUDENT_WORDS)


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({}, "rating"),
        ({"rating": "maybe"}, "rating"),
        ({"rating": "UP"}, "rating"),
        ({"rating": 1}, "rating"),
        ({"rating": True}, "rating"),
        ({"rating": None}, "rating"),
        ({"rating": "up", "reason": ""}, "reason"),
        ({"rating": "up", "reason": "   "}, "reason"),
        ({"rating": "up", "reason": "x" * 1001}, "reason"),
        ({"rating": "up", "reason": 5}, "reason"),
        ({"rating": "up", "user_id": str(uuid.uuid4())}, "user_id"),
        ({"rating": "up", "message_id": str(uuid.uuid4())}, "message_id"),
        ([], "body"),
    ],
)
def test_an_invalid_rating_is_refused_and_nothing_is_stored(http, answer, app_sessions, body, problem):
    response = http.put(f"/messages/{answer}/feedback", json=body, headers=ALICE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert problem in response.json()["error"]["message"]
    assert stored(app_sessions) == []


def test_a_reason_of_exactly_1000_characters_is_accepted(http, answer):
    assert rate(http, ALICE, answer, rating="up", reason="x" * 1000).status_code == 200


def test_a_question_cannot_be_rated(http, app_sessions):
    conversation = create(http, ALICE)
    add_turn(app_sessions, conversation["id"])

    with app_sessions() as session:
        question = session.query(MessageDB).filter_by(role="user").one().id

    response = rate(http, ALICE, question, rating="up")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "message_not_found"
    assert stored(app_sessions) == []


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize(
    "identifier",
    [str(uuid.uuid4()), "not-a-uuid", "1", "' OR '1'='1", uuid.uuid4().hex],
)
def test_an_identifier_that_names_nothing_is_not_found(http, method, identifier):
    response = http.request(
        method, f"/messages/{identifier}/feedback", json={"rating": "up"}, headers=ALICE
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "message_not_found"


# --- Removing -------------------------------------------------------------------


def test_a_rating_is_removed_and_removing_again_is_still_204(http, answer, app_sessions):
    rate(http, ALICE, answer, rating="up")

    first = http.delete(f"/messages/{answer}/feedback", headers=ALICE)
    again = http.delete(f"/messages/{answer}/feedback", headers=ALICE)

    assert (first.status_code, first.content) == (204, b"")
    assert again.status_code == 204
    assert stored(app_sessions) == []

    with app_sessions() as session:
        assert session.query(MessageDB).count() == 2


def test_deleting_the_conversation_deletes_its_ratings(http, app_sessions):
    conversation = create(http, ALICE)
    rate(http, ALICE, add_turn(app_sessions, conversation["id"]), rating="down", reason=STUDENT_WORDS)

    http.delete(f"/conversations/{conversation['id']}", headers=ALICE)

    assert stored(app_sessions) == []
    assert admin_list(http).json() == {"feedback": [], "next_cursor": None}


# --- Someone else's answer ------------------------------------------------------


def test_another_student_cannot_rate_change_or_remove_a_rating(http, answer, app_sessions):
    rate(http, ALICE, answer, rating="up", reason="Clear.")

    rated = rate(http, BOB, answer, rating="down", reason="Mine now.")
    removed = http.delete(f"/messages/{answer}/feedback", headers=BOB)

    assert rated.status_code == removed.status_code == 404
    assert stored(app_sessions) == [(answer, "up", "Clear.")]


def test_someone_elses_answer_and_a_missing_one_are_answered_identically(http, answer):
    def shape(response):
        body = response.json()
        body["error"].pop("request_id")
        return response.status_code, body

    other = rate(http, BOB, answer, rating="up")
    missing = rate(http, BOB, uuid.uuid4(), rating="up")

    assert shape(other) == shape(missing)
    assert shape(other)[1]["error"]["code"] == "message_not_found"


def test_an_admin_cannot_rate_a_students_answer(http, answer, app_sessions):
    assert rate(http, TEACHER, answer, rating="down").status_code == 404
    assert stored(app_sessions) == []


def test_every_query_for_a_students_rating_names_the_owner(http, answer, app_sessions):
    """Records the SQL of the student routes. The check that the answer is
    the caller's has the owner in its WHERE clause, and so does the delete."""

    statements = []
    engine = app_sessions.kw["bind"]

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    event.listen(engine, "before_cursor_execute", record)

    try:
        rate(http, BOB, answer, rating="up")
        rate(http, ALICE, answer, rating="up")
        http.delete(f"/messages/{answer}/feedback", headers=ALICE)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    checks = [s for s in statements if re.search(r"\bfrom messages\b", s)]
    deletes = [s for s in statements if s.startswith("delete from feedback")]

    assert len(checks) == 3 and len(deletes) == 1
    for statement in checks:
        assert "conversations.user_id = " in statement and "messages.role = " in statement, statement
    assert "feedback.user_id = " in deletes[0]
    # Bob's attempt never reached the feedback table.
    assert sum(1 for s in statements if s.startswith("insert into feedback")) == 1


# --- The admin list -------------------------------------------------------------


def test_an_admin_reads_every_rating_newest_first_with_question_and_answer(http, app_sessions):
    alices = add_turn(app_sessions, create(http, ALICE)["id"], question="What is a charter?")
    bobs = add_turn(app_sessions, create(http, BOB)["id"], question="Who signs it?")
    rate(http, ALICE, alices, rating="down", reason=STUDENT_WORDS)
    rate(http, BOB, bobs, rating="up")
    set_created(app_sessions, alices, datetime.now(timezone.utc) - timedelta(minutes=5))

    response = admin_list(http)

    assert response.status_code == 200
    body = response.json()
    assert body["next_cursor"] is None
    newest, older = body["feedback"]
    assert set(newest) == {
        "id", "message_id", "rating", "reason", "created_at", "updated_at",
        "question", "retrieval_query", "answer",
    }
    assert (newest["message_id"], newest["rating"], newest["reason"]) == (bobs, "up", None)
    assert (older["message_id"], older["rating"], older["reason"]) == (alices, "down", STUDENT_WORDS)
    assert (older["question"], older["retrieval_query"]) == ("What is a charter?", "What is a charter?")
    assert older["answer"] == ANSWER
    assert uuid.UUID(newest["id"]) and TIMESTAMP.match(newest["created_at"])


def test_the_admin_list_does_not_say_who_gave_a_rating(http, app_sessions):
    conversation = create(http, ALICE)
    rate(http, ALICE, add_turn(app_sessions, conversation["id"]), rating="down", reason=STUDENT_WORDS)

    with app_sessions() as session:
        owner = session.get(ConversationDB, uuid.UUID(conversation["id"])).user
        # No name is known for a user who signs in by invitation.
        secrets = [str(owner.id), owner.email, owner.object_id, conversation["id"]]

    text = json.dumps(admin_list(http).json())

    assert all(secrets)
    for secret in secrets:
        assert secret not in text


def test_the_answer_in_the_admin_list_does_not_name_its_conversation(answering_http):  # noqa: F811
    """A real answer, stored by POST /ask, carries `conversation_id` and
    `message_id` for the student who asked. The admin list drops both."""

    from test_assistant import CHARTER_QUESTION

    http = answering_http
    conversation = create(http, ALICE)
    asked = http.post(
        "/ask", json={"question": CHARTER_QUESTION, "conversation_id": conversation["id"]}, headers=ALICE
    ).json()
    assert asked["conversation_id"] == conversation["id"] and asked["message_id"]
    rate(http, ALICE, asked["message_id"], rating="up")

    (entry,) = admin_list(http).json()["feedback"]

    assert "conversation_id" not in entry["answer"] and "message_id" not in entry["answer"]
    assert conversation["id"] not in json.dumps(entry)
    # The message is named once, where the contract puts it, and the rest of
    # the answer is complete.
    assert entry["message_id"] == asked["message_id"]
    assert entry["answer"] == {k: v for k, v in asked.items() if k not in ("conversation_id", "message_id")}
    # The student still gets both when reading their own conversation.
    mine = http.get(f"/conversations/{conversation['id']}", headers=ALICE).json()
    assert mine["messages"][-1]["answer"]["conversation_id"] == conversation["id"]


def test_the_admin_query_selects_no_identity(http, answer, app_sessions):
    rate(http, ALICE, answer, rating="up")
    http.get("/me", headers=TEACHER)  # the admin's own user row, stored before recording
    statements = []
    engine = app_sessions.kw["bind"]

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    event.listen(engine, "before_cursor_execute", record)

    try:
        admin_list(http)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    [query] = [s for s in statements if "from feedback" in s]
    selected = query.split(" from ")[0]

    assert "user" not in selected and "conversation_id" not in selected
    assert " users" not in query and "join conversations" not in query


@pytest.mark.parametrize("who", [ALICE, BOB])
def test_a_student_cannot_read_the_ratings(http, answer, who, app_sessions):
    rate(http, ALICE, answer, rating="down", reason=STUDENT_WORDS)

    response = admin_list(http, who)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert STUDENT_WORDS not in response.text and "feedback" not in response.json()


def test_a_student_is_refused_before_the_database_is_read(http, answer, app_sessions):
    rate(http, ALICE, answer, rating="up")
    statements = []
    engine = app_sessions.kw["bind"]

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", record)

    try:
        assert admin_list(http, ALICE).status_code == 403
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert not any("feedback" in statement for statement in statements)


def test_the_admin_list_filters_by_rating(http, app_sessions):
    conversation = create(http, ALICE)["id"]
    up = add_turn(app_sessions, conversation)
    down = add_turn(app_sessions, conversation, question="And the sponsor?")
    rate(http, ALICE, up, rating="up")
    rate(http, ALICE, down, rating="down")

    assert [item["message_id"] for item in admin_list(http, rating="up").json()["feedback"]] == [up]
    assert [item["message_id"] for item in admin_list(http, rating="down").json()["feedback"]] == [down]
    assert [item["question"] for item in admin_list(http, rating="down").json()["feedback"]] == ["And the sponsor?"]


def test_the_admin_list_is_paged_with_a_cursor_and_misses_nothing(http, app_sessions):
    conversation = create(http, ALICE)["id"]
    now = datetime.now(timezone.utc)
    answers = []

    for number in range(5):
        answers.append(add_turn(app_sessions, conversation, question=f"Question {number}"))
        rate(http, ALICE, answers[-1], rating="up")
        set_created(app_sessions, answers[-1], now - timedelta(minutes=number))

    first = admin_list(http, limit=2).json()
    second = admin_list(http, limit=2, cursor=first["next_cursor"]).json()
    third = admin_list(http, limit=2, cursor=second["next_cursor"]).json()

    seen = [item["message_id"] for page in (first, second, third) for item in page["feedback"]]
    assert seen == answers
    assert first["next_cursor"] and second["next_cursor"] and third["next_cursor"] is None


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"limit": "many"}, {"rating": "sideways"}, {"cursor": "nonsense"}]
)
def test_invalid_list_parameters_are_refused(http, params):
    response = admin_list(http, **params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


# --- Sign-in and failures -------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/messages/" + str(uuid.uuid4()) + "/feedback"),
        ("DELETE", "/messages/" + str(uuid.uuid4()) + "/feedback"),
        ("GET", "/admin/feedback"),
    ],
)
def test_every_feedback_route_needs_a_token(http, method, path):
    response = http.request(method, path, json={"rating": "up"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_when_the_application_database_is_down_the_answer_is_storage_unavailable(
    http, answer, caplog
):
    http.app.state.storage = unreachable_sessions()

    for response in (
        rate(http, ALICE, answer, rating="up"),
        http.delete(f"/messages/{answer}/feedback", headers=ALICE),
        admin_list(http),
    ):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "storage_unavailable"
        assert "127.0.0.1" not in response.text and "password" not in response.text.lower()


def test_a_browser_may_send_put_from_an_allowed_origin(pipeline, app_sessions, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from aipm_rag.api import create_app
    from test_assistant import CONFIG
    from test_auth import authenticator

    monkeypatch.setenv("AIPM_API_CORS_ORIGINS", "http://localhost:5173")
    app = create_app(
        pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions, auth=authenticator()
    )
    response = TestClient(app).options(
        "/messages/" + str(uuid.uuid4()) + "/feedback",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "PUT"},
    )

    assert response.status_code == 200
    assert "PUT" in response.headers["access-control-allow-methods"]


def test_feedback_never_touches_the_knowledge_database(http, answer, SessionLocal):
    before = table_checksums(SessionLocal)

    rate(http, ALICE, answer, rating="down", reason=STUDENT_WORDS)
    admin_list(http)
    http.delete(f"/messages/{answer}/feedback", headers=ALICE)

    assert table_checksums(SessionLocal) == before
