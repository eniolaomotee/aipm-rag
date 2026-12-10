"""Monitoring: step times on each answer's log line, and the admin-only
numbers of what the server has been doing."""

import json
import logging
import re

import pytest

from aipm_generation import GenerationUnavailable
from aipm_rag.api_metrics import RECENT, Metrics
from generation_fakes import model_reply
from test_answer_cache import Served
from test_app_database import unreachable_sessions
from test_assistant import CHARTER_QUESTION, RISK_QUESTION, corpus, pipeline, read_only  # noqa: F401
from test_auth import ADMIN, STUDENT, authenticator, bearer
from test_progress import ask_events, parse


@pytest.fixture
def served(pipeline, app_sessions):  # noqa: F811
    return Served(pipeline, app_sessions, auth=authenticator())


def numbers(served, who=ADMIN):
    response = served.http.get("/admin/metrics", headers=bearer(who))
    assert response.status_code == 200

    return response.json()


# --- The counters themselves ----------------------------------------------------------


def test_counts_add_up_and_are_grouped_by_their_prefix():
    metrics = Metrics(clock=lambda: 100.0)
    metrics.count("answers"), metrics.count("answers"), metrics.count("declined")
    metrics.count("errors.busy", 3), metrics.count("cache.hit"), metrics.count("model_failures.ProviderThrottled")

    seen = metrics.snapshot()

    assert seen["answers"] == {"total": 2, "declined": 1, "follow_ups": 0}
    assert seen["errors"] == {"busy": 3} and seen["cache"] == {"hit": 1}
    assert seen["model_failures"] == {"ProviderThrottled": 1}
    assert seen["uptime_s"] == 0 and seen["timings"] == {}


def test_timings_are_summarised_as_median_p95_and_max():
    metrics = Metrics()
    for value in range(1, 101):
        metrics.observe("total", value)
    metrics.observe("search", 7.4)

    timings = metrics.snapshot()["timings"]

    assert timings["total"] == {"count": 100, "median_ms": 50, "p95_ms": 95, "max_ms": 100}
    assert timings["search"] == {"count": 1, "median_ms": 7, "p95_ms": 7, "max_ms": 7}


def test_only_the_most_recent_timings_are_kept():
    metrics = Metrics()
    for value in range(RECENT + 50):
        metrics.observe("total", value)

    assert metrics.snapshot()["timings"]["total"]["count"] == RECENT


# --- The log line --------------------------------------------------------------------


def test_each_answer_line_says_how_long_the_steps_took(served, caplog):
    with caplog.at_level(logging.INFO, logger="aipm_rag.api"):
        served.ask(headers=bearer(STUDENT))

    line = next(r.getMessage() for r in caplog.records if "status=200" in r.getMessage())
    times = {name: float(value) for name, value in re.findall(r"(\w+_ms)=(\d+)", line)}

    assert set(times) == {"duration_ms", "queue_ms", "search_ms", "generate_ms"}
    assert times["search_ms"] > 0
    assert times["queue_ms"] + times["search_ms"] + times["generate_ms"] <= times["duration_ms"] + 1
    assert "charter" not in line.lower()


def test_the_events_route_reports_the_same_steps(served, caplog):
    with caplog.at_level(logging.INFO, logger="aipm_rag.api"):
        parse(ask_events(served.http, headers=bearer(STUDENT)))

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("ask_events") and "status=200" in r.getMessage())

    assert float(re.search(r"search_ms=(\d+)", line).group(1)) > 0 and "generate_ms=" in line
    assert numbers(served)["timings"]["search"]["count"] == 1


# --- The route -----------------------------------------------------------------------


def test_the_numbers_are_for_admins_only(served):
    assert served.http.get("/admin/metrics").status_code == 401
    refused = served.http.get("/admin/metrics", headers=bearer(STUDENT))

    assert refused.status_code == 403 and refused.json()["error"]["code"] == "forbidden"
    assert "answers" not in refused.text


def test_a_server_that_has_answered_nothing_reports_zeros(served):
    seen = numbers(served)

    assert seen["answers"] == {"total": 0, "declined": 0, "follow_ups": 0}
    assert seen["errors"] == {} and seen["model_failures"] == {} and seen["timings"] == {}
    assert seen["queue"]["answering"] == 0 and seen["queue"]["waiting"] == 0
    assert seen["queue"]["max_concurrent"] >= 1 and seen["queue"]["max_waiting"] >= 0
    assert seen["feedback"] == {
        "up": 0, "down": 0, "down_share": None,
        "last_7_days": {"up": 0, "down": 0, "down_share": None},
    }


def test_answers_declines_and_follow_ups_are_counted_with_their_times(served):
    who = bearer(STUDENT)
    conversation = served.http.post("/conversations", json={}, headers=who).json()["id"]
    served.ask(headers=who, conversation_id=conversation)
    answering = served.model.complete_json
    # A follow-up is first rewritten to stand on its own, then answered.
    served.model.complete_json = lambda messages, schema, config: (
        json.dumps({"standalone_question": CHARTER_QUESTION})
        if "standalone_question" in json.dumps(schema) else answering(messages, schema, config)
    )
    assert served.ask("And who signs it?", headers=who, conversation_id=conversation).status_code == 200
    declined = json.dumps(model_reply("none", "", [], "The documents do not cover this."))
    served.model.complete_json = lambda *a, **k: declined
    served.ask("When is the exam?", headers=who)

    seen = numbers(served)

    assert seen["answers"] == {"total": 3, "declined": 1, "follow_ups": 1}
    assert seen["cache"] == {"off": 3}
    assert {name: t["count"] for name, t in seen["timings"].items()} == {
        "generate": 3, "queue": 3, "search": 3, "total": 3,
    }
    assert seen["timings"]["total"]["max_ms"] >= seen["timings"]["search"]["median_ms"] > 0


def test_errors_are_counted_by_code_and_model_failures_by_type(served):
    who = bearer(STUDENT)
    served.model.complete_json = lambda *a, **k: "not json"
    served.ask(headers=who)

    def unavailable(*a, **k):
        raise GenerationUnavailable("the provider at 10.0.0.7 said no")

    served.model.complete_json = unavailable
    served.ask(headers=who), served.ask(headers=who)
    served.http.post("/ask", json={"question": ""}, headers=who)       # refused by validation: not an answer

    seen = numbers(served)

    assert seen["errors"]["invalid_model_output"] == 1 and seen["errors"]["model_unavailable"] == 2
    assert seen["model_failures"] == {"GenerationUnavailable": 2}
    assert seen["answers"]["total"] == 0
    assert "10.0.0.7" not in json.dumps(seen)


def test_cache_hits_and_misses_are_counted_and_hits_are_timed_apart(pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_CACHE_TTL_S", "3600")
    served = Served(pipeline, app_sessions, auth=authenticator())
    who = bearer(STUDENT)
    served.ask(headers=who), served.ask(headers=who), served.ask(headers=who)
    served.ask(RISK_QUESTION, headers=who)

    seen = numbers(served)

    assert seen["cache"] == {"entries": 2, "given_from_entries": 2, "hit": 2, "miss": 2}
    assert seen["timings"]["total"]["count"] == 2 and seen["timings"]["from_cache"]["count"] == 2


def test_ratings_are_totalled_with_the_share_of_thumbs_down(served):
    who = bearer(STUDENT)
    answers = [
        served.ask(
            headers=who, conversation_id=served.http.post("/conversations", json={}, headers=who).json()["id"]
        ).json()["message_id"]
        for _ in range(4)
    ]
    for message, rating in zip(answers, ["up", "up", "up", "down"]):
        served.http.put(f"/messages/{message}/feedback", json={"rating": rating, "reason": "private words"}, headers=who)

    feedback = numbers(served)["feedback"]

    assert feedback == {
        "up": 3, "down": 1, "down_share": 0.25,
        "last_7_days": {"up": 3, "down": 1, "down_share": 0.25},
    }


def test_nothing_in_the_numbers_says_who_asked_or_what(served):
    who = bearer(STUDENT)
    conversation = served.http.post("/conversations", json={}, headers=who).json()["id"]
    message = served.ask(headers=who, conversation_id=conversation).json()
    served.http.put(f"/messages/{message['message_id']}/feedback", json={"rating": "down", "reason": "private words"}, headers=who)

    body = json.dumps(numbers(served)).lower()

    for private in ("charter", STUDENT, "student", "private words", conversation, message["message_id"], message["answer"].lower()):
        assert private not in body, private


def test_without_an_application_database_the_ratings_are_absent_not_an_error(pipeline, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_AUTH_MODE", "disabled")
    served = Served(pipeline, None)
    served.ask()

    seen = served.http.get("/admin/metrics").json()

    assert seen["feedback"] is None and seen["answers"]["total"] == 1


def test_a_database_that_is_down_does_not_break_the_numbers(pipeline, caplog):  # noqa: F811
    served = Served(pipeline, unreachable_sessions(), auth=authenticator(sessions=lambda storage, token, admins: ADMIN))

    with caplog.at_level(logging.WARNING, logger="aipm_rag.api_metrics"):
        response = served.http.get("/admin/metrics", headers=bearer(ADMIN))

    assert response.status_code == 200 and response.json()["feedback"] is None
    assert "feedback could not be counted (OperationalError)" in caplog.text
