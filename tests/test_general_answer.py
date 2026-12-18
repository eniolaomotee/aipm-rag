"""A labelled answer from the model's general knowledge, when the documents
do not cover a question (`AIPM_GENERAL_ANSWERS`)."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from aipm_generation import GenerationUnavailable
from aipm_rag import answer_cache, general_answer
from aipm_rag.api import create_app
from aipm_rag.assistant import AssistantConfigurationError, answer
from aipm_rag.general_answer import BASIS_DOCUMENTS, BASIS_GENERAL, BASIS_NONE, NOTICE
from generation_fakes import FakeClient, model_reply
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    chunk_of,
    corpus,
    pipeline,
    read_only,
)

UNCOVERED = "What is the critical path method?"
NO_EVIDENCE = model_reply("none", "", citations=(), reason="Nothing here covers this.")
OWN = "The critical path is the longest chain of dependent tasks; it sets the shortest possible duration."


def general_reply(answer=OWN, in_scope=True) -> dict:
    return {"in_scope": in_scope, "answer": answer}


def ask(pipeline, *script, question=UNCOVERED, **options):  # noqa: F811
    client = FakeClient(*script)

    return answer(question, pipeline, config=CONFIG, client=client, **options), client


# --- the setting ----------------------------------------------------------------------------


def test_general_answers_are_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("AIPM_GENERAL_ANSWERS", raising=False)
    assert general_answer.enabled() is False

    for value, expected in (("on", True), ("ON", True), ("yes", True), ("off", False), ("0", False)):
        monkeypatch.setenv("AIPM_GENERAL_ANSWERS", value)
        assert general_answer.enabled() is expected


def test_a_setting_that_is_neither_on_nor_off_stops_the_server(pipeline, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_GENERAL_ANSWERS", "sometimes")

    with pytest.raises(AssistantConfigurationError, match="AIPM_GENERAL_ANSWERS"):
        create_app(pipeline=pipeline, client=FakeClient(NO_EVIDENCE), config=CONFIG)


# --- the answer -----------------------------------------------------------------------------


def test_switched_off_an_uncovered_question_gets_the_fixed_sentence_and_one_model_call(pipeline):  # noqa: F811
    result, client = ask(pipeline, NO_EVIDENCE, general=False)

    assert result.basis == BASIS_NONE and result.insufficient_context
    assert result.answer == CONFIG.abstention_message
    assert len(client.calls) == 1


def test_switched_on_an_uncovered_question_is_answered_from_general_knowledge_and_says_so(pipeline):  # noqa: F811
    result, client = ask(pipeline, NO_EVIDENCE, general_reply(), general=True)

    assert result.answer == OWN
    assert result.basis == BASIS_GENERAL
    assert result.limitation == NOTICE          # written here, not by the model
    assert result.sources == ()                 # nothing is cited for it
    assert result.insufficient_context is True and result.evidence_level == "none"
    assert result.retrieved_chunk_ids           # the documents were searched first


def test_the_general_question_is_asked_without_any_passage(pipeline):  # noqa: F811
    _result, client = ask(pipeline, NO_EVIDENCE, general_reply(), general=True)

    grounded, own = client.calls
    assert "<chunk" in grounded["messages"][-1]["content"]
    assert [message["role"] for message in own["messages"]] == ["system", "user"]
    assert own["messages"][-1]["content"] == UNCOVERED
    assert "<chunk" not in json.dumps(own["messages"])
    assert own["schema"] == general_answer.GENERAL_SCHEMA


def test_a_question_the_documents_answer_is_not_touched(pipeline):  # noqa: F811
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    grounded = model_reply("sufficient", "It authorizes the project.", [str(charter.chunk_id)])
    result, client = ask(pipeline, grounded, question=CHARTER_QUESTION, general=True)

    assert result.basis == BASIS_DOCUMENTS and not result.insufficient_context
    assert [source.chunk_id for source in result.sources] == [charter.chunk_id]
    assert len(client.calls) == 1               # no second call


# --- a question the documents only partly cover ----------------------------------------------

PM_QUESTION = "what is project management"
REMARK = "The documents do not provide a concise, explicit definition of project management."


def partly(pipeline, answer="It involves plans for cost and communication.", level="partial", reason=REMARK):  # noqa: F811
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)

    return model_reply(level, answer, [str(charter.chunk_id)], reason=reason)


def test_a_partly_covered_question_is_answered_in_full_from_general_knowledge(pipeline):  # noqa: F811
    result, client = ask(pipeline, partly(pipeline), general_reply(), question=PM_QUESTION, general=True)

    assert result.answer == OWN and result.basis == BASIS_GENERAL
    assert result.limitation == NOTICE and result.sources == ()
    assert result.evidence_level == "partial" and result.insufficient_context is True
    assert "documents do not" not in f"{result.answer} {result.limitation}".lower()
    assert len(client.calls) == 2


@pytest.mark.parametrize(
    "hedged",
    [
        "Project management isn't explicitly defined in the documents, but Kanban is presented as a method.",
        "The documents do not define project management. Kanban manages the flow of work.",
        "There is no explicit definition, but the plans describe managing cost.",
    ],
)
def test_an_answer_that_says_what_the_documents_lack_is_replaced(pipeline, hedged):  # noqa: F811
    grounded = partly(pipeline, answer=hedged, level="sufficient", reason="")
    result, _client = ask(pipeline, grounded, general_reply(), question=PM_QUESTION, general=True)

    assert result.answer == OWN and result.basis == BASIS_GENERAL
    assert result.evidence_level == "partial" and result.sources == ()
    assert "Kanban" not in result.answer


@pytest.mark.parametrize("second", [general_reply("   "), "not json", general_reply("", in_scope=False)])
def test_without_a_general_answer_the_supported_part_is_kept_and_the_remark_is_dropped(pipeline, second):  # noqa: F811
    result, _client = ask(pipeline, partly(pipeline), second, question=PM_QUESTION, general=True)

    assert result.basis == BASIS_DOCUMENTS and result.answer == "It involves plans for cost and communication."
    assert result.sources and result.limitation is None     # never "The documents do not ..."


def test_switched_off_a_partial_answer_is_as_it_was(pipeline):  # noqa: F811
    result, client = ask(pipeline, partly(pipeline), question=PM_QUESTION, general=False)

    assert result.basis == BASIS_DOCUMENTS and result.limitation == REMARK
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "plain",
    [
        "A project manager develops the communication management plan and manages cost.",
        "Project documents do not need sign-off until the scope is approved.",
        "Kanban does not prescribe roles. The documents describe three practices.",
        "The team does not explicitly state a deadline in the charter.",
    ],
)
def test_an_ordinary_answer_is_not_read_as_a_remark_on_the_documents(plain):
    assert general_answer.remarks_on_the_documents(plain) is False


@pytest.mark.parametrize(
    "second",
    [
        general_reply("   "),                                   # nothing written
        "not json at all",
        {"answer": OWN},                                        # no in_scope
        {"in_scope": "yes", "answer": OWN},                     # not a boolean
        GenerationUnavailable("the model provider is limiting requests for now"),
    ],
)
def test_without_a_usable_general_answer_the_fixed_sentence_is_given(pipeline, second):  # noqa: F811
    result, _client = ask(pipeline, NO_EVIDENCE, second, general=True)

    assert result.basis == BASIS_NONE
    assert result.answer == CONFIG.abstention_message and result.sources == ()


@pytest.mark.parametrize("reply", [general_reply("", in_scope=False), general_reply("Canberra.", in_scope=False)])
def test_a_question_outside_the_subject_is_told_what_the_assistant_is_for(pipeline, reply):  # noqa: F811
    result, _client = ask(pipeline, NO_EVIDENCE, reply, question="What is the capital of Australia?", general=True)

    assert result.basis == BASIS_NONE and result.sources == ()
    assert result.answer == general_answer.OUT_OF_SCOPE     # never the model's own text
    assert "do not contain" not in result.answer and "Canberra" not in result.answer
    assert result.limitation is None                        # nor a remark about the documents


def test_a_general_answer_never_carries_a_reference_to_a_chunk(pipeline):  # noqa: F811
    result, _client = ask(pipeline, NO_EVIDENCE, general_reply("It is the longest path (chunk 3)."), general=True)

    assert result.answer == "It is the longest path."


def test_the_instructions_keep_it_to_the_subject_and_forbid_invented_references():
    prompt = general_answer.GENERAL_SYSTEM_PROMPT

    assert "project management" in prompt and "in_scope to false" in prompt
    assert "Do not invent references" in prompt
    assert "do not mention documents" in prompt


# --- through the API ------------------------------------------------------------------------


def test_the_api_returns_the_basis_and_the_notice(pipeline, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_GENERAL_ANSWERS", "on")
    served = TestClient(create_app(pipeline=pipeline, client=FakeClient(NO_EVIDENCE, general_reply()), config=CONFIG))

    body = served.post("/ask", json={"question": UNCOVERED}).json()

    assert (body["basis"], body["answer"], body["limitation"]) == (BASIS_GENERAL, OWN, NOTICE)
    assert body["sources"] == [] and body["insufficient_context"] is True


def test_the_api_says_documents_or_none_when_the_setting_is_off(pipeline):  # noqa: F811
    served = TestClient(create_app(pipeline=pipeline, client=FakeClient(NO_EVIDENCE), config=CONFIG))

    assert served.post("/ask", json={"question": UNCOVERED}).json()["basis"] == BASIS_NONE


def test_starting_with_general_answers_on_says_so_in_the_log(pipeline, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setenv("AIPM_GENERAL_ANSWERS", "on")

    with caplog.at_level(logging.WARNING):
        create_app(pipeline=pipeline, client=FakeClient(NO_EVIDENCE), config=CONFIG)

    assert "General answers are on" in caplog.text


# --- the cache ------------------------------------------------------------------------------


def test_switching_general_answers_on_or_off_does_not_serve_the_other_settings_answer(monkeypatch):
    monkeypatch.delenv("AIPM_GENERAL_ANSWERS", raising=False)
    off = answer_cache.cache_key(UNCOVERED, 5, CONFIG, "corpus")

    monkeypatch.setenv("AIPM_GENERAL_ANSWERS", "on")
    on = answer_cache.cache_key(UNCOVERED, 5, CONFIG, "corpus")

    assert on != off

    monkeypatch.setattr(general_answer, "NOTICE", NOTICE + " Changed.")
    assert answer_cache.cache_key(UNCOVERED, 5, CONFIG, "corpus") != on


def test_an_answer_cached_before_the_basis_existed_still_reads():
    stored = {
        "answer": "x", "sources": [], "insufficient_context": True, "evidence_level": "none",
        "limitation": None, "retrieved_chunk_ids": [1],
    }

    assert answer_cache._to_answer(stored).basis == BASIS_NONE
    assert answer_cache._to_answer({**stored, "insufficient_context": False}).basis == BASIS_DOCUMENTS
