"""Passwords beside the emailed link: hashing, registering, confirming,
signing in, and setting or changing one. Through the API, with the real
application test database; only the email is a stand-in.

Every password here is made up at run time.
"""

import logging
import secrets

import pytest
from fastapi.testclient import TestClient

from aipm_rag import passwords
from aipm_rag.api import create_app
from aipm_rag.app_models import PasswordDB, SessionDB, SignInLinkDB
from aipm_rag.auth import Authenticator, AuthSettings
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CONFIG,
    corpus,
    pipeline,
    read_only,
)
from test_auth import PAGE
from test_sign_in_api import ALICE, BOB, NOBODY, OPEN, SETTINGS, Service


def made_up(length: int = 14) -> str:
    return secrets.token_urlsafe(32)[:length]


@pytest.fixture(autouse=True)
def cheap_hashes(monkeypatch):
    """The real cost takes a noticeable time on purpose. One test below
    checks what it is; the others use a tiny one."""

    monkeypatch.setattr(passwords, "LOG_N", 4)
    monkeypatch.setattr(passwords, "P", 1)


class Accounts(Service):
    def register(self, email, password, **options):
        return self.http.post("/auth/register", json={"email": email, "password": password}, **options)

    def confirm_token(self, email, password) -> str:
        """Register and take the token out of the email."""

        before = len(self.outbox.sent)
        assert self.register(email, password).status_code == 202
        assert len(self.outbox.sent) == before + 1, "no email was sent"
        address, link = self.outbox.sent[-1]
        assert address == email and link.startswith(PAGE + "#token=")

        return link.split("#token=", 1)[1]

    def account(self, email, password) -> dict:
        """A confirmed account. Returns the header of the confirming session."""

        response = self.exchange(self.confirm_token(email, password))
        assert response.status_code == 200, response.text
        assert response.json()["user"]["has_password"] is True
        self.reset_limits()

        return {"Authorization": f"Bearer {response.json()['token']}"}

    def password_sign_in(self, email, password, **options):
        return self.http.post(
            "/auth/password-sessions", json={"email": email, "password": password}, **options
        )

    def header(self, response) -> dict:
        assert response.status_code == 200, response.text

        return {"Authorization": f"Bearer {response.json()['token']}"}

    def set_password(self, headers, password, current=None):
        body = {"password": password}

        if current is not None:
            body["current_password"] = current

        return self.http.put("/me/password", json=body, headers=headers)

    def has_password(self, headers) -> bool:
        return self.http.get("/me", headers=headers).json()["has_password"]


@pytest.fixture
def accounts(pipeline, app_sessions):  # noqa: F811
    return Accounts(pipeline, app_sessions, settings=OPEN)


@pytest.fixture
def invited_only(pipeline, app_sessions):  # noqa: F811
    return Accounts(pipeline, app_sessions, settings=SETTINGS)


def refused(response) -> None:
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert response.json()["error"]["message"] == "The email address or password is not right."
    assert response.headers["Cache-Control"] == "no-store"


# --- Hashing ------------------------------------------------------------------------


def test_a_hash_checks_only_its_own_password_and_never_contains_it():
    password = made_up()
    stored = passwords.hash_password(password)

    assert passwords.verify_password(password, stored)
    assert not passwords.verify_password(password + "x", stored)
    assert not passwords.verify_password(password.swapcase(), stored)
    assert password not in stored
    assert len(stored) <= passwords.HASH_MAX_LENGTH


def test_the_same_password_hashes_differently_each_time():
    password = made_up()

    assert passwords.hash_password(password) != passwords.hash_password(password)


def test_the_real_cost_is_the_documented_one(monkeypatch):
    monkeypatch.undo()

    assert (passwords.LOG_N, passwords.R, passwords.P) == (15, 8, 3)
    stored = passwords.hash_password(made_up())
    assert stored.startswith("scrypt$15$8$3$")
    assert len(stored) <= passwords.HASH_MAX_LENGTH


def test_a_hash_keeps_working_after_the_cost_is_raised(monkeypatch):
    password = made_up()
    stored = passwords.hash_password(password)
    monkeypatch.setattr(passwords, "LOG_N", 5)

    assert passwords.verify_password(password, stored)


@pytest.mark.parametrize("stored", [
    "", "plain", "scrypt$4$8$1$AAAA", "bcrypt$4$8$1$AAAA$AAAA", "scrypt$x$8$1$AAAA$AAAA",
    "scrypt$4$8$1$not base64!$AAAA",
    # Parameters no hash of ours has: refused, not computed.
    "scrypt$40$8$1$AAAA$AAAA", "scrypt$4$4096$1$AAAA$AAAA", "scrypt$4$8$4096$AAAA$AAAA",
])
def test_a_malformed_or_absurd_stored_hash_matches_nothing(stored):
    assert not passwords.verify_password(made_up(), stored)


def test_checking_against_no_hash_still_does_the_work(monkeypatch):
    calls = []
    real = passwords._scrypt
    monkeypatch.setattr(passwords, "_scrypt", lambda *a: calls.append(1) or real(*a))

    assert not passwords.verify_password(made_up(), None)
    assert len(calls) == 1


@pytest.mark.parametrize(("length", "accepted"), [(9, False), (10, True), (128, True), (129, False)])
def test_only_the_length_is_checked(length, accepted):
    password = "é" * length

    if accepted:
        passwords.check_strength(password)
    else:
        with pytest.raises(passwords.WeakPassword):
            passwords.check_strength(password)


# --- Registering and confirming -----------------------------------------------------


def test_registering_confirming_and_signing_in_with_the_password(accounts):
    password = made_up()

    response = accounts.register(ALICE, password)
    assert response.status_code == 202 and response.json() == {}
    assert response.headers["Cache-Control"] == "no-store"

    # Not usable until the address is confirmed.
    refused(accounts.password_sign_in(ALICE, password))

    token = accounts.outbox.sent[-1][1].split("#token=", 1)[1]
    confirmed = accounts.exchange(token)
    assert confirmed.status_code == 200
    assert confirmed.json()["user"]["has_password"] is True

    signed_in = accounts.password_sign_in(ALICE, password)
    assert signed_in.status_code == 200
    assert signed_in.headers["Cache-Control"] == "no-store"
    body = signed_in.json()
    assert set(body) == {"token", "expires_at", "user"}
    assert body["user"] == {**confirmed.json()["user"]}
    assert accounts.http.get("/me", headers=accounts.header(signed_in)).json() == body["user"]


def test_the_password_is_stored_only_as_a_hash_and_never_logged(accounts, caplog):
    password = made_up()

    with caplog.at_level(logging.DEBUG):
        headers = accounts.account(ALICE, password)
        accounts.password_sign_in(ALICE, password)
        accounts.password_sign_in(ALICE, password + "x")
        accounts.set_password(headers, made_up(), current=password)

    assert password not in caplog.text

    with accounts.storage() as session:
        stored = session.query(PasswordDB).one()

    assert stored.email == ALICE
    assert stored.password_hash.startswith("scrypt$") and password not in stored.password_hash
    assert stored.confirm_token_hash is None and stored.confirmed_at is not None


def test_registering_answers_the_same_for_a_new_an_existing_and_a_shut_out_address(invited_only):
    invited_only.invite(ALICE)
    invited_only.invite(BOB)
    invited_only.account(BOB, made_up())
    sent = len(invited_only.outbox.sent)

    new = invited_only.register(ALICE, made_up())
    existing = invited_only.register(BOB, made_up())
    uninvited = invited_only.register(NOBODY, made_up())

    def shown(response):
        headers = {k: v for k, v in response.headers.items() if k.lower() != "x-request-id"}

        return response.status_code, response.content, headers

    assert shown(new) == shown(existing) == shown(uninvited)
    assert new.status_code == 202 and new.json() == {}
    # The two that may sign in got an email; the third got nothing, and
    # nothing was stored for it.
    assert [address for address, _ in invited_only.outbox.sent[sent:]] == [ALICE, BOB]

    with invited_only.storage() as session:
        assert session.query(PasswordDB).filter_by(email=NOBODY).count() == 0
        assert session.query(SignInLinkDB).filter_by(email=NOBODY).count() == 0


def test_someone_elses_registration_is_not_confirmed_by_the_owners_own_link(accounts):
    """Registering another person's address must gain nothing."""

    attackers = made_up()
    accounts.register(ALICE, attackers)

    alice = accounts.sign_in(ALICE)  # an ordinary link, asked for by the owner

    assert accounts.has_password(alice) is False
    accounts.reset_limits()
    refused(accounts.password_sign_in(ALICE, attackers))


def test_registering_an_existing_account_does_not_touch_its_password(accounts):
    real = made_up()
    accounts.account(ALICE, real)
    attackers = made_up()

    token = accounts.confirm_token(ALICE, attackers)  # an email does go out: an ordinary link
    assert accounts.exchange(token).status_code == 200
    accounts.reset_limits()

    assert accounts.password_sign_in(ALICE, real).status_code == 200
    refused(accounts.password_sign_in(ALICE, attackers))


def test_registering_an_address_that_signs_in_by_link_gives_it_no_password(accounts):
    accounts.sign_in(ALICE)
    accounts.reset_limits()
    password = made_up()

    response = accounts.exchange(accounts.confirm_token(ALICE, password))

    assert response.status_code == 200 and response.json()["user"]["has_password"] is False
    refused(accounts.password_sign_in(ALICE, password))


def test_registering_again_before_confirming_replaces_the_pending_password(accounts):
    first, second = made_up(), made_up()
    accounts.confirm_token(ALICE, first)
    token = accounts.confirm_token(ALICE, second)

    assert accounts.exchange(token).json()["user"]["has_password"] is True
    accounts.reset_limits()
    refused(accounts.password_sign_in(ALICE, first))
    assert accounts.password_sign_in(ALICE, second).status_code == 200


def test_an_earlier_registration_link_no_longer_confirms(accounts):
    first, second = made_up(), made_up()
    old_token = accounts.confirm_token(ALICE, first)
    accounts.confirm_token(ALICE, second)

    signed_in = accounts.exchange(old_token)

    # Still a sign-in link for the address, and nothing more.
    assert signed_in.status_code == 200 and signed_in.json()["user"]["has_password"] is False
    accounts.reset_limits()
    refused(accounts.password_sign_in(ALICE, first))
    refused(accounts.password_sign_in(ALICE, second))


@pytest.mark.parametrize("length", [0, 9, 129])
def test_a_password_of_the_wrong_length_is_refused_before_anything_happens(accounts, length):
    response = accounts.register(ALICE, "p" * length)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "weak_password"
    assert response.json()["error"]["message"] == "password: use 10 to 128 characters"
    assert accounts.outbox.sent == [] and accounts.count(PasswordDB) == 0


@pytest.mark.parametrize("body", [
    {"email": "not an address", "password": "long enough here"},
    {"email": ALICE},
    {"password": "long enough here"},
    {"email": ALICE, "password": 12345678901},
    {"email": ALICE, "password": "long enough here", "role": "admin"},
])
def test_a_malformed_registration_is_an_invalid_request(accounts, body):
    response = accounts.http.post("/auth/register", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert accounts.outbox.sent == []


def test_registering_counts_as_asking_for_a_link(accounts):
    for _ in range(3):
        assert accounts.register(ALICE, made_up()).status_code == 202

    limited = accounts.register(ALICE, made_up())
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
    # The same count as the link route's.
    assert accounts.request_link(ALICE).status_code == 429
    assert len(accounts.outbox.sent) == 3


# --- Signing in -----------------------------------------------------------------------


def test_every_failed_sign_in_looks_the_same(accounts):
    password = made_up()
    accounts.account(ALICE, password)
    accounts.sign_in(BOB)                      # an account with no password
    accounts.register("pending@school.example", password)   # never confirmed
    accounts.reset_limits()

    answers = [
        accounts.password_sign_in(ALICE, password + "x"),
        accounts.password_sign_in(BOB, password),
        accounts.password_sign_in("pending@school.example", password),
        accounts.password_sign_in(NOBODY, password),
        accounts.password_sign_in(ALICE, "short"),
    ]

    for answer in answers:
        refused(answer)

    assert len({answer.json()["error"]["message"] for answer in answers}) == 1
    assert accounts.count(SessionDB) == 2  # the two sign-ins by link above, and no other


def test_every_attempt_hashes_once_whether_or_not_there_is_an_account(accounts, monkeypatch):
    password = made_up()
    accounts.account(ALICE, password)
    calls = []
    real = passwords._scrypt
    monkeypatch.setattr(passwords, "_scrypt", lambda *a: calls.append(1) or real(*a))

    accounts.password_sign_in(ALICE, password + "x")
    known = len(calls)
    accounts.password_sign_in(NOBODY, password)

    assert known == 1 and len(calls) == 2


def test_an_address_that_was_shut_out_cannot_sign_in_with_its_password(accounts):
    password = made_up()
    alice = accounts.account(ALICE, password)
    admin = accounts.admin()
    invite = accounts.invite(ALICE, admin)

    assert accounts.http.delete(f"/admin/invites/{invite['id']}", headers=admin).status_code == 204

    assert accounts.http.get("/me", headers=alice).status_code == 401
    refused(accounts.password_sign_in(ALICE, password))

    # Invited again, the same password works again.
    accounts.invite(ALICE, admin)
    assert accounts.password_sign_in(ALICE, password).status_code == 200


def test_sign_in_by_invitation_needs_the_invite_also_with_a_password(invited_only):
    invited_only.invite(ALICE)
    password = made_up()
    invited_only.account(ALICE, password)

    assert invited_only.password_sign_in(ALICE, password).status_code == 200

    # Not invited: registering stores nothing, so there is nothing to sign in with.
    invited_only.register(NOBODY, password)
    refused(invited_only.password_sign_in(NOBODY, password))


def test_guessing_is_limited_per_address_even_with_the_right_password(accounts):
    password = made_up()
    accounts.account(ALICE, password)

    for _ in range(10):
        refused(accounts.password_sign_in(ALICE, made_up()))

    limited = accounts.password_sign_in(ALICE, password)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) > 0
    # Another address is not affected by that address's count.
    refused(accounts.password_sign_in(BOB, made_up()))


def test_guessing_is_limited_per_client_across_addresses(accounts):
    for number in range(20):
        refused(accounts.password_sign_in(f"someone{number}@school.example", made_up()))

    assert accounts.password_sign_in("another@school.example", made_up()).status_code == 429


def test_a_password_session_is_an_ordinary_session_and_can_be_signed_out(accounts):
    password = made_up()
    accounts.account(ALICE, password)
    headers = accounts.header(accounts.password_sign_in(ALICE, password))

    assert accounts.http.get("/conversations", headers=headers).status_code == 200
    assert accounts.http.delete("/auth/sessions/current", headers=headers).status_code == 204
    assert accounts.http.get("/me", headers=headers).status_code == 401


def test_one_accounts_password_never_opens_another_account(accounts):
    alices, bobs = made_up(), made_up()
    accounts.account(ALICE, alices)
    accounts.account(BOB, bobs)

    refused(accounts.password_sign_in(BOB, alices))
    signed_in = accounts.password_sign_in(ALICE, alices)
    assert signed_in.json()["user"]["email"] == ALICE


# --- Setting and changing -------------------------------------------------------------


def test_a_link_session_sets_a_first_password_without_an_old_one(accounts):
    alice = accounts.sign_in(ALICE)
    assert accounts.has_password(alice) is False
    password = made_up()

    response = accounts.set_password(alice, password)

    assert response.status_code == 204 and response.content == b""
    assert accounts.has_password(alice) is True
    assert accounts.password_sign_in(ALICE, password).status_code == 200


def test_changing_a_password_from_a_password_session_needs_the_current_one(accounts):
    old, new = made_up(), made_up()
    accounts.account(ALICE, old)
    headers = accounts.header(accounts.password_sign_in(ALICE, old))

    refused(accounts.set_password(headers, new))
    refused(accounts.set_password(headers, new, current=made_up()))
    assert accounts.password_sign_in(ALICE, old).status_code == 200  # unchanged so far

    assert accounts.set_password(headers, new, current=old).status_code == 204
    accounts.reset_limits()
    refused(accounts.password_sign_in(ALICE, old))
    assert accounts.password_sign_in(ALICE, new).status_code == 200


def test_a_forgotten_password_is_replaced_through_an_emailed_link(accounts):
    forgotten, new = made_up(), made_up()
    accounts.account(ALICE, forgotten)
    accounts.reset_limits()

    by_link = accounts.sign_in(ALICE)

    assert accounts.set_password(by_link, new).status_code == 204
    refused(accounts.password_sign_in(ALICE, forgotten))
    assert accounts.password_sign_in(ALICE, new).status_code == 200


def test_changing_a_password_ends_the_other_sessions_and_keeps_this_one(accounts):
    old, new = made_up(), made_up()
    accounts.account(ALICE, old)
    here = accounts.header(accounts.password_sign_in(ALICE, old))
    elsewhere = accounts.header(accounts.password_sign_in(ALICE, old))
    bob = accounts.sign_in(BOB)

    assert accounts.set_password(here, new, current=old).status_code == 204

    assert accounts.http.get("/me", headers=here).status_code == 200
    assert accounts.http.get("/me", headers=elsewhere).status_code == 401
    assert accounts.http.get("/me", headers=bob).status_code == 200  # someone else's


def test_setting_a_password_replaces_a_pending_one_from_someone_elses_registration(accounts):
    attackers, own = made_up(), made_up()
    accounts.register(ALICE, attackers)
    alice = accounts.sign_in(ALICE)

    assert accounts.set_password(alice, own).status_code == 204
    accounts.reset_limits()
    refused(accounts.password_sign_in(ALICE, attackers))
    assert accounts.password_sign_in(ALICE, own).status_code == 200


def test_a_new_password_of_the_wrong_length_changes_nothing(accounts):
    old = made_up()
    accounts.account(ALICE, old)
    headers = accounts.header(accounts.password_sign_in(ALICE, old))

    response = accounts.set_password(headers, "short", current=old)

    assert response.status_code == 422 and response.json()["error"]["code"] == "weak_password"
    assert accounts.password_sign_in(ALICE, old).status_code == 200


def test_guessing_the_current_password_is_limited(accounts):
    old = made_up()
    accounts.account(ALICE, old)
    headers = accounts.header(accounts.password_sign_in(ALICE, old))

    for _ in range(10):
        refused(accounts.set_password(headers, made_up(), current=made_up()))

    assert accounts.set_password(headers, made_up(), current=old).status_code == 429


def test_setting_a_password_needs_a_session(accounts):
    response = accounts.http.put("/me/password", json={"password": made_up()})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert accounts.count(PasswordDB) == 0


# --- Sign-in switched off ---------------------------------------------------------------


def test_with_sign_in_disabled_there_are_no_password_routes(pipeline, app_sessions):  # noqa: F811
    app = create_app(
        pipeline=pipeline, client=None, config=CONFIG, storage=app_sessions,
        auth=Authenticator(AuthSettings(mode="disabled")),
    )
    http = TestClient(app)
    body = {"email": ALICE, "password": made_up()}

    assert http.post("/auth/register", json=body).status_code == 404
    assert http.post("/auth/password-sessions", json=body).status_code == 404
    assert http.put("/me/password", json={"password": made_up()}).status_code == 404
    assert http.get("/me").json()["has_password"] is False
