"""The question queue, the one-question-per-user rule and the rate limit.

First the queue on its own, with a clock the test moves; then through the
API with signed-in users and a scripted model that waits until it is told.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from aipm_rag import api
from aipm_rag.api import create_app
from aipm_rag.api_queue import Busy, QuestionInProgress, QuestionQueue, RateLimited
from aipm_rag.assistant import AssistantConfigurationError
from generation_fakes import FakeClient, model_reply
from test_api import WaitingClient, ask, serve_with
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    chunk_of,
    corpus,
    pipeline,
    read_only,
)
from test_auth import authenticator, bearer
from test_followup import ALICE, BOB, cited
from test_progress import parse

CAROL = bearer(oid="carol", preferred_username="carol@school.example")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# --- The queue on its own -----------------------------------------------------------


def test_slots_are_filled_then_the_queue_then_busy():
    queue = QuestionQueue(max_concurrent=2, max_queue=2)

    tickets = [queue.join() for _ in range(4)]

    assert [queue.position(ticket) for ticket in tickets] == [0, 0, 1, 2]
    assert queue.counts() == (2, 2)
    with pytest.raises(Busy):
        queue.join()
    # The refused question took nothing.
    assert queue.counts() == (2, 2)


def test_the_queue_is_first_come_first_served_and_positions_move_up():
    queue = QuestionQueue(max_concurrent=1, max_queue=3)
    running, second, third, fourth = (queue.join() for _ in range(4))

    running.release()
    assert [queue.position(ticket) for ticket in (second, third, fourth)] == [0, 1, 2]

    second.release()
    assert [queue.position(ticket) for ticket in (third, fourth)] == [0, 1]
    assert queue.counts() == (1, 1)


def test_no_queue_means_refusal_at_once():
    queue = QuestionQueue(max_concurrent=1, max_queue=0)
    queue.join()

    with pytest.raises(Busy):
        queue.join()


def test_releasing_twice_gives_back_one_slot():
    queue = QuestionQueue(max_concurrent=1, max_queue=1)
    first, second = queue.join(), queue.join()

    first.release()
    first.release()

    assert queue.counts() == (1, 0) and queue.position(second) == 0


def test_waiting_reports_each_position_once_and_returns_when_it_is_the_turn():
    queue = QuestionQueue(max_concurrent=1, max_queue=2)
    first, second, third = queue.join(), queue.join(), queue.join()
    seen = []

    waiter = threading.Thread(target=lambda: seen.append(third.wait(on_position=seen.append, poll_s=0.01)))
    waiter.start()
    time.sleep(0.1)
    first.release()
    time.sleep(0.1)
    second.release()
    waiter.join(timeout=10)

    assert seen == [2, 1, True]


def test_a_free_slot_reports_no_position():
    seen = []

    assert QuestionQueue(1, 1).join().wait(on_position=seen.append) is True
    assert seen == []


def test_a_question_whose_asker_left_the_queue_is_dropped_and_the_rest_move_up():
    queue = QuestionQueue(max_concurrent=1, max_queue=2)
    running, leaver, behind = queue.join(), queue.join(), queue.join()
    gone = threading.Event()
    gone.set()

    assert leaver.wait(gone=gone, poll_s=0.01) is False
    assert queue.position(behind) == 1 and queue.counts() == (1, 1)

    running.release()
    assert queue.position(behind) == 0


def test_leaving_does_not_stop_a_question_that_is_already_being_answered():
    queue = QuestionQueue(max_concurrent=1, max_queue=1)
    gone = threading.Event()
    gone.set()

    assert queue.join().wait(gone=gone) is True
    assert queue.counts() == (1, 0)


def test_one_question_per_user_waiting_or_being_answered():
    queue = QuestionQueue(max_concurrent=1, max_queue=5)
    running = queue.join("alice")
    waiting = queue.join("bob")

    for user in ("alice", "bob"):
        with pytest.raises(QuestionInProgress):
            queue.join(user)

    running.release()
    queue.join("alice")
    waiting.release()
    queue.join("bob")


def test_without_a_user_the_per_user_rules_do_not_apply():
    queue = QuestionQueue(max_concurrent=3, max_queue=0, rate_limit=1)

    assert [queue.position(queue.join()) for _ in range(3)] == [0, 0, 0]


def test_the_rate_limit_counts_accepted_questions_within_the_period():
    clock = Clock()
    queue = QuestionQueue(max_concurrent=5, max_queue=0, rate_limit=2, rate_period_s=60, clock=clock)

    queue.join("alice").release()
    clock.now += 20
    queue.join("alice").release()
    clock.now += 10

    with pytest.raises(RateLimited) as refused:
        queue.join("alice")

    # The first question leaves the period 30 seconds from now.
    assert refused.value.retry_after_s == 30
    # Someone else is not affected.
    queue.join("bob").release()

    clock.now += 30
    queue.join("alice").release()
    with pytest.raises(RateLimited) as refused:
        queue.join("alice")
    assert refused.value.retry_after_s == 20


def test_the_daily_limit_counts_questions_over_24_hours_beside_the_hourly_one():
    clock = Clock()
    queue = QuestionQueue(
        max_concurrent=5, max_queue=0, rate_limit=2, rate_period_s=3600, clock=clock, daily_limit=3,
    )

    queue.join("alice").release()
    queue.join("alice").release()
    with pytest.raises(RateLimited) as refused:
        queue.join("alice")
    assert refused.value.retry_after_s == 3600          # the hourly limit

    clock.now += 3600
    queue.join("alice").release()                       # third of the day
    clock.now += 3600
    # The hour is clear again, the day is not: the wait is until the first
    # question is 24 hours old.
    with pytest.raises(RateLimited) as refused:
        queue.join("alice")
    assert refused.value.retry_after_s == 24 * 3600 - 7200
    # A refused question was not counted, and someone else has their own day.
    queue.join("bob").release()

    clock.now += 24 * 3600 - 7200
    queue.join("alice").release()


def test_the_daily_limit_works_without_an_hourly_one_and_zero_turns_it_off():
    clock = Clock()
    only_daily = QuestionQueue(max_concurrent=5, max_queue=0, rate_limit=0, clock=clock, daily_limit=1)

    only_daily.join("alice").release()
    with pytest.raises(RateLimited) as refused:
        only_daily.join("alice")
    assert refused.value.retry_after_s == 24 * 3600

    unlimited = QuestionQueue(max_concurrent=5, max_queue=0, rate_limit=0, daily_limit=0)
    for _ in range(50):
        unlimited.join("alice").release()


def test_a_refused_question_does_not_count_towards_the_rate():
    clock = Clock()
    queue = QuestionQueue(max_concurrent=1, max_queue=0, rate_limit=2, rate_period_s=60, clock=clock)
    held = queue.join("bob")

    for _ in range(5):
        with pytest.raises(Busy):
            queue.join("alice")

    held.release()
    first = queue.join("alice")

    for _ in range(5):
        with pytest.raises(QuestionInProgress):
            queue.join("alice")

    first.release()
    # Two were accepted in all, so the second is still allowed.
    queue.join("alice").release()
    with pytest.raises(RateLimited):
        queue.join("alice")


def test_a_question_that_left_the_queue_unanswered_does_not_count():
    queue = QuestionQueue(max_concurrent=1, max_queue=1, rate_limit=1, rate_period_s=60, clock=Clock())
    held = queue.join("bob")
    gone = threading.Event()
    gone.set()

    assert queue.join("alice").wait(gone=gone, poll_s=0.01) is False

    held.release()
    queue.join("alice")


def test_a_zero_rate_limit_is_no_limit():
    queue = QuestionQueue(max_concurrent=1, max_queue=0, rate_limit=0)

    for _ in range(50):
        queue.join("alice").release()


def test_only_the_askers_own_conversation_counts_as_in_progress():
    queue = QuestionQueue(max_concurrent=1, max_queue=1)
    queue.join("alice", "c1")
    queue.join("bob", "c2")

    assert queue.conversation_in_progress("c1", "alice") and queue.conversation_in_progress("c2", "bob")
    assert not queue.conversation_in_progress("c1", "bob")
    assert not queue.conversation_in_progress("c3", "alice")


def test_many_threads_never_exceed_the_limit_and_all_get_their_turn():
    queue = QuestionQueue(max_concurrent=2, max_queue=30)
    lock = threading.Lock()
    inside, most, done = [0], [0], [0]

    def one():
        ticket = queue.join()
        ticket.wait(poll_s=0.005)
        with lock:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        time.sleep(0.01)
        with lock:
            inside[0] -= 1
            done[0] += 1
        ticket.release()

    with ThreadPoolExecutor(max_workers=30) as pool:
        list(pool.map(lambda _: one(), range(30)))

    assert done[0] == 30 and most[0] == 2
    assert queue.counts() == (0, 0)


# --- Settings -----------------------------------------------------------------------


def test_the_defaults(monkeypatch):
    for name in ("AIPM_API_MAX_CONCURRENT", "AIPM_API_MAX_QUEUE", "AIPM_API_RATE_LIMIT",
                 "AIPM_API_RATE_PERIOD_S", "AIPM_API_DAILY_LIMIT"):
        monkeypatch.delenv(name, raising=False)

    queue = api.question_queue()

    assert (queue.max_concurrent, queue.max_queue, queue.rate_limit, queue.rate_period_s) == (2, 8, 20, 3600)
    assert queue.daily_limit == 100


def test_the_daily_limit_is_read_from_the_environment_and_must_be_a_number(monkeypatch):
    monkeypatch.setenv("AIPM_API_DAILY_LIMIT", "7")
    assert api.question_queue().daily_limit == 7

    monkeypatch.setenv("AIPM_API_DAILY_LIMIT", "0")
    assert api.question_queue().daily_limit == 0

    for bad in ("-1", "many", "2.5"):
        monkeypatch.setenv("AIPM_API_DAILY_LIMIT", bad)
        with pytest.raises(api.AssistantConfigurationError, match="AIPM_API_DAILY_LIMIT"):
            api.question_queue()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AIPM_API_MAX_QUEUE", "-1"),
        ("AIPM_API_MAX_QUEUE", "many"),
        ("AIPM_API_RATE_LIMIT", "-5"),
        ("AIPM_API_RATE_LIMIT", "1.5"),
        ("AIPM_API_RATE_PERIOD_S", "0"),
        ("AIPM_API_MAX_CONCURRENT", "0"),
    ],
)
def test_an_unusable_setting_stops_the_server_from_starting(pipeline, monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(AssistantConfigurationError, match=name):
        create_app(pipeline=pipeline, client=FakeClient(model_reply()), config=CONFIG)


# --- Through the API ----------------------------------------------------------------


class Api:
    """The API with sign-in enforced, one slot, and a model that waits."""

    def __init__(self, pipeline, app_sessions, monkeypatch, **settings):  # noqa: F811
        for name, value in {"AIPM_API_MAX_CONCURRENT": 1, **settings}.items():
            monkeypatch.setenv(name, str(value))

        charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
        self.model = WaitingClient(cited(charter.chunk_id))
        self.app = create_app(
            pipeline=pipeline, client=self.model, config=CONFIG, storage=app_sessions, auth=authenticator()
        )
        self.http = TestClient(self.app)
        self.pool = ThreadPoolExecutor(max_workers=8)

    def ask(self, who, route="/ask", **fields):
        return self.http.post(route, json={"question": CHARTER_QUESTION, **fields}, headers=who)

    def start(self, who, route="/ask", **fields):
        """Ask on another thread, and return once the question has a place."""

        before = sum(self.app.state.questions.counts())
        pending = self.pool.submit(self.ask, who, route, **fields)
        deadline = time.monotonic() + 30

        while sum(self.app.state.questions.counts()) == before and time.monotonic() < deadline:
            time.sleep(0.01)

        return pending

    def finish(self, *pending):
        self.model.release.set()
        return [one.result(timeout=30) for one in pending]


@pytest.fixture
def served(pipeline, app_sessions, monkeypatch):  # noqa: F811
    served = Api(pipeline, app_sessions, monkeypatch)
    yield served
    served.model.release.set()
    served.pool.shutdown(wait=True)


def test_a_question_waits_for_a_slot_instead_of_being_refused(served):
    first = served.start(ALICE)
    second = served.start(BOB)

    assert served.app.state.questions.counts() == (1, 1)

    answers = served.finish(first, second)

    assert [answer.status_code for answer in answers] == [200, 200]
    assert served.app.state.questions.counts() == (0, 0)


def test_a_full_queue_is_busy_with_retry_after(pipeline, app_sessions, monkeypatch):  # noqa: F811
    served = Api(pipeline, app_sessions, monkeypatch, AIPM_API_MAX_QUEUE=1)
    first, second = served.start(ALICE), served.start(BOB)

    refused = served.ask(CAROL)
    served.finish(first, second)

    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "busy"
    assert refused.headers["Retry-After"] == str(api.BUSY_RETRY_AFTER_S)
    # The refused question never reached the model.
    assert len(served.model.calls) == 2


@pytest.mark.parametrize("route", ["/ask", "/ask/events"])
def test_a_second_question_from_the_same_user_is_refused_until_the_first_is_done(served, route):
    first = served.start(ALICE)

    refused = served.ask(ALICE, route)

    assert refused.status_code == 409
    assert refused.headers["content-type"] == "application/json"
    assert refused.json()["error"]["code"] == "question_in_progress"

    served.finish(first)
    assert served.ask(ALICE, route).status_code == 200


def test_the_rule_also_covers_a_question_that_is_still_waiting(served):
    first, second = served.start(ALICE), served.start(BOB)

    assert served.ask(BOB).json()["error"]["code"] == "question_in_progress"

    served.finish(first, second)


def test_the_events_route_reports_the_position_then_the_stages(served):
    first = served.start(ALICE)
    second = served.start(BOB, "/ask/events")
    third = served.start(CAROL, "/ask/events")

    _, bobs, carols = served.finish(first, second, third)

    def names(response):
        return [(event, data.get("position", data.get("stage"))) for event, data in parse(response)][:-1]

    assert names(bobs)[:2] == [("queued", 1), ("stage", "searching")]
    assert names(carols)[:3] == [("queued", 2), ("queued", 1), ("stage", "searching")]
    assert parse(bobs)[-1][0] == parse(carols)[-1][0] == "answer"


def test_no_queued_event_when_a_slot_is_free(served):
    served.model.release.set()

    events = parse(served.ask(ALICE, "/ask/events"))

    assert all(event != "queued" for event, _ in events)


def test_a_user_over_the_rate_limit_is_refused_with_the_time_to_wait(pipeline, app_sessions, monkeypatch):  # noqa: F811
    served = Api(pipeline, app_sessions, monkeypatch, AIPM_API_RATE_LIMIT=2, AIPM_API_RATE_PERIOD_S=600)
    served.model.release.set()

    assert [served.ask(ALICE).status_code for _ in range(2)] == [200, 200]
    refused = served.ask(ALICE)
    on_events = served.ask(ALICE, "/ask/events")

    assert refused.status_code == on_events.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert 590 <= int(refused.headers["Retry-After"]) <= 600
    assert len(served.model.calls) == 2
    # Each user has their own count.
    assert served.ask(BOB).status_code == 200


def test_a_user_over_the_daily_limit_is_refused_until_the_day_has_passed(pipeline, app_sessions, monkeypatch):  # noqa: F811
    served = Api(pipeline, app_sessions, monkeypatch, AIPM_API_RATE_LIMIT=0, AIPM_API_DAILY_LIMIT=2)
    served.model.release.set()

    assert [served.ask(ALICE).status_code for _ in range(2)] == [200, 200]
    refused = served.ask(ALICE)

    assert refused.status_code == 429 and refused.json()["error"]["code"] == "rate_limited"
    assert 24 * 3600 - 60 <= int(refused.headers["Retry-After"]) <= 24 * 3600
    assert len(served.model.calls) == 2
    assert served.ask(BOB).status_code == 200


def test_a_question_refused_before_it_is_accepted_does_not_use_up_the_limit(pipeline, app_sessions, monkeypatch):  # noqa: F811
    served = Api(pipeline, app_sessions, monkeypatch, AIPM_API_RATE_LIMIT=1)
    served.model.release.set()

    assert served.ask(ALICE, question="   ").status_code == 422
    assert served.ask(ALICE, conversation_id="00000000-0000-4000-8000-000000000000").status_code == 404
    assert served.http.post("/ask", json={"k": 3}, headers=ALICE).status_code == 422

    assert served.ask(ALICE).status_code == 200
    assert served.ask(ALICE).status_code == 429


def test_other_routes_are_not_rate_limited(pipeline, app_sessions, monkeypatch):  # noqa: F811
    served = Api(pipeline, app_sessions, monkeypatch, AIPM_API_RATE_LIMIT=1)
    served.model.release.set()
    served.ask(ALICE)

    assert [served.http.get("/conversations", headers=ALICE).status_code for _ in range(5)] == [200] * 5
    assert served.http.get("/me", headers=ALICE).status_code == 200


def test_a_conversation_with_a_question_in_progress_cannot_be_deleted(served):
    conversation = served.http.post("/conversations", json={}, headers=ALICE).json()["id"]
    other = served.http.post("/conversations", json={}, headers=ALICE).json()["id"]
    pending = served.start(ALICE, conversation_id=conversation)

    refused = served.http.delete(f"/conversations/{conversation}", headers=ALICE)
    # Another of her conversations is not in the way, and nobody else learns anything.
    elsewhere = served.http.delete(f"/conversations/{other}", headers=ALICE)
    bobs_view = served.http.delete(f"/conversations/{conversation}", headers=BOB)

    assert refused.status_code == 409 and refused.json()["error"]["code"] == "question_in_progress"
    assert elsewhere.status_code == 204
    assert bobs_view.status_code == 404

    [answer] = served.finish(pending)
    assert answer.status_code == 200
    assert served.http.delete(f"/conversations/{conversation}", headers=ALICE).status_code == 204


def test_with_sign_in_disabled_the_per_user_rules_are_off(pipeline, monkeypatch):
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    monkeypatch.setenv("AIPM_API_RATE_LIMIT", "1")
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = WaitingClient(cited(charter.chunk_id))
    http = serve_with(pipeline, client)

    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = [pool.submit(ask, http) for _ in range(3)]
        assert client.started.wait(timeout=30)
        client.release.set()
        statuses = [one.result(timeout=30).status_code for one in pending]

    # Three at once from the one local user: queued, not refused, not limited.
    assert statuses == [200, 200, 200]


def test_a_question_whose_listener_left_the_queue_is_dropped(pipeline, app_sessions, monkeypatch):  # noqa: F811
    """A real server and a real connection, closed while still queued."""

    uvicorn = pytest.importorskip("uvicorn")
    import httpx

    served = Api(pipeline, app_sessions, monkeypatch)
    questions = served.app.state.questions
    server = uvicorn.Server(uvicorn.Config(served.app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 30
        while not (server.started and server.servers) and time.monotonic() < deadline:
            time.sleep(0.02)
        url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/ask/events"
        body = {"question": CHARTER_QUESTION}

        with httpx.stream("POST", url, json=body, headers=ALICE, timeout=30) as running:
            assert served.model.started.wait(timeout=30)

            with httpx.stream("POST", url, json=body, headers=BOB, timeout=30) as waiting:
                lines = waiting.iter_lines()
                assert [next(lines), next(lines)] == ["event: queued", 'data: {"position": 1}']
                assert questions.counts() == (1, 1)
            # Bob has gone, still queued.

            deadline = time.monotonic() + 30
            while questions.counts() != (1, 0) and time.monotonic() < deadline:
                time.sleep(0.05)
            left = questions.counts()

            served.model.release.set()
            assert "event: answer" in running.read().decode()
    finally:
        served.model.release.set()
        server.should_exit = True
        thread.join(timeout=30)
        served.pool.shutdown(wait=True)

    assert left == (1, 0)
    # Only Alice's question reached the model, and Bob may ask again at once.
    assert len(served.model.calls) == 1
    assert served.ask(BOB).status_code == 200
