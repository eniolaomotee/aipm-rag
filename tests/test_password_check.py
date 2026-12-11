"""scripts/password_check.py against a real server with real sign-in."""

import io
import threading
import time

import pytest

from aipm_rag import passwords
from aipm_rag.app_models import SessionDB
from scripts import password_check
from test_assistant import corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_passwords import Accounts, made_up
from test_sign_in_api import ALICE, OPEN


@pytest.fixture
def running(pipeline, app_sessions, monkeypatch):  # noqa: F811
    uvicorn = pytest.importorskip("uvicorn")
    monkeypatch.setattr(passwords, "LOG_N", 4)
    service = Accounts(pipeline, app_sessions, settings=OPEN)
    server = uvicorn.Server(uvicorn.Config(service.app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30

    while not (server.started and server.servers) and time.monotonic() < deadline:
        time.sleep(0.02)

    service.url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    yield service

    server.should_exit = True
    thread.join(timeout=30)


def test_every_check_passes_for_an_account_with_a_password_and_prints_no_secret(running):
    password = made_up()
    running.account(ALICE, password)
    sessions = running.count(SessionDB)
    out = io.StringIO()

    code = password_check.run(running.url, ALICE, lambda: password, out)

    report = out.getvalue()
    assert code == 0, report
    assert "all checks passed" in report and "FAIL" not in report
    assert report.count("ok  ") == 9
    assert password not in report
    # The session it made is gone.
    assert running.count(SessionDB) == sessions


def test_a_wrong_password_fails_the_check(running):
    running.account(ALICE, made_up())
    out = io.StringIO()

    code = password_check.run(running.url, ALICE, made_up, out)

    assert code == 1
    assert "FAIL  the password gives a session: got 401 invalid_credentials" in out.getvalue()


def test_no_password_given_stops_the_check(running):
    out = io.StringIO()

    assert password_check.run(running.url, ALICE, lambda: "", out) == 1
    assert "No password given." in out.getvalue()


def test_a_server_that_cannot_be_reached_is_reported(capsys):
    assert password_check.main(["--url", "http://127.0.0.1:9", "--email", ALICE]) == 2
    assert "could not be reached" in capsys.readouterr().err
