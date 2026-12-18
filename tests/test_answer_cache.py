"""The answer cache: an identical first question is answered from the answer
kept for it, with no search and no model call."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from aipm_rag import answer_cache, api
from aipm_rag.answer_cache import AnswerCache, CacheConfigurationError, cache_key, normalise, ttl_from_env
from aipm_rag.api import create_app
from aipm_rag.app_models import AnswerCacheDB
from aipm_rag.assistant import AssistantConfigurationError, answer
from generation_fakes import model_reply
from test_app_database import unreachable_sessions
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    RISK_QUESTION,
    FakeClient,
    chunk_of,
    corpus,
    pipeline,
    read_only,
)
from test_auth import ADMIN, STUDENT, authenticator, bearer
from test_progress import ask_events, parse, stages

NOON = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
CORPUS = [3, 40]


class CountingModel:
    """Answers every question by citing the charter, and counts the calls."""

    def __init__(self, chunk_id, text="It authorizes the project."):
        self.chunk_id, self.text, self.calls = chunk_id, text, 0

    def complete_json(self, messages, schema, config):
        self.calls += 1

        return json.dumps(model_reply("sufficient", f"{self.text} ({self.calls})", [str(self.chunk_id)]))


class Served:
    def __init__(self, pipeline, storage, auth=None, **options):  # noqa: F811
        charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
        self.model = CountingModel(charter.chunk_id)
        self.storage = storage
        self.searches = []
        self.app = create_app(
            pipeline=pipeline, client=self.model, config=CONFIG, storage=storage, auth=auth, **options
        )
        self.http = TestClient(self.app)
        retrieve = self.app.state.searches.retrieve

        def counted(*arguments, **keywords):
            self.searches.append(1)
            return retrieve(*arguments, **keywords)

        self.app.state.searches.retrieve = counted

    def ask(self, question=CHARTER_QUESTION, headers=None, **fields):
        return self.http.post("/ask", json={"question": question, **fields}, headers=headers)

    def entries(self) -> int:
        with self.storage() as session:
            return session.query(AnswerCacheDB).count()


@pytest.fixture
def served(pipeline, app_sessions):  # noqa: F811
    return Served(pipeline, app_sessions)


# --- The key ----------------------------------------------------------------------------


def test_case_and_spacing_do_not_make_a_question_different_and_nothing_else_is_ignored():
    assert normalise("  What does a  Project Charter\tformally authorize? ") == normalise(CHARTER_QUESTION)

    same = cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS)
    assert cache_key("what does a project charter formally   AUTHORIZE?", 5, CONFIG, CORPUS) == same
    # Wording and punctuation are the question.
    assert cache_key(CHARTER_QUESTION.rstrip("?"), 5, CONFIG, CORPUS) != same
    assert cache_key(CHARTER_QUESTION.replace("formally ", ""), 5, CONFIG, CORPUS) != same


def test_anything_the_answer_depends_on_changes_the_key():
    from dataclasses import replace

    same = cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS)

    assert cache_key(CHARTER_QUESTION, 6, CONFIG, CORPUS) != same                        # k
    assert cache_key(CHARTER_QUESTION, 5, CONFIG, [3, 41]) != same                       # the corpus
    assert cache_key(CHARTER_QUESTION, 5, CONFIG, [4, 40]) != same
    for change in ({"model": "another-model"}, {"temperature": 0.7}, {"seed": 8}, {"max_output_tokens": 300},
                   {"num_ctx": 4096}, {"max_retries": 0}, {"abstention_message": "No."}):
        assert cache_key(CHARTER_QUESTION, 5, replace(CONFIG, **change), CORPUS) != same, change
    # Where the model is served and how long it may take are not part of the answer.
    assert cache_key(CHARTER_QUESTION, 5, replace(CONFIG, host="http://elsewhere:11434", request_timeout_s=9), CORPUS) == same


def test_a_change_to_the_instructions_changes_the_key(monkeypatch):
    same = cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS)

    monkeypatch.setattr(answer_cache, "SYSTEM_PROMPT", answer_cache.SYSTEM_PROMPT + " Be brief.")
    assert cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS) != same


def test_raising_the_key_version_abandons_every_stored_answer(monkeypatch):
    assert answer_cache.KEY_VERSION >= 2        # 2 since a partly covered question changed
    same = cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS)

    monkeypatch.setattr(answer_cache, "KEY_VERSION", answer_cache.KEY_VERSION + 1)
    assert cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS) != same


def test_the_key_says_nothing_about_the_question():
    key = cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS)

    assert len(key) == 64 and int(key, 16) >= 0
    assert "charter" not in key


# --- The store ----------------------------------------------------------------------------


@pytest.fixture
def real_answer(pipeline):  # noqa: F811
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)

    return answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=CountingModel(charter.chunk_id))


def test_an_answer_is_kept_and_given_back_exactly(app_sessions, real_answer):
    cache = AnswerCache(app_sessions, ttl_s=3600)

    assert cache.get("k" * 64, now=NOON) is None
    cache.put("k" * 64, real_answer, now=NOON)
    again = cache.get("k" * 64, now=NOON + timedelta(minutes=59))

    assert again == real_answer and again.to_dict() == real_answer.to_dict()
    assert again.sources and again.sources[0].document_title


def test_an_entry_expires_and_is_removed_when_another_is_kept(app_sessions, real_answer):
    cache = AnswerCache(app_sessions, ttl_s=3600)
    cache.put("a" * 64, real_answer, now=NOON)

    assert cache.get("a" * 64, now=NOON + timedelta(hours=1)) is None
    cache.put("b" * 64, real_answer, now=NOON + timedelta(hours=2))

    with app_sessions() as session:
        assert [row.key for row in session.query(AnswerCacheDB)] == ["b" * 64]


def test_keeping_again_replaces_the_answer_and_starts_its_time_again(app_sessions, real_answer):
    from dataclasses import replace

    cache = AnswerCache(app_sessions, ttl_s=3600)
    cache.put("a" * 64, real_answer, now=NOON)
    cache.get("a" * 64, now=NOON)
    cache.put("a" * 64, replace(real_answer, answer="A newer answer."), now=NOON + timedelta(minutes=50))

    assert cache.get("a" * 64, now=NOON + timedelta(minutes=100)).answer == "A newer answer."
    with app_sessions() as session:
        assert session.query(AnswerCacheDB).one().hits == 1


def test_hits_are_counted_and_an_entry_can_be_forgotten(app_sessions, real_answer):
    cache = AnswerCache(app_sessions, ttl_s=3600)
    cache.put("a" * 64, real_answer)
    for _ in range(3):
        cache.get("a" * 64)

    assert cache.counts() == (1, 3)
    assert cache.forget("a" * 64) is True and cache.forget("a" * 64) is False
    assert cache.get("a" * 64) is None and cache.counts() == (0, 0)


def test_only_the_key_and_the_answer_are_stored(app_sessions, real_answer):
    AnswerCache(app_sessions, ttl_s=3600).put(cache_key(CHARTER_QUESTION, 5, CONFIG, CORPUS), real_answer)

    with app_sessions() as session:
        columns = set(session.execute(text("SELECT * FROM answer_cache")).keys())
        row = session.execute(text("SELECT answer_cache::text FROM answer_cache")).scalar_one()

    assert columns == {"key", "answer", "created_at", "expires_at", "hits"}
    assert CHARTER_QUESTION not in row and "formally authorize" not in row.lower()


def test_a_cache_that_is_off_or_has_no_storage_keeps_nothing(app_sessions, real_answer):
    for cache in (AnswerCache(app_sessions, ttl_s=0), AnswerCache(None, ttl_s=3600)):
        assert not cache.enabled
        cache.put("a" * 64, real_answer)
        assert cache.get("a" * 64) is None and cache.forget("a" * 64) is False

    with app_sessions() as session:
        assert session.query(AnswerCacheDB).count() == 0


def test_a_database_that_is_down_is_a_miss_and_never_an_error(real_answer, caplog):
    cache = AnswerCache(unreachable_sessions(), ttl_s=3600)

    with caplog.at_level(logging.WARNING, logger="aipm_rag.answer_cache"):
        assert cache.get("a" * 64) is None
        cache.put("a" * 64, real_answer)
        assert cache.forget("a" * 64) is False

    assert "cache: could not be read (OperationalError)" in caplog.text
    assert "127.0.0.1" not in caplog.text and "psycopg" not in caplog.text


def test_a_row_of_an_older_shape_is_a_miss(app_sessions):
    with app_sessions.begin() as session:
        session.add(AnswerCacheDB(key="a" * 64, answer={"answer": "old"}, expires_at=NOON + timedelta(days=9999)))

    assert AnswerCache(app_sessions, ttl_s=3600).get("a" * 64, now=NOON) is None


@pytest.mark.parametrize(("value", "ttl"), [(None, 86400), ("0", 0), ("600", 600)])
def test_the_time_answers_are_kept_is_a_setting(monkeypatch, value, ttl):
    if value is None:
        monkeypatch.delenv("AIPM_API_CACHE_TTL_S", raising=False)
    else:
        monkeypatch.setenv("AIPM_API_CACHE_TTL_S", value)

    assert ttl_from_env() == ttl


@pytest.mark.parametrize("value", ["-1", "forever", "1.5", str(31 * 24 * 3600)])
def test_a_setting_that_is_not_usable_stops_the_app(pipeline, monkeypatch, value):  # noqa: F811
    monkeypatch.setenv("AIPM_API_CACHE_TTL_S", value)

    with pytest.raises(CacheConfigurationError, match="AIPM_API_CACHE_TTL_S"):
        ttl_from_env()
    with pytest.raises(AssistantConfigurationError, match="AIPM_API_CACHE_TTL_S"):
        create_app(pipeline=pipeline, client=object(), config=CONFIG)


# --- Through the API ------------------------------------------------------------------------


def test_the_same_question_again_costs_no_search_and_no_model_call(served, caplog):
    first = served.ask()

    with caplog.at_level(logging.INFO, logger="aipm_rag.api"):
        again = served.ask("  what does a project charter formally AUTHORIZE?  ")

    assert first.status_code == again.status_code == 200
    assert again.json() == {**first.json(), "retrieval_query": again.json()["retrieval_query"]}
    assert again.json()["answer"].endswith("(1)") and again.json()["sources"] == first.json()["sources"]
    assert served.model.calls == 1 and len(served.searches) == 1
    assert "cache=hit" in caplog.text and served.entries() == 1


def test_a_different_question_or_k_is_answered_afresh(served):
    served.ask()
    served.ask(RISK_QUESTION)
    served.ask(k=3)

    assert served.model.calls == 3 and served.entries() == 3


def test_a_declined_question_is_kept_too(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions)
    declined = json.dumps(model_reply("none", "", [], "The documents do not cover this."))
    served.model.complete_json = lambda *a, **k: (served.searches.append("model"), declined)[1]

    first = served.ask("When is the exam?")
    again = served.ask("When is the exam?")

    assert first.json()["insufficient_context"] is True and again.json() == first.json()
    assert served.searches.count("model") == 1


def test_a_follow_up_is_never_answered_from_the_cache(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions, auth=authenticator())
    who = bearer(STUDENT)
    conversation = served.http.post("/conversations", json={}, headers=who).json()["id"]
    served.ask(headers=who)                                    # kept, outside any conversation
    assert served.model.calls == 1

    opening = served.ask(headers=who, conversation_id=conversation)
    assert served.model.calls == 1                             # a first question: from the cache
    assert opening.json()["message_id"] and opening.json()["conversation_id"] == conversation

    served.ask(headers=who, conversation_id=conversation)       # the same words, now a follow-up
    assert served.model.calls >= 3                             # rewritten and answered, not looked up
    assert served.entries() == 1


def test_an_answer_from_the_cache_is_stored_in_the_conversation_like_any_other(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions, auth=authenticator())
    alice, bob = bearer("alice@school.example"), bearer("bob@school.example")
    hers = served.http.post("/conversations", json={}, headers=alice).json()["id"]
    his = served.http.post("/conversations", json={}, headers=bob).json()["id"]

    first = served.ask(headers=alice, conversation_id=hers).json()
    second = served.ask(headers=bob, conversation_id=his).json()

    assert served.model.calls == 1
    assert second["answer"] == first["answer"] and second["sources"] == first["sources"]
    # Each has their own message, in their own conversation, and nothing of the other's.
    assert second["message_id"] != first["message_id"] and second["conversation_id"] == his
    stored = served.http.get(f"/conversations/{his}", headers=bob).json()["messages"]
    assert [m["role"] for m in stored] == ["user", "assistant"] and hers not in json.dumps(stored)
    assert served.http.get(f"/conversations/{hers}", headers=bob).status_code == 404
    assert "cache_key" not in json.dumps(stored)


def test_a_thumbs_down_removes_the_answer_so_it_is_not_given_again(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions, auth=authenticator())
    alice, bob = bearer("alice@school.example"), bearer("bob@school.example")
    hers = served.http.post("/conversations", json={}, headers=alice).json()["id"]
    his = served.http.post("/conversations", json={}, headers=bob).json()["id"]
    first = served.ask(headers=alice, conversation_id=hers).json()
    second = served.ask(headers=bob, conversation_id=his).json()
    assert served.model.calls == 1

    # A thumbs-up changes nothing.
    served.http.put(f"/messages/{first['message_id']}/feedback", json={"rating": "up"}, headers=alice)
    assert served.entries() == 1
    # Bob, who got the kept answer, finds it wrong.
    rated = served.http.put(f"/messages/{second['message_id']}/feedback", json={"rating": "down"}, headers=bob)

    assert rated.status_code == 200 and served.entries() == 0
    served.ask(headers=alice)
    assert served.model.calls == 2


def test_progress_events_for_a_kept_answer_are_the_search_stage_and_the_answer(served):
    first = parse(ask_events(served.http))
    again = parse(ask_events(served.http))

    assert [stage for stage, _ in stages(first)][0] == "searching" and len(stages(first)) > 1
    assert stages(again) == [("searching", 1)]
    assert again[-1][0] == "answer" and again[-1][1] == first[-1][1]
    assert served.model.calls == 1


def test_the_two_routes_share_the_cache(served):
    served.ask()
    events = parse(ask_events(served.http))

    assert events[-1][1]["answer"].endswith("(1)") and served.model.calls == 1


def test_a_kept_answer_does_not_take_a_place_or_count_towards_the_limits(pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_RATE_LIMIT", "1")
    served = Served(pipeline, app_sessions, auth=authenticator())
    who = bearer(STUDENT)

    assert [served.ask(headers=who).status_code for _ in range(4)] == [200] * 4
    assert served.model.calls == 1
    # A question that needs the model is still limited.
    assert served.ask(RISK_QUESTION, headers=who).status_code == 429


def test_a_change_to_the_corpus_is_a_miss(served, monkeypatch):
    served.ask()
    monkeypatch.setattr(api, "CORPUS_MEMO_S", 0)
    monkeypatch.setattr(api, "searchable_corpus", lambda sessions: (99, 9999))

    served.ask()

    assert served.model.calls == 2 and served.entries() == 2


def test_a_failed_answer_is_not_kept(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions)
    served.model.complete_json = lambda *a, **k: "not json"

    assert served.ask().status_code == 502
    assert served.entries() == 0


def test_with_the_cache_off_every_question_is_answered(pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_CACHE_TTL_S", "0")
    served = Served(pipeline, app_sessions)

    served.ask(), served.ask()

    assert served.model.calls == 2 and served.entries() == 0


def test_without_an_application_database_questions_are_answered_as_before(pipeline):  # noqa: F811
    served = Served(pipeline, None)

    assert served.ask().status_code == served.ask().status_code == 200
    assert served.model.calls == 2


def test_a_cache_that_cannot_be_reached_does_not_stop_an_answer(pipeline, caplog):  # noqa: F811
    served = Served(pipeline, unreachable_sessions())

    with caplog.at_level(logging.WARNING):
        response = served.ask()

    assert response.status_code == 200 and response.json()["sources"]
    assert "cache: could not be read" in caplog.text and "cache: could not be written" in caplog.text


def test_the_question_is_not_logged_on_a_hit(served, caplog):
    served.ask()

    with caplog.at_level(logging.DEBUG):
        served.ask()

    assert "charter" not in caplog.text.lower()
