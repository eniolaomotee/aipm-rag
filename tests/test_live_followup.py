"""Opt-in: a follow-up question against the real model and the knowledge
corpus. Skipped unless asked for.

    AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_followup.py -v -s

Needs what tests/test_live_gemma.py needs, and the empty application test
database (`createdb aipm_rag_app_test`). Conversations are stored there and
removed afterwards; the knowledge corpus is only read.

Passing shows that the rewrite and the answer connect with a real model.
Three questions are not an evaluation; see docs/generation-evaluation.md.
"""

import os
import time

import pytest
from fastapi.testclient import TestClient

from aipm_rag.api import create_app
from aipm_rag.assistant import build_pm_assistant
from aipm_rag.auth import Authenticator, AuthSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AIPM_LIVE_GEMMA") != "1",
    reason="live model test; set AIPM_LIVE_GEMMA=1 to run it",
)

FIRST = "What stages does the white paper on productive meetings break meeting management into?"
FOLLOW_UP = "Explain that more simply."
CHANGE_OF_SUBJECT = "What is the boiling point of tungsten in degrees Celsius?"


@pytest.fixture
def http(app_sessions):
    pytest.importorskip("ollama")
    app = create_app(
        pipeline=build_pm_assistant(),
        storage=app_sessions,
        auth=Authenticator(AuthSettings(mode="disabled")),
    )

    return TestClient(app)


def ask(http, question, conversation):
    started = time.monotonic()
    response = http.post("/ask", json={"question": question, "conversation_id": conversation})
    body = response.json()
    print(f"\nQ: {question}\n   {response.status_code} in {time.monotonic() - started:.1f}s")

    if response.status_code == 200:
        print(f"   searched for: {body['retrieval_query']}")
        print(f"   evidence: {body['evidence_level']}  sources: {[s['chunk_id'] for s in body['sources']]}")
        print(f"   A: {body['answer']}")

    assert response.status_code == 200, body

    return body


def test_a_follow_up_is_rewritten_and_answered_from_retrieved_chunks(http):
    conversation = http.post("/conversations", json={}).json()["id"]

    first = ask(http, FIRST, conversation)
    assert first["insufficient_context"] is False
    assert first["retrieval_query"] == FIRST

    follow_up = ask(http, FOLLOW_UP, conversation)

    # It was turned into a question of its own, about the same subject.
    assert follow_up["retrieval_query"] != FOLLOW_UP
    assert "meeting" in follow_up["retrieval_query"].lower()
    # And answered from chunks retrieved for that question, with citations
    # that resolve, or declined; never from the conversation alone.
    assert len(follow_up["retrieved_chunk_ids"]) == 5

    if not follow_up["insufficient_context"]:
        assert follow_up["sources"]

        for source in follow_up["sources"]:
            assert source["chunk_id"] in follow_up["retrieved_chunk_ids"]

    other = ask(http, CHANGE_OF_SUBJECT, conversation)

    # A new subject is not dragged back to the old one, and the documents
    # still do not cover it.
    assert "tungsten" in other["retrieval_query"].lower()
    assert other["insufficient_context"] is True and other["sources"] == []

    stored = http.get(f"/conversations/{conversation}").json()
    assert stored["message_count"] == 6
    assert [m["content"] for m in stored["messages"][0::2]] == [FIRST, FOLLOW_UP, CHANGE_OF_SUBJECT]
