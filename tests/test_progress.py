"""Progress events: `POST /ask/events` reports the stages of an answer and
never sends answer text before the answer is final.

Real requests through the application to real retrieval and the real
generation code on aipm_rag_test, with a scripted model.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from aipm_generation import GenerationUnavailable, LLMResponse
from aipm_rag import api, api_progress
from aipm_rag.api import create_app
from aipm_rag.api_progress import FirstTokenOllamaClient, ProgressClient
from aipm_rag.app_models import MessageDB
from aipm_rag.app_store import StorageUnavailable
from aipm_rag.followup import REWRITE_SCHEMA
from generation_fakes import FakeClient, model_reply
from test_api import SECRET_HOST, WaitingClient, ask, serve_with
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    chunk_of,
    cite,
    corpus,
    pipeline,
    read_only,
)
from test_auth import authenticator
from test_followup import ALICE, BOB, FOLLOW_UP, STANDALONE, Served, cited, rewrite

SECRET_ANSWER = "Zebra-striped answer text that must not leak early."


@pytest.fixture
def charter(pipeline):  # noqa: F811
    return chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)


def ask_events(http: TestClient, question=CHARTER_QUESTION, headers=None, **fields):
    return http.post("/ask/events", json={"question": question, **fields}, headers=headers)


def parse(response) -> list[tuple[str, dict]]:
    """The events of a stream, in order. Fails on anything that is not an
    event of exactly one `event:` and one `data:` line, or a comment."""

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []

    for block in response.text.split("\n\n"):
        if not block or block.startswith(":"):
            continue

        lines = block.split("\n")
        assert len(lines) == 2 and lines[0].startswith("event: ") and lines[1].startswith("data: "), block
        events.append((lines[0][len("event: "):], json.loads(lines[1][len("data: "):])))

    return events


def stages(events) -> list[tuple[str, int]]:
    return [(data["stage"], data["attempt"]) for event, data in events if event == "stage"]


class FirstTokenClient(FakeClient):
    """A scripted model that says when it starts its reply, as the Ollama
    client used by this route does."""

    reports_first_token = True

    def complete_json(self, messages, schema, config, on_first_token=None):
        reply = super().complete_json(messages, schema, config)

        if on_first_token is not None:
            on_first_token()

        return reply


# --- The stream ---------------------------------------------------------------------


def test_the_stages_are_reported_in_order_and_the_answer_comes_last(pipeline, charter):
    http = serve_with(pipeline, FirstTokenClient(cited(charter.chunk_id, "It authorizes the project.")))

    response = ask_events(http)
    events = parse(response)

    assert stages(events) == [
        ("searching", 1), ("reading", 1), ("writing", 1), ("checking_citations", 1),
    ]
    assert [event for event, _ in events] == ["stage"] * 4 + ["answer"]
    assert response.headers["X-Request-ID"]
    assert response.headers["cache-control"] == "no-store"


def test_the_answer_event_is_the_body_post_ask_returns(pipeline, charter):
    http = serve_with(pipeline, cite(charter.chunk_id, text="It authorizes the project."))

    [answer] = [data for event, data in parse(ask_events(http)) if event == "answer"]

    assert answer == ask(http).json()
    assert answer["answer"] == "It authorizes the project."
    assert [source["chunk_id"] for source in answer["sources"]] == [charter.chunk_id]


def test_a_client_that_cannot_tell_when_writing_starts_skips_that_stage(pipeline, charter):
    http = serve_with(pipeline, cite(charter.chunk_id))

    assert stages(parse(ask_events(http))) == [("searching", 1), ("reading", 1), ("checking_citations", 1)]


def test_no_answer_text_is_sent_before_the_answer_event(pipeline, charter):
    http = serve_with(pipeline, FirstTokenClient(cited(charter.chunk_id, SECRET_ANSWER)))

    response = ask_events(http)
    *before, (last, answer) = parse(response)

    assert last == "answer" and answer["answer"] == SECRET_ANSWER
    # The text appears once in the whole stream: in the final event.
    assert response.text.count(SECRET_ANSWER) == 1
    for event, data in before:
        assert event == "stage" and set(data) == {"stage", "attempt"}


def test_an_answer_the_citation_check_discards_is_never_sent(pipeline):
    # Every attempt cites a chunk that was not retrieved.
    http = serve_with(pipeline, FirstTokenClient(model_reply(answer=SECRET_ANSWER, citations=["999999"])))

    response = ask_events(http)
    events = parse(response)

    assert SECRET_ANSWER not in response.text
    assert [event for event, _ in events].count("answer") == 0
    event, data = events[-1]
    assert event == "error" and data["status"] == 502
    assert data["error"]["code"] == "invalid_model_output"
    assert data["error"]["request_id"] == response.headers["X-Request-ID"]
    assert set(data) == {"status", "error"} and set(data["error"]) == {"code", "message", "request_id"}


def test_each_new_attempt_repeats_the_model_stages_with_a_higher_number(pipeline, charter):
    client = FirstTokenClient("this is not json", cited(charter.chunk_id))
    http = serve_with(pipeline, client)

    events = parse(ask_events(http))

    assert stages(events) == [
        ("searching", 1),
        ("reading", 1), ("writing", 1), ("checking_citations", 1),
        ("reading", 2), ("writing", 2), ("checking_citations", 2),
    ]
    assert events[-1][0] == "answer"


def test_a_declined_question_is_an_answer_not_an_error(pipeline):
    http = serve_with(pipeline, FakeClient(model_reply("none", "", [], "Not covered.")))

    event, data = parse(ask_events(http))[-1]

    assert event == "answer"
    assert data["insufficient_context"] is True and data["sources"] == []


def test_a_failure_after_the_stream_has_started_is_an_error_event(pipeline):
    http = serve_with(pipeline, FakeClient(GenerationUnavailable(f"cannot reach {SECRET_HOST}")))

    response = ask_events(http)
    events = parse(response)

    assert stages(events) == [("searching", 1), ("reading", 1)]
    event, data = events[-1]
    assert event == "error" and data["status"] == 503
    assert data["error"]["code"] == "model_unavailable"
    # The fixed message, as on POST /ask: no host, no driver text.
    assert data["error"]["message"] == ask(http).json()["error"]["message"]
    assert "secret-host" not in response.text


def test_exactly_one_final_event_and_nothing_after_it(pipeline, charter):
    for client in (cite(charter.chunk_id), FakeClient(GenerationUnavailable("down"))):
        names = [event for event, _ in parse(ask_events(serve_with(pipeline, client)))]

        assert sum(1 for name in names if name in ("answer", "error")) == 1
        assert names[-1] in ("answer", "error")


def test_the_data_of_an_event_is_one_line_even_when_the_answer_is_not(pipeline, charter):
    http = serve_with(pipeline, cite(charter.chunk_id, text="First line.\nSecond line."))

    response = ask_events(http)

    assert parse(response)[-1][1]["answer"] == "First line.\nSecond line."
    assert "First line.\\nSecond line." in response.text


# --- Refused before the stream starts -----------------------------------------------


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"question": "   "}, "invalid_question"),
        ({"question": "x" * 4001}, "invalid_question"),
        ({"question": CHARTER_QUESTION, "k": 0}, "invalid_request"),
        ({"question": CHARTER_QUESTION, "database": "other"}, "invalid_request"),
        ({}, "invalid_request"),
    ],
)
def test_an_invalid_request_gets_an_ordinary_json_error_and_no_stream(pipeline, body, code):
    client = FakeClient(model_reply())
    http = serve_with(pipeline, client)

    response = http.post("/ask/events", json=body)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/json"
    assert response.json()["error"]["code"] == code
    # The same answer POST /ask gives, apart from the request ID.
    same = http.post("/ask", json=body).json()["error"]
    assert (same["code"], same["message"]) == (code, response.json()["error"]["message"])
    assert client.calls == []


def test_a_full_server_refuses_with_busy_as_json(pipeline, charter, monkeypatch):
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    monkeypatch.setenv("AIPM_API_MAX_QUEUE", "0")
    client = WaitingClient(cited(charter.chunk_id))
    http = serve_with(pipeline, client)

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(ask_events, http)
        assert client.started.wait(timeout=30)

        refused = ask_events(http)

        client.release.set()
        assert parse(first.result(timeout=30))[-1][0] == "answer"

    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "busy"
    assert refused.headers["Retry-After"] == str(api.BUSY_RETRY_AFTER_S)


def test_the_slot_is_given_back_after_an_answer_and_after_an_error(pipeline, charter, monkeypatch):
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    client = FakeClient(cited(charter.chunk_id), GenerationUnavailable("down"), cited(charter.chunk_id))
    http = serve_with(pipeline, client)

    assert [parse(ask_events(http))[-1][0] for _ in range(3)] == ["answer", "error", "answer"]
    assert ask(http).status_code == 200


def test_a_token_is_required(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions)

    response = served.http.post("/ask/events", json={"question": CHARTER_QUESTION})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert served.client.calls == []


# --- In a conversation --------------------------------------------------------------


def test_a_follow_up_is_answered_stored_and_its_rewrite_reports_no_stage(pipeline, app_sessions, charter):  # noqa: F811
    served = Served(pipeline, app_sessions)
    conversation = served.conversation()
    served.script(cited(charter.chunk_id, "It authorizes the project."))
    served.ask(CHARTER_QUESTION, conversation)
    served.script(rewrite(), cited(charter.chunk_id, "It lets the project start."))

    events = parse(ask_events(served.http, FOLLOW_UP, headers=ALICE, conversation_id=conversation))

    # Two model calls, one attempt at the answer.
    assert [call["schema"] is REWRITE_SCHEMA for call in served.client.calls] == [True, False]
    assert stages(events) == [("searching", 1), ("reading", 1), ("checking_citations", 1)]

    answer = events[-1][1]
    assert events[-1][0] == "answer"
    assert answer["retrieval_query"] == STANDALONE and answer["conversation_id"] == conversation

    messages = served.read(conversation)["messages"]
    assert [message["content"] for message in messages][-2:] == [FOLLOW_UP, "It lets the project start."]
    assert messages[-1]["id"] == answer["message_id"]


def test_someone_elses_conversation_is_not_found_before_any_stream_or_model_call(pipeline, app_sessions):  # noqa: F811
    served = Served(pipeline, app_sessions)
    conversation = served.conversation(ALICE)
    served.script(model_reply())

    response = ask_events(served.http, CHARTER_QUESTION, headers=BOB, conversation_id=conversation)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "conversation_not_found"
    assert served.client.calls == []


def test_an_answer_that_cannot_be_stored_is_not_sent(pipeline, app_sessions, charter, monkeypatch):  # noqa: F811
    served = Served(pipeline, app_sessions)
    conversation = served.conversation()
    served.script(cited(charter.chunk_id, SECRET_ANSWER))

    def fail(*arguments, **options):
        raise StorageUnavailable()

    monkeypatch.setattr(api, "append_turn", fail)

    response = ask_events(served.http, CHARTER_QUESTION, headers=ALICE, conversation_id=conversation)
    event, data = parse(response)[-1]

    assert event == "error" and data["status"] == 503
    assert data["error"]["code"] == "storage_unavailable"
    assert SECRET_ANSWER not in response.text


# --- Keeping the connection, and losing it ------------------------------------------


def test_a_comment_keeps_the_connection_open_while_the_model_works(pipeline, charter):
    client = WaitingClient(cited(charter.chunk_id))
    http = serve_with(pipeline, client)
    http.app.state.keepalive_s = 0.05

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(ask_events, http)
        assert client.started.wait(timeout=30)
        time.sleep(0.4)
        client.release.set()
        response = pending.result(timeout=30)

    assert response.text.count(": keep-alive\n\n") >= 2
    # Comments are not events.
    assert parse(response)[-1][0] == "answer"


def test_the_default_interval_is_fifteen_seconds(pipeline):
    assert serve_with(pipeline, FakeClient(model_reply())).app.state.keepalive_s == 15.0


def test_a_question_whose_listener_has_gone_is_still_answered_and_stored(pipeline, app_sessions, charter):  # noqa: F811
    """A real server and a real connection, closed after the first event."""

    uvicorn = pytest.importorskip("uvicorn")
    import httpx

    client = WaitingClient(cited(charter.chunk_id, "It authorizes the project."))
    app = create_app(
        pipeline=pipeline, client=client, config=CONFIG, storage=app_sessions, auth=authenticator()
    )
    local = TestClient(app)
    conversation = local.post("/conversations", json={}, headers=ALICE).json()["id"]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 30
        while not (server.started and server.servers) and time.monotonic() < deadline:
            time.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]

        with httpx.stream(
            "POST", f"http://127.0.0.1:{port}/ask/events",
            json={"question": CHARTER_QUESTION, "conversation_id": conversation}, headers=ALICE, timeout=30,
        ) as response:
            assert response.status_code == 200
            first = next(response.iter_lines())
            assert first == "event: stage"
            assert client.started.wait(timeout=30)
        # The connection is closed here, with the model still working.

        client.release.set()
        deadline = time.monotonic() + 30
        stored = 0
        while stored < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
            with app_sessions() as session:
                stored = session.query(MessageDB).count()
    finally:
        client.release.set()
        server.should_exit = True
        thread.join(timeout=30)

    assert stored == 2
    messages = local.get(f"/conversations/{conversation}", headers=ALICE).json()["messages"]
    assert messages[-1]["content"] == "It authorizes the project."


# --- The pieces ---------------------------------------------------------------------


def test_the_progress_client_passes_the_reply_on_untouched():
    reported = []
    inner = FakeClient(model_reply(answer="Untouched."))
    client = ProgressClient(inner, lambda stage, attempt: reported.append((stage, attempt)))

    reply = client.complete_json([{"role": "user", "content": "q"}], {"type": "object"}, CONFIG)

    assert isinstance(reply, LLMResponse) and json.loads(reply.text)["answer"] == "Untouched."
    assert reported == [("reading", 1), ("checking_citations", 1)]
    assert inner.calls[0]["messages"] == [{"role": "user", "content": "q"}]


def test_the_progress_client_reports_nothing_for_a_rewrite():
    reported = []
    client = ProgressClient(FakeClient(rewrite()), lambda stage, attempt: reported.append((stage, attempt)))

    client.complete_json([], REWRITE_SCHEMA, CONFIG)

    assert reported == []


def test_a_model_failure_leaves_checking_citations_unreported():
    reported = []
    client = ProgressClient(
        FakeClient(GenerationUnavailable("down")), lambda stage, attempt: reported.append((stage, attempt))
    )

    with pytest.raises(GenerationUnavailable):
        client.complete_json([], {"type": "object"}, CONFIG)

    assert reported == [("reading", 1)]


class FakeOllama:
    """Stands in for `ollama.Client`: a plain reply, or the same reply in pieces."""

    PIECES = ["", "{\"answer\": ", "\"streamed\"}"]

    def __init__(self):
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)

        if not kwargs.get("stream"):
            return {"message": {"content": "".join(self.PIECES)}, "prompt_eval_count": 7, "eval_count": 3}

        def parts():
            for number, piece in enumerate(self.PIECES):
                last = number == len(self.PIECES) - 1
                yield {
                    "message": {"content": piece},
                    **({"prompt_eval_count": 7, "eval_count": 3} if last else {}),
                }

        return parts()


def first_token_client() -> tuple[FirstTokenOllamaClient, FakeOllama]:
    pytest.importorskip("ollama")
    client = FirstTokenOllamaClient()
    fake = FakeOllama()
    client._client._client = fake

    return client, fake


def test_the_streamed_reply_is_the_reply_a_plain_call_returns():
    client, fake = first_token_client()
    heard = []

    plain = client.complete_json([{"role": "user", "content": "q"}], {"type": "object"}, CONFIG)
    streamed = client.complete_json(
        [{"role": "user", "content": "q"}], {"type": "object"}, CONFIG, on_first_token=lambda: heard.append(1)
    )

    assert (streamed.text, streamed.prompt_tokens, streamed.output_tokens) == (
        plain.text, plain.prompt_tokens, plain.output_tokens,
    )
    # Told once, at the first piece that has text.
    assert heard == [1]
    # The same request both times, apart from asking for a stream.
    first, second = fake.calls
    assert "stream" not in first and second.pop("stream") is True
    assert first == second


def test_a_listener_does_not_outlive_its_call():
    client, fake = first_token_client()

    client.complete_json([], {"type": "object"}, CONFIG, on_first_token=lambda: None)
    client.complete_json([], {"type": "object"}, CONFIG)

    assert [bool(call.get("stream")) for call in fake.calls] == [True, False]


def test_a_stream_that_breaks_is_the_model_being_unavailable():
    client, fake = first_token_client()

    def broken(**kwargs):
        def parts():
            yield {"message": {"content": "{"}}
            raise ConnectionError(f"lost {SECRET_HOST}")

        return parts()

    fake.chat = broken

    with pytest.raises(GenerationUnavailable):
        client.complete_json([], {"type": "object"}, CONFIG, on_first_token=lambda: None)


def test_the_four_stages_are_the_contracts():
    assert api_progress.STAGES == ("searching", "reading", "writing", "checking_citations")
