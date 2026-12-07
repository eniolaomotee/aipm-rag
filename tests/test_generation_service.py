import json

from aipm_generation import (DEFAULT_ABSTENTION_MESSAGE, GenerationConfig, answer_question, answer_with_retriever,
                             generate_answer)
from aipm_generation.service import UNKNOWN_TITLE
from generation_fakes import FakeClient, chunks, model_reply  # noqa: F401

CFG = GenerationConfig()


def test_exact_contract_keys(chunks):
    client = FakeClient(model_reply(citations=("1",)))
    out = answer_question("What is a charter?", chunks, CFG, client)
    assert set(out) == {"answer", "sources", "insufficient_context"}
    assert out["insufficient_context"] is False
    assert out["sources"] == [{"document_title": "Doc A", "chunk_id": 1}]
    json.dumps(out)


def test_titles_come_from_metadata_and_fall_back():
    chunks = [{"chunk_id": 1, "text": "x y z"}, {"chunk_id": 2, "text": "a b c", "document_title": "Plan"}]
    out = answer_question("q", chunks, CFG, FakeClient(model_reply(citations=("1", "2"))))
    assert out["sources"] == [{"document_title": UNKNOWN_TITLE, "chunk_id": 1}, {"document_title": "Plan", "chunk_id": 2}]


def test_fabricated_and_duplicate_ids_never_reach_sources(chunks):
    out = answer_question("q", chunks, CFG, FakeClient(model_reply(citations=("1", "1", "99"))))
    assert [s["chunk_id"] for s in out["sources"]] == [1]


def test_partial_appends_limitation(chunks):
    reply = model_reply(level="partial", reason="Costs are not covered.")
    out = answer_question("q", chunks, CFG, FakeClient(reply))
    assert out["insufficient_context"] is False
    assert out["answer"].endswith("Limitation: Costs are not covered.")


def test_abstention(chunks):
    reply = model_reply(level="none", answer="From my own knowledge...", citations=(), reason="Not covered.")
    out = answer_question("q", chunks, CFG, FakeClient(reply))
    assert out["insufficient_context"] is True
    assert out["sources"] == []
    assert out["answer"] == CFG.abstention_message


def test_empty_context_abstains_without_calling_model():
    client = FakeClient(model_reply())
    out = answer_question("q", [], CFG, client)
    assert out["insufficient_context"] is True and client.calls == []


def test_detailed_adds_details(chunks):
    out = answer_question("q", chunks, CFG, FakeClient(model_reply()), detailed=True)
    assert out["details"]["evidence_level"] == "sufficient"


class ListRetriever:
    """Returns the same ranked chunks for every question."""

    CHUNKS = [
        {"chunk_id": 42, "document_title": "Risk Management Plan", "text": "The process has five steps."},
        {"chunk_id": 51, "document_title": "Project Charter Guide", "text": "A charter authorizes the project."},
    ]

    def retrieve(self, question: str, k: int = 5) -> list:
        return self.CHUNKS[:k]


def test_answer_with_retriever_object_and_callable():
    retriever = ListRetriever()
    reply = model_reply(citations=("42",))
    for r in (retriever, retriever.retrieve):
        out = answer_with_retriever("What is the risk management process?", r, 3, CFG, FakeClient(reply))
        assert out["sources"] == [{"document_title": "Risk Management Plan", "chunk_id": 42}]


# ---------------- configuration (from the package's test_evaluation.py) ----------------
def test_abstention_message_is_what_the_user_sees_when_nothing_is_found():
    result = generate_answer("What is a charter?", [], GenerationConfig(), FakeClient({}))
    assert result["answer"] == DEFAULT_ABSTENTION_MESSAGE


def test_configuration_can_be_overridden_from_environment(monkeypatch):
    monkeypatch.setenv("AIPM_GEN_MODEL", "gemma4:12b")
    monkeypatch.setenv("AIPM_GEN_TEMPERATURE", "1.0")
    monkeypatch.setenv("AIPM_GEN_NUM_CTX", "4096")
    monkeypatch.setenv("AIPM_GEN_THINK", "true")
    monkeypatch.setenv("AIPM_GEN_SEED", "3")
    config = GenerationConfig.from_env(max_retries=0)
    assert (config.model, config.temperature, config.num_ctx, config.think, config.seed, config.max_retries) == \
        ("gemma4:12b", 1.0, 4096, True, 3, 0)
