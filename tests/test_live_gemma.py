"""Opt-in smoke test against a real model. Skipped unless asked for.

    AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_gemma.py -v -s

It needs, already in place:
- Ollama running, with the model from AIPM_GEN_MODEL (default gemma4:e2b-it-qat)
  installed. Nothing is downloaded or started here.
- The `llm` extra: uv sync --extra llm
- The PM knowledge corpus in aipm_rag_knowledge. It is only read.

This checks that the parts connect and that the response is well formed. Two
questions cannot show that answers are correct, that citations support them,
or that the model declines reliably.
"""

import os

import pytest

from aipm_generation import GenerationConfig
from aipm_rag.assistant import AssistantAnswer, answer, build_pm_assistant

pytestmark = pytest.mark.skipif(
    os.environ.get("AIPM_LIVE_GEMMA") != "1",
    reason="live model test; set AIPM_LIVE_GEMMA=1 to run it",
)

ANSWERABLE = "What stages does the white paper on productive meetings break meeting management into?"
# Nothing in a project-management corpus bears on this.
OUT_OF_CORPUS = "What is the boiling point of tungsten in degrees Celsius?"


@pytest.fixture(scope="module")
def pipeline():
    pytest.importorskip("ollama")
    return build_pm_assistant()


def check_structure(result: AssistantAnswer) -> None:
    assert isinstance(result, AssistantAnswer)
    assert isinstance(result.answer, str) and result.answer.strip()
    assert result.evidence_level in ("sufficient", "partial", "none")
    assert result.insufficient_context == (result.evidence_level == "none")
    assert len(result.retrieved_chunk_ids) == 5

    for source in result.sources:
        # Every citation resolved to a chunk that was retrieved.
        assert source.chunk_id in result.retrieved_chunk_ids
        assert source.document_title and source.document_id


def show(question: str, result: AssistantAnswer) -> None:
    print(f"\nQ: {question}\nevidence: {result.evidence_level}\nA: {result.answer}")
    for source in result.sources:
        print(f"  - {source.document_title} (page/sheet {source.page}, chunk {source.chunk_index})")
    if result.limitation:
        print(f"limitation: {result.limitation}")
    if result.rejected_citations:
        print(f"rejected citations: {result.rejected_citations}")


def test_an_answerable_question_is_answered_with_resolved_citations(pipeline):
    result = answer(ANSWERABLE, pipeline, config=GenerationConfig.from_env())
    show(ANSWERABLE, result)

    check_structure(result)
    assert result.insufficient_context is False
    assert len(result.sources) >= 1
    assert "pm-general/got-to-have-meeting" in {source.document_id for source in result.sources}


def test_a_question_outside_the_corpus_is_declined(pipeline):
    config = GenerationConfig.from_env()
    result = answer(OUT_OF_CORPUS, pipeline, config=config)
    show(OUT_OF_CORPUS, result)

    check_structure(result)
    assert result.insufficient_context is True
    assert result.sources == ()
    assert result.answer == config.abstention_message
