"""End-to-end tests of the assistant: real retrieval and the real generation
code on aipm_rag_test, with a scripted model in place of Gemma.

No model server is needed. What these tests cannot show is how a real model
behaves; see tests/test_live_gemma.py for that.
"""

import json

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from aipm_generation import GenerationConfig, GenerationUnavailable, generate_answer
from aipm_rag import assistant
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
    to_evidence,
)
from aipm_rag.database import create_session_factory
from aipm_rag.retrieval.chunks import RetrievedChunk
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline
from aipm_rag.serving import (
    ServingConfigurationError,
    build_serving_pipeline,
    open_read_only_engine,
)
from conftest import FakeCrossEncoder, FakeEmbeddingModel, write_pdf
from generation_fakes import FakeClient, model_reply
from scripts import ask
from test_ingestion_service import ingest, shared_metadata, write_docx, write_xlsx

TEST_DATABASE = "aipm_rag_test"
CONFIG = GenerationConfig()

CHARTER = "A project charter formally authorizes the project and names the project manager."
RISKS = "A risk register lists every risk with its probability, impact and owner."
MEETINGS = "Meeting minutes go out within one day and record decisions and actions."
CHARTE = "La charte informatique impose un mot de passe robuste pour chaque compte étudiant."

ATTRIBUTION = "Copyright 2005 Example Knowledge Network. All rights reserved."
TERMS = "May be copied for non-commercial use with this notice."


@pytest.fixture
def read_only(SessionLocal):
    engine = open_read_only_engine(TEST_DATABASE)

    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


@pytest.fixture
def corpus(SessionLocal, tmp_path):
    """Four small documents: a PDF, a Word file, a workbook and a French PDF."""

    write_pdf(tmp_path / "charter-source.pdf", CHARTER)
    ingest(
        SessionLocal,
        tmp_path / "charter-source.pdf",
        "pm-general/charter",
        shared_metadata(
            title="Project Charter Guide",
            attribution=ATTRIBUTION,
            usage_conditions=TERMS,
        ),
    )

    write_docx(tmp_path / "risks-source.docx", "Risk Register", [RISKS])
    ingest(
        SessionLocal,
        tmp_path / "risks-source.docx",
        "templates/risk-register",
        shared_metadata(title="Risk Register Template", source_type="template"),
    )

    write_xlsx(
        tmp_path / "workbook-source.xlsx",
        {"Cover": [["Project workbook cover sheet"]], "Empty": [], "Minutes": [[MEETINGS]]},
    )
    ingest(
        SessionLocal,
        tmp_path / "workbook-source.xlsx",
        "pm-general/workbook",
        shared_metadata(title="Project Workbook"),
    )

    write_pdf(tmp_path / "charte-source.pdf", CHARTE)
    ingest(
        SessionLocal,
        tmp_path / "charte-source.pdf",
        "school/charte-informatique",
        shared_metadata(title="Charte informatique", source_type="school", collection="school"),
    )

    return tmp_path


@pytest.fixture
def pipeline(corpus, read_only):
    return build_serving_pipeline(
        read_only,
        TEST_DATABASE,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )


def chunk_of(pipeline, document_id: str, question: str) -> RetrievedChunk:
    """The retrieved chunk of one document, looked up as a test would expect."""

    for chunk in pipeline.retrieve(question, 20):
        if chunk.document_id == document_id:
            return chunk

    raise AssertionError(f"{document_id} was not retrieved")


def cite(*chunk_ids, level="sufficient", text="An answer.", reason=""):
    return FakeClient(
        model_reply(level, text, [str(chunk_id) for chunk_id in chunk_ids], reason)
    )


CHARTER_QUESTION = "What does a project charter formally authorize?"
RISK_QUESTION = "What does a risk register list for every risk?"


# --- Retrieval and generation ------------------------------------------------


def test_an_answerable_question_returns_the_answer_and_its_source(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, text="It authorizes the project.")

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert isinstance(result, AssistantAnswer)
    assert result.answer == "It authorizes the project."
    assert result.insufficient_context is False
    assert result.evidence_level == "sufficient"
    assert result.limitation is None
    assert result.rejected_citations == ()

    assert result.sources == (
        Source(
            chunk_id=charter.chunk_id,
            document_id="pm-general/charter",
            document_title="Project Charter Guide",
            page=1,
            chunk_index=1,
            version_number=1,
            source_type="general",
            collection="general",
            attribution=ATTRIBUTION,
            usage_conditions=TERMS,
        ),
    )
    assert len(client.calls) == 1


def test_a_question_needing_several_chunks_returns_every_cited_source(pipeline):
    question = "How do a project charter and a risk register differ?"
    charter = chunk_of(pipeline, "pm-general/charter", question)
    risks = chunk_of(pipeline, "templates/risk-register", question)

    # Cited in the opposite order to their IDs: citation order is kept.
    result = answer(
        question, pipeline, config=CONFIG, client=cite(risks.chunk_id, charter.chunk_id)
    )

    assert [source.chunk_id for source in result.sources] == [risks.chunk_id, charter.chunk_id]
    assert [source.document_title for source in result.sources] == [
        "Risk Register Template",
        "Project Charter Guide",
    ]


def test_a_partial_answer_keeps_its_sources_and_says_what_is_missing(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, level="partial", reason="The budget is not covered.")

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert result.evidence_level == "partial"
    assert result.insufficient_context is False
    assert result.limitation == "The budget is not covered."
    assert [source.chunk_id for source in result.sources] == [charter.chunk_id]


def test_an_unanswerable_question_has_no_sources_and_none_of_the_models_text(pipeline):
    leaked = "From general knowledge, tungsten boils at 5930 degrees."
    client = FakeClient(model_reply("none", leaked, ["1"], "The documents do not cover this."))

    result = answer("What is the boiling point of tungsten?", pipeline, config=CONFIG, client=client)

    assert result.insufficient_context is True
    assert result.evidence_level == "none"
    assert result.sources == ()
    assert result.answer == CONFIG.abstention_message
    assert "tungsten" not in result.answer
    assert result.limitation == "The documents do not cover this."
    # Retrieval still returned its nearest chunks; they are reported, not cited.
    assert len(result.retrieved_chunk_ids) > 0


def test_empty_retrieval_declines_without_calling_the_model(SessionLocal, tmp_path, read_only):
    # The only document is unapproved, so nothing can be retrieved.
    write_pdf(tmp_path / "draft.pdf", CHARTER)
    ingest(SessionLocal, tmp_path / "draft.pdf", "draft", shared_metadata(approved=False))
    pipeline = build_serving_pipeline(
        read_only,
        TEST_DATABASE,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )
    client = cite(1)

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert result.retrieved_chunk_ids == ()
    assert result.insufficient_context is True
    assert result.sources == ()
    assert client.calls == []


def test_evidence_reaches_generation_in_retrieval_order(pipeline):
    question = "project charter risk register meeting minutes"
    ranked = [chunk.chunk_id for chunk in pipeline.retrieve(question, 4)]
    assert len(ranked) == 4 and ranked != sorted(ranked)

    received = []

    def spy(question, context, config, client):
        received.extend(context)
        return generate_answer(question, context, config, client)

    result = answer(question, pipeline, 4, config=CONFIG, client=cite(ranked[0]), generate=spy)

    assert [item["chunk_id"] for item in received] == ranked
    assert list(result.retrieved_chunk_ids) == ranked


def test_k_limits_how_much_evidence_is_retrieved(pipeline):
    question = "project charter risk register meeting minutes"
    top = pipeline.retrieve(question, 2)

    result = answer(question, pipeline, 2, config=CONFIG, client=cite(top[0].chunk_id))

    assert list(result.retrieved_chunk_ids) == [chunk.chunk_id for chunk in top]


# --- Citations ---------------------------------------------------------------


def test_an_unknown_citation_beside_a_valid_one_is_rejected_and_reported(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, 999_999, "page 87")

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert [source.chunk_id for source in result.sources] == [charter.chunk_id]
    assert result.rejected_citations == ("999999", "page 87")


def test_only_unknown_citations_never_produce_an_answer(pipeline):
    client = cite(999_999, text="Confident and unsupported.")

    with pytest.raises(InvalidGenerationOutputError, match="3 attempt"):
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert len(client.calls) == 3


def test_a_citation_generation_failed_to_check_is_still_refused(pipeline):
    """The adapter checks citations itself and does not rely on generation."""

    def careless(question, context, config, client):
        return {
            "answer": "An answer.",
            "citations": [{"chunk_id": context[0]["chunk_id"]}, {"chunk_id": 999_999}],
            "insufficient_evidence": False,
            "evidence_level": "sufficient",
            "abstention_reason": None,
            "meta": {},
        }

    with pytest.raises(InvalidCitationError, match="999999"):
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, generate=careless)


@pytest.mark.parametrize("invented", ["Project Charter Guide", "1", True, None, 1.5, 1.0])
def test_a_citation_must_be_a_retrieved_chunk_id_exactly(pipeline, invented):
    def careless(question, context, config, client):
        return {
            "answer": "An answer.",
            "citations": [{"chunk_id": invented}],
            "insufficient_evidence": False,
            "evidence_level": "sufficient",
            "abstention_reason": None,
            "meta": {},
        }

    with pytest.raises(InvalidCitationError):
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, generate=careless)


def test_duplicate_citations_give_one_source(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, charter.chunk_id, f" {charter.chunk_id} ")

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert [source.chunk_id for source in result.sources] == [charter.chunk_id]


def test_duplicates_from_a_careless_generator_also_give_one_source(pipeline):
    def careless(question, context, config, client):
        first = context[0]["chunk_id"]
        return {
            "answer": "An answer.",
            "citations": [{"chunk_id": first}, {"chunk_id": first}],
            "insufficient_evidence": False,
            "evidence_level": "sufficient",
            "abstention_reason": None,
            "meta": {},
        }

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, generate=careless)

    assert len(result.sources) == 1


def test_titles_and_locations_come_from_the_database_not_the_model(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(
        charter.chunk_id,
        text='See "Invented Handbook", page 87, by Someone Else.',
    )

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)
    source = result.sources[0]

    assert (source.document_title, source.page) == ("Project Charter Guide", 1)
    assert "Invented Handbook" not in json.dumps(
        [s.__dict__ for s in result.sources], ensure_ascii=False
    )


def test_a_source_carries_its_attribution_and_usage_conditions(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    risks = chunk_of(pipeline, "templates/risk-register", RISK_QUESTION)

    with_terms = answer(
        CHARTER_QUESTION, pipeline, config=CONFIG, client=cite(charter.chunk_id)
    ).sources[0]
    without_terms = answer(
        RISK_QUESTION, pipeline, config=CONFIG, client=cite(risks.chunk_id)
    ).sources[0]

    assert (with_terms.attribution, with_terms.usage_conditions) == (ATTRIBUTION, TERMS)
    assert (without_terms.attribution, without_terms.usage_conditions) == (None, None)


def test_the_response_holds_no_file_path_or_version_id(pipeline, corpus):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=cite(charter.chunk_id))
    as_text = json.dumps(result.to_dict(), ensure_ascii=False)

    assert charter.source and "charter-source.pdf" in charter.source
    assert "charter-source" not in as_text
    assert str(corpus) not in as_text
    assert charter.version_id not in as_text
    assert set(result.to_dict()["sources"][0]) == {
        "chunk_id",
        "document_id",
        "document_title",
        "page",
        "chunk_index",
        "version_number",
        "source_type",
        "collection",
        "attribution",
        "usage_conditions",
    }


# --- Failures ----------------------------------------------------------------


class BrokenPipeline:
    # Declares itself approved-only, so the failure under test is retrieval.
    approved_only = True

    def __init__(self, error):
        self.error = error

    def retrieve(self, question, k):
        raise self.error


def test_a_database_failure_is_a_retrieval_error_and_generation_is_not_called():
    outage = OperationalError("SELECT 1", {}, Exception("connection refused for user secret-user"))
    client = cite(1)

    with pytest.raises(RetrievalError) as raised:
        answer(CHARTER_QUESTION, BrokenPipeline(outage), config=CONFIG, client=client)

    assert raised.value.__cause__ is outage
    assert "OperationalError" in str(raised.value)
    # The database's own message, which can name a host or user, is not repeated.
    assert "secret-user" not in str(raised.value)
    assert client.calls == []
    assert not isinstance(raised.value, GenerationError)


def test_a_real_database_outage_during_retrieval_is_a_retrieval_error(pipeline, read_only):
    engine = read_only.kw["bind"]
    client = cite(1)

    def refuse(dialect, connection_record, cargs, cparams):
        raise OperationalError("connect", {}, Exception("server is down"))

    # Drop the open connections and make every new one fail.
    event.listen(engine, "do_connect", refuse)
    engine.dispose()

    with pytest.raises(RetrievalError):
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert client.calls == []


def test_a_retrieval_bug_is_not_mistaken_for_an_invalid_question():
    with pytest.raises(RetrievalError):
        answer(
            CHARTER_QUESTION,
            BrokenPipeline(ValueError("Chunk text cannot be empty.")),
            config=CONFIG,
            client=cite(1),
        )


def test_an_unreachable_model_is_a_generation_error_not_an_abstention(pipeline):
    client = FakeClient(GenerationUnavailable("cannot reach Ollama at the default Ollama host"))

    with pytest.raises(ModelUnavailableError, match="cannot reach Ollama") as raised:
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert isinstance(raised.value, GenerationError)
    assert not isinstance(raised.value, RetrievalError)


def real_ollama_client_over(inner):
    """The real OllamaClient error handling, with the network call replaced."""

    ollama = pytest.importorskip("ollama")
    from aipm_generation.clients import OllamaClient

    client = OllamaClient.__new__(OllamaClient)
    client._ollama, client._client, client._host = ollama, inner, "the test host"
    return client


def test_an_ollama_timeout_is_a_model_unavailable_error(pipeline):
    httpx = pytest.importorskip("httpx")

    class TimesOut:
        def chat(self, **kwargs):
            raise httpx.ReadTimeout("timed out")

    with pytest.raises(ModelUnavailableError, match="cannot reach Ollama"):
        answer(
            CHARTER_QUESTION, pipeline, config=CONFIG, client=real_ollama_client_over(TimesOut())
        )


def test_a_missing_model_is_a_model_unavailable_error_that_says_what_to_do(pipeline):
    ollama = pytest.importorskip("ollama")

    class MissingModel:
        def chat(self, **kwargs):
            raise ollama.ResponseError("model 'gemma4:e2b-it-qat' not found", 404)

    with pytest.raises(ModelUnavailableError, match="ollama pull gemma4:e2b-it-qat"):
        answer(
            CHARTER_QUESTION,
            pipeline,
            config=CONFIG,
            client=real_ollama_client_over(MissingModel()),
        )


def test_an_ollama_server_that_is_not_running_is_a_model_unavailable_error(pipeline):
    pytest.importorskip("ollama")
    config = GenerationConfig(host="http://127.0.0.1:9", request_timeout_s=3)

    with pytest.raises(ModelUnavailableError, match="cannot reach Ollama"):
        answer(CHARTER_QUESTION, pipeline, config=config)


@pytest.mark.parametrize(
    "reply",
    [
        "not json at all",
        '{"evidence_level": "certain", "answer": "A.", "citations": ["1"]}',
        model_reply("sufficient", "", ["1"]),
        model_reply("sufficient", "No citation given.", []),
    ],
)
def test_malformed_model_output_is_an_error_not_an_abstention(pipeline, reply):
    client = FakeClient(reply)

    with pytest.raises(InvalidGenerationOutputError):
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert len(client.calls) == CONFIG.max_retries + 1


def test_malformed_output_that_recovers_on_retry_is_accepted(pipeline):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = FakeClient("not json", model_reply("sufficient", "Recovered.", [str(charter.chunk_id)]))

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=client)

    assert result.answer == "Recovered."


@pytest.mark.parametrize(
    "broken",
    [
        None,
        "an answer",
        {"answer": "An answer."},
        {
            "answer": "An answer.",
            "citations": [],
            "insufficient_evidence": False,
            "evidence_level": "sufficient",
            "abstention_reason": None,
            "meta": {},
        },
    ],
)
def test_a_malformed_generation_result_is_refused(pipeline, broken):
    with pytest.raises(InvalidGenerationOutputError):
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, generate=lambda *a: broken)


@pytest.mark.parametrize("question", ["", "   ", None, 42])
def test_an_empty_or_non_text_question_is_refused_before_retrieval(question):
    with pytest.raises(ValueError, match="Question cannot be empty"):
        answer(question, BrokenPipeline(AssertionError("retrieval must not run")))


@pytest.mark.parametrize("k", [0, -1, 2.5, "5", True])
def test_an_invalid_k_is_refused_before_retrieval(k):
    with pytest.raises(ValueError, match="k must be"):
        answer(CHARTER_QUESTION, BrokenPipeline(AssertionError("retrieval must not run")), k)


def test_an_overlong_question_is_refused_as_invalid_input(pipeline):
    with pytest.raises(ValueError, match="longer than"):
        answer("why " * 2000, pipeline, config=CONFIG, client=cite(1))


def test_the_assistant_is_built_on_the_knowledge_database_only(monkeypatch):
    calls = []

    def fake_build(**kwargs):
        calls.append(kwargs)
        return "pipeline"

    monkeypatch.setattr(assistant, "build_knowledge_pipeline", fake_build)

    assert assistant.build_pm_assistant(embedding_model="e", cross_encoder="c") == "pipeline"
    assert calls == [{"embedding_model": "e", "cross_encoder": "c"}]


# --- Corpus and metadata -----------------------------------------------------


def test_a_word_document_source_has_no_page(pipeline):
    risks = chunk_of(pipeline, "templates/risk-register", RISK_QUESTION)

    source = answer(
        RISK_QUESTION, pipeline, config=CONFIG, client=cite(risks.chunk_id)
    ).sources[0]

    assert source.document_title == "Risk Register Template"
    assert source.page is None
    assert source.chunk_index == 1
    assert source.source_type == "template"


def test_a_workbook_source_keeps_its_sheet_position(pipeline):
    question = "When do meeting minutes go out?"
    minutes = chunk_of(pipeline, "pm-general/workbook", question)
    assert "minutes" in minutes.text.lower()

    source = answer(question, pipeline, config=CONFIG, client=cite(minutes.chunk_id)).sources[0]

    # Third sheet, counting the empty one before it.
    assert (source.document_title, source.page) == ("Project Workbook", 3)


def test_a_french_question_finds_and_cites_the_french_document(pipeline):
    question = "Quel mot de passe la charte informatique impose-t-elle pour un compte étudiant ?"
    top = pipeline.retrieve(question)[0]
    assert top.document_id == "school/charte-informatique"

    client = cite(top.chunk_id, text="Un mot de passe robuste.")
    result = answer(question, pipeline, config=CONFIG, client=client)

    assert result.answer == "Un mot de passe robuste."
    assert result.sources[0].document_title == "Charte informatique"
    assert (result.sources[0].source_type, result.sources[0].collection) == ("school", "school")
    assert "mot de passe robuste" in client.calls[0]["messages"][1]["content"]


def test_the_latest_version_is_what_gets_cited(SessionLocal, tmp_path, read_only):
    path = tmp_path / "charter.pdf"
    write_pdf(path, "The project charter draft names no manager.")
    ingest(SessionLocal, path, "charter", shared_metadata(title="Project Charter Guide"))
    write_pdf(path, CHARTER)
    ingest(SessionLocal, path, "charter", shared_metadata(title="Project Charter Guide"))

    pipeline = build_serving_pipeline(
        read_only,
        TEST_DATABASE,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )
    retrieved = pipeline.retrieve(CHARTER_QUESTION, 20)
    assert [chunk.version_number for chunk in retrieved] == [2]

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=cite(retrieved[0].chunk_id))

    assert result.sources[0].version_number == 2


def test_an_unapproved_document_cannot_be_cited(SessionLocal, tmp_path, read_only, corpus):
    write_pdf(tmp_path / "draft.pdf", "A project charter draft that formally authorizes nothing yet.")
    ingest(
        SessionLocal,
        tmp_path / "draft.pdf",
        "draft",
        shared_metadata(title="Unapproved draft", approved=False),
    )
    with SessionLocal() as session:
        draft_chunk_id = session.scalar(
            text(
                "SELECT c.id FROM chunks c JOIN document_versions dv "
                "ON dv.version_id = c.version_id WHERE dv.document_id = 'draft'"
            )
        )

    pipeline = build_serving_pipeline(
        read_only,
        TEST_DATABASE,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(draft_chunk_id, charter.chunk_id)

    result = answer(CHARTER_QUESTION, pipeline, 20, config=CONFIG, client=client)

    assert draft_chunk_id not in result.retrieved_chunk_ids
    assert [source.document_id for source in result.sources] == ["pm-general/charter"]
    assert result.rejected_citations == (str(draft_chunk_id),)
    assert "draft" not in client.calls[0]["messages"][1]["content"]


# --- Transaction boundary ----------------------------------------------------


def test_no_database_connection_is_open_while_the_model_generates(pipeline, read_only):
    engine = read_only.kw["bind"]
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    seen = []

    class WatchingClient:
        def complete_json(self, messages, schema, config):
            seen.append(engine.pool.checkedout())
            return json.dumps(model_reply("sufficient", "A.", [str(charter.chunk_id)]))

    # The counter does notice an open session.
    with read_only() as session:
        session.execute(text("SELECT 1"))
        assert engine.pool.checkedout() == 1

    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=WatchingClient())

    assert seen == [0]
    assert result.sources[0].chunk_id == charter.chunk_id


# --- Prompt integrity --------------------------------------------------------


def test_generation_receives_only_chunk_ids_and_text(pipeline):
    received = []

    def spy(question, context, config, client):
        received.extend(context)
        return generate_answer(question, context, config, client)

    retrieved = pipeline.retrieve(CHARTER_QUESTION)
    answer(
        CHARTER_QUESTION, pipeline, config=CONFIG, client=cite(retrieved[0].chunk_id), generate=spy
    )

    assert received == [
        {"chunk_id": chunk.chunk_id, "text": chunk.text} for chunk in retrieved
    ]
    assert to_evidence(retrieved[0]).keys() == {"chunk_id", "text"}


def test_the_prompt_holds_no_metadata_paths_or_connection_details(pipeline, corpus, read_only):
    question = "project charter risk register meeting minutes charte"
    retrieved = pipeline.retrieve(question, 20)
    assert len(retrieved) == 5
    client = cite(retrieved[0].chunk_id)

    answer(question, pipeline, 20, config=CONFIG, client=client)

    prompt = "\n".join(message["content"] for message in client.calls[0]["messages"])
    url = read_only.kw["bind"].url

    for chunk in retrieved:
        assert f'<chunk id="{chunk.chunk_id}">' in prompt
        assert chunk.text in prompt

        for hidden in (chunk.title, chunk.document_id, chunk.source, chunk.version_id):
            assert hidden not in prompt

    for hidden in (
        ATTRIBUTION,
        TERMS,
        str(corpus),
        "-source.",
        "source_type",
        "usage_conditions",
        TEST_DATABASE,
        url.username,
        url.password,
    ):
        assert hidden not in prompt


# --- Command line ------------------------------------------------------------


def test_the_command_line_prints_the_answer_and_its_sources(pipeline, capsys):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id, text="It authorizes the project.")

    status = ask.main([CHARTER_QUESTION], pipeline=pipeline, client=client)
    printed = capsys.readouterr().out

    assert status == ask.EXIT_OK
    assert "It authorizes the project." in printed
    assert "1. Project Charter Guide (page/sheet 1, chunk 1)" in printed
    assert ATTRIBUTION in printed and TERMS in printed
    assert "charter-source" not in printed


def test_the_command_line_can_print_json(pipeline, capsys):
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)

    status = ask.main(
        ["--json", "--k", "3", CHARTER_QUESTION], pipeline=pipeline, client=cite(charter.chunk_id)
    )
    printed = json.loads(capsys.readouterr().out)

    assert status == ask.EXIT_OK
    assert printed["sources"][0]["document_title"] == "Project Charter Guide"
    assert len(printed["retrieved_chunk_ids"]) == 3
    assert printed["insufficient_context"] is False


def test_the_command_line_reports_each_failure_with_its_own_status(pipeline, capsys, monkeypatch):
    outage = OperationalError("SELECT 1", {}, Exception("down"))
    assert ask.main(["q"], pipeline=BrokenPipeline(outage), client=cite(1)) == (
        ask.EXIT_RETRIEVAL_FAILED
    )

    unavailable = FakeClient(GenerationUnavailable("cannot reach Ollama"))
    assert ask.main(["q"], pipeline=pipeline, client=unavailable) == ask.EXIT_GENERATION_FAILED

    assert ask.main(["   "], pipeline=pipeline, client=cite(1)) == ask.EXIT_INVALID_INPUT
    assert ask.main(["--k", "0", "q"], pipeline=pipeline, client=cite(1)) == ask.EXIT_INVALID_INPUT

    def refuse():
        raise ServingConfigurationError("Connected to 'aipm_rag_test', not 'aipm_rag_knowledge'.")

    monkeypatch.setattr(ask, "build_pm_assistant", refuse)
    assert ask.main(["q"], client=cite(1)) == ask.EXIT_CONFIGURATION

    errors = capsys.readouterr().err
    assert "Retrieval failed" in errors
    assert "Generation failed" in errors
    assert errors.count("Invalid input") == 2
    assert "Configuration error: Connected to 'aipm_rag_test'" in errors

    assert len({ask.EXIT_OK, ask.EXIT_INVALID_INPUT, ask.EXIT_RETRIEVAL_FAILED,
                ask.EXIT_GENERATION_FAILED, ask.EXIT_CONFIGURATION}) == 5


def test_the_command_line_reports_a_bad_setting_as_configuration_not_input(
    pipeline, capsys, monkeypatch
):
    monkeypatch.setenv("AIPM_GEN_NUM_CTX", "lots")
    counting = CountingPipeline(pipeline)

    status = ask.main([CHARTER_QUESTION], pipeline=counting, client=cite(1))
    errors = capsys.readouterr().err

    assert status == ask.EXIT_CONFIGURATION
    assert "Configuration error" in errors and "AIPM_GEN_NUM_CTX" in errors
    assert "Invalid input" not in errors
    assert counting.calls == 0


def test_the_command_line_refuses_an_unfiltered_pipeline(SessionLocal, corpus, capsys):
    unfiltered = build_retrieval_pipeline(
        SessionLocal, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )

    assert ask.main([CHARTER_QUESTION], pipeline=unfiltered, client=cite(1)) == (
        ask.EXIT_CONFIGURATION
    )
    assert "not restricted to approved documents" in capsys.readouterr().err


# --- Approved-only pipelines (R2) --------------------------------------------


class CountingPipeline:
    """Wraps a pipeline and counts how often retrieval is asked for."""

    def __init__(self, inner, approved_only=True):
        self.inner = inner
        self.approved_only = approved_only
        self.calls = 0

    def retrieve(self, question, k):
        self.calls += 1
        return self.inner.retrieve(question, k)


def test_the_serving_pipeline_is_accepted(pipeline):
    assert pipeline.approved_only is True

    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    result = answer(CHARTER_QUESTION, pipeline, config=CONFIG, client=cite(charter.chunk_id))

    assert result.sources[0].document_id == "pm-general/charter"


def test_an_unfiltered_pipeline_is_refused_before_anything_runs(SessionLocal, corpus):
    unfiltered = build_retrieval_pipeline(
        SessionLocal, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )
    assert unfiltered.approved_only is False
    counting = CountingPipeline(unfiltered, approved_only=unfiltered.approved_only)
    client = cite(1)

    with pytest.raises(AssistantConfigurationError, match="not restricted to approved"):
        answer(CHARTER_QUESTION, unfiltered, config=CONFIG, client=client)

    with pytest.raises(AssistantConfigurationError, match="not restricted to approved"):
        answer(CHARTER_QUESTION, counting, config=CONFIG, client=client)

    assert counting.calls == 0
    assert client.calls == []


@pytest.mark.parametrize("declared", [False, None, "yes", 1])
def test_only_an_explicit_true_counts_as_approved_only(pipeline, declared):
    counting = CountingPipeline(pipeline, approved_only=declared)

    with pytest.raises(AssistantConfigurationError):
        answer(CHARTER_QUESTION, counting, config=CONFIG, client=cite(1))

    assert counting.calls == 0


def test_a_pipeline_that_does_not_say_is_refused():
    class Undeclared:
        def retrieve(self, question, k):
            raise AssertionError("retrieval must not run")

    with pytest.raises(AssistantConfigurationError):
        answer(CHARTER_QUESTION, Undeclared(), config=CONFIG, client=cite(1))


def test_answer_has_no_switch_that_allows_unapproved_documents():
    import inspect

    assert set(inspect.signature(answer).parameters) == {
        "question", "pipeline", "k", "config", "client", "generate",
        # Whether an uncovered question gets a labelled general answer. It
        # changes nothing about which documents can be searched.
        "general",
    }


def test_an_unfiltered_pipeline_error_is_not_an_invalid_question(SessionLocal, corpus):
    unfiltered = build_retrieval_pipeline(
        SessionLocal, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )

    with pytest.raises(AssistantConfigurationError) as raised:
        answer(CHARTER_QUESTION, unfiltered, config=CONFIG, client=cite(1))

    assert not isinstance(raised.value, (ValueError, RetrievalError, GenerationError))


# --- A stale index cannot leak an unapproved document (R1) --------------------


def test_a_newly_unapproved_document_cannot_reach_generation(SessionLocal, tmp_path, read_only):
    zebras = "Zebras graze on the savanna plains in large herds."
    walruses = "Walruses rest on arctic ice floes between dives."
    write_pdf(tmp_path / "zebras.pdf", zebras)
    write_pdf(tmp_path / "walruses.pdf", walruses)
    write_pdf(tmp_path / "charter.pdf", CHARTER)
    ingest(SessionLocal, tmp_path / "zebras.pdf", "zebras", shared_metadata(title="Zebras"))
    ingest(
        SessionLocal,
        tmp_path / "walruses.pdf",
        "walruses",
        shared_metadata(title="Walruses", approved=False),
    )
    # Ingested last, so it holds the highest chunk ID before and after.
    ingest(SessionLocal, tmp_path / "charter.pdf", "charter", shared_metadata(title="Charter"))

    pipeline = build_serving_pipeline(
        read_only,
        TEST_DATABASE,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )
    question = "Where do zebras graze?"
    zebra_chunk = chunk_of(pipeline, "zebras", question)

    # Approval is swapped directly in the database: one document out, one of
    # the same size in. Chunk count and highest ID do not change, so the BM25
    # staleness check sees nothing.
    with SessionLocal.begin() as session:
        session.execute(
            text(
                "UPDATE source_documents SET approved = (document_id = 'walruses') "
                "WHERE document_id IN ('zebras', 'walruses')"
            )
        )
    assert pipeline.bm25.refresh_if_stale() is False
    assert zebra_chunk.chunk_id in pipeline.bm25(question, 20)

    received = []

    def spy(question, context, config, client):
        received.extend(context)
        return generate_answer(question, context, config, client)

    client = cite(zebra_chunk.chunk_id, level="sufficient")
    with pytest.raises(InvalidGenerationOutputError):
        # The model insists on citing the withdrawn chunk; it is never accepted.
        answer(question, pipeline, 20, config=CONFIG, client=client, generate=spy)

    assert received, "the approved documents are still offered as evidence"
    assert zebra_chunk.chunk_id not in {item["chunk_id"] for item in received}
    for call in client.calls:
        prompt = "\n".join(message["content"] for message in call["messages"][:2])
        assert "Zebras graze" not in prompt
        assert f'<chunk id="{zebra_chunk.chunk_id}">' not in prompt

    # The newly approved document is served instead.
    walrus = chunk_of(pipeline, "walruses", "Where do walruses rest?")
    result = answer(
        "Where do walruses rest?", pipeline, 20, config=CONFIG, client=cite(walrus.chunk_id)
    )
    assert [source.document_title for source in result.sources] == ["Walruses"]
    assert zebra_chunk.chunk_id not in result.retrieved_chunk_ids


# --- Generation settings are checked before retrieval (R6) --------------------


@pytest.mark.parametrize(
    "variable, value",
    [
        ("AIPM_GEN_NUM_CTX", "lots"),
        ("AIPM_GEN_TEMPERATURE", "warm"),
        ("AIPM_GEN_MAX_RETRIES", "2.5"),
        ("AIPM_GEN_REQUEST_TIMEOUT_S", "soon"),
    ],
)
def test_an_invalid_environment_setting_is_a_configuration_error(
    pipeline, monkeypatch, variable, value
):
    monkeypatch.setenv(variable, value)
    counting = CountingPipeline(pipeline)
    client = cite(1)

    with pytest.raises(AssistantConfigurationError) as raised:
        answer(CHARTER_QUESTION, counting, client=client)

    assert variable in str(raised.value)
    assert not isinstance(raised.value, ValueError)
    assert isinstance(raised.value.__cause__, ValueError)
    assert counting.calls == 0
    assert client.calls == []


@pytest.mark.parametrize(
    "config, problem",
    [
        (GenerationConfig(num_ctx=600), "num_ctx is too small"),
        (GenerationConfig(num_ctx=0), "num_ctx must be"),
        (GenerationConfig(max_retries=-1), "max_retries must be"),
        (GenerationConfig(max_output_tokens=0), "max_output_tokens must be"),
        (GenerationConfig(request_timeout_s=0), "request_timeout_s must be"),
        (GenerationConfig(model="  "), "model must name"),
        (GenerationConfig(id_field="id"), "id_field and text_field"),
        (GenerationConfig(text_field="content"), "id_field and text_field"),
        ({"model": "gemma4:e4b"}, "must be a GenerationConfig"),
    ],
)
def test_an_invalid_configuration_is_refused_before_retrieval(pipeline, config, problem):
    counting = CountingPipeline(pipeline)
    client = cite(1)

    with pytest.raises(AssistantConfigurationError, match=problem) as raised:
        answer(CHARTER_QUESTION, counting, config=config, client=client)

    assert not isinstance(raised.value, ValueError)
    assert counting.calls == 0
    assert client.calls == []


def test_a_missing_ollama_package_is_found_before_retrieval(pipeline, monkeypatch):
    monkeypatch.setattr(assistant.importlib.util, "find_spec", lambda name: None)
    counting = CountingPipeline(pipeline)

    with pytest.raises(AssistantConfigurationError, match="uv sync --extra llm"):
        answer(CHARTER_QUESTION, counting, config=CONFIG)

    assert counting.calls == 0

    # A supplied client does not need the package.
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    result = answer(CHARTER_QUESTION, counting, config=CONFIG, client=cite(charter.chunk_id))
    assert result.sources and counting.calls == 1


def test_an_overlong_question_is_invalid_input_and_stops_before_retrieval(pipeline):
    counting = CountingPipeline(pipeline)

    with pytest.raises(ValueError, match="longer than"):
        answer("why " * 2000, counting, config=CONFIG, client=cite(1))

    assert counting.calls == 0


def test_invalid_input_is_still_reported_as_invalid_input(pipeline, monkeypatch):
    # Even when the configuration is also wrong, an empty question is the
    # asker's error and is reported as one.
    monkeypatch.setenv("AIPM_GEN_NUM_CTX", "lots")

    with pytest.raises(ValueError, match="Question cannot be empty"):
        answer("  ", CountingPipeline(pipeline), client=cite(1))


def test_valid_environment_settings_are_used_as_before(pipeline, monkeypatch):
    monkeypatch.setenv("AIPM_GEN_MODEL", "gemma4:12b")
    monkeypatch.setenv("AIPM_GEN_MAX_RETRIES", "0")
    monkeypatch.setenv("AIPM_GEN_TEMPERATURE", "0.3")
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id)

    result = answer(CHARTER_QUESTION, pipeline, client=client)

    used = client.calls[0]["config"]
    assert (used.model, used.max_retries, used.temperature) == ("gemma4:12b", 0, 0.3)
    assert result.sources[0].chunk_id == charter.chunk_id


def test_the_default_configuration_is_valid(pipeline, monkeypatch):
    for name in [name for name in __import__("os").environ if name.startswith("AIPM_GEN_")]:
        monkeypatch.delenv(name)
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    client = cite(charter.chunk_id)

    answer(CHARTER_QUESTION, pipeline, client=client)

    assert client.calls[0]["config"] == GenerationConfig()


def test_a_value_error_inside_generation_is_not_blamed_on_the_asker(pipeline):
    def rejects(question, context, config, client):
        raise ValueError("context[0] has no 'chunk_id' field")

    with pytest.raises(GenerationError, match="rejected its input") as raised:
        answer(CHARTER_QUESTION, pipeline, config=CONFIG, generate=rejects)

    assert not isinstance(raised.value, ValueError)
