"""The connector and action routes: connecting a service, and confirming a
write the assistant proposed.

Sign-in is enforced, with the stand-in sessions of test_auth, so that
"another student" is a different verified account. The fake connector
stands in for every outside service.
"""

import base64
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aipm_rag.api import create_app
from aipm_rag.api_connectors import CONNECT_ATTEMPTS, ConnectorSetup, connectors_from_env
from aipm_rag.app_models import ConnectorActionDB, ConnectorCredentialDB, UserDB
from aipm_rag.assistant import AssistantConfigurationError
from aipm_rag.connector_store import (
    CredentialBox,
    CredentialsUnreadable,
    credentials_lookup,
    propose_action,
)
from aipm_rag.connectors import ConnectorConfigurationError, Registry
from aipm_rag.connectors.dispatch import ProposedWrite
from aipm_rag.connectors.fake import FakeConnector
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE, BOB, TIMESTAMP, create

# Generated at run time: the secret scan flags fixed values that look like credentials.
ALICE_TOKEN = "fake-" + os.urandom(8).hex()
BOB_TOKEN = "fake-" + os.urandom(8).hex()

CREATE = ProposedWrite(
    "fake", "create_items", {"items": [{"title": "Sign-in page"}, {"title": "Backlog view"}]},
    "Create 2 items in the fake service",
)


@pytest.fixture
def fake():
    return FakeConnector()


@pytest.fixture
def box():
    return CredentialBox(os.urandom(32))


@pytest.fixture
def http(pipeline, app_sessions, fake, box):  # noqa: F811
    app = create_app(
        pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions, auth=authenticator(),
        connectors=ConnectorSetup(Registry([fake]), box),
    )

    return TestClient(app)


@pytest.fixture
def off(pipeline, app_sessions):  # noqa: F811
    """The API with no connector switched on: the default."""

    app = create_app(
        pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions, auth=authenticator(),
        connectors=ConnectorSetup(),
    )

    return TestClient(app)


def connect(http, who, token):
    return http.put("/connectors/fake/credentials", json={"credentials": {"token": token}}, headers=who)


def user_id(app_sessions, email):
    with app_sessions() as session:
        return session.query(UserDB).filter_by(email=email).one().id


def proposed(http, app_sessions, who=ALICE, email="alice@school.example", write=CREATE) -> str:
    """A write proposed to a user, as answering a question will. Returns its ID."""

    http.get("/connectors", headers=who)  # the user exists once they have called

    return str(propose_action(app_sessions, user_id(app_sessions, email), write).id)


def set_expired(app_sessions, action_id):
    with app_sessions.begin() as session:
        session.get(ConnectorActionDB, uuid.UUID(action_id)).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)


# --- Off by default ------------------------------------------------------------


def test_with_no_connector_on_nothing_is_listed_and_nothing_is_found(off):
    assert off.get("/connectors", headers=ALICE).json() == {"connectors": []}

    response = off.put("/connectors/fake/credentials", json={"credentials": {"token": "x"}}, headers=ALICE)
    assert (response.status_code, response.json()["error"]["code"]) == (404, "connector_not_found")

    for method, path in [("get", ""), ("post", "/confirm"), ("post", "/cancel")]:
        response = getattr(off, method)(f"/actions/{uuid.uuid4()}{path}", headers=ALICE)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "action_not_found")


def test_the_routes_need_a_session(http):
    assert http.get("/connectors").status_code == 401
    assert http.post(f"/actions/{uuid.uuid4()}/confirm").status_code == 401


# --- Connecting ----------------------------------------------------------------


def test_a_connector_is_listed_with_what_it_needs(http):
    response = http.get("/connectors", headers=ALICE)

    assert response.status_code == 200
    assert response.json() == {
        "connectors": [
            {"name": "fake", "title": "Fake service", "connected": False, "account": None,
             "connected_at": None, "fields": [{"name": "token", "label": "Token", "secret": True}],
             "auth": "credentials", "site": None}
        ]
    }


def test_connecting_checks_the_credentials_and_stores_them_sealed(http, app_sessions):
    response = connect(http, ALICE, ALICE_TOKEN)

    assert response.status_code == 200
    body = response.json()
    assert (body["connected"], body["account"]) == (True, "Fake account")
    assert TIMESTAMP.match(body["connected_at"])
    assert http.get("/connectors", headers=ALICE).json()["connectors"][0]["connected"] is True

    with app_sessions() as session:
        sealed = session.query(ConnectorCredentialDB).one().sealed

    assert ALICE_TOKEN not in sealed
    assert ALICE_TOKEN not in response.text


def test_connecting_again_replaces_the_credentials(http, app_sessions, fake):
    connect(http, ALICE, "first-" + ALICE_TOKEN)
    connect(http, ALICE, ALICE_TOKEN)
    fake.seed(ALICE_TOKEN, "Only under the second token")

    with app_sessions() as session:
        assert session.query(ConnectorCredentialDB).count() == 1


def test_credentials_the_service_refuses_are_not_stored(http, app_sessions):
    response = connect(http, ALICE, "rejected")

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    with app_sessions() as session:
        assert session.query(ConnectorCredentialDB).count() == 0


def test_an_unreachable_service_is_503_and_nothing_is_stored(http, app_sessions, fake):
    fake.unavailable = True

    response = connect(http, ALICE, ALICE_TOKEN)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "connector_unavailable")
    with app_sessions() as session:
        assert session.query(ConnectorCredentialDB).count() == 0


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"credentials": {}},
        {"credentials": {"token": ""}},
        {"credentials": {"token": "   "}},
        {"credentials": {"token": "x" * 1001}},
        {"credentials": {"token": 5}},
        {"credentials": {"token": "a", "email": "b"}},
        {"credentials": {"password": "a"}},
        {"credentials": "a-token"},
        {"credentials": {"token": "a"}, "user_id": str(uuid.uuid4())},
    ],
)
def test_a_malformed_body_is_invalid_and_its_values_are_not_repeated(http, app_sessions, body):
    response = http.put("/connectors/fake/credentials", json=body, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_request")
    assert "x" * 50 not in response.text
    with app_sessions() as session:
        assert session.query(ConnectorCredentialDB).count() == 0


def test_an_unknown_connector_is_not_found(http):
    response = http.put("/connectors/jira/credentials", json={"credentials": {"token": "a"}}, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (404, "connector_not_found")


def test_one_users_connection_is_not_anothers(http):
    connect(http, ALICE, ALICE_TOKEN)

    assert http.get("/connectors", headers=BOB).json()["connectors"][0]["connected"] is False


def test_disconnecting_forgets_the_credentials_and_cancels_pending_actions(http, app_sessions):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)

    assert http.delete("/connectors/fake/credentials", headers=ALICE).status_code == 204
    assert http.delete("/connectors/fake/credentials", headers=ALICE).status_code == 204

    assert http.get("/connectors", headers=ALICE).json()["connectors"][0]["connected"] is False
    assert http.get(f"/actions/{action}", headers=ALICE).json()["status"] == "cancelled"


def test_disconnecting_leaves_other_users_alone(http, app_sessions):
    connect(http, ALICE, ALICE_TOKEN)
    connect(http, BOB, BOB_TOKEN)
    bobs = proposed(http, app_sessions, BOB, "bob@school.example")

    http.delete("/connectors/fake/credentials", headers=ALICE)

    assert http.get("/connectors", headers=BOB).json()["connectors"][0]["connected"] is True
    assert http.get(f"/actions/{bobs}", headers=BOB).json()["status"] == "pending"


def test_no_credential_reaches_the_log(http, caplog):
    caplog.set_level(logging.DEBUG)

    connect(http, ALICE, ALICE_TOKEN)
    connect(http, BOB, "rejected")

    assert ALICE_TOKEN not in caplog.text


# --- Actions -------------------------------------------------------------------


def test_a_pending_action_is_read_by_its_owner(http, app_sessions):
    conversation = create(http, ALICE)
    http.get("/connectors", headers=ALICE)
    action = propose_action(
        app_sessions, user_id(app_sessions, "alice@school.example"), CREATE,
        conversation_id=uuid.UUID(conversation["id"]),
    )

    response = http.get(f"/actions/{action.id}", headers=ALICE)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "id", "connector", "operation", "summary", "details", "status", "result",
        "conversation_id", "message_id", "created_at", "expires_at",
    }
    assert (body["status"], body["summary"], body["details"]) == ("pending", CREATE.summary, CREATE.arguments)
    assert (body["conversation_id"], body["message_id"], body["result"]) == (conversation["id"], None, None)
    created = datetime.strptime(body["created_at"], "%Y-%m-%dT%H:%M:%SZ")
    expires = datetime.strptime(body["expires_at"], "%Y-%m-%dT%H:%M:%SZ")
    assert expires - created == timedelta(minutes=30)


def test_someone_elses_action_looks_like_no_action(http, app_sessions, fake):
    connect(http, BOB, BOB_TOKEN)
    alices = proposed(http, app_sessions)
    missing = str(uuid.uuid4())

    for path in ("", "/confirm", "/cancel"):
        method = http.get if path == "" else http.post
        theirs, nothing = method(f"/actions/{alices}{path}", headers=BOB), method(f"/actions/{missing}{path}", headers=BOB)

        assert theirs.status_code == nothing.status_code == 404
        assert theirs.json()["error"]["code"] == nothing.json()["error"]["code"] == "action_not_found"
        assert theirs.json()["error"]["message"] == nothing.json()["error"]["message"]

    assert fake.calls == []
    assert http.get(f"/actions/{alices}", headers=ALICE).json()["status"] == "pending"


def test_an_identifier_that_is_not_a_uuid_is_not_found(http):
    assert http.get("/actions/not-a-uuid", headers=ALICE).json()["error"]["code"] == "action_not_found"


def test_confirming_runs_the_stored_arguments_once(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)

    response = http.post(f"/actions/{action}/confirm", headers=ALICE)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "done"
    assert body["result"] == {"summary": "Created 2 items", "data": [{"key": "FAKE-1"}, {"key": "FAKE-2"}]}
    assert [item["title"] for item in fake.items(ALICE_TOKEN)] == ["Sign-in page", "Backlog view"]
    assert fake.items(BOB_TOKEN) == []

    again = http.post(f"/actions/{action}/confirm", headers=ALICE)

    assert (again.status_code, again.json()["error"]["code"]) == (409, "action_not_pending")
    assert len(fake.items(ALICE_TOKEN)) == 2
    assert http.get(f"/actions/{action}", headers=ALICE).json()["status"] == "done"


def test_two_confirmations_at_once_run_it_once(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)
    start = threading.Barrier(2)
    statuses = []

    def confirm():
        start.wait()
        statuses.append(http.post(f"/actions/{action}/confirm", headers=ALICE).status_code)

    threads = [threading.Thread(target=confirm) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(statuses) == [200, 409]
    assert fake.calls == ["create_items"]
    assert len(fake.items(ALICE_TOKEN)) == 2


def test_an_expired_action_cannot_run(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)
    set_expired(app_sessions, action)

    response = http.post(f"/actions/{action}/confirm", headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "action_not_pending")
    assert http.get(f"/actions/{action}", headers=ALICE).json()["status"] == "expired"
    assert fake.calls == []


def test_a_cancelled_action_cannot_run(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)

    first = http.post(f"/actions/{action}/cancel", headers=ALICE)
    second = http.post(f"/actions/{action}/cancel", headers=ALICE)
    confirmed = http.post(f"/actions/{action}/confirm", headers=ALICE)

    assert (first.status_code, first.json()["status"]) == (200, "cancelled")
    assert (second.status_code, second.json()["status"]) == (200, "cancelled")
    assert (confirmed.status_code, confirmed.json()["error"]["code"]) == (409, "action_not_pending")
    assert fake.calls == []


def test_a_finished_or_expired_action_cannot_be_cancelled(http, app_sessions):
    connect(http, ALICE, ALICE_TOKEN)
    done = proposed(http, app_sessions)
    http.post(f"/actions/{done}/confirm", headers=ALICE)
    expired = proposed(http, app_sessions)
    set_expired(app_sessions, expired)

    for action in (done, expired):
        response = http.post(f"/actions/{action}/cancel", headers=ALICE)
        assert (response.status_code, response.json()["error"]["code"]) == (409, "action_not_pending")


def test_confirming_without_a_connection_fails_and_says_why(http, app_sessions, fake):
    action = proposed(http, app_sessions)

    body = http.post(f"/actions/{action}/confirm", headers=ALICE).json()

    assert body["status"] == "failed"
    assert body["result"]["code"] == "connector_not_connected"
    assert body["result"]["message"].startswith("The service is not connected.")
    assert fake.calls == []


def test_a_write_that_fails_part_way_says_what_was_done(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    fake.fail_after = 1
    action = proposed(http, app_sessions)

    body = http.post(f"/actions/{action}/confirm", headers=ALICE).json()

    assert body["status"] == "failed"
    assert body["result"] == {
        "code": "operation_failed",
        "message": "The service refused or failed the action.",
        "partial": [{"key": "FAKE-1"}],
    }


def test_an_unexpected_failure_is_recorded_and_never_left_running(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)
    secret = "driver said: host=db.internal user=owner"

    def explode(arguments, credentials):
        raise RuntimeError(secret)

    # Operations are frozen; this fake is this test's own.
    object.__setattr__(fake.operation("create_items"), "run", explode)

    response = http.post(f"/actions/{action}/confirm", headers=ALICE)

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["result"]["code"]) == ("failed", "internal_error")
    assert secret not in response.text


def test_arguments_tampered_with_in_storage_are_refused(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)

    with app_sessions.begin() as session:
        session.get(ConnectorActionDB, uuid.UUID(action)).arguments = {"items": [], "delete_all": True}

    body = http.post(f"/actions/{action}/confirm", headers=ALICE).json()

    assert (body["status"], body["result"]["code"]) == ("failed", "invalid_arguments")
    assert fake.calls == []


# --- Sealing -------------------------------------------------------------------


def test_sealed_credentials_open_only_for_their_user_and_connector(box):
    alice, bob = uuid.uuid4(), uuid.uuid4()
    sealed = box.seal(alice, "fake", {"token": ALICE_TOKEN})

    assert box.open(alice, "fake", sealed)["token"] == ALICE_TOKEN

    for who, connector in ((bob, "fake"), (alice, "jira")):
        with pytest.raises(CredentialsUnreadable):
            box.open(who, connector, sealed)


def test_credentials_moved_to_another_user_count_as_not_connected(http, app_sessions, box):
    connect(http, ALICE, ALICE_TOKEN)
    http.get("/connectors", headers=BOB)
    bob = user_id(app_sessions, "bob@school.example")

    with app_sessions.begin() as session:
        row = session.query(ConnectorCredentialDB).one()
        session.add(ConnectorCredentialDB(user_id=bob, connector="fake", sealed=row.sealed, account=row.account))

    assert credentials_lookup(app_sessions, box, bob)("fake") is None


def test_credentials_sealed_with_another_key_count_as_not_connected(http, app_sessions):
    connect(http, ALICE, ALICE_TOKEN)
    alice = user_id(app_sessions, "alice@school.example")

    assert credentials_lookup(app_sessions, CredentialBox(os.urandom(32)), alice)("fake") is None


def test_a_box_never_shows_its_key():
    key = os.urandom(32)

    assert key.hex() not in repr(CredentialBox(key))


# --- Settings ------------------------------------------------------------------


def a_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def test_the_settings_switch_connectors_on():
    setup = connectors_from_env({"AIPM_CONNECTORS": "fake", "AIPM_CONNECTOR_KEY": a_key()})

    assert setup.on and setup.registry.names == ("fake",)


def test_no_setting_means_off_and_needs_no_key():
    assert not connectors_from_env({}).on


@pytest.mark.parametrize("key", ["short", "not base64 !!", base64.urlsafe_b64encode(b"x" * 16).decode()])
def test_a_key_that_is_not_32_bytes_is_refused_without_repeating_it(key):
    with pytest.raises(ConnectorConfigurationError, match="AIPM_CONNECTOR_KEY") as failure:
        connectors_from_env({"AIPM_CONNECTORS": "fake", "AIPM_CONNECTOR_KEY": key})

    assert key not in str(failure.value)


def test_the_server_does_not_start_with_bad_connector_settings(pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_CONNECTORS", "trello")
    monkeypatch.setenv("AIPM_CONNECTOR_KEY", a_key())

    with pytest.raises(AssistantConfigurationError, match="AIPM_CONNECTORS"):
        create_app(pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions, auth=authenticator())


def test_by_default_no_connector_is_on(pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.delenv("AIPM_CONNECTORS", raising=False)
    app = create_app(pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions, auth=authenticator())

    assert TestClient(app).get("/connectors", headers=ALICE).json() == {"connectors": []}


# --- Review fixes: nothing of a connector's own error is logged; limits ----------


def test_an_unexpected_failure_while_confirming_logs_no_credential(http, app_sessions, fake, caplog):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)

    def explode(arguments, credentials):
        raise RuntimeError(f"POST https://internal.example/api failed with token {credentials['token']}")

    object.__setattr__(fake.operation("create_items"), "run", explode)

    with caplog.at_level(logging.DEBUG):
        response = http.post(f"/actions/{action}/confirm", headers=ALICE)

    assert (response.json()["status"], response.json()["result"]["code"]) == ("failed", "internal_error")

    for text in (response.text, caplog.text):
        assert ALICE_TOKEN not in text and "internal.example" not in text

    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize("error", [RuntimeError, ValueError])
def test_an_unexpected_failure_while_connecting_is_503_and_logs_no_credential(http, app_sessions, fake, caplog, error):
    def check(credentials):
        raise error(f"https://internal.example refused {credentials['token']}")

    fake.check = check

    with caplog.at_level(logging.DEBUG):
        response = connect(http, ALICE, ALICE_TOKEN)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "connector_unavailable")

    for text in (response.text, caplog.text):
        assert ALICE_TOKEN not in text and "internal.example" not in text

    with app_sessions() as session:
        assert session.query(ConnectorCredentialDB).count() == 0


def test_connecting_is_limited_per_user(http, fake):
    checked, check = [], fake.check
    fake.check = lambda credentials: checked.append(1) or check(credentials)

    for _ in range(CONNECT_ATTEMPTS):
        assert connect(http, ALICE, ALICE_TOKEN).status_code == 200

    refused = connect(http, ALICE, ALICE_TOKEN)

    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "rate_limited")
    assert int(refused.headers["retry-after"]) >= 1
    # The service was not called for the refused attempt.
    assert len(checked) == CONNECT_ATTEMPTS
    # Another user is not held back by it.
    assert connect(http, BOB, BOB_TOKEN).status_code == 200


def test_a_refused_body_does_not_count_as_an_attempt(http):
    for _ in range(CONNECT_ATTEMPTS + 2):
        assert http.put("/connectors/fake/credentials", json={"credentials": {}}, headers=ALICE).status_code == 422

    assert connect(http, ALICE, ALICE_TOKEN).status_code == 200


def set_running_since(app_sessions, action_id, minutes):
    with app_sessions.begin() as session:
        row = session.get(ConnectorActionDB, uuid.UUID(action_id))
        row.status = "running"
        row.updated_at = datetime.now(timezone.utc) - timedelta(minutes=minutes)


def test_an_action_left_running_is_closed_as_outcome_unknown_and_never_runs(http, app_sessions, fake):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)
    set_running_since(app_sessions, action, minutes=11)

    read = http.get(f"/actions/{action}", headers=ALICE).json()

    assert (read["status"], read["result"]["code"]) == ("failed", "outcome_unknown")
    assert http.post(f"/actions/{action}/confirm", headers=ALICE).status_code == 409
    assert http.post(f"/actions/{action}/cancel", headers=ALICE).status_code == 409
    assert fake.items(ALICE_TOKEN) == []


def test_an_action_that_only_just_started_running_is_left_alone(http, app_sessions):
    connect(http, ALICE, ALICE_TOKEN)
    action = proposed(http, app_sessions)
    set_running_since(app_sessions, action, minutes=2)

    assert http.get(f"/actions/{action}", headers=ALICE).json()["status"] == "running"
