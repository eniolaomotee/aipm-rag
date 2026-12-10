"""Opt-in smoke test of the HTTP API against a real model. Skipped unless
asked for.

    AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_api.py -v -s

It needs what tests/test_live_gemma.py needs: Ollama running with the model
from AIPM_GEN_MODEL (default gemma4:e2b-it-qat) installed, the `llm` extra,
and the PM knowledge corpus in aipm_rag_knowledge, which is only read.

This checks that the API, retrieval and a real model connect, and that
`/ready` and `/ask` agree. It is not an evaluation of the answers.
"""

import os

import pytest
from fastapi.testclient import TestClient

from aipm_rag.api import create_app
from aipm_rag.assistant import build_pm_assistant
from aipm_rag.auth import Authenticator, AuthSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AIPM_LIVE_GEMMA") != "1",
    reason="live model test; set AIPM_LIVE_GEMMA=1 to run it",
)

# This test is about the model and the corpus. Sign-in has its own tests,
# which need no model; here every request is the local developer.
NO_SIGN_IN = Authenticator(AuthSettings(mode="disabled"))

ANSWERABLE = "What stages does the white paper on productive meetings break meeting management into?"
# Nothing in a project-management corpus bears on this.
OUT_OF_CORPUS = "What is the boiling point of tungsten in degrees Celsius?"


@pytest.fixture(scope="module")
def http():
    pytest.importorskip("ollama")
    # No client, no probe, no settings: what scripts.serve runs, without
    # sign-in and without the application database.
    return TestClient(create_app(pipeline=build_pm_assistant(), auth=NO_SIGN_IN))


def test_ready_means_the_model_is_loaded_and_a_question_is_then_answered(http):
    ready = http.get("/ready")
    print(f"\n/ready: {ready.status_code} {ready.json()}")

    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": {"ok": True}, "model": {"ok": True}}
    assert body["corpus"]["documents"] >= 1 and body["corpus"]["chunks"] >= 1

    response = http.post("/ask", json={"question": ANSWERABLE})
    print(f"/ask: {response.status_code} {response.json()}")

    # Ready was reported, so the model must not be the reason for a failure.
    assert response.status_code == 200
    answer = response.json()
    assert answer["insufficient_context"] is False
    assert answer["answer"].strip()
    assert len(answer["retrieved_chunk_ids"]) == 5
    assert len(answer["sources"]) >= 1

    for source in answer["sources"]:
        assert source["chunk_id"] in answer["retrieved_chunk_ids"]
        assert source["document_title"] and source["document_id"]
        assert "text" not in source and "source" not in source


def test_a_question_outside_the_corpus_is_declined_with_status_200(http):
    response = http.post("/ask", json={"question": OUT_OF_CORPUS})
    print(f"\n/ask: {response.status_code} {response.json()}")

    assert response.status_code == 200
    body = response.json()
    assert body["insufficient_context"] is True
    assert body["evidence_level"] == "none"
    assert body["sources"] == []


def test_a_model_that_is_not_installed_is_not_ready_and_cannot_answer(monkeypatch):
    monkeypatch.setenv("AIPM_GEN_MODEL", "aipm-no-such-model:0")
    http = TestClient(create_app(pipeline=build_pm_assistant(), auth=NO_SIGN_IN))

    ready = http.get("/ready")
    asked = http.post("/ask", json={"question": ANSWERABLE})

    assert ready.status_code == 503
    assert ready.json()["checks"]["model"] == {"ok": False, "reason": "the model is not installed"}
    assert asked.status_code == 503
    assert asked.json()["error"]["code"] == "model_unavailable"


def test_progress_events_report_every_stage_and_send_the_answer_once(http):
    import json

    response = http.post("/ask/events", json={"question": ANSWERABLE})
    print(f"\n/ask/events: {response.status_code}\n{response.text}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    blocks = [block.split("\n") for block in response.text.split("\n\n") if block and not block.startswith(":")]
    events = [(lines[0][len("event: "):], json.loads(lines[1][len("data: "):])) for lines in blocks]
    stages = [data["stage"] for event, data in events if event == "stage"]

    # A real model: the first token is seen, so `writing` is reported.
    assert stages[:4] == ["searching", "reading", "writing", "checking_citations"]
    assert events[-1][0] == "answer"
    answer = events[-1][1]
    assert answer["insufficient_context"] is False and answer["sources"]
    # Nothing the model wrote was sent before the answer.
    assert response.text.count(json.dumps(answer["answer"], ensure_ascii=False)) == 1
