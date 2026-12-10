"""The load-test script: its arithmetic, and one run against a real server
with a scripted model. It measures nothing about a real model here."""

import threading
import time

import pytest

from aipm_rag.api import create_app
from generation_fakes import FakeClient, model_reply
from scripts import load_test
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)


def result(seconds, status=200, code=None) -> dict:
    return {"seconds": seconds, "status": status, "code": code}


def test_timings_are_of_answered_questions_and_refusals_are_counted_by_code():
    row = load_test.summarise(
        5,
        [result(10.0), result(30.0), result(20.0), result(0.1, 503, "busy"), result(0.1, 503, "busy")],
        wall_seconds=30.0,
    )

    assert row["answered"] == 3
    assert row["not_answered"] == {"busy": 2}
    assert row["seconds_per_answer"] == {"fastest": 10.0, "median": 20.0, "slowest": 30.0}
    assert row["answers_per_minute"] == 6.0


def test_a_level_where_nothing_was_answered_has_no_timings():
    row = load_test.summarise(2, [result(0.2, 0, "URLError"), result(0.1, 409, "question_in_progress")], 0.2)

    assert row["answered"] == 0
    assert row["seconds_per_answer"] == {"fastest": None, "median": None, "slowest": None}
    assert row["not_answered"] == {"URLError": 1, "question_in_progress": 1}
    assert "URLError 1, question_in_progress 1" in load_test.render([row])


def test_the_default_levels_are_one_two_four_and_eight():
    assert load_test.LEVELS == (1, 2, 4, 8)
    assert len(load_test.QUESTIONS) == max(load_test.LEVELS)


@pytest.fixture
def url(pipeline, monkeypatch):  # noqa: F811
    uvicorn = pytest.importorskip("uvicorn")
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    monkeypatch.setenv("AIPM_API_MAX_QUEUE", "2")
    app = create_app(pipeline=pipeline, client=FakeClient(model_reply("none", "", [], "No.")), config=CONFIG)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30

    while not (server.started and server.servers) and time.monotonic() < deadline:
        time.sleep(0.02)

    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    server.should_exit = True
    thread.join(timeout=30)


def test_simultaneous_questions_wait_their_turn_and_the_overflow_is_reported(url, capsys):
    assert load_test.main(["--url", url, "--levels", "1", "3", "5"]) == 0

    one, three, five = [line.split() for line in capsys.readouterr().out.splitlines()[1:]]

    # One slot and a queue of two: three are answered, the rest refused.
    assert (one[0], one[1]) == ("1", "1")
    assert (three[0], three[1]) == ("3", "3")
    assert (five[0], five[1]) == ("5", "3") and five[-2:] == ["busy", "2"]


def test_a_server_that_is_not_there_measures_nothing(capsys):
    assert load_test.main(["--url", "http://127.0.0.1:9", "--levels", "1"]) == 2
    assert "Nothing was measured" in capsys.readouterr().err
