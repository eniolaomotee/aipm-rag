"""Conversations: a student creates, lists, reads and deletes their own, and
can never reach anyone else's.

Sign-in is enforced here, with the stand-in sessions of test_auth, so
that "another student" is a different verified account and not a parameter.
"""

import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from aipm_rag.api import create_app
from aipm_rag.app_models import ConversationDB, FeedbackDB, MessageDB, UserDB
from aipm_rag.app_store import decode_cursor, encode_cursor
from aipm_rag.db_models import Base
from test_app_database import SECRET_PASSWORD, SECRET_USER, unreachable_sessions
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import ADMIN, authenticator, bearer

ALICE = bearer(oid="alice", preferred_username="alice@school.example", name="Alice")
BOB = bearer(oid="bob", preferred_username="bob@school.example", name="Bob")
TEACHER = bearer(oid="teacher", preferred_username=ADMIN, name="Teacher")

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

ANSWER = {
    "answer": "A charter names the sponsor.",
    "sources": [{"chunk_id": 7, "document_id": "pm-general/charter", "document_title": "Charter"}],
    "insufficient_context": False,
    "evidence_level": "sufficient",
    "limitation": None,
    "retrieved_chunk_ids": [7, 8],
    "rejected_citations": [],
}


@pytest.fixture
def http(pipeline, app_sessions):  # noqa: F811
    app = create_app(
        pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions, auth=authenticator()
    )

    return TestClient(app)


def create(http, who, **body) -> dict:
    response = http.post("/conversations", json=body, headers=who)
    assert response.status_code == 201, response.text

    return response.json()


def add_turn(app_sessions, conversation_id: str, question="What is a charter?", rating=None, at=None):
    """Store a question and its answer, as answering will. Returns the answer's ID."""

    with app_sessions.begin() as session:
        conversation = session.get(ConversationDB, uuid.UUID(conversation_id))
        position = len(conversation.messages)
        session.add(
            MessageDB(conversation=conversation, position=position, role="user", content=question)
        )
        reply = MessageDB(
            conversation=conversation,
            position=position + 1,
            role="assistant",
            content=ANSWER["answer"],
            answer=ANSWER,
            retrieval_query=question,
        )
        session.add(reply)
        session.flush()

        if rating:
            session.add(FeedbackDB(message=reply, user_id=conversation.user_id, rating=rating))

        if at is not None:
            conversation.updated_at = at

        return str(reply.id)


def set_updated(app_sessions, conversation_id: str, at: datetime) -> None:
    with app_sessions.begin() as session:
        session.get(ConversationDB, uuid.UUID(conversation_id)).updated_at = at


# --- Creating -------------------------------------------------------------------


def test_a_conversation_is_created_for_the_caller(http, app_sessions):
    body = create(http, ALICE, title="  Project charter  ")

    assert set(body) == {"id", "title", "created_at", "updated_at", "message_count"}
    assert uuid.UUID(body["id"])
    assert body["title"] == "Project charter"
    assert body["message_count"] == 0
    assert TIMESTAMP.match(body["created_at"]) and TIMESTAMP.match(body["updated_at"])

    with app_sessions() as session:
        owner = session.get(ConversationDB, uuid.UUID(body["id"])).user

    assert owner.email == "alice@school.example"


def test_a_title_is_optional(http):
    assert create(http, ALICE)["title"] is None
    assert create(http, ALICE, title=None)["title"] is None


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({"title": ""}, "title"),
        ({"title": "   "}, "title"),
        ({"title": "x" * 201}, "title"),
        ({"title": 5}, "title"),
        ({"title": ["a"]}, "title"),
        ({"owner": "bob"}, "owner"),
        ({"user_id": str(uuid.uuid4())}, "user_id"),
        ({"id": str(uuid.uuid4())}, "id"),
        ([], "body"),
        ("text", "body"),
    ],
)
def test_an_invalid_body_is_refused_and_nothing_is_created(http, app_sessions, body, problem):
    response = http.post("/conversations", json=body, headers=ALICE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert problem in response.json()["error"]["message"]

    with app_sessions() as session:
        assert session.query(ConversationDB).count() == 0


def test_a_title_of_exactly_200_characters_is_accepted(http):
    assert create(http, ALICE, title="x" * 200)["title"] == "x" * 200


def test_a_missing_body_is_refused(http):
    response = http.post("/conversations", headers=ALICE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


# --- Listing --------------------------------------------------------------------


def listed(http, who, **params) -> dict:
    response = http.get("/conversations", params=params, headers=who)
    assert response.status_code == 200, response.text

    return response.json()


def test_someone_with_no_conversations_gets_an_empty_list(http):
    assert listed(http, ALICE) == {"conversations": [], "next_cursor": None}


def test_the_list_is_the_callers_own_most_recently_updated_first(http, app_sessions):
    base = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    oldest = create(http, ALICE, title="oldest")
    middle = create(http, ALICE, title="middle")
    newest = create(http, ALICE, title="newest")
    set_updated(app_sessions, oldest["id"], base)
    set_updated(app_sessions, newest["id"], base + timedelta(hours=2))
    add_turn(app_sessions, middle["id"], at=base + timedelta(hours=1))

    body = listed(http, ALICE)

    assert [item["title"] for item in body["conversations"]] == ["newest", "middle", "oldest"]
    assert [item["message_count"] for item in body["conversations"]] == [0, 2, 0]
    assert body["conversations"][1]["updated_at"] == "2026-12-01T13:00:00Z"
    assert body["next_cursor"] is None
    # Messages are not part of a list.
    assert all("messages" not in item for item in body["conversations"])


def test_the_list_is_paged_with_a_cursor_and_misses_nothing(http, app_sessions):
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    created = [create(http, ALICE, title=f"c{number}") for number in range(7)]

    # Two share a time, so the order within a time is also settled.
    for number, conversation in enumerate(created):
        set_updated(app_sessions, conversation["id"], base + timedelta(minutes=number // 2))

    seen, cursor, pages = [], None, 0

    while True:
        params = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        body = listed(http, ALICE, **params)
        seen += [item["id"] for item in body["conversations"]]
        pages += 1
        cursor = body["next_cursor"]

        if cursor is None:
            break

    assert pages == 3
    assert len(seen) == 7 and set(seen) == {conversation["id"] for conversation in created}
    assert seen == [item["id"] for item in listed(http, ALICE, limit=100)["conversations"]]


def test_a_full_last_page_has_no_cursor(http):
    for _ in range(2):
        create(http, ALICE)

    assert listed(http, ALICE, limit=2)["next_cursor"] is None


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"limit": -1}, {"limit": "many"}])
def test_a_limit_out_of_range_is_refused(http, params):
    response = http.get("/conversations", params=params, headers=ALICE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "cursor",
    ["nonsense", "e30", "W10", "WyJub3QgYSBkYXRlIiwgIngiXQ", "x" * 600, "'; DROP TABLE conversations; --"],
)
def test_a_cursor_the_server_did_not_issue_is_refused(http, cursor):
    response = http.get("/conversations", params={"cursor": cursor}, headers=ALICE)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_unknown_query_parameters_are_ignored(http):
    create(http, ALICE)

    assert len(listed(http, ALICE, user_id=str(uuid.uuid4()), owner="bob")["conversations"]) == 1


# --- Reading --------------------------------------------------------------------


def test_a_conversation_is_read_with_its_messages_oldest_first(http, app_sessions):
    conversation = create(http, ALICE, title="Charter")
    first = add_turn(app_sessions, conversation["id"], question="What is a charter?", rating="up")
    add_turn(app_sessions, conversation["id"], question="Explain that more simply.")

    response = http.get(f"/conversations/{conversation['id']}", headers=ALICE)

    assert response.status_code == 200
    body = response.json()
    # `workflow` says where it stands in a guided workflow: null in none.
    assert set(body) == {"id", "title", "created_at", "updated_at", "message_count", "messages", "workflow"}
    assert body["workflow"] is None
    assert body["message_count"] == 4

    messages = body["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user", "assistant"]
    assert [message["content"] for message in messages] == [
        "What is a charter?",
        ANSWER["answer"],
        "Explain that more simply.",
        ANSWER["answer"],
    ]

    for message in messages:
        assert set(message) == {"id", "role", "content", "created_at", "answer", "feedback"}
        assert TIMESTAMP.match(message["created_at"])

    question, answer = messages[0], messages[1]
    assert question["answer"] is None and question["feedback"] is None
    # The stored response, complete.
    assert answer["answer"] == ANSWER
    assert answer["id"] == first
    assert answer["feedback"]["rating"] == "up"
    assert answer["feedback"]["message_id"] == first
    assert set(answer["feedback"]) == {"message_id", "rating", "reason", "created_at", "updated_at"}
    assert messages[3]["feedback"] is None


def test_an_empty_conversation_is_read_with_no_messages(http):
    conversation = create(http, ALICE)

    body = http.get(f"/conversations/{conversation['id']}", headers=ALICE).json()

    assert body["messages"] == [] and body["message_count"] == 0


# --- Deleting -------------------------------------------------------------------


def test_deleting_removes_the_conversation_its_messages_and_their_feedback(http, app_sessions):
    kept = create(http, ALICE, title="kept")
    gone = create(http, ALICE, title="gone")
    add_turn(app_sessions, kept["id"], rating="up")
    add_turn(app_sessions, gone["id"], rating="down")

    response = http.delete(f"/conversations/{gone['id']}", headers=ALICE)

    assert response.status_code == 204
    assert response.content == b""

    with app_sessions() as session:
        assert session.query(ConversationDB).count() == 1
        assert session.query(MessageDB).count() == 2
        assert session.query(FeedbackDB).count() == 1
        assert session.query(UserDB).count() == 1

    assert [item["title"] for item in listed(http, ALICE)["conversations"]] == ["kept"]
    assert http.get(f"/conversations/{gone['id']}", headers=ALICE).status_code == 404
    # Deleting it again is not found.
    assert http.delete(f"/conversations/{gone['id']}", headers=ALICE).status_code == 404


# --- Not found ------------------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "DELETE"])
@pytest.mark.parametrize(
    "identifier",
    [
        str(uuid.uuid4()),
        "not-a-uuid",
        "1",
        "0",
        "null",
        "' OR '1'='1",
        "00000000-0000-0000-0000-000000000000",
        "{" + str(uuid.uuid4()) + "}",
        uuid.uuid4().hex,
    ],
)
def test_an_identifier_that_names_nothing_is_not_found(http, method, identifier):
    response = http.request(method, f"/conversations/{identifier}", headers=ALICE)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "conversation_not_found"


# --- Another student's conversation ---------------------------------------------
#
# The point of the whole file. Alice's conversation exists, with a question,
# an answer and a rating. Bob is a different, equally valid account.


@pytest.fixture
def alices(http, app_sessions) -> dict:
    conversation = create(http, ALICE, title="Alice's private questions")
    add_turn(app_sessions, conversation["id"], question="Alice asked this.", rating="up")

    return conversation


def without_request_id(response) -> tuple:
    error = response.json()["error"]

    return response.status_code, error["code"], error["message"]


def test_another_student_cannot_read_it(http, alices):
    response = http.get(f"/conversations/{alices['id']}", headers=BOB)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "conversation_not_found"
    assert "Alice" not in response.text


def test_another_student_cannot_delete_it(http, alices, app_sessions):
    response = http.delete(f"/conversations/{alices['id']}", headers=BOB)

    assert response.status_code == 404

    with app_sessions() as session:
        assert session.query(ConversationDB).count() == 1
        assert session.query(MessageDB).count() == 2
        assert session.query(FeedbackDB).count() == 1

    # Alice still has it, intact.
    assert http.get(f"/conversations/{alices['id']}", headers=ALICE).json()["message_count"] == 2


def test_another_student_does_not_see_it_listed(http, alices):
    bobs = create(http, BOB, title="Bob's")

    assert [item["id"] for item in listed(http, BOB)["conversations"]] == [bobs["id"]]
    assert [item["id"] for item in listed(http, ALICE)["conversations"]] == [alices["id"]]
    assert "Alice" not in http.get("/conversations", headers=BOB).text


def test_someone_elses_and_a_missing_one_are_answered_identically(http, alices):
    """So that an identifier cannot be tested for existence."""

    missing = str(uuid.uuid4())

    for method in ("GET", "DELETE"):
        theirs = http.request(method, f"/conversations/{alices['id']}", headers=BOB)
        nothing = http.request(method, f"/conversations/{missing}", headers=BOB)

        assert without_request_id(theirs) == without_request_id(nothing)
        assert set(theirs.headers) == set(nothing.headers)


def test_an_admin_cannot_read_list_or_delete_a_students_conversation(http, alices, app_sessions):
    assert http.get("/me", headers=TEACHER).json()["role"] == "admin"

    assert http.get(f"/conversations/{alices['id']}", headers=TEACHER).status_code == 404
    assert http.delete(f"/conversations/{alices['id']}", headers=TEACHER).status_code == 404
    assert listed(http, TEACHER)["conversations"] == []

    with app_sessions() as session:
        assert session.query(ConversationDB).count() == 1


def test_a_cursor_is_a_position_and_not_a_permission(http, alices, app_sessions):
    """Bob replays Alice's cursor, and one he builds himself around her
    conversation. Either way he pages through his own, which are none."""

    for number in range(3):
        create(http, ALICE, title=f"more {number}")

    alices_cursor = listed(http, ALICE, limit=1)["next_cursor"]
    assert alices_cursor

    forged = encode_cursor(datetime(2100, 1, 1, tzinfo=timezone.utc), uuid.UUID(alices["id"]))

    for cursor in (alices_cursor, forged):
        assert listed(http, BOB, cursor=cursor) == {"conversations": [], "next_cursor": None}

    # And the cursor itself carries no user.
    moment, identifier = decode_cursor(alices_cursor)
    assert isinstance(moment, datetime) and isinstance(identifier, uuid.UUID)


def test_the_owner_cannot_be_chosen_by_the_request(http, alices, app_sessions):
    """Nothing Bob can put in a request makes him Alice."""

    with app_sessions() as session:
        alice_id = str(session.query(UserDB).filter_by(email="alice@school.example").one().id)

    spoofed = {**BOB, "X-User-Id": alice_id, "X-Forwarded-User": "alice@school.example"}

    assert http.get(f"/conversations/{alices['id']}", headers=spoofed).status_code == 404
    assert http.get(
        f"/conversations/{alices['id']}", params={"user_id": alice_id}, headers=BOB
    ).status_code == 404
    assert listed(http, BOB, user_id=alice_id)["conversations"] == []
    assert http.post("/conversations", json={"user_id": alice_id}, headers=BOB).status_code == 422


def test_a_user_is_their_address_however_it_is_written(http):
    """With sign-in by invitation the address is the person: the same address
    is the same user, and a different one never is, however alike."""

    one = bearer(preferred_username="shared@school.example")
    same = bearer(preferred_username="Shared@School.Example")
    alike = bearer(preferred_username="shared2@school.example")
    conversation = create(http, one, title="mine")

    assert http.get(f"/conversations/{conversation['id']}", headers=same).status_code == 200
    assert http.get(f"/conversations/{conversation['id']}", headers=alike).status_code == 404
    assert listed(http, alike)["conversations"] == []


def test_every_query_for_a_conversation_names_its_owner(http, alices, app_sessions):
    """Records the SQL the routes send. Each statement that touches
    conversations has the owner in its WHERE clause, or inserts one."""

    from sqlalchemy import event

    statements = []
    engine = app_sessions.kw["bind"]

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    event.listen(engine, "before_cursor_execute", record)

    try:
        created = create(http, BOB)
        listed(http, BOB)
        http.get(f"/conversations/{created['id']}", headers=BOB)
        http.get(f"/conversations/{alices['id']}", headers=BOB)
        http.delete(f"/conversations/{alices['id']}", headers=BOB)
        http.delete(f"/conversations/{created['id']}", headers=BOB)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    touching = [
        statement
        for statement in statements
        if re.search(r"\b(from|into|update) conversations\b", statement)
    ]

    assert len(touching) >= 6

    for statement in touching:
        if statement.startswith("insert"):
            assert "user_id" in statement
        else:
            assert "conversations.user_id = " in statement, statement


# --- Sign-in and failures -------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/conversations"),
        ("GET", "/conversations"),
        ("GET", "/conversations/" + str(uuid.uuid4())),
        ("DELETE", "/conversations/" + str(uuid.uuid4())),
    ],
)
def test_every_conversation_route_needs_a_token(http, method, path):
    response = http.request(method, path)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_an_account_that_is_not_allowed_in_cannot_create_one(http, app_sessions):
    stranger = bearer(oid="stranger", preferred_username="stranger@elsewhere.example")

    # Not invited, so there is no session to be forbidden with: 401.
    assert http.post("/conversations", json={}, headers=stranger).status_code == 401

    with app_sessions() as session:
        assert session.query(ConversationDB).count() == 0 and session.query(UserDB).count() == 0


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/conversations", {}),
        ("GET", "/conversations", None),
        ("GET", "/conversations/" + str(uuid.uuid4()), None),
        ("DELETE", "/conversations/" + str(uuid.uuid4()), None),
    ],
)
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

    for secret in (SECRET_USER, SECRET_PASSWORD, "127.0.0.1", "psycopg", "sqlalchemy"):
        assert secret not in response.text


def test_the_knowledge_database_is_not_touched(http, SessionLocal, app_sessions):
    def rows():
        with SessionLocal() as session:
            return {
                table: session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                for table in Base.metadata.tables
            }

    before = rows()
    conversation = create(http, ALICE)
    add_turn(app_sessions, conversation["id"])
    listed(http, ALICE)
    http.get(f"/conversations/{conversation['id']}", headers=ALICE)
    http.delete(f"/conversations/{conversation['id']}", headers=ALICE)

    assert rows() == before
