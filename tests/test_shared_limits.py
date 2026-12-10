"""The queue and the limits kept in the application database, so that
several API workers share them. Two queue objects on one database stand in
for two workers."""

import logging
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from aipm_rag.api import create_app, question_queue, shared_state
from aipm_rag.api_queue import Busy, QuestionInProgress, QuestionQueue, RateLimited
from aipm_rag.app_store import StorageUnavailable
from aipm_rag.assistant import AssistantConfigurationError
from aipm_rag.auth import Authenticator
from aipm_rag.shared_limits import SharedAttemptLimiter, SharedQuestionQueue, hashed
from scripts import serve
from test_answer_cache import Served
from test_app_database import unreachable_sessions
from test_assistant import CHARTER_QUESTION, CONFIG, RISK_QUESTION, corpus, pipeline, read_only  # noqa: F401
from test_auth import STUDENT, authenticator, bearer
from test_progress import ask_events, parse
from test_sign_in_api import ALICE, BOB, OPEN, Service


def worker(sessions, **limits) -> SharedQuestionQueue:
    options = {"max_concurrent": 1, "max_queue": 2, "heartbeat_s": 3600, "poll_s": 0.02, **limits}

    return SharedQuestionQueue(lambda: sessions, **options)


def rows(sessions, table) -> list:
    with sessions() as session:
        return session.execute(text(f"SELECT * FROM {table}")).mappings().all()


def age(sessions, table, column, seconds) -> None:
    with sessions.begin() as session:
        session.execute(text(f"UPDATE {table} SET {column} = {column} - make_interval(secs => :s)"), {"s": seconds})


# --- The queue ----------------------------------------------------------------------------


def test_two_workers_share_the_slots_and_the_queue(app_sessions):
    one, two = worker(app_sessions), worker(app_sessions)

    first = one.join("alice")
    second = two.join("bob")
    third = one.join("carol")

    assert first.running and not second.running and not third.running
    assert (two.position(second), one.position(third)) == (1, 2)
    assert one.counts() == two.counts() == (1, 2)
    with pytest.raises(Busy):
        two.join("dave")
    assert one.counts() == (1, 2)                    # a refused question leaves nothing behind


def test_a_place_is_passed_on_in_order_of_joining_whichever_worker_holds_it(app_sessions):
    one, two = worker(app_sessions), worker(app_sessions)
    first, second, third = one.join("alice"), two.join("bob"), one.join("carol")

    # Carol looks first, but Bob joined first: the free slot is his.
    first.release()
    assert one.position(third) == 2 and not third.running
    assert two.position(second) == 0 and second.running
    assert one.position(third) == 1
    second.release()
    assert one.position(third) == 0
    third.release(), third.release()                 # safe to call twice
    assert one.counts() == (0, 0) and rows(app_sessions, "queue_tickets") == []


def test_a_user_has_one_question_at_a_time_across_workers(app_sessions):
    one, two = worker(app_sessions, max_concurrent=2), worker(app_sessions, max_concurrent=2)
    ticket = one.join("alice", "conversation-1")

    with pytest.raises(QuestionInProgress):
        two.join("alice")
    assert two.conversation_in_progress("conversation-1", "alice") is True
    assert two.conversation_in_progress("conversation-1", "bob") is False
    assert two.conversation_in_progress("conversation-2", "alice") is False

    ticket.release()
    two.join("alice").release()


def test_with_sign_in_off_there_is_no_user_and_no_per_user_rule(app_sessions):
    queue = worker(app_sessions, max_concurrent=3, rate_limit=1)

    tickets = [queue.join(None) for _ in range(3)]

    assert all(ticket.running for ticket in tickets) and rows(app_sessions, "limit_events") == []


def test_the_hourly_limit_is_counted_across_workers(app_sessions):
    one, two = (worker(app_sessions, rate_limit=2, rate_period_s=600) for _ in range(2))
    one.join("alice").release()
    two.join("alice").release()

    with pytest.raises(RateLimited) as refused:
        one.join("alice")
    assert 590 <= refused.value.retry_after_s <= 600
    two.join("bob").release()                         # another user is not affected

    age(app_sessions, "limit_events", "at", 601)
    one.join("alice").release()


def test_the_daily_limit_is_counted_too_and_the_longer_wait_is_reported(app_sessions):
    queue = worker(app_sessions, rate_limit=1, rate_period_s=60, daily_limit=1)
    queue.join("alice").release()

    with pytest.raises(RateLimited) as refused:
        queue.join("alice")

    assert refused.value.retry_after_s > 86000


def test_a_question_that_left_while_waiting_does_not_count(app_sessions):
    queue = worker(app_sessions, rate_limit=1, daily_limit=1)
    running = queue.join("alice")
    waiting = queue.join("bob")
    assert len(rows(app_sessions, "limit_events")) == 4

    waiting.release()
    running.release()

    assert len(rows(app_sessions, "limit_events")) == 2
    queue.join("bob").release()                        # Bob may still ask
    with pytest.raises(RateLimited):
        queue.join("alice")                            # Alice was answered: it counted


def test_a_refused_question_does_not_count(app_sessions):
    queue = worker(app_sessions, max_queue=0, rate_limit=1)
    holding = queue.join("alice")

    with pytest.raises(Busy):
        queue.join("bob")

    holding.release()
    queue.join("bob").release()


def test_a_worker_that_died_holds_no_place(app_sessions):
    dead, alive = worker(app_sessions), worker(app_sessions)
    dead.join("alice")                                 # never released: the process is gone
    waiting = alive.join("bob")
    assert alive.position(waiting) == 1

    age(app_sessions, "queue_tickets", "seen_at", 31)
    with app_sessions.begin() as session:              # Bob's own worker is alive
        session.execute(text("UPDATE queue_tickets SET seen_at = clock_timestamp() WHERE id = :id"), {"id": waiting.id})

    assert alive.position(waiting) == 0
    assert alive.counts() == (1, 0)
    alive.join("alice")                                # and Alice is not locked out


def test_a_live_worker_keeps_its_places(app_sessions):
    queue = worker(app_sessions)
    ticket = queue.join("alice")
    age(app_sessions, "queue_tickets", "seen_at", 20)

    queue.mark_seen()
    age(app_sessions, "queue_tickets", "seen_at", 20)

    assert queue.counts() == (1, 0)
    ticket.release()
    queue.mark_seen()                                  # nothing held: nothing to do


def test_the_heartbeat_runs_by_itself(app_sessions):
    queue = worker(app_sessions, heartbeat_s=0.05)
    ticket = queue.join("alice")
    age(app_sessions, "queue_tickets", "seen_at", 25)
    seen = threading.Event()

    for _ in range(100):
        if queue.counts() == (1, 0) and rows(app_sessions, "queue_tickets")[0]["seen_at"] is not None:
            with app_sessions() as session:
                fresh = session.execute(
                    text("SELECT seen_at > clock_timestamp() - interval '5 seconds' FROM queue_tickets")
                ).scalar_one()
            if fresh:
                break
        seen.wait(0.05)

    assert fresh
    ticket.release()


def test_waiting_reports_each_place_and_ends_when_the_turn_comes(app_sessions):
    one, two = worker(app_sessions), worker(app_sessions)
    first, second, third = one.join("alice"), two.join("bob"), one.join("carol")
    places = []
    waited = threading.Thread(target=lambda: places.append(third.wait(on_position=places.append)))
    waited.start()

    second.wait(on_position=lambda place: first.release())    # Bob is told 1, Alice finishes
    second.release()
    waited.join(timeout=10)

    # It may pass from 2 to its turn without being seen at 1.
    assert places[0] == 2 and places[-1] is True and places in ([2, True], [2, 1, True])
    assert first.wait() is True                                 # a running ticket does not wait
    third.release()


def test_a_question_whose_asker_left_gives_its_place_up(app_sessions):
    queue = worker(app_sessions)
    running, waiting = queue.join("alice"), queue.join("bob")
    gone = threading.Event()
    gone.set()

    assert waiting.wait(gone=gone) is False
    assert queue.counts() == (1, 0)
    running.release()


def test_the_tables_cannot_say_who_asked(app_sessions):
    queue = worker(app_sessions, rate_limit=5)
    queue.join("alice@school.example", "0b9f6f0e-conversation")

    stored = str(rows(app_sessions, "queue_tickets")) + str(rows(app_sessions, "limit_events"))

    assert "alice" not in stored and "0b9f6f0e" not in stored
    assert hashed("user", "alice@school.example") in stored and len(hashed("user", "x")) == 64


def test_without_the_database_a_question_is_refused_and_leaving_never_fails(app_sessions, caplog):
    down = SharedQuestionQueue(lambda: unreachable_sessions(), 1, 1)

    with pytest.raises(StorageUnavailable):
        down.join("alice")
    with pytest.raises(StorageUnavailable):
        down.counts()
    with pytest.raises(StorageUnavailable):
        SharedQuestionQueue(lambda: None, 1, 1).join("alice")

    queue = worker(app_sessions)
    ticket = queue.join("alice")
    queue._storage = lambda: unreachable_sessions()
    with caplog.at_level(logging.WARNING, logger="aipm_rag.shared_limits"):
        ticket.release()
        queue.mark_seen()

    assert "a place could not be given up (OperationalError)" in caplog.text
    assert "127.0.0.1" not in caplog.text


# --- Counted attempts ---------------------------------------------------------------------


def limiter(sessions, scope="links_address", limit=2, period_s=900.0):
    return SharedAttemptLimiter(lambda: sessions, scope, limit, period_s)


def test_attempts_are_counted_across_workers_and_come_back_with_time(app_sessions):
    one, two = limiter(app_sessions), limiter(app_sessions)

    assert one.retry_after(ALICE) is None
    one.count(ALICE), two.count(ALICE)

    assert 890 <= two.retry_after(ALICE) <= 901 and one.retry_after(ALICE) == two.retry_after(ALICE)
    assert one.retry_after(BOB) is None                # per key

    age(app_sessions, "limit_events", "at", 901)
    assert one.retry_after(ALICE) is None


def test_limits_of_different_kinds_do_not_mix_and_no_address_is_stored(app_sessions):
    links, exchanges = limiter(app_sessions, "links_address", 1), limiter(app_sessions, "exchanges_client", 1)
    links.count(ALICE)

    assert links.retry_after(ALICE) and exchanges.retry_after(ALICE) is None
    assert "alice" not in str(rows(app_sessions, "limit_events"))


def test_old_attempts_are_removed(app_sessions):
    counted = limiter(app_sessions)
    counted.count(ALICE)
    age(app_sessions, "limit_events", "at", 26 * 3600)

    counted.count(BOB)

    assert len(rows(app_sessions, "limit_events")) == 1


def test_a_limiter_without_its_database_refuses(app_sessions):
    down = SharedAttemptLimiter(lambda: unreachable_sessions(), "links_address", 2, 900)

    with pytest.raises(StorageUnavailable):
        down.retry_after(ALICE)
    with pytest.raises(StorageUnavailable):
        down.count(ALICE)


# --- The setting ------------------------------------------------------------------------


def test_the_state_is_in_memory_unless_the_database_is_asked_for(monkeypatch, app_sessions):
    monkeypatch.delenv("AIPM_API_SHARED_STATE", raising=False)
    assert shared_state() is False and isinstance(question_queue(lambda: app_sessions), QuestionQueue)

    monkeypatch.setenv("AIPM_API_SHARED_STATE", "database")
    queue = question_queue(lambda: app_sessions)

    assert shared_state() is True and isinstance(queue, SharedQuestionQueue)
    assert (queue.max_concurrent, queue.max_queue, queue.rate_limit, queue.daily_limit) == (2, 8, 20, 100)


def test_a_misspelt_setting_stops_the_app(monkeypatch, pipeline):  # noqa: F811
    monkeypatch.setenv("AIPM_API_SHARED_STATE", "redis")

    with pytest.raises(AssistantConfigurationError, match="AIPM_API_SHARED_STATE"):
        create_app(pipeline=pipeline, client=object(), config=CONFIG)


# --- Through the API: two apps on one database are two workers ---------------------------------


@pytest.fixture
def shared(monkeypatch):
    monkeypatch.setenv("AIPM_API_SHARED_STATE", "database")


def test_a_student_cannot_multiply_their_limit_by_the_number_of_workers(shared, pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_RATE_LIMIT", "2")
    one, two = (Served(pipeline, app_sessions, auth=authenticator()) for _ in range(2))
    who = bearer(STUDENT)

    assert one.ask(headers=who).status_code == 200
    assert two.ask(headers=who).status_code == 200
    refused = one.ask(headers=who)

    assert refused.status_code == 429 and refused.json()["error"]["code"] == "rate_limited"
    assert int(refused.headers["Retry-After"]) > 3000
    assert two.ask(RISK_QUESTION, headers=who).status_code == 429
    assert two.ask(headers=bearer("other@school.example")).status_code == 200


def test_both_routes_answer_and_leave_the_queue_empty(shared, pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions, auth=authenticator())
    who = bearer(STUDENT)

    assert served.ask(headers=who).status_code == 200
    events = parse(ask_events(served.http, headers=who))

    assert events[-1][0] == "answer"
    assert rows(app_sessions, "queue_tickets") == []
    assert served.http.get("/admin/metrics", headers=bearer("teacher@school.example")).json()["queue"]["answering"] == 0


def test_a_failed_answer_also_gives_its_place_back(shared, pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions, auth=authenticator())
    served.model.complete_json = lambda *a, **k: "not json"

    assert served.ask(headers=bearer(STUDENT)).status_code == 502
    assert rows(app_sessions, "queue_tickets") == []


def test_when_every_slot_is_taken_on_another_worker_this_one_is_busy(shared, pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    monkeypatch.setenv("AIPM_API_MAX_QUEUE", "0")
    served = Served(pipeline, app_sessions, auth=authenticator())
    elsewhere = worker(app_sessions, max_queue=0).join("someone-else")

    refused = served.ask(headers=bearer(STUDENT))
    assert refused.status_code == 503 and refused.json()["error"]["code"] == "busy"

    elsewhere.release()
    assert served.ask(headers=bearer(STUDENT)).status_code == 200


def test_sign_in_link_limits_are_shared_between_workers(shared, pipeline, app_sessions):  # noqa: F811
    one, two = (Service(pipeline, app_sessions, settings=OPEN) for _ in range(2))

    # Three links per address in fifteen minutes, wherever they are asked for.
    statuses = [service.request_link(ALICE).status_code for service in (one, two, one, two, one)]

    assert statuses == [202, 202, 202, 429, 429]
    assert len(one.outbox.sent) + len(two.outbox.sent) == 3
    assert two.request_link(BOB).status_code == 202 and len(two.outbox.sent) + len(one.outbox.sent) == 4
    assert "alice" not in str(rows(app_sessions, "limit_events"))


# --- The server script ----------------------------------------------------------------------


def test_several_workers_are_refused_without_shared_state(monkeypatch, capsys):
    monkeypatch.setenv("AIPM_AUTH_MODE", "disabled")
    monkeypatch.delenv("AIPM_API_SHARED_STATE", raising=False)
    monkeypatch.setattr(serve, "open_app_engine", lambda: __import__("sqlalchemy").create_engine("postgresql+psycopg://"))
    monkeypatch.setattr(serve, "build_pm_assistant", lambda: pytest.fail("no model should be loaded"))

    assert serve.main(["--workers", "2"]) == serve.EXIT_CONFIGURATION
    assert "AIPM_API_SHARED_STATE=database" in capsys.readouterr().err


def test_a_worker_count_below_one_is_refused():
    with pytest.raises(SystemExit):
        serve.main(["--workers", "0"])
