"""Invites, sign-in links and sessions, on the application test database."""

import hashlib
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from aipm_rag.app_models import InviteDB, SessionDB, SignInLinkDB, UserDB
from aipm_rag.app_store import InvalidCursor, StorageUnavailable
from aipm_rag.sign_in_store import (
    LINK_LIFETIME,
    InvalidLink,
    InviteExists,
    InviteNotFound,
    create_invite,
    create_link,
    end_session,
    exchange_link,
    identity_of,
    list_invites,
    normalise_email,
    purge_expired,
    revoke_invite,
    session_user,
    token_hash,
)

ALICE = "alice@school.example"
BOB = "bob@school.example"
TEACHER = "teacher@school.example"
ADMINS = frozenset({TEACHER})
WEEK = timedelta(days=7)
NOON = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def signed_in(storage, email=ALICE, now=NOON, admins=ADMINS):
    """Invite if needed, make a link and exchange it."""

    if email not in admins:
        try:
            create_invite(storage, email)
        except InviteExists:
            pass

    return exchange_link(storage, create_link(storage, email, admins, now), WEEK, admins, now)


def count(storage, model) -> int:
    with storage() as session:
        return session.query(model).count()


# --- Addresses ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("alice@school.example", "alice@school.example"),
        ("  Alice@School.Example \n", "alice@school.example"),
        ("a.b+c@sub.school.example", "a.b+c@sub.school.example"),
        ("étudiant@école.example", "étudiant@école.example"),
    ],
)
def test_an_address_is_trimmed_and_lower_cased(given, expected):
    assert normalise_email(given) == expected


@pytest.mark.parametrize(
    "given",
    ["", "   ", "alice", "@school.example", "alice@", "a@b@c.example", "a b@c.example",
     "a@c .example", "a@.example", "a@example.", "a\n@b.example", "a@b.example\r\nBcc: x@y.example",
     "a\x00@b.example", "a" * 320 + "@b.example", None, 5, ["a@b.example"]],
)
def test_what_is_not_shaped_like_an_address_is_refused(given):
    assert normalise_email(given) is None


def test_the_same_address_is_always_the_same_identity():
    assert identity_of(ALICE) == identity_of(ALICE)
    assert identity_of(ALICE).object_id != identity_of(BOB).object_id
    assert len(identity_of("a" * 300 + "@b.example").object_id) == 64


# --- Invites -----------------------------------------------------------------------


def test_an_invite_is_created_in_force(app_sessions):
    invite = create_invite(app_sessions, ALICE)

    assert invite.email == ALICE
    assert invite.revoked_at is None and invite.last_sign_in_at is None
    assert isinstance(invite.id, uuid.UUID) and invite.created_at.tzinfo is not None


def test_an_address_cannot_have_two_invites_in_force(app_sessions):
    create_invite(app_sessions, ALICE)

    with pytest.raises(InviteExists):
        create_invite(app_sessions, ALICE)

    assert count(app_sessions, InviteDB) == 1


def test_two_invitations_at_the_same_moment_make_one_invite(app_sessions):
    outcomes = []
    start = threading.Barrier(4)

    def invite():
        start.wait()
        try:
            create_invite(app_sessions, ALICE)
            outcomes.append("created")
        except InviteExists:
            outcomes.append("exists")

    threads = [threading.Thread(target=invite) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["created", "exists", "exists", "exists"]
    assert count(app_sessions, InviteDB) == 1


def test_the_database_refuses_an_address_that_is_not_lower_case(app_sessions):
    with pytest.raises(StorageUnavailable):
        create_invite(app_sessions, "Alice@School.Example")


def test_invites_are_listed_newest_first_with_revoked_ones(app_sessions):
    first = create_invite(app_sessions, ALICE)
    second = create_invite(app_sessions, BOB)
    with app_sessions.begin() as session:
        session.execute(text("UPDATE invites SET created_at = created_at - interval '1 hour' WHERE id = :i"),
                        {"i": first.id})
    revoke_invite(app_sessions, first.id)

    page, cursor = list_invites(app_sessions, 10)

    assert [invite.id for invite in page] == [second.id, first.id]
    assert page[1].revoked_at is not None and cursor is None


def test_the_invite_list_is_paged_and_misses_nothing(app_sessions):
    made = [create_invite(app_sessions, f"student{n}@school.example").id for n in range(5)]
    seen, cursor = [], None

    while True:
        page, cursor = list_invites(app_sessions, 2, cursor)
        seen += [invite.id for invite in page]
        if cursor is None:
            break

    assert sorted(seen) == sorted(made) and len(seen) == 5


@pytest.mark.parametrize("cursor", ["nonsense", "e30", "WzEsMl0"])
def test_a_cursor_that_was_not_issued_is_refused(app_sessions, cursor):
    with pytest.raises(InvalidCursor):
        list_invites(app_sessions, 10, cursor)


def test_revoking_an_unknown_invite_is_not_found(app_sessions):
    with pytest.raises(InviteNotFound):
        revoke_invite(app_sessions, uuid.uuid4())


def test_revoking_twice_keeps_the_first_time(app_sessions):
    invite = create_invite(app_sessions, ALICE)

    first = revoke_invite(app_sessions, invite.id, NOON)
    second = revoke_invite(app_sessions, invite.id, NOON + timedelta(hours=1))

    assert first.revoked_at == second.revoked_at == NOON


def test_a_revoked_address_can_be_invited_again_and_keeps_its_user(app_sessions):
    before = signed_in(app_sessions).user
    [invite], _ = list_invites(app_sessions, 10)
    revoke_invite(app_sessions, invite.id)

    again = create_invite(app_sessions, ALICE)
    after = signed_in(app_sessions).user

    assert again.id != invite.id
    assert after.id == before.id
    assert count(app_sessions, InviteDB) == 2 and count(app_sessions, UserDB) == 1


# --- Links -------------------------------------------------------------------------


def test_an_invited_address_gets_a_link_stored_only_as_a_hash(app_sessions):
    create_invite(app_sessions, ALICE)

    token = create_link(app_sessions, ALICE, ADMINS, NOON)

    assert len(token) >= 43
    with app_sessions() as session:
        [row] = session.query(SignInLinkDB).all()
        dump = session.execute(text("SELECT row_to_json(l)::text FROM sign_in_links l")).scalar_one()
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest() == token_hash(token)
    assert row.expires_at == NOON + LINK_LIFETIME == NOON + timedelta(minutes=15)
    assert token not in dump


def test_an_uninvited_address_gets_no_link_and_nothing_is_stored(app_sessions):
    create_invite(app_sessions, ALICE)

    assert create_link(app_sessions, BOB, ADMINS, NOON) is None
    assert count(app_sessions, SignInLinkDB) == 0


def test_a_configured_admin_is_invited_without_an_invite(app_sessions):
    token = create_link(app_sessions, TEACHER, ADMINS, NOON)

    session = exchange_link(app_sessions, token, WEEK, ADMINS, NOON)

    assert session.user.email == TEACHER
    assert count(app_sessions, InviteDB) == 0
    # Not an admin any more, not invited any more.
    assert create_link(app_sessions, TEACHER, frozenset(), NOON) is None


def test_a_revoked_address_gets_no_link(app_sessions):
    invite = create_invite(app_sessions, ALICE)
    revoke_invite(app_sessions, invite.id)

    assert create_link(app_sessions, ALICE, ADMINS, NOON) is None


def test_two_links_are_never_the_same(app_sessions):
    create_invite(app_sessions, ALICE)

    tokens = {create_link(app_sessions, ALICE, ADMINS, NOON) for _ in range(20)}

    assert len(tokens) == 20


def test_making_a_link_clears_expired_ones(app_sessions):
    create_invite(app_sessions, ALICE)
    create_link(app_sessions, ALICE, ADMINS, NOON)

    create_link(app_sessions, ALICE, ADMINS, NOON + timedelta(minutes=16))

    assert count(app_sessions, SignInLinkDB) == 1


# --- Exchanging a link -------------------------------------------------------------


def test_a_link_gives_a_session_and_the_user(app_sessions):
    create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)

    new = exchange_link(app_sessions, token, WEEK, ADMINS, NOON + timedelta(minutes=5))

    assert new.user.email == ALICE and new.user.name is None
    assert new.expires_at == NOON + timedelta(minutes=5) + WEEK
    assert new.token != token
    assert session_user(app_sessions, new.token, ADMINS, NOON + timedelta(minutes=6)) == new.user
    with app_sessions() as session:
        [row] = session.query(SessionDB).all()
        dump = session.execute(text("SELECT row_to_json(s)::text FROM sessions s")).scalar_one()
        [invite] = session.query(InviteDB).all()
    assert row.token_hash == token_hash(new.token) and new.token not in dump
    assert invite.last_sign_in_at == NOON + timedelta(minutes=5)


def test_a_link_works_once_only(app_sessions):
    create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)
    exchange_link(app_sessions, token, WEEK, ADMINS, NOON)

    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, token, WEEK, ADMINS, NOON)

    assert count(app_sessions, SessionDB) == 1


def test_a_link_exchanged_by_many_at_once_gives_one_session(app_sessions):
    create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)
    outcomes = []
    start = threading.Barrier(6)

    def exchange():
        start.wait()
        try:
            exchange_link(app_sessions, token, WEEK, ADMINS, NOON)
            outcomes.append("session")
        except InvalidLink:
            outcomes.append("refused")

    threads = [threading.Thread(target=exchange) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["refused"] * 5 + ["session"]
    assert count(app_sessions, SessionDB) == 1


def test_an_expired_link_fails(app_sessions):
    create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)

    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, token, WEEK, ADMINS, NOON + timedelta(minutes=15))

    assert count(app_sessions, SessionDB) == 0 and count(app_sessions, UserDB) == 0


def test_a_link_works_until_just_before_it_expires(app_sessions):
    create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)

    assert exchange_link(app_sessions, token, WEEK, ADMINS, NOON + timedelta(minutes=14, seconds=59))


@pytest.mark.parametrize("token", ["", "nonsense", "x" * 43, "' OR 1=1 --"])
def test_an_unknown_link_fails(app_sessions, token):
    create_invite(app_sessions, ALICE)
    create_link(app_sessions, ALICE, ADMINS, NOON)

    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, token, WEEK, ADMINS, NOON)


def test_the_hash_of_a_link_is_not_a_link(app_sessions):
    create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)

    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, token_hash(token), WEEK, ADMINS, NOON)


def test_a_link_of_an_address_revoked_since_fails_and_is_used_up(app_sessions):
    invite = create_invite(app_sessions, ALICE)
    token = create_link(app_sessions, ALICE, ADMINS, NOON)
    # The link survives only if revoking forgot it; put one back to prove
    # that the exchange checks for itself.
    revoke_invite(app_sessions, invite.id)
    with app_sessions.begin() as session:
        session.add(SignInLinkDB(email=ALICE, token_hash=token_hash(token),
                                 expires_at=NOON + LINK_LIFETIME))

    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, token, WEEK, ADMINS, NOON)

    assert count(app_sessions, SignInLinkDB) == 0 and count(app_sessions, SessionDB) == 0


def test_signing_in_uses_up_the_other_links_of_the_address_only(app_sessions):
    create_invite(app_sessions, ALICE)
    create_invite(app_sessions, BOB)
    first = create_link(app_sessions, ALICE, ADMINS, NOON)
    second = create_link(app_sessions, ALICE, ADMINS, NOON)
    bobs = create_link(app_sessions, BOB, ADMINS, NOON)

    exchange_link(app_sessions, first, WEEK, ADMINS, NOON)

    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, second, WEEK, ADMINS, NOON)
    assert exchange_link(app_sessions, bobs, WEEK, ADMINS, NOON).user.email == BOB


def test_signing_in_twice_is_the_same_user_with_two_sessions(app_sessions):
    one = signed_in(app_sessions)
    two = signed_in(app_sessions)

    assert one.user.id == two.user.id and one.token != two.token
    assert count(app_sessions, UserDB) == 1 and count(app_sessions, SessionDB) == 2


# --- Sessions ----------------------------------------------------------------------


def test_a_session_expires(app_sessions):
    new = signed_in(app_sessions)

    assert session_user(app_sessions, new.token, ADMINS, NOON + WEEK - timedelta(seconds=1)) == new.user
    assert session_user(app_sessions, new.token, ADMINS, NOON + WEEK) is None


def test_using_a_session_does_not_extend_it(app_sessions):
    new = signed_in(app_sessions)

    for day in range(1, 7):
        assert session_user(app_sessions, new.token, ADMINS, NOON + timedelta(days=day))

    assert session_user(app_sessions, new.token, ADMINS, NOON + WEEK) is None


@pytest.mark.parametrize("token", ["", "nonsense", "' OR 1=1 --"])
def test_an_unknown_session_token_is_nobody(app_sessions, token):
    signed_in(app_sessions)

    assert session_user(app_sessions, token, ADMINS, NOON) is None


def test_the_hash_of_a_session_token_is_not_a_session(app_sessions):
    new = signed_in(app_sessions)

    assert session_user(app_sessions, token_hash(new.token), ADMINS, NOON) is None


def test_signing_out_ends_that_session_only(app_sessions):
    one = signed_in(app_sessions)
    two = signed_in(app_sessions)

    assert end_session(app_sessions, one.token) is True
    assert end_session(app_sessions, one.token) is False

    assert session_user(app_sessions, one.token, ADMINS, NOON) is None
    assert session_user(app_sessions, two.token, ADMINS, NOON) == two.user


def test_revoking_an_invite_ends_every_session_and_link_of_that_address_only(app_sessions):
    one = signed_in(app_sessions)
    two = signed_in(app_sessions)
    bobs = signed_in(app_sessions, BOB)
    pending = create_link(app_sessions, ALICE, ADMINS, NOON)
    [invite] = [i for i in list_invites(app_sessions, 10)[0] if i.email == ALICE]

    revoke_invite(app_sessions, invite.id)

    assert session_user(app_sessions, one.token, ADMINS, NOON) is None
    assert session_user(app_sessions, two.token, ADMINS, NOON) is None
    assert session_user(app_sessions, bobs.token, ADMINS, NOON) == bobs.user
    with pytest.raises(InvalidLink):
        exchange_link(app_sessions, pending, WEEK, ADMINS, NOON)
    assert count(app_sessions, SessionDB) == 1


def test_a_session_whose_invite_is_gone_is_refused_even_if_its_row_survives(app_sessions):
    new = signed_in(app_sessions)

    # As if revoking had not deleted the session.
    with app_sessions.begin() as session:
        session.execute(text("UPDATE invites SET revoked_at = now()"))

    assert count(app_sessions, SessionDB) == 1
    assert session_user(app_sessions, new.token, ADMINS, NOON) is None


def test_an_admin_removed_from_the_configuration_loses_their_session(app_sessions):
    new = signed_in(app_sessions, TEACHER)

    assert session_user(app_sessions, new.token, ADMINS, NOON) == new.user
    assert session_user(app_sessions, new.token, frozenset(), NOON) is None


def test_deleting_a_user_deletes_their_sessions(app_sessions):
    new = signed_in(app_sessions)

    with app_sessions.begin() as session:
        session.execute(text("DELETE FROM users WHERE id = :i"), {"i": new.user.id})

    assert count(app_sessions, SessionDB) == 0


def test_purging_removes_only_what_has_expired(app_sessions):
    old = signed_in(app_sessions, ALICE)
    new = signed_in(app_sessions, BOB)
    create_link(app_sessions, BOB, ADMINS, NOON)
    with app_sessions.begin() as session:
        session.execute(
            text("UPDATE sessions SET expires_at = :then WHERE token_hash = :hash"),
            {"then": NOON - timedelta(seconds=1), "hash": token_hash(old.token)},
        )
        session.add(SignInLinkDB(email=BOB, token_hash="0" * 64, expires_at=NOON - timedelta(minutes=1)))

    assert purge_expired(app_sessions, NOON) == (1, 1)

    assert count(app_sessions, SessionDB) == 1 and count(app_sessions, SignInLinkDB) == 1
    assert session_user(app_sessions, new.token, ADMINS, NOON) == new.user


def test_signing_in_clears_expired_sessions_of_anyone(app_sessions):
    signed_in(app_sessions, ALICE, NOON - timedelta(days=8))

    signed_in(app_sessions, BOB, NOON)

    assert count(app_sessions, SessionDB) == 1


# --- Failures ----------------------------------------------------------------------


def test_no_storage_is_storage_unavailable():
    for call in (
        lambda: create_invite(None, ALICE),
        lambda: list_invites(None, 10),
        lambda: revoke_invite(None, uuid.uuid4()),
        lambda: create_link(None, ALICE),
        lambda: exchange_link(None, "x", WEEK),
        lambda: session_user(None, "x"),
        lambda: end_session(None, "x"),
        lambda: purge_expired(None),
    ):
        with pytest.raises(StorageUnavailable):
            call()


def test_a_database_outage_is_storage_unavailable_without_the_drivers_words(app_sessions):
    engine = app_sessions.kw["bind"]

    def refuse(dialect, connection_record, cargs, cparams):
        raise OperationalError("connect", {}, Exception("could not connect to db.internal as app_role"))

    event.listen(engine, "do_connect", refuse)
    engine.dispose()

    try:
        for call in (
            lambda: create_invite(app_sessions, ALICE),
            lambda: create_link(app_sessions, ALICE),
            lambda: exchange_link(app_sessions, "x", WEEK),
            lambda: session_user(app_sessions, "x"),
            lambda: end_session(app_sessions, "x"),
        ):
            with pytest.raises(StorageUnavailable) as raised:
                call()
            assert "db.internal" not in str(raised.value) and "app_role" not in str(raised.value)
    finally:
        # The fixture needs the database again to clean up.
        event.remove(engine, "do_connect", refuse)


# --- Open sign-in ---------------------------------------------------------------------


def test_with_open_sign_up_an_address_needs_no_invite_and_without_it_does():
    """The rule on its own: (invite in force, invite revoked, open) -> allowed."""

    from aipm_rag.sign_in_store import _lets_in

    assert [_lets_in(*case) for case in (
        (False, False, False), (True, False, False), (False, True, False), (True, True, False),
        (False, False, True), (True, False, True), (False, True, True), (True, True, True),
    )] == [False, True, False, True, True, True, False, True]
