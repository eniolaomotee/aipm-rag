"""The HTTP API, end to end: real requests, real retrieval and the real
generation code on aipm_rag_test, with a scripted model in place of Gemma.

No model server is needed. How a real model behaves is not shown here.
"""

import dataclasses
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from aipm_generation import GenerationConfig, GenerationUnavailable
from aipm_rag import api
from aipm_rag.api import MAX_K, AskResponse, SourceResponse, create_app, describe_failure
from aipm_rag.assistant import (
    AssistantAnswer,
    AssistantConfigurationError,
    GenerationError,
    InvalidCitationError,
    InvalidGenerationOutputError,
    ModelUnavailableError,
    RetrievalError,
    Source,
    answer,
)
from aipm_rag.database import create_database_engine
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline
from aipm_rag.serving import ServingConfigurationError
from conftest import FakeCrossEncoder, FakeEmbeddingModel, write_pdf
from generation_fakes import FakeClient, model_reply
from scripts import serve

# The four-document corpus and its read-only serving pipeline.
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    ATTRIBUTION,
    CHARTER_QUESTION,
    CONFIG,
    TERMS,
    BrokenPipeline,
    chunk_of,
    cite,
    corpus,
    pipeline,
    read_only,
)
from test_ingestion_service import delete, ingest, shared_metadata

SECRET_HOST = "http://secret-host.internal:11434"
SECRET_USER = "secret-user"


def serve_with(pipeline, client, **options) -> TestClient:
    return TestClient(
        create_app(pipeline=pipeline, client=client, config=CONFIG, **options),
        raise_server_exceptions=False,
    )


def ask(http: TestClient, question=CHARTER_QUESTION, **fields):
    return http.post("/ask", json={"question": question, **fields})


def error_of(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]
    return body["error"]


# --- Answers ------------------------------------------------------------------


def test_a_question_is_answered_with_sources_from_the_database(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, text="It authorizes the project.")

    response = ask(serve_with(pipeline, client))

    assert response.status_code == 200
    assert response.headers["X-Request-ID"]

    body = response.json()
    assert body["answer"] == "It authorizes the project."
    assert body["insufficient_context"] is False
    assert body["evidence_level"] == "sufficient"
    assert body["limitation"] is None
    assert body["rejected_citations"] == []
    assert charter.chunk_id in body["retrieved_chunk_ids"]
    assert body["sources"] == [
        {
            "chunk_id": charter.chunk_id,
            "document_id": "pm-general/charter",
            "document_title": "Project Charter Guide",
            "page": 1,
            "chunk_index": charter.chunk_index,
            "version_number": 1,
            "source_type": "general",
            "collection": "general",
            "attribution": ATTRIBUTION,
            "usage_conditions": TERMS,
        }
    ]


NOT_STORED = {"conversation_id": None, "message_id": None, "retrieval_query": CHARTER_QUESTION}


def test_the_response_is_exactly_what_the_assistant_returns(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    direct = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=cite(charter.chunk_id))

    response = ask(serve_with(pipeline, cite(charter.chunk_id)))

    # Tuples become lists in JSON. The assistant's fields are unchanged; the
    # API adds where the answer was stored (nowhere, here) and what was
    # searched for (the question itself, for a first question).
    assert response.json() == AskResponse(**direct.to_dict(), **NOT_STORED).model_dump()
    assert set(response.json()) == {
        field.name for field in dataclasses.fields(AssistantAnswer)
    } | set(NOT_STORED)


def test_the_documented_schema_has_the_assistants_fields():
    assert set(AskResponse.model_fields) == {
        field.name for field in dataclasses.fields(AssistantAnswer)
    } | set(NOT_STORED)
    assert set(SourceResponse.model_fields) == {
        field.name for field in dataclasses.fields(Source)
    }


def test_neither_the_stored_path_nor_the_chunk_text_is_returned(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)

    raw = ask(serve_with(pipeline, cite(charter.chunk_id))).text

    assert "charter-source" not in raw
    assert charter.text not in raw


def test_k_chooses_how_many_chunks_are_retrieved(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    http = serve_with(pipeline, cite(charter.chunk_id))

    assert len(ask(http, k=1).json()["retrieved_chunk_ids"]) == 1
    assert len(ask(http, k=3).json()["retrieved_chunk_ids"]) == 3


def test_declining_is_a_normal_response_with_no_sources(pipeline):
    client = FakeClient(model_reply("none", "Tungsten boils.", [], "Nothing about metals."))

    response = ask(serve_with(pipeline, client), "What is the boiling point of tungsten?")

    assert response.status_code == 200
    body = response.json()
    assert body["insufficient_context"] is True
    assert body["evidence_level"] == "none"
    assert body["sources"] == []
    assert body["answer"] == CONFIG.abstention_message
    assert body["limitation"] == "Nothing about metals."


def test_a_partial_answer_says_what_is_not_covered(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, level="partial", reason="Budget is not covered.")

    body = ask(serve_with(pipeline, client)).json()

    assert body["insufficient_context"] is False
    assert body["evidence_level"] == "partial"
    assert body["limitation"] == "Budget is not covered."
    assert len(body["sources"]) == 1


# --- Ingestion reaches a running server ---------------------------------------


AUDIT = "A quality audit verifies that the zebra checklist was followed by the team."
AUDIT_REVISED = "A quality audit verifies that the walrus checklist was followed by the team."
AUDIT_QUESTION = "What does a quality audit verify about the checklist?"


def shown_to_the_model(client: FakeClient) -> str:
    return "\n".join(message["content"] for message in client.calls[-1]["messages"])


def ask_citing(http, client, pipeline, document_id, question=AUDIT_QUESTION):
    """Ask over HTTP with the model scripted to cite `document_id`'s chunk."""

    chunk = chunk_of(pipeline, document_id, question)
    client.script[:] = [model_reply(citations=[str(chunk.chunk_id)])]
    return ask(http, question)


def test_a_document_ingested_while_serving_is_answered_from_without_a_restart(
    SessionLocal, pipeline, tmp_path
):
    client = FakeClient(model_reply("none", "", [], "Not covered."))
    http = serve_with(pipeline, client)

    assert ask(http, AUDIT_QUESTION).json()["sources"] == []
    assert "zebra" not in shown_to_the_model(client)

    write_pdf(tmp_path / "audit.pdf", AUDIT)
    ingest(SessionLocal, tmp_path / "audit.pdf", "pm-general/audit", shared_metadata(title="Audit Guide"))

    body = ask_citing(http, client, pipeline, "pm-general/audit").json()

    assert [source["document_title"] for source in body["sources"]] == ["Audit Guide"]
    assert body["sources"][0]["version_number"] == 1
    assert "zebra" in shown_to_the_model(client)


def test_a_new_version_replaces_the_old_text_while_serving(SessionLocal, pipeline, tmp_path):
    client = FakeClient(model_reply())
    http = serve_with(pipeline, client)
    metadata = shared_metadata(title="Audit Guide")

    write_pdf(tmp_path / "audit.pdf", AUDIT)
    ingest(SessionLocal, tmp_path / "audit.pdf", "pm-general/audit", metadata)
    first = ask_citing(http, client, pipeline, "pm-general/audit").json()

    write_pdf(tmp_path / "audit.pdf", AUDIT_REVISED)
    ingest(SessionLocal, tmp_path / "audit.pdf", "pm-general/audit", metadata)
    second = ask_citing(http, client, pipeline, "pm-general/audit").json()

    assert first["sources"][0]["version_number"] == 1
    assert second["sources"][0]["version_number"] == 2
    assert first["sources"][0]["chunk_id"] not in second["retrieved_chunk_ids"]

    prompt = shown_to_the_model(client)
    assert "walrus" in prompt
    assert "zebra" not in prompt


def test_a_document_whose_approval_is_withdrawn_stops_being_served(
    SessionLocal, pipeline, tmp_path
):
    client = FakeClient(model_reply())
    http = serve_with(pipeline, client)

    write_pdf(tmp_path / "audit.pdf", AUDIT)
    ingest(SessionLocal, tmp_path / "audit.pdf", "pm-general/audit", shared_metadata(title="Audit Guide"))
    served = ask_citing(http, client, pipeline, "pm-general/audit").json()
    audit_chunk = served["sources"][0]["chunk_id"]

    # Changed directly in the database: the chunk count and highest ID stay
    # the same, so the in-memory index does not notice by itself.
    with SessionLocal.begin() as session:
        session.execute(
            text("UPDATE source_documents SET approved = false WHERE document_id = 'pm-general/audit'")
        )

    client.script[:] = [model_reply("none", "", [], "Not covered.")]
    body = ask(http, AUDIT_QUESTION, k=MAX_K).json()

    assert audit_chunk not in body["retrieved_chunk_ids"]
    assert "zebra" not in shown_to_the_model(client)


def test_an_unapproved_document_never_reaches_the_model(SessionLocal, pipeline, tmp_path):
    write_pdf(tmp_path / "draft.pdf", AUDIT)
    ingest(
        SessionLocal,
        tmp_path / "draft.pdf",
        "pm-general/audit-draft",
        shared_metadata(title="Audit draft", approved=False),
    )
    client = FakeClient(model_reply("none", "", [], "Not covered."))

    body = ask(serve_with(pipeline, client), AUDIT_QUESTION, k=MAX_K).json()

    # The four approved documents; the workbook has two sheets with text.
    assert len(body["retrieved_chunk_ids"]) == 5
    assert "zebra" not in shown_to_the_model(client)


def test_a_deleted_document_stops_being_served(SessionLocal, pipeline, tmp_path):
    client = FakeClient(model_reply())
    http = serve_with(pipeline, client)

    write_pdf(tmp_path / "audit.pdf", AUDIT)
    ingest(SessionLocal, tmp_path / "audit.pdf", "pm-general/audit", shared_metadata(title="Audit Guide"))
    audit_chunk = ask_citing(http, client, pipeline, "pm-general/audit").json()["sources"][0]["chunk_id"]

    assert delete(SessionLocal, "pm-general/audit") is True

    client.script[:] = [model_reply("none", "", [], "Not covered.")]
    body = ask(http, AUDIT_QUESTION, k=MAX_K).json()

    assert audit_chunk not in body["retrieved_chunk_ids"]
    assert "zebra" not in shown_to_the_model(client)


# --- Invalid requests ---------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"question": None},
        {"question": 7},
        {"question": ["What is a charter?"]},
        {"question": CHARTER_QUESTION, "k": 0},
        {"question": CHARTER_QUESTION, "k": MAX_K + 1},
        {"question": CHARTER_QUESTION, "k": "5"},
        {"question": CHARTER_QUESTION, "k": True},
        {"question": CHARTER_QUESTION, "k": 2.5},
        # Nothing may look like a way to choose the database or lift a filter.
        {"question": CHARTER_QUESTION, "database": "aipm_rag"},
        {"question": CHARTER_QUESTION, "approved_only": False},
    ],
)
def test_a_malformed_request_is_refused_before_anything_runs(pipeline, body):
    client = cite(1)
    searches = []
    pipeline.reranked = lambda question, k: searches.append(question) or []

    response = serve_with(pipeline, client).post("/ask", json=body)

    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_request"
    assert client.calls == []
    assert searches == []


def test_a_body_that_is_not_json_is_refused(pipeline):
    response = serve_with(pipeline, cite(1)).post(
        "/ask", content="not json", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_request"


@pytest.mark.parametrize("question", ["", "   \n", "x" * (CONFIG.max_question_chars + 1)])
def test_an_empty_or_over_long_question_is_the_askers_mistake(pipeline, question):
    client = cite(1)

    response = ask(serve_with(pipeline, client), question)

    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_question"
    assert client.calls == []


def test_unknown_paths_and_methods_use_the_same_error_shape(pipeline):
    http = serve_with(pipeline, cite(1))

    assert error_of(http.get("/nowhere"))["code"] == "not_found"
    assert error_of(http.get("/ask"))["code"] == "method_not_allowed"


# --- Failures -----------------------------------------------------------------


def test_an_unreachable_model_is_503_and_the_host_is_not_disclosed(pipeline, caplog):
    client = FakeClient(GenerationUnavailable(f"cannot reach Ollama at {SECRET_HOST}. Is it running?"))

    with caplog.at_level(logging.INFO, logger="aipm_rag.api"):
        response = ask(serve_with(pipeline, client))

    assert response.status_code == 503
    assert error_of(response)["code"] == "model_unavailable"
    assert "secret-host" not in response.text
    assert "secret-host" not in caplog.text
    assert "code=model_unavailable" in caplog.text


def test_a_database_outage_is_503_and_the_drivers_message_is_not_disclosed(caplog):
    outage = OperationalError("SELECT 1", {}, Exception(f"connection refused for user {SECRET_USER}"))
    client = cite(1)

    with caplog.at_level(logging.INFO, logger="aipm_rag.api"):
        response = ask(serve_with(BrokenPipeline(outage), client))

    assert response.status_code == 503
    assert error_of(response)["code"] == "retrieval_unavailable"
    assert SECRET_USER not in response.text
    assert SECRET_USER not in caplog.text
    assert "RetrievalError <- OperationalError" in caplog.text
    assert client.calls == []


def test_unusable_model_output_is_502_not_a_declined_answer(pipeline):
    client = FakeClient("this is not JSON")

    response = ask(serve_with(pipeline, client))

    assert response.status_code == 502
    assert error_of(response)["code"] == "invalid_model_output"
    assert len(client.calls) == 1 + CONFIG.max_retries


def test_a_citation_of_a_chunk_that_was_not_retrieved_is_never_returned(pipeline):
    # 999999 is no chunk. Generation drops it, retries, and gives up.
    response = ask(serve_with(pipeline, cite(999999)))

    assert response.status_code == 502
    assert error_of(response)["code"] == "invalid_model_output"
    assert "sources" not in response.json()


def test_an_invalid_generation_setting_is_500_not_the_askers_mistake(pipeline):
    http = TestClient(
        create_app(pipeline=pipeline, client=cite(1), config=GenerationConfig(num_ctx=10))
    )

    response = ask(http)

    assert response.status_code == 500
    assert error_of(response)["code"] == "configuration_error"


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (api.Busy(), 503, "busy"),
        (ModelUnavailableError("x"), 503, "model_unavailable"),
        (InvalidCitationError("x"), 502, "invalid_citation"),
        (InvalidGenerationOutputError("x"), 502, "invalid_model_output"),
        (GenerationError("x"), 502, "generation_failed"),
        (RetrievalError("x"), 503, "retrieval_unavailable"),
        (AssistantConfigurationError("x"), 500, "configuration_error"),
        (ValueError("Question cannot be empty."), 422, "invalid_question"),
        (RuntimeError(f"host {SECRET_HOST}"), 500, "internal_error"),
    ],
)
def test_every_failure_has_its_own_status_and_code(error, status, code):
    found_status, found_code, message = describe_failure(error)

    assert (found_status, found_code) == (status, code)
    assert "secret-host" not in message
    # Only an invalid question's own text is passed on.
    assert (message == str(error)) == (code == "invalid_question")


def test_an_unexpected_error_is_500_and_discloses_nothing():
    response = ask(serve_with(BrokenPipeline(None), cite(1)))  # raising None is a TypeError

    # Retrieval wraps whatever goes wrong inside it.
    assert response.status_code == 503

    class Exploding:
        approved_only = True

        @property
        def SessionLocal(self):
            raise RuntimeError(f"host {SECRET_HOST}")

        def retrieve(self, question, k):
            return []

    response = serve_with(Exploding(), cite(1)).get("/ready")

    assert response.status_code == 500
    assert error_of(response)["code"] == "internal_error"
    assert "secret-host" not in response.text


# --- Load ---------------------------------------------------------------------


class WaitingClient(FakeClient):
    """A model that does not reply until it is told to."""

    def __init__(self, *script):
        super().__init__(*script)
        self.started = threading.Event()
        self.release = threading.Event()

    def complete_json(self, messages, schema, config):
        self.started.set()
        assert self.release.wait(timeout=30)
        return super().complete_json(messages, schema, config)


def test_a_question_beyond_the_limit_is_refused_at_once_and_the_slot_is_given_back(
    pipeline, monkeypatch
):
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    # No queue: the behaviour before there was one. The queue is in test_queue.
    monkeypatch.setenv("AIPM_API_MAX_QUEUE", "0")
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = WaitingClient(model_reply(citations=[str(charter.chunk_id)]))
    http = serve_with(pipeline, client)

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(ask, http)
        assert client.started.wait(timeout=30)

        refused = ask(http)

        client.release.set()
        assert first.result(timeout=30).status_code == 200

    assert refused.status_code == 503
    assert error_of(refused)["code"] == "busy"
    assert refused.headers["Retry-After"] == str(api.BUSY_RETRY_AFTER_S)
    assert len(client.calls) == 1

    assert ask(http).status_code == 200


def test_a_failed_question_gives_its_slot_back(pipeline, monkeypatch):
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", "1")
    http = serve_with(pipeline, FakeClient(GenerationUnavailable("down")))

    assert [ask(http).status_code for _ in range(3)] == [503, 503, 503]
    assert error_of(ask(http))["code"] == "model_unavailable"


def test_searches_take_turns(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    inside, overlaps = [], []
    search = pipeline.reranked

    def watched(question, k):
        inside.append(1)
        overlaps.append(len(inside))
        threading.Event().wait(0.05)
        inside.pop()
        return search(question, k)

    pipeline.reranked = watched
    http = serve_with(pipeline, cite(charter.chunk_id))

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = [future.result(timeout=30).status_code for future in [pool.submit(ask, http) for _ in range(2)]]

    assert statuses == [200, 200]
    assert overlaps == [1, 1]


@pytest.mark.parametrize("value", ["0", "-1", "many", "1.5"])
def test_an_invalid_concurrency_limit_stops_startup(pipeline, monkeypatch, value):
    monkeypatch.setenv("AIPM_API_MAX_CONCURRENT", value)

    with pytest.raises(AssistantConfigurationError, match="AIPM_API_MAX_CONCURRENT"):
        create_app(pipeline=pipeline, client=cite(1), config=CONFIG)


# --- Health and readiness -----------------------------------------------------


def test_health_touches_neither_the_database_nor_the_model():
    http = serve_with(BrokenPipeline(RuntimeError("no database")), None, model_probe=lambda config: "down")

    response = http.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_reports_the_searchable_corpus_and_the_model(pipeline):
    asked = []

    response = serve_with(pipeline, None, model_probe=lambda config: asked.append(config.model)).get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": {"ok": True}, "model": {"ok": True}},
        # Four documents; the workbook has two sheets with text.
        "corpus": {"documents": 4, "chunks": 5},
        "model": CONFIG.model,
    }
    assert asked == [CONFIG.model]


def test_ready_counts_only_the_latest_version_of_approved_documents(SessionLocal, pipeline, tmp_path):
    http = serve_with(pipeline, cite(1))
    metadata = shared_metadata(title="Audit Guide")

    for content in (AUDIT, AUDIT_REVISED):
        write_pdf(tmp_path / "audit.pdf", content)
        ingest(SessionLocal, tmp_path / "audit.pdf", "pm-general/audit", metadata)

    write_pdf(tmp_path / "draft.pdf", AUDIT)
    ingest(SessionLocal, tmp_path / "draft.pdf", "draft", shared_metadata(approved=False))

    assert http.get("/ready").json()["corpus"] == {"documents": 5, "chunks": 6}


def test_ready_is_503_when_the_model_cannot_be_used(pipeline):
    response = serve_with(pipeline, None, model_probe=lambda config: "the model is not installed").get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == {"ok": True}
    assert body["checks"]["model"] == {"ok": False, "reason": "the model is not installed"}


def test_ready_is_503_when_the_database_cannot_be_read(pipeline, monkeypatch):
    def outage(SessionLocal):
        raise OperationalError("SELECT 1", {}, Exception(f"refused for user {SECRET_USER}"))

    monkeypatch.setattr(api, "searchable_corpus", outage)

    response = serve_with(pipeline, None, model_probe=lambda config: None).get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["database"] == {"ok": False, "reason": "the database cannot be read"}
    assert body["corpus"] is None
    assert SECRET_USER not in response.text


def test_ready_is_503_when_nothing_is_searchable(SessionLocal, pipeline):
    with SessionLocal.begin() as session:
        session.execute(text("UPDATE source_documents SET approved = false"))

    response = serve_with(pipeline, cite(1)).get("/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["database"]["reason"] == "no approved document is searchable"


def test_a_scripted_model_is_reported_as_not_checked(pipeline):
    body = serve_with(pipeline, cite(1)).get("/ready").json()

    assert body["checks"]["model"] == {"ok": True, "checked": False}


def test_the_ollama_probe_reports_an_unreachable_server_without_naming_it():
    pytest.importorskip("ollama")
    # Port 9 (discard) is not an Ollama server.
    config = GenerationConfig(host="http://127.0.0.1:9")

    reason = api.ollama_model_problem(config)

    assert reason == "the model server cannot be reached"


def probe_against(monkeypatch, outcome):
    """Run the real probe against an Ollama client that does `outcome`."""

    ollama = pytest.importorskip("ollama")
    requests = []

    class Client:
        def __init__(self, host=None, timeout=None):
            requests.append({"host": host, "timeout": timeout})

        def generate(self, **arguments):
            requests.append(arguments)

            if isinstance(outcome, Exception):
                raise outcome

            return outcome

        def __getattr__(self, name):
            raise AssertionError(f"the probe must only load the model, not call {name}()")

    monkeypatch.setattr(ollama, "Client", Client)
    config = GenerationConfig(model="some-model:1", host=SECRET_HOST, num_ctx=4096, request_timeout_s=42.0)

    return api.ollama_model_problem(config), requests


def test_the_ollama_probe_loads_the_model_as_a_question_would(monkeypatch):
    reason, requests = probe_against(monkeypatch, {"done_reason": "load"})

    assert reason is None
    assert requests == [
        {"host": SECRET_HOST, "timeout": 42.0},
        # No prompt, so nothing is generated; the context window questions use.
        {"model": "some-model:1", "prompt": "", "options": {"num_ctx": 4096}},
    ]


def test_an_installed_model_that_cannot_be_loaded_is_not_ready(monkeypatch, caplog):
    ollama = pytest.importorskip("ollama")
    too_big = ollama.ResponseError("model requires 8.8 GiB but only 4.8 GiB are available", 500)

    with caplog.at_level(logging.WARNING, logger="aipm_rag.api"):
        reason, _ = probe_against(monkeypatch, too_big)

    assert reason == "the model server could not load the model"
    # Ollama's explanation is for the operator.
    assert "requires 8.8 GiB" in caplog.text
    assert "secret-host" not in caplog.text


def test_the_ollama_probe_tells_the_other_failures_apart(monkeypatch):
    ollama = pytest.importorskip("ollama")
    import httpx

    def reason_for(outcome):
        return probe_against(monkeypatch, outcome)[0]

    assert reason_for(ollama.ResponseError("model 'some-model:1' not found", 404)) == "the model is not installed"
    assert reason_for(httpx.ReadTimeout("timed out")) == "the model did not load in time"
    assert reason_for(httpx.ConnectError(f"refused by {SECRET_HOST}")) == "the model server cannot be reached"
    assert reason_for(ConnectionError(f"refused by {SECRET_HOST}")) == "the model server cannot be reached"


def test_ready_is_503_when_the_real_probe_cannot_load_the_model(pipeline, monkeypatch):
    ollama = pytest.importorskip("ollama")

    class Client:
        def __init__(self, host=None, timeout=None):
            pass

        def generate(self, **arguments):
            raise ollama.ResponseError("model requires 8.8 GiB but only 4.8 GiB are available", 500)

    monkeypatch.setattr(ollama, "Client", Client)

    # No client and no probe given: the default probe is used.
    response = TestClient(create_app(pipeline=pipeline, config=CONFIG)).get("/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["model"] == {
        "ok": False,
        "reason": "the model server could not load the model",
    }
    assert "GiB" not in response.text


# --- Startup ------------------------------------------------------------------


def test_the_server_refuses_a_pipeline_that_is_not_restricted_to_approved_documents(
    SessionLocal, corpus
):
    unfiltered = build_retrieval_pipeline(
        SessionLocal, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )

    with pytest.raises(AssistantConfigurationError, match="approved"):
        create_app(pipeline=unfiltered, client=cite(1), config=CONFIG)


def test_without_a_pipeline_the_serving_pipeline_is_built_once_at_startup(pipeline, monkeypatch):
    built = []
    opened = []
    monkeypatch.setattr(api, "build_pm_assistant", lambda: built.append(1) or pipeline)
    monkeypatch.setattr(
        api,
        "open_app_engine",
        lambda: opened.append(1) or create_database_engine(database_name="aipm_rag_app_test"),
    )
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    app = create_app(client=cite(charter.chunk_id), config=CONFIG)

    assert built == [] and opened == []  # nothing is loaded until the server starts

    with TestClient(app) as http:
        assert ask(http).status_code == 200
        assert ask(http).status_code == 200
        # The application database is opened alongside, and it is not the corpus.
        assert app.state.storage.kw["bind"].url.database == "aipm_rag_app_test"

    assert built == [1] and opened == [1]


def test_startup_fails_when_serving_is_misconfigured(monkeypatch):
    def refuse():
        raise ServingConfigurationError("AIPM_ENV is 'production', which requires a dedicated serving role")

    monkeypatch.setattr(api, "build_pm_assistant", refuse)

    with pytest.raises(ServingConfigurationError, match="dedicated serving role"):
        with TestClient(create_app(client=cite(1), config=CONFIG)):
            pass


def test_a_generation_setting_that_cannot_be_parsed_stops_startup(pipeline, monkeypatch):
    monkeypatch.setenv("AIPM_GEN_NUM_CTX", "lots")

    with pytest.raises(AssistantConfigurationError, match="AIPM_GEN_NUM_CTX"):
        create_app(pipeline=pipeline, client=cite(1))


def test_the_api_has_no_route_that_changes_the_documents(pipeline):
    app = create_app(pipeline=pipeline, client=cite(1), config=CONFIG)

    routes = {
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", ())
        if method not in ("HEAD", "OPTIONS")
    }

    # No route ingests, approves or deletes a document. Adding a route must
    # be deliberate, and one that writes may only write to the application
    # database (see test_app_database and test_conversations).
    assert routes == {
        ("POST", "/ask"),
        # The same question, answered as a stream of progress events.
        ("POST", "/ask/events"),
        ("GET", "/health"),
        ("GET", "/ready"),
        # Who the caller is. Stores the user in the application database,
        # never anything in the knowledge database.
        ("GET", "/me"),
        # The caller's own conversations, in the application database.
        ("POST", "/conversations"),
        ("GET", "/conversations"),
        ("GET", "/conversations/{conversation_id}"),
        ("DELETE", "/conversations/{conversation_id}"),
        # Guided workflows: the list is fixed text, and leaving one marks a
        # stored answer in the application database. Without AIPM_WORKFLOWS
        # the list is empty.
        ("GET", "/workflows"),
        ("POST", "/schedules"),
        # A draft task list from a description: asks the model, stores nothing.
        ("POST", "/schedules/draft"),
        # A schedule's input kept in the caller's account. In the application database.
        ("POST", "/saved-schedules"),
        ("GET", "/saved-schedules"),
        ("GET", "/saved-schedules/{schedule_id}"),
        ("PUT", "/saved-schedules/{schedule_id}"),
        ("DELETE", "/saved-schedules/{schedule_id}"),
        ("DELETE", "/conversations/{conversation_id}/workflow"),
        # The caller's rating of one of their own answers, and, for an admin,
        # every rating. In the application database.
        ("PUT", "/messages/{message_id}/feedback"),
        ("DELETE", "/messages/{message_id}/feedback"),
        ("GET", "/admin/feedback"),
        ("GET", "/admin/metrics"),
        # Who is invited, in the application database. Sign-in is disabled
        # in these tests, so the three /auth routes do not exist here.
        ("POST", "/admin/invites"),
        ("GET", "/admin/invites"),
        ("DELETE", "/admin/invites/{invite_id}"),
        # The approved documents, read through the read-only connection.
        ("GET", "/documents"),
        # The caller's connectors and the writes proposed to them, in the
        # application database. A write to an outside service runs only on
        # confirm; none touches the knowledge database. Without
        # AIPM_CONNECTORS they list nothing and find nothing.
        ("GET", "/connectors"),
        ("PUT", "/connectors/{name}/credentials"),
        ("DELETE", "/connectors/{name}/credentials"),
        # Connecting on a service's own sign-in page: the application database only.
        ("POST", "/connectors/{name}/oauth/start"),
        ("POST", "/connectors/{name}/oauth/callback"),
        ("GET", "/connectors/{name}/sites"),
        ("PUT", "/connectors/{name}/site"),
        ("GET", "/actions/{action_id}"),
        ("POST", "/actions/{action_id}/confirm"),
        ("POST", "/actions/{action_id}/cancel"),
        # Served here because sign-in is disabled in these tests.
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
    }


def test_answering_writes_nothing(SessionLocal, pipeline):
    def rows():
        with SessionLocal() as session:
            return session.execute(
                text(
                    "SELECT (SELECT count(*) FROM source_documents), "
                    "(SELECT count(*) FROM document_versions), (SELECT count(*) FROM chunks), "
                    "(SELECT count(*) FROM chunk_embeddings), (SELECT count(*) FROM embedding_models)"
                )
            ).one()

    before = rows()
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    http = serve_with(pipeline, cite(charter.chunk_id), model_probe=lambda config: None)

    assert ask(http).status_code == 200
    assert http.get("/ready").status_code == 200
    assert rows() == before


# --- Browsers -----------------------------------------------------------------


def test_no_origin_is_allowed_unless_configured(pipeline):
    response = serve_with(pipeline, cite(1)).get("/health", headers={"Origin": "http://localhost:5173"})

    assert "access-control-allow-origin" not in response.headers


def test_a_configured_origin_is_allowed_and_others_are_not(pipeline, monkeypatch):
    monkeypatch.setenv("AIPM_API_CORS_ORIGINS", "http://localhost:5173, https://pm.example")
    http = serve_with(pipeline, cite(1))

    allowed = http.get("/health", headers={"Origin": "http://localhost:5173"})
    other = http.get("/health", headers={"Origin": "https://elsewhere.example"})

    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "X-Request-ID" in allowed.headers["access-control-expose-headers"]
    assert "access-control-allow-origin" not in other.headers


# --- The command ----------------------------------------------------------------


@pytest.fixture(autouse=True)
def serve_stores_in_the_test_database(monkeypatch):
    """`scripts.serve` opens the application database before anything else.
    Here that is the test one, never whatever this machine is set up with."""

    monkeypatch.setattr(
        serve, "open_app_engine", lambda: create_database_engine(database_name="aipm_rag_app_test")
    )


def test_the_serve_command_reports_a_configuration_error_and_does_not_listen(monkeypatch, capsys):
    # Only the `api` extra installs it.
    uvicorn = pytest.importorskip("uvicorn")

    def refuse():
        raise ServingConfigurationError("SERVING_DB_USER is set but SERVING_DB_PASSWORD is not.")

    listened = []
    monkeypatch.setattr(serve, "build_pm_assistant", refuse)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: listened.append(kwargs))

    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "Configuration error: SERVING_DB_USER is set" in capsys.readouterr().err
    assert listened == []


def test_the_serve_command_listens_on_this_machine_only_by_default(pipeline, monkeypatch):
    # Only the `api` extra installs it.
    uvicorn = pytest.importorskip("uvicorn")

    listened = []
    monkeypatch.setattr(serve, "build_pm_assistant", lambda: pipeline)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: listened.append((app, kwargs)))

    assert serve.main([]) == serve.EXIT_OK

    (app, options), = listened
    assert options["host"] == "127.0.0.1"
    assert options["port"] == 8000
    assert app.state.pipeline is pipeline


@pytest.mark.parametrize(
    ("host", "warned"),
    [("127.0.0.1", False), ("localhost", False), ("0.0.0.0", True), ("192.168.1.20", True)],
)
def test_the_serve_command_warns_when_it_listens_beyond_this_machine(
    pipeline, monkeypatch, caplog, host, warned
):
    # Only the `api` extra installs it.
    uvicorn = pytest.importorskip("uvicorn")

    monkeypatch.setattr(serve, "build_pm_assistant", lambda: pipeline)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: None)
    # Listening elsewhere is only possible with sign-in configured.
    monkeypatch.setenv("AIPM_AUTH_MODE", "invite")
    monkeypatch.setenv("AIPM_AUTH_ADMIN_EMAILS", "teacher@school.example")
    monkeypatch.setenv("AIPM_AUTH_LINK_BASE_URL", "https://assistant.school.example/sign-in/verify")
    monkeypatch.setenv("AIPM_EMAIL_MODE", "log")

    with caplog.at_level(logging.WARNING, logger="scripts.serve"):
        assert serve.main(["--host", host]) == serve.EXIT_OK

    assert ("no rate limit" in caplog.text) is warned


def test_the_default_model_can_be_overridden_from_the_environment(monkeypatch):
    monkeypatch.delenv("AIPM_GEN_MODEL", raising=False)
    assert GenerationConfig.from_env().model == "gemma4:e2b-it-qat"

    monkeypatch.setenv("AIPM_GEN_MODEL", "another-model:1")
    assert GenerationConfig.from_env().model == "another-model:1"
