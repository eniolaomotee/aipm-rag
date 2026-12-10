"""Signing in by invitation, through the API, with real invites, links and
sessions in the application test database. Only the email is a stand-in: an
outbox that keeps what would have been sent.
"""

import logging
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from aipm_rag import api_sign_in
from aipm_rag.api import create_app
from aipm_rag.app_models import InviteDB, SessionDB, SignInLinkDB, UserDB
from aipm_rag.auth import Authenticator, AuthSettings
from aipm_rag.sign_in_email import EmailNotSent
from aipm_rag.sign_in_store import token_hash
from test_api import error_of
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    chunk_of,
    cite,
    corpus,
    pipeline,
    read_only,
)
from test_auth import PAGE, Outbox

ALICE = "alice@school.example"
BOB = "bob@school.example"
TEACHER = "teacher@school.example"
NOBODY = "nobody@elsewhere.example"
# Most of this file is about sign-in by invitation; open sign-in has its own
# section at the end.
SETTINGS = AuthSettings(mode="invite", admin_emails=frozenset({TEACHER}), link_base_url=PAGE)
OPEN = AuthSettings(mode="open", admin_emails=frozenset({TEACHER}), link_base_url=PAGE)


class Service:
    """The API with sign-in enforced for real, and an outbox for its email."""

    def __init__(self, pipeline, storage, settings=SETTINGS, outbox=None):  # noqa: F811
        charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
        self.storage = storage
        self.outbox = outbox or Outbox()
        self.app = create_app(
            pipeline=pipeline, client=cite(charter.chunk_id), config=CONFIG,
            storage=storage, auth=Authenticator(settings), email=self.outbox,
        )
        self.http = TestClient(self.app)

    def request_link(self, email, **options):
        return self.http.post("/auth/links", json={"email": email}, **options)

    def link_token(self, email) -> str:
        """Ask for a link and take its token out of the email."""

        before = len(self.outbox.sent)
        assert self.request_link(email).status_code == 202
        assert len(self.outbox.sent) == before + 1, "no email was sent"
        address, link = self.outbox.sent[-1]
        assert address == email and link.startswith(PAGE + "#token=")

        return link.split("#token=", 1)[1]

    def exchange(self, token):
        return self.http.post("/auth/sessions", json={"token": token})

    def sign_in(self, email) -> dict:
        """The Authorization header of a new session for `email`."""

        response = self.exchange(self.link_token(email))
        assert response.status_code == 200, response.text

        return {"Authorization": f"Bearer {response.json()['token']}"}

    def admin(self) -> dict:
        return self.sign_in(TEACHER)

    def invite(self, email, admin=None) -> dict:
        response = self.http.post("/admin/invites", json={"email": email}, headers=admin or self.admin())
        assert response.status_code == 201, response.text
        self.reset_limits()

        return response.json()

    def reset_limits(self) -> None:
        for limiter in self.app.state.sign_in_limits:
            limiter._attempts.clear()

    def count(self, model) -> int:
        with self.storage() as session:
            return session.query(model).count()


@pytest.fixture
def service(pipeline, app_sessions):  # noqa: F811
    return Service(pipeline, app_sessions)


# --- The whole way in ---------------------------------------------------------------


def test_the_first_admin_signs_in_on_a_fresh_install_and_invites_a_student(service):
    assert service.count(InviteDB) == 0 and service.count(UserDB) == 0

    teacher = service.sign_in(TEACHER)
    assert service.http.get("/me", headers=teacher).json()["role"] == "admin"

    invite = service.http.post("/admin/invites", json={"email": "Alice@School.Example"}, headers=teacher)
    assert invite.status_code == 201
    assert invite.json()["email"] == ALICE and invite.json()["role"] == "student"

    alice = service.sign_in(ALICE)
    me = service.http.get("/me", headers=alice).json()
    assert me == {
        "id": me["id"], "email": ALICE, "name": None, "role": "student", "has_password": False,
    }

    asked = service.http.post("/ask", json={"question": CHARTER_QUESTION}, headers=alice)
    assert asked.status_code == 200 and asked.json()["sources"]


def test_exchanging_a_link_returns_the_session_its_expiry_and_the_user(service):
    service.invite(ALICE)
    before = datetime.now(UTC)

    response = service.exchange(service.link_token(ALICE))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"token", "expires_at", "user"}
    assert set(body["user"]) == {"id", "email", "name", "role", "has_password"}
    assert body["user"] == service.http.get("/me", headers={"Authorization": f"Bearer {body['token']}"}).json()
    expires = datetime.strptime(body["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert timedelta(days=7) - timedelta(minutes=1) < expires - before <= timedelta(days=7, seconds=1)
    assert response.headers["Cache-Control"] == "no-store"
    assert len(body["token"]) >= 43


def test_the_email_goes_to_the_address_with_a_link_to_the_configured_page(service):
    service.invite(ALICE)

    token = service.link_token(ALICE)

    [(address, link)] = [sent for sent in service.outbox.sent if sent[0] == ALICE]
    assert address == ALICE and link == f"{PAGE}#token={token}"


def test_the_link_is_built_from_configuration_never_from_the_request(service):
    service.invite(ALICE)

    service.request_link(ALICE, headers={"Host": "attacker.example", "Origin": "https://attacker.example",
                                         "X-Forwarded-Host": "attacker.example"})

    assert service.outbox.sent[-1][1].startswith(PAGE + "#token=")
    assert "attacker" not in service.outbox.sent[-1][1]


# --- A link works once, and not for long --------------------------------------------


def test_a_link_works_once_only(service):
    service.invite(ALICE)
    token = service.link_token(ALICE)

    assert service.exchange(token).status_code == 200
    again = service.exchange(token)

    assert again.status_code == 401
    assert error_of(again)["code"] == "invalid_link"
    assert again.headers["Cache-Control"] == "no-store"
    assert "WWW-Authenticate" not in again.headers
    assert service.count(SessionDB) == 2  # the admin's and Alice's one


def test_an_expired_link_fails(service):
    service.invite(ALICE)
    token = service.link_token(ALICE)
    with service.storage.begin() as session:
        session.execute(text("UPDATE sign_in_links SET expires_at = now() - interval '1 second'"))

    response = service.exchange(token)

    assert response.status_code == 401 and error_of(response)["code"] == "invalid_link"
    assert service.count(UserDB) == 1  # only the admin


def test_a_link_expires_fifteen_minutes_after_it_was_made(service):
    service.invite(ALICE)
    service.link_token(ALICE)

    with service.storage() as session:
        created, expires = session.execute(text("SELECT created_at, expires_at FROM sign_in_links")).one()

    assert timedelta(minutes=14, seconds=58) < expires - created < timedelta(minutes=15, seconds=2)


def test_every_way_a_link_can_be_wrong_gets_the_same_answer(service):
    service.invite(ALICE)
    used = service.link_token(ALICE)
    service.exchange(used)
    expired = service.link_token(ALICE)
    with service.storage.begin() as session:
        session.execute(text("UPDATE sign_in_links SET expires_at = now() - interval '1 minute'"))
    revoked_invite = service.invite(BOB)
    revoked = service.link_token(BOB)
    service.http.delete(f"/admin/invites/{revoked_invite['id']}", headers=service.admin())
    service.reset_limits()

    answers = set()
    for token in (used, expired, revoked, "never-issued", token_hash(used), "x" * 512):
        response = service.exchange(token)
        error = response.json()["error"]
        answers.add((response.status_code, error["code"], error["message"]))

    assert answers == {(401, "invalid_link", "This sign-in link cannot be used. Ask for a new one.")}


def test_only_hashes_of_links_and_sessions_are_stored(service):
    service.invite(ALICE)
    link = service.link_token(ALICE)
    pending = service.link_token(ALICE)
    session_token = service.exchange(link).json()["token"]

    with service.storage() as session:
        dump = "".join(
            session.execute(text(f"SELECT coalesce(string_agg(t::text, ''), '') FROM {table} t")).scalar_one()
            for table in ("sign_in_links", "sessions", "invites", "users")
        )

    for secret in (link, pending, session_token):
        assert secret not in dump
    assert token_hash(session_token) in dump


@pytest.mark.parametrize("body", [{}, {"token": ""}, {"token": 5}, {"token": "x" * 513}, {"token": "x", "email": ALICE}, []])
def test_a_malformed_exchange_is_invalid_request(service, body):
    response = service.http.post("/auth/sessions", json=body)

    assert response.status_code == 422 and error_of(response)["code"] == "invalid_request"


# --- Asking for a link says nothing about who is invited ------------------------------


def comparable(response) -> tuple:
    headers = {name: value for name, value in response.headers.items() if name.lower() != "x-request-id"}

    return response.status_code, response.content, sorted(headers.items())


def test_an_uninvited_address_gets_no_link_no_email_and_the_same_response(service):
    service.invite(ALICE)
    links_before, sent_before = service.count(SignInLinkDB), len(service.outbox.sent)

    invited = service.request_link(ALICE)
    uninvited = service.request_link(NOBODY)
    revoked_invite = service.invite(BOB)
    service.http.delete(f"/admin/invites/{revoked_invite['id']}", headers=service.admin())
    service.reset_limits()
    revoked = service.request_link(BOB)

    assert invited.status_code == 202 and invited.json() == {}
    assert comparable(invited) == comparable(uninvited) == comparable(revoked)
    # One link and one email: Alice's.
    assert service.count(SignInLinkDB) == links_before + 1
    assert [address for address, _ in service.outbox.sent[sent_before:] if address != "teacher@school.example"] == [ALICE]
    assert service.count(UserDB) == 1


def test_the_response_does_not_wait_for_the_lookup_or_the_email(pipeline, app_sessions):  # noqa: F811
    """A real server and a real connection. The email is held back until the
    caller has its answer: had the route waited for it, the request would
    time out instead."""

    uvicorn = pytest.importorskip("uvicorn")
    import httpx

    sending = threading.Event()
    let_go = threading.Event()

    class HeldOutbox(Outbox):
        def send_sign_in_link(self, address, link):
            sending.set()
            let_go.wait(timeout=30)
            super().send_sign_in_link(address, link)

    service = Service(pipeline, app_sessions, outbox=HeldOutbox())
    server = uvicorn.Server(uvicorn.Config(service.app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 30
        while not (server.started and server.servers) and time.monotonic() < deadline:
            time.sleep(0.02)
        url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/auth/links"

        invited = httpx.post(url, json={"email": TEACHER}, timeout=5)
        answered_while_held = sending.wait(timeout=10) and not let_go.is_set()
        uninvited = httpx.post(url, json={"email": NOBODY}, timeout=5)

        assert invited.status_code == uninvited.status_code == 202
        assert invited.content == uninvited.content == b"{}"
        # The invited address's email was still being sent when its request
        # had already been answered.
        assert answered_while_held and service.outbox.sent == []
    finally:
        let_go.set()
        server.should_exit = True
        thread.join(timeout=30)

    assert [address for address, _ in service.outbox.sent] == [TEACHER]


def test_the_route_does_nothing_but_validate_and_count_before_it_answers():
    """The handler's own body: no lookup, no store, no sender."""

    import inspect

    source = inspect.getsource(api_sign_in.register)
    handler = source[source.index("def request_link"):source.index("@app.post(SESSIONS_PATH)")]

    assert "background.add_task(deliver" in handler
    for forbidden in ("create_link", "send_sign_in_link", "storage", "admin_emails", "_invited"):
        assert forbidden not in handler, forbidden


def test_a_failure_to_store_or_send_is_not_reported_to_the_caller(pipeline, app_sessions, caplog):  # noqa: F811
    class Broken(Outbox):
        def send_sign_in_link(self, address, link):
            raise EmailNotSent()

    working = Service(pipeline, app_sessions)
    working.invite(ALICE)
    expected = comparable(working.request_link(NOBODY))
    broken = Service(pipeline, app_sessions, outbox=Broken())

    with caplog.at_level(logging.DEBUG):
        response = broken.request_link(ALICE)

    assert comparable(response) == expected
    assert "not delivered (EmailNotSent)" in caplog.text
    assert ALICE not in caplog.text and "#token=" not in caplog.text


def test_an_unexpected_failure_while_sending_is_not_reported_either(pipeline, app_sessions, caplog):  # noqa: F811
    class Exploding(Outbox):
        def send_sign_in_link(self, address, link):
            raise RuntimeError(f"smtp exploded for {address} with {link}")

    service = Service(pipeline, app_sessions, outbox=Exploding())

    with caplog.at_level(logging.DEBUG):
        response = service.request_link(TEACHER)

    assert response.status_code == 202 and response.json() == {}
    assert "failed (RuntimeError)" in caplog.text
    assert "exploded" not in caplog.text and "#token=" not in caplog.text


@pytest.mark.parametrize(
    "body",
    [{}, {"email": ""}, {"email": "not-an-address"}, {"email": "a@b@c.example"}, {"email": "a b@c.example"},
     {"email": 5}, {"email": None}, {"email": ALICE, "role": "admin"}, {"email": "a" * 400 + "@b.example"},
     {"email": "a@b.example\r\nBcc: x@y.example"}, []],
)
def test_a_malformed_address_is_invalid_request_whoever_is_invited(service, body):
    response = service.http.post("/auth/links", json=body)

    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_request"
    assert service.outbox.sent == []


def test_the_shape_check_gives_invited_and_uninvited_addresses_the_same_message(service):
    service.invite(ALICE)

    # A shape that is wrong in the same way, built from each address.
    one = service.http.post("/auth/links", json={"email": ALICE + " "+ "x"})
    other = service.http.post("/auth/links", json={"email": NOBODY + " " + "x"})

    assert one.json()["error"]["message"] == other.json()["error"]["message"] == "email: not an email address"


# --- Limits on asking -----------------------------------------------------------------


def test_links_are_limited_per_address_the_same_for_invited_and_uninvited(service):
    service.invite(ALICE)

    def run(email):
        service.reset_limits()
        return [comparable_status(service.request_link(email)) for _ in range(5)]

    def comparable_status(response):
        return response.status_code, response.json().get("error", {}).get("code"), "Retry-After" in response.headers

    invited, uninvited = run(ALICE), run(NOBODY)

    assert invited == uninvited == [(202, None, False)] * 3 + [(429, "rate_limited", True)] * 2


def test_a_limited_request_says_how_long_to_wait_and_sends_nothing(service):
    service.invite(ALICE)
    for _ in range(3):
        service.request_link(ALICE)
    sent = len(service.outbox.sent)

    refused = service.request_link(ALICE)

    assert refused.status_code == 429
    assert error_of(refused)["message"] == "Too many attempts for now. Try again later."
    assert 890 <= int(refused.headers["Retry-After"]) <= 901
    assert len(service.outbox.sent) == sent
    # Someone else's address is not affected.
    assert service.request_link(TEACHER).status_code == 202


def test_links_are_limited_per_client_across_addresses(service):
    statuses = [service.request_link(f"student{n}@school.example").status_code for n in range(12)]

    assert statuses == [202] * 10 + [429] * 2


def test_exchange_attempts_are_limited_per_client(service):
    statuses = [service.exchange(f"guess-{n}").status_code for n in range(22)]

    assert statuses == [401] * 20 + [429] * 2


def test_the_limiter_forgets_after_the_period_and_counts_nothing_when_refusing():
    now = [1000.0]
    limiter = api_sign_in.AttemptLimiter(2, period_s=60, clock=lambda: now[0])
    other = api_sign_in.AttemptLimiter(1, period_s=60, clock=lambda: now[0])

    api_sign_in.admit((limiter, "a"), (other, "x"))
    with pytest.raises(api_sign_in.TooManyAttempts) as refused:
        api_sign_in.admit((limiter, "a"), (other, "x"))
    assert 1 <= refused.value.retry_after_s <= 61
    # The refused attempt was not counted against the first limiter.
    api_sign_in.admit((limiter, "a"))
    with pytest.raises(api_sign_in.TooManyAttempts):
        api_sign_in.admit((limiter, "a"))

    now[0] += 61
    api_sign_in.admit((limiter, "a"), (other, "x"))


# --- Sessions ---------------------------------------------------------------------------


def test_a_session_expires(service):
    service.invite(ALICE)
    alice = service.sign_in(ALICE)
    assert service.http.get("/me", headers=alice).status_code == 200

    with service.storage.begin() as session:
        session.execute(text("UPDATE sessions SET expires_at = now() - interval '1 second'"))

    response = service.http.get("/me", headers=alice)
    assert response.status_code == 401 and error_of(response)["code"] == "unauthenticated"


def test_the_session_length_comes_from_the_settings(pipeline, app_sessions):  # noqa: F811
    short = AuthSettings(mode="invite", admin_emails=frozenset({TEACHER}), link_base_url=PAGE,
                         session_lifetime=timedelta(hours=2))
    service = Service(pipeline, app_sessions, settings=short)

    body = service.exchange(service.link_token(TEACHER)).json()

    expires = datetime.strptime(body["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert timedelta(hours=1, minutes=59) < expires - datetime.now(UTC) <= timedelta(hours=2)


def test_signing_out_ends_the_session_and_is_not_an_error_twice(service):
    service.invite(ALICE)
    alice = service.sign_in(ALICE)
    elsewhere = service.sign_in(ALICE)

    assert service.http.delete("/auth/sessions/current", headers=alice).status_code == 204
    assert service.http.delete("/auth/sessions/current", headers=alice).status_code == 204
    assert service.http.delete("/auth/sessions/current").status_code == 204
    assert service.http.delete("/auth/sessions/current", headers={"Authorization": "Basic x"}).status_code == 204

    assert service.http.get("/me", headers=alice).status_code == 401
    # Her other browser is still signed in.
    assert service.http.get("/me", headers=elsewhere).status_code == 200


def test_a_revoked_invite_ends_its_sessions_at_once(service):
    teacher = service.admin()
    invite = service.invite(ALICE, teacher)
    bobs_invite = service.invite(BOB, teacher)
    alice, alice_again, bob = service.sign_in(ALICE), service.sign_in(ALICE), service.sign_in(BOB)
    pending = service.link_token(ALICE)

    revoked = service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher)

    assert revoked.status_code == 204 and revoked.content == b""
    for header in (alice, alice_again):
        response = service.http.get("/me", headers=header)
        assert response.status_code == 401 and error_of(response)["code"] == "unauthenticated"
        assert service.http.post("/ask", json={"question": CHARTER_QUESTION}, headers=header).status_code == 401
    # Her unused link is gone too, and she gets no new one.
    assert service.exchange(pending).status_code == 401
    sent = len(service.outbox.sent)
    service.reset_limits()
    assert service.request_link(ALICE).status_code == 202 and len(service.outbox.sent) == sent
    # Nobody else is touched.
    assert service.http.get("/me", headers=bob).status_code == 200
    assert service.http.get("/me", headers=teacher).status_code == 200
    assert bobs_invite["revoked_at"] is None


def test_a_session_is_refused_once_its_invite_is_gone_even_if_its_row_survives(service):
    service.invite(ALICE)
    alice = service.sign_in(ALICE)

    with service.storage.begin() as session:
        session.execute(text("UPDATE invites SET revoked_at = now()"))

    assert service.count(SessionDB) >= 1
    assert service.http.get("/me", headers=alice).status_code == 401


def test_inviting_again_after_revoking_gives_back_the_same_user_and_their_conversations(service):
    teacher = service.admin()
    invite = service.invite(ALICE, teacher)
    alice = service.sign_in(ALICE)
    before = service.http.get("/me", headers=alice).json()["id"]
    conversation = service.http.post("/conversations", json={"title": "Mine"}, headers=alice).json()["id"]
    service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher)

    service.invite(ALICE, teacher)
    back = service.sign_in(ALICE)

    assert service.http.get("/me", headers=back).json()["id"] == before
    assert service.http.get(f"/conversations/{conversation}", headers=back).status_code == 200
    # The old session did not come back with the invite.
    assert service.http.get("/me", headers=alice).status_code == 401


def test_one_users_session_cannot_read_anothers_data(service):
    teacher = service.admin()
    service.invite(ALICE, teacher)
    service.invite(BOB, teacher)
    alice, bob = service.sign_in(ALICE), service.sign_in(BOB)
    conversation = service.http.post("/conversations", json={"title": "Alice's"}, headers=alice).json()["id"]
    asked = service.http.post(
        "/ask", json={"question": CHARTER_QUESTION, "conversation_id": conversation}, headers=alice
    ).json()

    assert service.http.get("/me", headers=bob).json()["email"] == BOB
    assert service.http.get("/conversations", headers=bob).json()["conversations"] == []
    for who in (bob, teacher):
        missing = service.http.get(f"/conversations/{conversation}", headers=who)
        assert missing.status_code == 404 and error_of(missing)["code"] == "conversation_not_found"
        assert service.http.delete(f"/conversations/{conversation}", headers=who).status_code == 404
        assert service.http.put(
            f"/messages/{asked['message_id']}/feedback", json={"rating": "up"}, headers=who
        ).status_code == 404
        assert service.http.post(
            "/ask", json={"question": "And then?", "conversation_id": conversation}, headers=who
        ).status_code == 404

    mine = service.http.get(f"/conversations/{conversation}", headers=alice)
    assert mine.status_code == 200 and len(mine.json()["messages"]) == 2


def test_a_session_token_is_not_a_link_and_a_link_is_not_a_session(service):
    service.invite(ALICE)
    link = service.link_token(ALICE)

    assert service.http.get("/me", headers={"Authorization": f"Bearer {link}"}).status_code == 401
    session_token = service.exchange(link).json()["token"]
    assert service.exchange(session_token).status_code == 401


# --- Invites, for an admin --------------------------------------------------------------


def test_an_admin_route_refuses_a_student_before_anything_is_read(service):
    teacher = service.admin()
    invite = service.invite(ALICE, teacher)
    alice = service.sign_in(ALICE)
    statements = []
    from sqlalchemy import event
    engine = service.storage.kw["bind"]

    def record(connection, cursor, statement, *rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)

    try:
        responses = [
            service.http.get("/admin/invites", headers=alice),
            service.http.post("/admin/invites", json={"email": BOB}, headers=alice),
            service.http.delete(f"/admin/invites/{invite['id']}", headers=alice),
            service.http.get("/admin/feedback", headers=alice),
        ]
    finally:
        event.remove(engine, "before_cursor_execute", record)

    for response in responses:
        assert response.status_code == 403 and error_of(response)["code"] == "forbidden"
        assert BOB not in response.text and ALICE not in response.text

    # Each request looked its session up, and that is all that was read.
    beyond_the_session = [statement for statement in statements if "sessions" not in statement]
    assert not any(
        table in statement for statement in beyond_the_session for table in ("invites", "feedback", "messages")
    ), beyond_the_session
    assert service.count(InviteDB) == 1
    # Her own invite is still in force: she could not revoke it.
    assert service.http.get("/me", headers=alice).status_code == 200


def test_an_invite_has_exactly_the_fields_of_the_contract(service):
    teacher = service.admin()

    created = service.http.post("/admin/invites", json={"email": ALICE}, headers=teacher)

    assert created.status_code == 201
    body = created.json()
    assert set(body) == {"id", "email", "role", "created_at", "revoked_at", "last_sign_in_at"}
    assert body["email"] == ALICE and body["role"] == "student"
    assert body["revoked_at"] is None and body["last_sign_in_at"] is None
    assert body["created_at"].endswith("Z")
    # Inviting sends nothing.
    assert [address for address, _ in service.outbox.sent] == [TEACHER]


def test_an_invite_for_a_configured_admin_shows_the_admin_role(service):
    teacher = service.admin()

    assert service.invite(TEACHER, teacher)["role"] == "admin"


def test_inviting_an_address_twice_is_invite_exists(service):
    teacher = service.admin()
    service.invite(ALICE, teacher)

    again = service.http.post("/admin/invites", json={"email": " ALICE@school.example "}, headers=teacher)

    assert again.status_code == 409 and error_of(again)["code"] == "invite_exists"
    assert service.count(InviteDB) == 1


@pytest.mark.parametrize("body", [{}, {"email": "nope"}, {"email": 3}, {"email": ALICE, "role": "admin"}, {"email": ""}])
def test_a_malformed_invite_is_invalid_request(service, body):
    response = service.http.post("/admin/invites", json=body, headers=service.admin())

    assert response.status_code == 422 and error_of(response)["code"] == "invalid_request"
    assert service.count(InviteDB) == 0


def test_the_list_shows_every_invite_newest_first_with_sign_ins_and_revocations(service):
    teacher = service.admin()
    first = service.invite(ALICE, teacher)
    second = service.invite(BOB, teacher)
    with service.storage.begin() as session:
        session.execute(text("UPDATE invites SET created_at = created_at - interval '1 hour' WHERE email = :e"),
                        {"e": ALICE})
    service.sign_in(ALICE)
    service.http.delete(f"/admin/invites/{second['id']}", headers=teacher)

    listed = service.http.get("/admin/invites", headers=teacher)

    assert listed.status_code == 200
    body = listed.json()
    assert set(body) == {"invites", "next_cursor"} and body["next_cursor"] is None
    assert [invite["id"] for invite in body["invites"]] == [second["id"], first["id"]]
    bobs, alices = body["invites"]
    assert bobs["revoked_at"] is not None and bobs["last_sign_in_at"] is None
    assert alices["revoked_at"] is None and alices["last_sign_in_at"] is not None
    # An admin by configuration has no invite and is not listed.
    assert TEACHER not in listed.text


def test_the_list_is_paged(service):
    teacher = service.admin()
    made = [service.invite(f"student{n}@school.example", teacher)["id"] for n in range(5)]
    seen, cursor = [], None

    while True:
        page = service.http.get("/admin/invites", params={"limit": 2, **({"cursor": cursor} if cursor else {})},
                                headers=teacher).json()
        seen += [invite["id"] for invite in page["invites"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert sorted(seen) == sorted(made)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"cursor": "nonsense"}])
def test_invalid_list_parameters_are_refused(service, params):
    response = service.http.get("/admin/invites", params=params, headers=service.admin())

    assert response.status_code == 422 and error_of(response)["code"] == "invalid_request"


def test_revoking_is_not_an_error_twice_and_unknown_is_not_found(service):
    teacher = service.admin()
    invite = service.invite(ALICE, teacher)

    assert service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher).status_code == 204
    assert service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher).status_code == 204

    for identifier in ("00000000-0000-4000-8000-000000000000", "not-a-uuid", "1"):
        response = service.http.delete(f"/admin/invites/{identifier}", headers=teacher)
        assert response.status_code == 404 and error_of(response)["code"] == "invite_not_found"


def test_an_admin_by_configuration_stays_invited_whatever_their_invite_says(service):
    teacher = service.admin()
    invite = service.invite(TEACHER, teacher)

    service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher)

    # Their sessions were ended, as for anyone, and they can sign in again.
    assert service.http.get("/me", headers=teacher).status_code == 401
    service.reset_limits()
    assert service.http.get("/me", headers=service.sign_in(TEACHER)).json()["role"] == "admin"


# --- What is logged, and what happens when storage is down ------------------------------


def test_no_link_token_session_token_or_address_is_logged(service, caplog):
    with caplog.at_level(logging.DEBUG):
        teacher = service.admin()
        service.invite(ALICE, teacher)
        link = service.link_token(ALICE)
        session_token = service.exchange(link).json()["token"]
        service.exchange(link)
        service.request_link(NOBODY)
        service.http.get("/me", headers={"Authorization": f"Bearer {session_token}"})
        service.http.delete("/auth/sessions/current", headers={"Authorization": f"Bearer {session_token}"})

    for secret in (link, session_token, teacher["Authorization"].split()[1], ALICE, NOBODY, TEACHER):
        assert secret not in caplog.text

    assert "sign-in request_id=" in caplog.text and "user=" in caplog.text


def test_when_the_database_is_down_a_link_request_still_answers_the_same(pipeline, app_sessions, caplog):  # noqa: F811
    from test_app_database import unreachable_sessions

    expected = comparable(Service(pipeline, app_sessions).request_link(NOBODY))
    down = Service(pipeline, unreachable_sessions())

    with caplog.at_level(logging.WARNING):
        response = down.request_link(TEACHER)

    assert comparable(response) == expected
    assert "not delivered (StorageUnavailable)" in caplog.text
    assert down.outbox.sent == []


def test_when_the_database_is_down_exchange_and_sign_out_say_so_without_details(pipeline):  # noqa: F811
    from test_app_database import unreachable_sessions

    down = Service(pipeline, unreachable_sessions())

    for response in (
        down.exchange("anything"),
        down.http.delete("/auth/sessions/current", headers={"Authorization": "Bearer anything"}),
    ):
        assert response.status_code == 503 and error_of(response)["code"] == "storage_unavailable"
        assert "127.0.0.1" not in response.text and "psycopg" not in response.text


# --- Open sign-in: anyone with an email address ------------------------------------------


@pytest.fixture
def open_service(pipeline, app_sessions):  # noqa: F811
    return Service(pipeline, app_sessions, settings=OPEN)


def test_with_open_sign_in_anyone_signs_in_without_an_invite(open_service):
    assert open_service.count(InviteDB) == 0

    someone = open_service.sign_in(NOBODY)

    me = open_service.http.get("/me", headers=someone).json()
    assert me["email"] == NOBODY and me["role"] == "student" and me["name"] is None
    asked = open_service.http.post("/ask", json={"question": CHARTER_QUESTION}, headers=someone)
    assert asked.status_code == 200 and asked.json()["sources"]
    # Signing in made a user, and no invite.
    assert open_service.count(InviteDB) == 0 and open_service.count(UserDB) == 1


def test_with_open_sign_in_a_new_user_is_a_student_and_is_refused_on_admin_routes(open_service):
    someone = open_service.sign_in(NOBODY)

    for response in (
        open_service.http.get("/admin/invites", headers=someone),
        open_service.http.post("/admin/invites", json={"email": BOB}, headers=someone),
        open_service.http.get("/admin/feedback", headers=someone),
    ):
        assert response.status_code == 403 and error_of(response)["code"] == "forbidden"

    assert open_service.http.get("/me", headers=open_service.admin()).json()["role"] == "admin"


def test_with_open_sign_in_the_link_rules_are_the_same(open_service):
    token = open_service.link_token(NOBODY)

    assert open_service.exchange(token).status_code == 200
    assert error_of(open_service.exchange(token))["code"] == "invalid_link"

    expired = open_service.link_token(NOBODY)
    with open_service.storage.begin() as session:
        session.execute(text("UPDATE sign_in_links SET expires_at = now() - interval '1 second'"))
    assert open_service.exchange(expired).status_code == 401


def test_with_open_sign_in_one_users_session_cannot_read_anothers_data(open_service):
    one, other = open_service.sign_in(NOBODY), open_service.sign_in("other@elsewhere.example")
    conversation = open_service.http.post("/conversations", json={"title": "Mine"}, headers=one).json()["id"]

    assert open_service.http.get(f"/conversations/{conversation}", headers=other).status_code == 404
    assert open_service.http.get("/conversations", headers=other).json()["conversations"] == []
    assert open_service.http.get(f"/conversations/{conversation}", headers=one).status_code == 200


def test_with_open_sign_in_a_revoked_invite_keeps_the_address_out(open_service):
    """How an admin shuts someone out when nobody needs an invite: invite
    the address and revoke it. Its sessions end, and it gets no new link."""

    teacher = open_service.admin()
    someone = open_service.sign_in(NOBODY)
    bystander = open_service.sign_in(BOB)
    pending = open_service.link_token(NOBODY)

    invite = open_service.invite(NOBODY, teacher)
    assert open_service.http.get("/me", headers=someone).status_code == 200
    revoked = open_service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher)

    assert revoked.status_code == 204
    assert open_service.http.get("/me", headers=someone).status_code == 401
    assert open_service.exchange(pending).status_code == 401
    sent = len(open_service.outbox.sent)
    open_service.reset_limits()
    refused = open_service.request_link(NOBODY)
    # Same answer as for anyone, and nothing is sent.
    assert refused.status_code == 202 and refused.json() == {}
    assert len(open_service.outbox.sent) == sent
    # Nobody else is touched.
    assert open_service.http.get("/me", headers=bystander).status_code == 200

    # Inviting the address again lets it back in, as the same user.
    open_service.invite(NOBODY, teacher)
    assert open_service.http.get("/me", headers=open_service.sign_in(NOBODY)).json()["email"] == NOBODY


def test_with_open_sign_in_a_blocked_address_gets_the_same_response_as_any_other(open_service):
    teacher = open_service.admin()
    invite = open_service.invite(BOB, teacher)
    open_service.http.delete(f"/admin/invites/{invite['id']}", headers=teacher)
    open_service.reset_limits()

    assert comparable(open_service.request_link(BOB)) == comparable(open_service.request_link(NOBODY))


def test_with_open_sign_in_the_limits_on_asking_still_hold(open_service):
    per_address = [open_service.request_link(NOBODY).status_code for _ in range(5)]
    assert per_address == [202] * 3 + [429] * 2
    # At most three emails went to the address.
    assert len([sent for sent in open_service.outbox.sent if sent[0] == NOBODY]) == 3

    open_service.reset_limits()
    per_client = [open_service.request_link(f"person{n}@elsewhere.example").status_code for n in range(12)]
    assert per_client == [202] * 10 + [429] * 2


def test_the_same_database_under_invite_mode_refuses_who_open_mode_let_in(pipeline, app_sessions):  # noqa: F811
    """Switching the setting back to `invite` ends open sign-ups at the
    next request: being allowed in is asked every time."""

    opened = Service(pipeline, app_sessions, settings=OPEN)
    someone = opened.sign_in(NOBODY)
    assert opened.http.get("/me", headers=someone).status_code == 200

    closed = Service(pipeline, app_sessions, settings=SETTINGS)

    assert closed.http.get("/me", headers=someone).status_code == 401
    sent = len(closed.outbox.sent)
    assert closed.request_link(NOBODY).status_code == 202 and len(closed.outbox.sent) == sent


# --- How many sign-in emails go out in a day ----------------------------------------------


def capped(pipeline, storage, mode="open", **caps):  # noqa: F811
    settings = AuthSettings(mode=mode, admin_emails=frozenset({TEACHER}), link_base_url=PAGE, **caps)

    return Service(pipeline, storage, settings=settings)


def ask_for_links(service, addresses) -> list[str]:
    """Ask for a link for each address, past the per-client limit, and
    return who was emailed."""

    before = len(service.outbox.sent)

    for address in addresses:
        for limiter in service.app.state.sign_in_limits[:3]:
            limiter._attempts.clear()
        assert service.request_link(address).status_code == 202

    return [address for address, _ in service.outbox.sent[before:]]


def test_new_addresses_share_a_daily_budget_of_emails(pipeline, app_sessions, caplog):  # noqa: F811
    service = capped(pipeline, app_sessions, new_address_links_per_day=3)
    strangers = [f"made-up-{n}@elsewhere.example" for n in range(6)]

    with caplog.at_level(logging.WARNING, logger="aipm_rag.api_sign_in"):
        emailed = ask_for_links(service, strangers)

    assert emailed == strangers[:3]
    assert caplog.text.count("not sent: the daily limit for new addresses is reached") == 3
    for address in strangers:
        assert address not in caplog.text


def test_a_flood_of_new_addresses_does_not_stop_someone_who_has_signed_in_before(pipeline, app_sessions):  # noqa: F811
    service = capped(pipeline, app_sessions, new_address_links_per_day=2)
    returning = service.sign_in(ALICE)                      # one of the day's two
    service.http.delete("/auth/sessions/current", headers=returning)

    emailed = ask_for_links(service, [f"made-up-{n}@elsewhere.example" for n in range(5)] + [ALICE])

    # One more new address fitted; after that only Alice, who is known, got mail.
    assert emailed == ["made-up-0@elsewhere.example", ALICE]
    assert service.http.get("/me", headers=service.sign_in(ALICE)).status_code == 200


def test_every_address_shares_the_total_daily_budget_except_admins(pipeline, app_sessions, caplog):  # noqa: F811
    service = capped(pipeline, app_sessions, links_per_day=2, new_address_links_per_day=0)

    with caplog.at_level(logging.WARNING, logger="aipm_rag.api_sign_in"):
        emailed = ask_for_links(service, [ALICE, BOB, NOBODY, TEACHER, TEACHER])

    # Two for everyone else, and the admin is never capped: they must be
    # able to get in to see what is going on.
    assert emailed == [ALICE, BOB, TEACHER, TEACHER]
    assert "not sent: the daily limit for all addresses is reached" in caplog.text


def test_a_capped_request_gets_the_same_response_and_a_blocked_address_uses_no_budget(pipeline, app_sessions):  # noqa: F811
    service = capped(pipeline, app_sessions, new_address_links_per_day=1)
    teacher = service.admin()
    blocked = service.invite(BOB, teacher)
    service.http.delete(f"/admin/invites/{blocked['id']}", headers=teacher)

    assert ask_for_links(service, [BOB, BOB]) == []          # blocked: nothing sent, nothing counted
    for limiter in service.app.state.sign_in_limits[:3]:
        limiter._attempts.clear()
    within = service.request_link(ALICE)
    for limiter in service.app.state.sign_in_limits[:3]:
        limiter._attempts.clear()
    over = service.request_link(NOBODY)

    assert comparable(within) == comparable(over)
    assert [address for address, _ in service.outbox.sent if address != TEACHER] == [ALICE]


def test_zero_means_no_daily_cap(pipeline, app_sessions):  # noqa: F811
    service = capped(pipeline, app_sessions, links_per_day=0, new_address_links_per_day=0)
    strangers = [f"made-up-{n}@elsewhere.example" for n in range(8)]

    assert ask_for_links(service, strangers) == strangers


def test_by_invitation_the_new_address_budget_does_not_apply(pipeline, app_sessions):  # noqa: F811
    """A class invited in one day is all new addresses, and none of them
    made up: only the total applies."""

    service = capped(pipeline, app_sessions, mode="invite", new_address_links_per_day=1)
    teacher = service.admin()
    pupils = [f"pupil{n}@school.example" for n in range(4)]
    for pupil in pupils:
        service.invite(pupil, teacher)

    assert ask_for_links(service, pupils) == pupils
