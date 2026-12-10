"""scripts/invite.py, run against the application test database."""

from datetime import timedelta

import pytest

from aipm_rag.app_models import InviteDB, SessionDB, SignInLinkDB
from aipm_rag.sign_in_store import create_invite, create_link, exchange_link, session_user
from scripts import invite
from test_sign_in_store import ALICE, BOB, NOON, WEEK, count


def run(storage, *arguments) -> int:
    return invite.main(list(arguments), storage=storage)


def test_add_invites_each_address_once(app_sessions, capsys):
    assert run(app_sessions, "add", "Alice@School.Example", BOB) == 0
    assert capsys.readouterr().out.splitlines() == [f"invited: {ALICE}", f"invited: {BOB}"]

    assert run(app_sessions, "add", ALICE) == 1
    assert "already invited" in capsys.readouterr().out
    assert count(app_sessions, InviteDB) == 2


def test_add_refuses_what_is_not_an_address_and_still_invites_the_rest(app_sessions, capsys):
    assert run(app_sessions, "add", "not-an-address", ALICE) == 1

    captured = capsys.readouterr()
    assert "not an email address" in captured.err and f"invited: {ALICE}" in captured.out
    assert count(app_sessions, InviteDB) == 1


def test_list_shows_state_and_last_sign_in(app_sessions, capsys):
    create_invite(app_sessions, ALICE)
    create_invite(app_sessions, BOB)
    exchange_link(app_sessions, create_link(app_sessions, ALICE, now=NOON), WEEK, now=NOON)
    run(app_sessions, "revoke", BOB)
    capsys.readouterr()

    assert run(app_sessions, "list") == 0

    captured = capsys.readouterr()
    lines = {line.split("\t")[0]: line for line in captured.out.splitlines()}
    assert "in force" in lines[ALICE] and "last sign-in 2026-12-10 12:00 UTC" in lines[ALICE]
    assert "revoked" in lines[BOB] and "last sign-in never" in lines[BOB]
    assert "2 invites" in captured.err


def test_revoke_ends_the_sessions_of_that_address(app_sessions, capsys):
    create_invite(app_sessions, ALICE)
    new = exchange_link(app_sessions, create_link(app_sessions, ALICE, now=NOON), WEEK, now=NOON)
    create_link(app_sessions, ALICE, now=NOON)

    assert run(app_sessions, "revoke", "ALICE@school.example") == 0

    assert capsys.readouterr().out.strip() == f"revoked: {ALICE}"
    assert session_user(app_sessions, new.token, now=NOON) is None
    assert count(app_sessions, SessionDB) == 0 and count(app_sessions, SignInLinkDB) == 0


def test_revoke_of_an_address_with_no_invite_changes_nothing(app_sessions, capsys):
    assert run(app_sessions, "revoke", ALICE) == 1
    assert "no invite in force" in capsys.readouterr().err


def test_block_shuts_out_an_address_that_was_never_invited(app_sessions, capsys):
    """With open sign-in: the address signs in without an invite, is
    blocked, and from then on has no session and gets no link."""

    new = exchange_link(
        app_sessions, create_link(app_sessions, ALICE, now=NOON, open_sign_up=True),
        timedelta(hours=1), now=NOON, open_sign_up=True,
    )
    assert session_user(app_sessions, new.token, now=NOON, open_sign_up=True) is not None

    assert run(app_sessions, "block", "Alice@School.Example") == 0

    assert capsys.readouterr().out.strip() == f"blocked: {ALICE}"
    assert session_user(app_sessions, new.token, now=NOON, open_sign_up=True) is None
    assert create_link(app_sessions, ALICE, now=NOON, open_sign_up=True) is None
    assert count(app_sessions, SessionDB) == 0

    # Again changes nothing; `add` lets the address back in.
    assert run(app_sessions, "block", ALICE) == 0
    assert capsys.readouterr().out.strip() == f"already blocked: {ALICE}"
    assert run(app_sessions, "add", ALICE) == 0
    assert create_link(app_sessions, ALICE, now=NOON, open_sign_up=True) is not None


def test_block_revokes_an_invite_in_force_and_refuses_what_is_not_an_address(app_sessions, capsys):
    create_invite(app_sessions, ALICE)

    assert run(app_sessions, "block", ALICE, "not-an-address") == 1

    captured = capsys.readouterr()
    assert captured.out.strip() == f"blocked: {ALICE}" and "not an email address" in captured.err
    assert create_link(app_sessions, ALICE, now=NOON, open_sign_up=True) is None
    assert create_link(app_sessions, ALICE, now=NOON) is None


def test_purge_reports_what_it_deleted(app_sessions, capsys):
    create_invite(app_sessions, ALICE)
    create_link(app_sessions, ALICE, now=NOON - timedelta(hours=1))

    assert run(app_sessions, "purge") == 0
    assert capsys.readouterr().out.strip() == "deleted 1 expired link and 0 expired sessions"


def test_an_unusable_database_is_a_configuration_error_without_details(monkeypatch, capsys):
    # A name the application database may never have.
    monkeypatch.setenv("APP_DB_NAME", "aipm_rag_knowledge")

    assert invite.main(["list"]) == 5

    captured = capsys.readouterr()
    assert captured.err.startswith("Configuration error:") and captured.out == ""


def test_a_command_is_required(app_sessions):
    with pytest.raises(SystemExit) as stopped:
        run(app_sessions)

    assert stopped.value.code == 2
