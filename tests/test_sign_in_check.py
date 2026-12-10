"""scripts/sign_in_check.py against a real server with real sign-in."""

import io
import threading
import time

import pytest

from scripts import sign_in_check
from test_assistant import corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_sign_in_api import NOBODY, TEACHER, Service


@pytest.fixture
def running(pipeline, app_sessions):  # noqa: F811
    uvicorn = pytest.importorskip("uvicorn")
    service = Service(pipeline, app_sessions)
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


def emailed_link(service):
    """What the person would paste: the newest link in the outbox."""

    def read() -> str:
        deadline = time.monotonic() + 10
        while not service.outbox.sent and time.monotonic() < deadline:
            time.sleep(0.01)

        return service.outbox.sent[-1][1] if service.outbox.sent else ""

    return read


def test_every_check_passes_for_an_invited_address_and_prints_no_secret(running):
    out = io.StringIO()

    code = sign_in_check.run(running.url, TEACHER, emailed_link(running), out)

    report = out.getvalue()
    assert code == 0, report
    assert "all checks passed" in report and "FAIL" not in report
    assert report.count("ok  ") == 9
    assert "signed in as admin, until 20" in report
    link = running.outbox.sent[-1][1]
    assert link not in report and link.split("#token=")[1] not in report
    # The session it made is gone.
    from aipm_rag.app_models import SessionDB
    assert running.count(SessionDB) == 0


def test_an_uninvited_address_gets_its_202_and_then_no_link(running):
    out = io.StringIO()

    code = sign_in_check.run(running.url, NOBODY, lambda: "", out)

    assert code == 1
    assert "ok    asking for a link answers 202" in out.getvalue()
    # The script cannot know why no link came, and says so: the server log does.
    assert "the address is not allowed in" in out.getvalue()
    assert '"not delivered": the email could not be sent' in out.getvalue()
    assert "docs/sign-in.md" in out.getvalue()


def test_a_wrong_link_fails_the_check(running):
    out = io.StringIO()

    code = sign_in_check.run(running.url, TEACHER, lambda: "https://x.example/sign-in#token=made-up", out)

    assert code == 1 and "FAIL  the link gives a session: got 401 invalid_link" in out.getvalue()


def test_a_whole_link_or_a_bare_token_is_accepted():
    assert sign_in_check.token_of(" https://a.example/sign-in/verify#token=abc \n") == "abc"
    assert sign_in_check.token_of("abc") == "abc"


def test_a_server_that_is_not_there_is_reported(capsys):
    assert sign_in_check.main(["--url", "http://127.0.0.1:9", "--email", TEACHER]) == 2
    assert "could not be reached" in capsys.readouterr().err


def test_a_server_with_sign_in_disabled_is_reported(pipeline):  # noqa: F811
    uvicorn = pytest.importorskip("uvicorn")
    from aipm_rag.api import create_app
    from aipm_rag.auth import Authenticator, AuthSettings
    from test_assistant import CONFIG

    app = create_app(pipeline=pipeline, client=object(), config=CONFIG,
                     auth=Authenticator(AuthSettings(mode="disabled")))
    # `/me` needs storage to answer 200; without it the script sees a 503.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 30
        while not (server.started and server.servers) and time.monotonic() < deadline:
            time.sleep(0.02)
        url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        out = io.StringIO()

        assert sign_in_check.run(url, TEACHER, lambda: "", out) == 1
        assert "FAIL  a request without a session is refused" in out.getvalue()
    finally:
        server.should_exit = True
        thread.join(timeout=30)
