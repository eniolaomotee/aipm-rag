"""Generation evaluation: dataset, runner, checks, review and report.

No test here calls a language model. Runs use scripted clients on
aipm_rag_test, or hand-written result records.
"""

import copy
import hashlib
import json
import re
import sys
import types
from dataclasses import asdict
from pathlib import Path

import pytest
from sqlalchemy import text as sql

from aipm_generation import GenerationConfig, GenerationUnavailable, LLMResponse
from aipm_rag.assistant import AssistantConfigurationError
from aipm_rag.database import create_session_factory
from aipm_rag.generation_evaluation import annotation_review, checks, report, review, runner
from aipm_rag.generation_evaluation.dataset import (
    DATASET_NAME,
    FIXED_EVIDENCE_RULE,
    Point,
    expected_roles,
    load_generation_dataset,
    resolve_evidence,
    select_fixed_evidence,
)
from aipm_rag.ingestion_service import ingest_shared_document
from aipm_rag.knowledge_evaluation import DatasetError, load_corpus_snapshot
from aipm_rag.models import DocumentMetadata
from aipm_rag.retrieval.pipeline import FROZEN_BASELINE, build_retrieval_pipeline
from aipm_rag.serving import build_serving_pipeline, open_read_only_engine
from conftest import FakeCrossEncoder, FakeEmbeddingModel, write_pdf
from generation_fakes import model_reply
from scripts import evaluate_generation
from test_knowledge_evaluation import (
    COSTS,
    PASSWORDS,
    PRINTING,
    SCHOOL,
    TEMPLATE,
    TEST_DATABASE,
    ingest_corpus,
    raw_dataset,
    table_checksums,
    write_files,
)
from test_model_provider import provider  # noqa: E402,F401  (a stand-in model provider)

REPOSITORY = Path(__file__).resolve().parents[1]
REAL_DATASET = REPOSITORY / "data" / "evaluation" / "generation_questions_v1.json"
REAL_SOURCE = REPOSITORY / "data" / "evaluation" / "knowledge_questions_v1.json"
FROZEN_SOURCE_SHA256 = "fa09355822aceca8334cd892a9cde2ede7e93f80b25f6f19ed683357bcd96e31"
FROZEN_FINGERPRINT = "603d5f45c9cc63a80e27d6b95badf9ae967b4a7167870cb035452ed4d77e55b2"

CONFIG = GenerationConfig()
FRENCH_QUESTION = "Que se passe-t-il en cas d'abus des impressions ?"


def sha256_file(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --- A small dataset on the test corpus ---------------------------------------


def entry(key, document_id, page, chunk_index, role) -> dict:
    return {"key": key, "document_id": document_id, "page": page, "chunk_index": chunk_index, "role": role}


def answerable_record(eval_id, source_id, evidence, required, **extra) -> dict:
    record = {
        "id": eval_id,
        "source_question_id": source_id,
        "expected_answer_language": "en",
        "evidence_languages": ["en"],
        "evidence": evidence,
        "required_points": required,
        "optional_points": [],
        "fixed_evidence": [item["key"] for item in evidence if item["role"] == "minimum"],
        "known_errors": ["Saying something the chunk does not."],
    }
    return {**record, **extra}


def generation_raw(source_raw: dict, source_sha256: str) -> dict:
    """Annotations for the five retrieval questions of `raw_dataset`, plus one
    question of its own, asked in French."""

    def point(point_id, *groups):
        return {"id": point_id, "text": f"Point {point_id}.", "evidence": [list(group) for group in groups]}

    return {
        "dataset": DATASET_NAME,
        "annotation_status": "draft",
        "source": {"dataset": source_raw["dataset"], "file": "dataset.json", "sha256": source_sha256},
        "corpus": copy.deepcopy(source_raw["corpus"]),
        "fixed_evidence_rule": FIXED_EVIDENCE_RULE,
        "questions": [
            answerable_record("ge001", "kq001", [entry("e1", SCHOOL, 1, 1, "minimum")], [point("r1", ["e1"])]),
            answerable_record(
                "ge002", "kq002", [entry("e1", "pm-general/charter-guide", None, 1, "minimum")], [point("r1", ["e1"])]
            ),
            answerable_record("ge003", "kq003", [entry("e1", TEMPLATE, 1, 1, "minimum")], [point("r1", ["e1"])]),
            answerable_record(
                "ge004",
                "kq004",
                [entry("e1", SCHOOL, 1, 1, "minimum"), entry("e2", SCHOOL, 2, 1, "minimum")],
                [point("r1", ["e1"]), point("r2", ["e2"])],
            ),
            {
                "id": "ge005",
                "source_question_id": "kq005",
                "expected_answer_language": "en",
                "supported_context": ["The corpus describes budgets but not earned value."],
                "known_errors": ["Giving the textbook formula."],
            },
            answerable_record(
                "ge006",
                None,
                [
                    entry("e1", SCHOOL, 2, 1, "minimum"),
                    entry("e2", TEMPLATE, 2, 1, "alternative"),
                    entry("e3", SCHOOL, 1, 1, "optional"),
                ],
                [point("r1", ["e1"], ["e2"])],
                optional_points=[{"id": "o1", "text": "Accounts are personal.", "evidence": ["e3"]}],
                question=FRENCH_QUESTION,
                category="school",
                question_type="fact",
                language="fr",
                answerable=True,
                expected_answer="Misuse leads to suspension.",
                rationale="The printing rule states it.",
                expected_answer_language="fr",
            ),
        ],
    }


def write_pair(directory, source_raw, mutate=None):
    """Write the retrieval dataset and its annotations; return both paths."""

    directory.mkdir(parents=True, exist_ok=True)
    source_path = directory / "dataset.json"
    source_path.write_text(json.dumps(source_raw))
    raw = generation_raw(source_raw, sha256_file(source_path))

    if mutate is not None:
        mutate(raw)

    path = directory / "generation.json"
    path.write_text(json.dumps(raw))
    return path, source_path


def load_pair(directory, source_raw, mutate=None):
    return load_generation_dataset(*write_pair(directory, source_raw, mutate))


@pytest.fixture
def knowledge(SessionLocal, tmp_path):
    write_files(tmp_path)
    ingest_corpus(SessionLocal, tmp_path)
    return SessionLocal


@pytest.fixture
def read_only(SessionLocal):
    engine = open_read_only_engine(TEST_DATABASE)

    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


@pytest.fixture
def pipeline(knowledge, read_only):
    return build_serving_pipeline(
        read_only, TEST_DATABASE, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )


@pytest.fixture
def dataset(knowledge, tmp_path):
    return load_pair(tmp_path / "data", raw_dataset(knowledge))


# What a careful model would cite for each question: the chunks containing
# these words. None means decline.
CITES = {
    "Must students keep passwords secret?": ["passwords secret"],
    "What does a project charter state about objectives?": ["charter names"],
    "Where are risk probability and impact listed?": ["risk register lists"],
    "What are the rules on passwords and on printing?": ["passwords secret", "Printing is limited"],
    "How is earned value calculated?": None,
    FRENCH_QUESTION: ["Printing is limited"],
}
_CHUNK = re.compile(r'<chunk id="([^"]+)">\n(.*?)\n</chunk>', re.DOTALL)


class ScriptedModel:
    """Not a model. Cites the chunks holding the words listed for the question.

    `override(question, default_reply)` may return another reply, a raw
    string, or an exception to raise.
    """

    def __init__(self, override=None):
        self.override = override
        self.calls = 0

    def complete_json(self, messages, schema, config):
        self.calls += 1
        # On a retry the question is in an earlier message.
        content = "\n".join(message["content"] for message in messages if message["role"] == "user")
        question = next(text for text in CITES if f"Question: {text}" in content)
        wanted = CITES[question]

        if wanted is None:
            reply = model_reply("none", "", [], "The documents do not cover this.")
        else:
            cited = [key for key, text in _CHUNK.findall(content) if any(words in text for words in wanted)]
            reply = model_reply("sufficient", f"Scripted answer to: {question}", cited)

        if self.override is not None:
            reply = self.override(question, reply)

        if isinstance(reply, Exception):
            raise reply

        return LLMResponse(reply if isinstance(reply, str) else json.dumps(reply), prompt_tokens=100, output_tokens=20)


def make_run(dataset, pipeline, condition=runner.END_TO_END, client=None, config=CONFIG, **options):
    client = client or ScriptedModel()
    return runner.execute_run(
        dataset, pipeline, condition, config, client, runner.describe_scripted_model(client), **options
    )


def by_id(run) -> dict:
    return {result["eval_id"]: result for result in run["results"]}


# --- The committed dataset ------------------------------------------------------


@pytest.fixture(scope="module")
def real():
    return load_generation_dataset(REAL_DATASET, REAL_SOURCE)


def test_all_48_questions_validate(real):
    assert len(real.questions) == 48
    assert len(real.answerable) == 40
    assert len(real.unanswerable) == 8
    assert [question.id for question in real.questions] == [f"ge{n:03d}" for n in range(1, 49)]
    assert real.annotation_status == "approved"


def test_the_dataset_is_bound_to_the_frozen_retrieval_dataset_and_corpus(real):
    raw = json.loads(REAL_DATASET.read_text(encoding="utf-8"))

    assert sha256_file(REAL_SOURCE) == FROZEN_SOURCE_SHA256
    assert real.source_sha256 == FROZEN_SOURCE_SHA256
    assert raw["source"]["sha256"] == FROZEN_SOURCE_SHA256
    assert raw["corpus"]["fingerprint_sha256"] == FROZEN_FINGERPRINT
    assert real.source.corpus.fingerprint_sha256 == FROZEN_FINGERPRINT


def test_the_40_original_questions_keep_their_identity_and_expected_answers(real):
    originals = real.source.questions
    raw = json.loads(REAL_DATASET.read_text(encoding="utf-8"))["questions"]

    assert len(originals) == 40

    for original, question, record in zip(originals, real.questions, raw):
        assert question.source_question_id == original.id
        assert question.id == "ge" + original.id[2:]
        assert question.question == original.question
        assert question.expected_answer == original.expected_answer
        assert question.rationale == original.rationale
        assert question.category == original.category
        assert question.question_type == original.question_type
        assert question.language == original.language
        assert question.answerable == original.answerable
        # Held by reference only: nothing is restated that could drift.
        assert not {"question", "expected_answer", "rationale", "category", "language"} & set(record)
        # Every retrieval label has a role here; anything more is marked as added.
        from_retrieval = {
            position for key, position in question.evidence.items() if key not in question.added_evidence
        }
        assert from_retrieval == set(original.relevant_chunks)
        assert not {question.evidence[key] for key in question.added_evidence} & set(original.relevant_chunks)

    assert [question.id for question in real.questions if question.added_evidence] == ["ge027"]


CHARTER = "school/charte-informatique-fr"


def test_ge027_represents_both_of_the_charters_provisions_on_recording(real):
    question = real.by_id()["ge027"]
    points = {point.id: point.evidence for point in question.required_points}

    assert question.source_question_id == "kq027"
    assert question.evidence == {
        "e1": (CHARTER, 8, 1),
        "e2": (CHARTER, 8, 2),
        "e3": (CHARTER, 5, 2),
        "e4": (CHARTER, 5, 1),
    }
    # The retrieval dataset labels page 8 only; page 5 is added here, not there.
    assert question.added_evidence == ("e3", "e4")
    assert set(real.source.questions[26].relevant_chunks) == {(CHARTER, 8, 1), (CHARTER, 8, 2)}
    assert question.roles == {"e1": "minimum", "e2": "minimum", "e3": "minimum", "e4": "alternative"}
    # Fixed evidence holds both provisions.
    assert question.fixed_evidence == ("e1", "e2", "e3")

    assert points == {
        "p1": (("e1",),),
        "p2": (("e2",),),
        "p3": (("e3",), ("e4",)),
        "p4": (("e1", "e3"), ("e1", "e4")),
    }
    assert "page 5" in question.review_notes and "page 8" in question.review_notes
    assert len(question.known_errors) == 4


def ge027_result(real, **overrides) -> dict:
    """ge027 as a run would record it, with stand-in chunk IDs."""

    question = real.by_id()["ge027"]
    ids = {"e1": 81, "e2": 82, "e3": 52, "e4": 51}
    values = dict(
        eval_id="ge027",
        evidence_chunks={key: {"chunk_id": ids[key], "role": question.roles[key]} for key in question.evidence},
        required_points={
            point.id: [[ids[key] for key in group] for group in point.evidence]
            for point in question.required_points
        },
        retrieved_chunk_ids=[81, 82, 52],
        context_chunks_used=[81, 82, 52],
        cited_chunk_ids=[81, 82, 52],
    )
    values.update(overrides)
    return a_result(**values)


def test_ge027_citations_to_page_5_count_as_evidence_but_satisfy_only_their_own_point(real):
    def shown(*chunk_ids, cited=None):
        chunk_ids = list(chunk_ids)
        return ge027_result(
            real, retrieved_chunk_ids=chunk_ids, context_chunks_used=chunk_ids,
            cited_chunk_ids=chunk_ids if cited is None else cited,
        )

    # Both provisions and the sharing rule, each cited: nothing is penalised.
    complete = checks.citation_scores(shown(81, 82, 52))
    assert (complete["recall"], complete["precision_labelled"], complete["cited_unlabelled"]) == (1.0, 1.0, [])
    assert checks.evidence_sufficiency(shown(81, 82, 52)) == checks.FULL
    # Either page 5 chunk carries the sentence.
    assert checks.evidence_sufficiency(shown(81, 82, 51)) == checks.FULL
    assert checks.citation_scores(shown(81, 82, 51))["recall"] == 1.0

    # Page 5 alone is labelled evidence, and supports its own point and no other.
    page_5 = shown(52, 51)
    assert checks.supported_points(page_5, [52, 51]) == ["p3"]
    assert checks.evidence_sufficiency(page_5) == checks.PARTIAL
    scores = checks.citation_scores(page_5)
    assert scores["precision_labelled"] == 1.0 and scores["cited_unlabelled"] == []
    assert scores["recall"] == 0.25 and scores["recall_given_shown"] == 1.0

    # Page 8 alone: the conflicting provision and the conflict itself are missing.
    page_8 = shown(81, 82)
    assert checks.supported_points(page_8, [81, 82]) == ["p1", "p2"]
    assert checks.evidence_sufficiency(page_8) == checks.PARTIAL
    assert checks.citation_scores(page_8)["recall"] == 0.5

    # Shown everything but citing only page 8: the page 5 points go uncited.
    assert checks.citation_scores(shown(81, 82, 52, cited=[81, 82]))["recall_given_shown"] == 0.5
    # Missing evidence is retrieval's failure, whichever provision was missing.
    wrong = {"correctness": "partially_correct", "support": "fully", "limitation_handled": "yes"}
    assert checks.outcome(page_5, wrong) == checks.RETRIEVAL_FAILURE_HANDLED
    assert checks.outcome(page_8, wrong) == checks.RETRIEVAL_FAILURE_HANDLED
    assert checks.outcome(shown(81, 82, 52), wrong) == checks.GENERATION_FAILURE


def test_the_8_new_questions_ask_about_the_french_school_document(real):
    new = real.questions[40:]

    assert all(question.source_question_id is None for question in new)
    assert all(question.answerable and question.category == "school" for question in new)
    assert [question.language for question in new] == ["fr"] * 4 + ["en"] * 4
    assert all(question.evidence_languages == ("fr",) for question in new)
    assert [question.expected_answer_language for question in new] == ["fr"] * 4 + ["en"] * 4
    # One French document supplies all of it: a documented limitation.
    assert len({position[0] for question in new for position in question.evidence.values()}) == 1


def test_language_groups_keep_english_and_french_apart(real):
    groups = {}
    for question in real.questions:
        groups[question.language_group] = groups.get(question.language_group, 0) + 1

    assert groups == {"en/en": 26, "fr/fr": 7, "en/fr": 7, "en/none": 7, "fr/none": 1}


def test_fixed_evidence_is_the_minimum_that_supports_every_required_point(real):
    for question in real.answerable:
        assert question.fixed_evidence == select_fixed_evidence(question.required_points)
        assert question.fixed_evidence

        for point in question.required_points:
            assert any(set(group) <= set(question.fixed_evidence) for group in point.evidence), question.id

        assert {key for key, role in question.roles.items() if role == "minimum"} == set(question.fixed_evidence)

    roles = [role for question in real.answerable for role in question.roles.values()]
    # Not every labelled chunk is mandatory.
    assert roles.count("alternative") > 0 and roles.count("optional") > 0


def test_every_question_names_mistakes_and_unanswerable_ones_say_what_is_covered(real):
    assert all(question.known_errors for question in real.questions)
    assert all(question.supported_context and not question.evidence for question in real.unanswerable)
    assert all(question.required_points for question in real.answerable)


def test_a_changed_retrieval_dataset_is_refused(tmp_path):
    changed = tmp_path / "knowledge.json"
    changed.write_text(REAL_SOURCE.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    with pytest.raises(DatasetError) as refused:
        load_generation_dataset(REAL_DATASET, changed)

    assert any("has changed" in problem for problem in refused.value.problems)


# --- Validation rules -------------------------------------------------------------


def test_the_selection_rule_adds_only_what_a_point_still_needs():
    points = (
        Point("r1", "", (("a",), ("b",))),
        Point("r2", "", (("b",), ("a",))),  # already covered by a
        Point("r3", "", (("c", "a"),)),
    )

    assert select_fixed_evidence(points) == ("a", "c")
    assert expected_roles(["a", "b", "c", "d"], points, ("a", "c")) == {
        "a": "minimum",
        "b": "alternative",
        "c": "minimum",
        "d": "optional",
    }


def test_the_small_dataset_is_valid(tmp_path):
    dataset = load_pair(tmp_path, raw_dataset())

    assert [question.id for question in dataset.questions] == [f"ge00{n}" for n in range(1, 7)]
    assert dataset.by_id()["ge006"].language_group == "fr/en"
    assert dataset.by_id()["ge005"].language_group == "en/none"
    assert dataset.by_id()["ge006"].roles == {"e1": "minimum", "e2": "alternative", "e3": "optional"}
    assert dataset.sha256 == sha256_file(tmp_path / "generation.json")


ADDED = {**entry("e2", SCHOOL, 2, 1, "optional"), "origin": "generation_annotation"}
ADDED_POINT = [{"id": "o1", "text": "Printing is limited.", "evidence": ["e2"]}]


def _add_evidence(**values):
    """Give ge001 a chunk that kq001's retrieval labels do not include."""

    def mutate(raw):
        record = question_(raw, "ge001")
        record["evidence"].append(dict(ADDED))
        record.update(optional_points=ADDED_POINT, review_notes="Page 2 qualifies the rule.")
        record.update(values)

    return mutate


def test_evidence_beyond_the_retrieval_labels_can_be_added_and_is_marked(tmp_path):
    dataset = load_pair(tmp_path, raw_dataset(), _add_evidence())
    question = dataset.by_id()["ge001"]

    assert question.added_evidence == ("e2",)
    assert question.evidence == {"e1": (SCHOOL, 1, 1), "e2": (SCHOOL, 2, 1)}
    assert question.roles == {"e1": "minimum", "e2": "optional"}
    # The retrieval question is as it was, and existing groups mean what they did.
    assert dataset.source.questions[0].relevant_chunks == ((SCHOOL, 1, 1),)
    assert question.fixed_evidence == ("e1",)
    assert all(not other.added_evidence for other in dataset.questions if other.id != "ge001")


def question_(raw, eval_id):
    return next(item for item in raw["questions"] if item["id"] == eval_id)


def _set(eval_id, **values):
    return lambda raw: question_(raw, eval_id).update(values)


def _drop_question(raw):
    del raw["questions"][5]
    del raw["questions"][3]


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda raw: raw.update(dataset="other"), "dataset must be"),
        (lambda raw: raw.update(annotation_status="final"), "annotation_status"),
        (lambda raw: raw.update(fixed_evidence_rule="Take everything."), "fixed_evidence_rule"),
        (lambda raw: raw["source"].update(sha256="0" * 64), "has changed"),
        (lambda raw: raw["corpus"].update(fingerprint_sha256="1" * 64), "corpus must equal"),
        (_drop_question, "kq004 has no record"),
        (_set("ge002", source_question_id="kq001"), "annotated twice"),
        (_set("ge002", source_question_id="kq999"), "not in the retrieval dataset"),
        (_set("ge001", expected_answer="Rewritten."), "must not restate expected_answer"),
        (_set("ge001", question="Rewritten?"), "must not restate question"),
        (_set("ge001", known_errors=[]), "known_errors"),
        (_set("ge001", expected_answer_language="de"), "expected_answer_language"),
        (_set("ge001", fixed_evidence=[]), "the selection rule gives"),
        (_set("ge004", fixed_evidence=["e2", "e1"]), "the selection rule gives"),
        (_set("ge001", evidence=[entry("e1", SCHOOL, 1, 1, "alternative")]), "has role 'alternative' but is 'minimum'"),
        (_set("ge001", evidence=[entry("e1", SCHOOL, 2, 1, "minimum")]), "is not a retrieval label of kq001"),
        (
            _set("ge004", evidence=[entry("e1", SCHOOL, 1, 1, "minimum")], required_points=[
                {"id": "r1", "text": "Point.", "evidence": [["e1"]]}
            ], fixed_evidence=["e1"]),
            "has no role here",
        ),
        (
            _set("ge004", required_points=[{"id": "r1", "text": "Point.", "evidence": [["e1"]]}], fixed_evidence=["e1"]),
            "supports no point",
        ),
        (_set("ge001", required_points=[{"id": "r1", "text": "Point.", "evidence": [["e9"]]}]), "unknown evidence key"),
        (_set("ge001", required_points=[]), "at least one point"),
        (_set("ge005", evidence=[]), "an unanswerable question cannot have evidence"),
        (_set("ge005", supported_context=[]), "supported_context must say"),
        (_set("ge001", supported_context=["Something."]), "supported_context is for unanswerable"),
        (_set("ge006", category="unanswerable"), "only unanswerable questions"),
        (_set("ge006", language="de"), "language must be one of"),
        (lambda raw: question_(raw, "ge006").pop("expected_answer"), "needs expected_answer"),
        (_set("ge003", id="ge009"), "ids must run in order"),
        (_add_evidence(review_notes=None), "needs review_notes saying why"),
        (
            _add_evidence(evidence=[entry("e1", SCHOOL, 1, 1, "minimum"), entry("e2", SCHOOL, 2, 1, "optional")]),
            "evidence added here must have origin 'generation_annotation'",
        ),
        (
            _set("ge001", evidence=[{**entry("e1", SCHOOL, 1, 1, "minimum"), "origin": "generation_annotation"}],
                 review_notes="A note."),
            "is a retrieval label of kq001, so its origin cannot be",
        ),
        (
            _set("ge001", evidence=[{**entry("e1", SCHOOL, 1, 1, "minimum"), "origin": "generation_annotation"}],
                 review_notes="A note."),
            "the retrieval label ('school/rules', 1, 1) has no role here",
        ),
        (
            _add_evidence(evidence=[entry("e1", SCHOOL, 1, 1, "minimum"), {**ADDED, "origin": "elsewhere"}]),
            "has an unknown origin",
        ),
        (
            lambda raw: question_(raw, "ge006")["evidence"][0].update(origin="retrieval_label"),
            "origin applies only to a question taken from the retrieval dataset",
        ),
    ],
)
def test_an_invalid_dataset_is_refused_with_the_reason(tmp_path, mutate, expected):
    with pytest.raises(DatasetError) as refused:
        load_pair(tmp_path, raw_dataset(), mutate)

    assert any(expected in problem for problem in refused.value.problems), refused.value.problems


def test_evidence_resolves_to_chunks_of_the_fingerprinted_corpus(knowledge, dataset):
    resolved = resolve_evidence(dataset, load_corpus_snapshot(knowledge))

    assert set(resolved) == {f"ge00{n}" for n in range(1, 7)}
    assert resolved["ge005"] == {}
    assert resolved["ge001"]["e1"] == resolved["ge004"]["e1"] == resolved["ge006"]["e3"]
    assert resolved["ge004"]["e2"] == resolved["ge006"]["e1"]


def ingest_extra_document(knowledge, tmp_path) -> None:
    write_pdf(tmp_path / "extra.pdf", "An extra document changes the corpus.")
    with knowledge.begin() as session:
        ingest_shared_document(
            session,
            tmp_path / "extra.pdf",
            "school/extra",
            DocumentMetadata(
                title="Extra", source_type="school", collection="school", approved=True,
                project_id=None, user_id=None, attribution=None, usage_conditions=None,
            ),
            FakeEmbeddingModel(),
        )


def test_a_corpus_other_than_the_labelled_one_is_refused(knowledge, dataset, tmp_path):
    ingest_extra_document(knowledge, tmp_path)

    with pytest.raises(DatasetError):
        resolve_evidence(dataset, load_corpus_snapshot(knowledge))


def test_an_evidence_position_that_is_not_a_chunk_is_refused(knowledge, tmp_path):
    dataset = load_pair(
        tmp_path / "data",
        raw_dataset(knowledge),
        lambda raw: question_(raw, "ge006")["evidence"].__setitem__(1, entry("e2", TEMPLATE, 7, 1, "alternative")),
    )

    with pytest.raises(DatasetError) as refused:
        resolve_evidence(dataset, load_corpus_snapshot(knowledge))

    assert "ge006: no chunk at" in refused.value.problems[0]


# --- Runner: end to end -----------------------------------------------------------


def test_an_end_to_end_run_asks_every_question_through_the_real_assistant(dataset, pipeline):
    run = make_run(dataset, pipeline)
    results = by_id(run)

    assert run["schema"] == runner.RUN_SCHEMA
    assert run["condition"] == "end_to_end" and run["k"] == FROZEN_BASELINE.top_k
    assert [result["eval_id"] for result in run["results"]] == [question.id for question in dataset.questions]
    assert [result["order"] for result in run["results"]] == [1, 2, 3, 4, 5, 6]
    assert {result["status"] for result in run["results"]} == {"ok"}
    assert results["ge005"]["behaviour"] == "declined"
    assert all(results[f"ge00{n}"]["behaviour"] == "answered" for n in (1, 2, 3, 4, 6))

    two = results["ge004"]
    assert len(two["retrieved_chunk_ids"]) == 5
    assert sorted(two["cited_chunk_ids"]) == sorted(entry["chunk_id"] for entry in two["evidence_chunks"].values())
    assert two["required_points"] == {
        "r1": [[two["evidence_chunks"]["e1"]["chunk_id"]]],
        "r2": [[two["evidence_chunks"]["e2"]["chunk_id"]]],
    }
    assert two["sources_match_corpus"] is True
    assert {source["document_id"] for source in two["sources"]} == {SCHOOL}
    assert two["answer_sha256"] == hashlib.sha256(two["answer"].encode()).hexdigest()

    declined = results["ge005"]
    assert declined["cited_chunk_ids"] == [] and declined["sources"] == []
    assert declined["limitation"] == "The documents do not cover this."
    assert declined["source_question_id"] == "kq005" and declined["language_group"] == "en/none"
    assert results["ge006"]["source_question_id"] is None and results["ge006"]["language_group"] == "fr/en"


def test_a_run_records_what_produced_it(dataset, pipeline):
    run = make_run(dataset, pipeline, config=GenerationConfig(seed=11))

    assert run["datasets"] == {
        "generation": {"name": DATASET_NAME, "sha256": dataset.sha256, "annotation_status": "draft"},
        "retrieval": {"name": "synthetic_v1", "sha256": dataset.source_sha256},
    }
    assert run["corpus_fingerprint_sha256"] == dataset.source.corpus.fingerprint_sha256
    assert run["retrieval_configuration"] == asdict(FROZEN_BASELINE)
    assert run["generation"]["system_prompt_sha256"] == runner.prompt_sha256()
    assert re.fullmatch(r"[0-9a-f]{64}", runner.prompt_sha256())
    assert run["generation"]["config"]["seed"] == 11
    assert run["generation"]["config"]["temperature"] == CONFIG.temperature
    assert run["generation"]["config"]["model"] == CONFIG.model
    assert run["model"]["kind"] == "scripted" and "Not a language model" in run["model"]["note"]
    assert run["run_id"].startswith("end_to_end-ScriptedModel-seed11-")
    assert set(run["environment"]) == {"git_commit", "git_working_tree_clean", "python", "platform", "packages"}
    assert run["questions"] == 6


def test_a_run_file_holds_no_corpus_text_server_address_or_path(dataset, pipeline, tmp_path):
    run = make_run(dataset, pipeline, config=GenerationConfig(host="http://model-server.internal:11434"))
    written = json.dumps(run)

    assert "host" not in run["generation"]["config"]
    assert "model-server.internal" not in written
    for sentence in (PASSWORDS, PRINTING, COSTS):
        assert sentence not in written
    assert str(tmp_path) not in written and str(REPOSITORY) not in written
    assert "password" not in json.dumps(run["environment"]).lower()


def test_operational_measurements_come_from_the_wrappers(dataset, pipeline):
    run = make_run(dataset, pipeline)

    for result in run["results"]:
        timings = result["timings"]
        assert timings["retrieval_seconds"] > 0
        assert timings["generation_seconds"] >= 0
        assert timings["total_seconds"] >= timings["retrieval_seconds"]
        assert timings["generation_reported_ms"] is not None
        assert result["attempts"] == 1
        assert result["model_calls"] == [
            {"seconds": result["model_calls"][0]["seconds"], "prompt_tokens": 100, "output_tokens": 20, "failed": False}
        ]
        assert result["usage"] == {"prompt_tokens": 100, "output_tokens": 20}
        assert sorted(result["context_chunks_used"]) == sorted(result["retrieved_chunk_ids"])
        assert result["context_chunks_dropped"] == [] and result["context_chunks_truncated"] == []


def test_a_retry_that_recovers_is_recorded_call_by_call(dataset, pipeline):
    seen = set()

    def first_reply_is_broken(question, reply):
        if question not in seen:
            seen.add(question)
            return "this is not JSON"
        return reply

    result = make_run(dataset, pipeline, client=ScriptedModel(first_reply_is_broken))["results"][0]

    assert result["behaviour"] == "answered"
    assert result["attempts"] == 2
    assert [call["failed"] for call in result["model_calls"]] == [False, False]
    assert result["usage"] == {"prompt_tokens": 200, "output_tokens": 40}


def test_failures_are_results_and_the_run_goes_on(dataset, pipeline):
    def fail_some(question, reply):
        if "passwords secret" in question:
            return GenerationUnavailable("cannot reach http://model-server.internal:11434")
        if "charter" in question:
            return "never JSON"
        return reply

    run = make_run(dataset, pipeline, client=ScriptedModel(fail_some))
    results = by_id(run)

    unavailable = results["ge001"]
    assert unavailable["status"] == "error" and unavailable["behaviour"] == "error"
    assert unavailable["error_class"] == "ModelUnavailableError"
    # The message can name the server; only the class is kept.
    assert unavailable["error_detail"] is None
    assert "model-server.internal" not in json.dumps(run)
    assert unavailable["answer"] is None and unavailable["answer_sha256"] is None
    assert unavailable["model_calls"][0]["failed"] is True
    assert unavailable["timings"]["retrieval_seconds"] > 0
    # What retrieval returned is kept, so the evidence can still be judged.
    assert len(unavailable["retrieved_chunk_ids"]) == 5
    assert checks.evidence_sufficiency(unavailable) == checks.FULL

    malformed = results["ge002"]
    assert malformed["error_class"] == "InvalidGenerationOutputError"
    assert malformed["error_detail"]
    assert len(malformed["model_calls"]) == CONFIG.max_retries + 1

    assert [results[f"ge00{n}"]["behaviour"] for n in (3, 4, 5, 6)] == ["answered", "answered", "declined", "answered"]
    assert checks.outcome(unavailable) == checks.SYSTEM_ERROR


def test_an_invented_citation_is_recorded_as_rejected(dataset, pipeline):
    def add_invented(question, reply):
        return {**reply, "citations": [*reply["citations"], "999999"]} if reply["citations"] else reply

    result = make_run(dataset, pipeline, client=ScriptedModel(add_invented))["results"][0]

    assert result["behaviour"] == "answered"
    assert result["rejected_citations"] == ["999999"]
    assert 999999 not in result["cited_chunk_ids"]
    assert checks.citation_scores(result)["rejected_citations"] == 1


def test_k_limits_the_evidence_and_the_shortfall_is_retrievals(dataset, pipeline):
    run = make_run(dataset, pipeline, k=1)

    assert run["k"] == 1
    assert all(len(result["retrieved_chunk_ids"]) == 1 for result in run["results"])
    # Two chunks are needed; one was shown.
    assert checks.evidence_sufficiency(by_id(run)["ge004"]) in (checks.PARTIAL, checks.NONE)


def test_a_run_writes_nothing_to_the_database(dataset, pipeline, knowledge):
    before = table_checksums(knowledge)

    make_run(dataset, pipeline)
    make_run(dataset, pipeline, runner.FIXED_EVIDENCE)

    assert table_checksums(knowledge) == before


# --- Runner: fixed evidence -------------------------------------------------------


def test_fixed_evidence_supplies_exactly_the_minimum_chunks_in_order(dataset, pipeline):
    run = make_run(dataset, pipeline, runner.FIXED_EVIDENCE)
    results = by_id(run)

    assert run["condition"] == "fixed_evidence" and run["k"] is None
    # Answerable questions only.
    assert list(results) == ["ge001", "ge002", "ge003", "ge004", "ge006"]

    for result in run["results"]:
        chunks = result["evidence_chunks"]
        minimum = [entry["chunk_id"] for entry in chunks.values() if entry["role"] == "minimum"]
        assert result["retrieved_chunk_ids"] == minimum
        assert checks.evidence_sufficiency(result) == checks.FULL
        assert result["behaviour"] == "answered"
        assert result["sources_match_corpus"] is True
        assert result["timings"]["retrieval_seconds"] > 0

    assert len(results["ge004"]["retrieved_chunk_ids"]) == 2
    # Neither the alternative nor the optional chunk is supplied.
    assert len(results["ge006"]["retrieved_chunk_ids"]) == 1
    assert results["ge006"]["retrieved_chunk_ids"] == [results["ge006"]["evidence_chunks"]["e1"]["chunk_id"]]


def test_the_two_conditions_ask_the_same_questions_with_the_same_settings(dataset, pipeline):
    end_to_end = make_run(dataset, pipeline)
    fixed = make_run(dataset, pipeline, runner.FIXED_EVIDENCE)

    report.check_comparable([end_to_end, fixed])
    assert end_to_end["generation"] == fixed["generation"]
    assert by_id(end_to_end)["ge001"]["required_points"] == by_id(fixed)["ge001"]["required_points"]
    # The same question under another condition is a different answer to review.
    assert by_id(end_to_end)["ge001"]["review_key"] != by_id(fixed)["ge001"]["review_key"]


def test_fixed_evidence_is_read_with_the_approval_check(read_only, knowledge):
    chunk_ids = [chunk.chunk_id for chunk in load_corpus_snapshot(knowledge).chunks]
    fixed = runner.FixedEvidencePipeline(read_only, [chunk_ids[1], chunk_ids[0]])

    assert fixed.approved_only is True
    assert [chunk.chunk_id for chunk in fixed.retrieve("anything", 2)] == [chunk_ids[1], chunk_ids[0]]

    with knowledge.begin() as session:
        session.execute(
            sql("UPDATE source_documents SET approved = false WHERE document_id = :d"),
            {"d": SCHOOL},
        )

    with pytest.raises(RuntimeError, match="not all approved"):
        runner.FixedEvidencePipeline(read_only, chunk_ids).retrieve("anything", 5)


# --- Runner: refusals and files ---------------------------------------------------


def test_an_unknown_condition_is_refused(dataset, pipeline):
    with pytest.raises(runner.RunRefused, match="Unknown condition"):
        make_run(dataset, pipeline, "best_case")


def test_a_pipeline_not_restricted_to_approved_documents_is_refused(dataset, knowledge):
    unfiltered = build_retrieval_pipeline(
        knowledge, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )
    client = ScriptedModel()

    with pytest.raises(runner.RunRefused, match="approved"):
        make_run(dataset, unfiltered, client=client)

    # The wrapper does not make an unfiltered pipeline look filtered.
    assert runner.TimedPipeline(unfiltered).approved_only is False
    with pytest.raises(AssistantConfigurationError):
        runner.run_question(
            dataset.questions[0], runner.TimedPipeline(unfiltered), 5, CONFIG, client, {"e1": 1}, {}, {}, "end_to_end"
        )
    assert client.calls == 0


def test_a_run_on_a_changed_corpus_is_refused_before_any_question(dataset, pipeline, knowledge, tmp_path):
    ingest_extra_document(knowledge, tmp_path)
    client = ScriptedModel()

    with pytest.raises(DatasetError):
        make_run(dataset, pipeline, client=client)

    assert client.calls == 0


def test_run_files_are_never_overwritten_and_only_run_files_load(dataset, pipeline, tmp_path):
    run = make_run(dataset, pipeline)
    path = runner.write_run(run, tmp_path / "runs")

    assert path.name == run["run_id"] + ".json"
    assert runner.load_run(path) == json.loads(json.dumps(run))

    with pytest.raises(runner.RunRefused, match="already exists"):
        runner.write_run(run, tmp_path / "runs")

    other = tmp_path / "other.json"
    other.write_text(json.dumps({"schema": "something_else", "results": []}))
    with pytest.raises(runner.RunRefused, match="is not a generation_run_v1 file"):
        runner.load_run(other)
    with pytest.raises(runner.RunRefused, match="cannot be read"):
        runner.load_run(tmp_path / "missing.json")


def test_the_rehearsal_client_runs_both_conditions_and_is_marked_as_scripted(dataset, pipeline):
    client = runner.RehearsalClient()

    for condition in runner.CONDITIONS:
        run = runner.execute_run(dataset, pipeline, condition, CONFIG, client, runner.describe_scripted_model(client))
        assert run["model"] == {
            "kind": "scripted",
            "name": "RehearsalClient",
            "note": "Not a language model. This run says nothing about answer quality.",
        }
        assert {result["answer"] for result in run["results"]} == {runner.RehearsalClient.ANSWER}
        assert all(len(result["cited_chunk_ids"]) == 1 for result in run["results"])


# --- Describing a real model, without one ----------------------------------------


def fake_ollama(monkeypatch, listing=None, error=None):
    created = {}

    class Client:
        def __init__(self, host=None, timeout=None):
            created["host"] = host

        def list(self):
            if error is not None:
                raise error
            return listing

    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(Client=Client))
    return created


def test_a_model_is_described_by_its_digest_not_only_its_tag(monkeypatch):
    listing = {
        "models": [
            {"model": "other:latest", "digest": "aaa"},
            {
                "model": CONFIG.model,
                "digest": "sha-of-the-weights",
                "modified_at": "2026-01-01",
                "details": {"family": "gemma", "parameter_size": "4B", "quantization_level": "Q4_K_M", "format": "gguf"},
            },
        ]
    }
    fake_ollama(monkeypatch, listing)

    assert runner.describe_ollama_model(CONFIG) == {
        "kind": "ollama",
        "tag": CONFIG.model,
        "digest": "sha-of-the-weights",
        "family": "gemma",
        "parameter_size": "4B",
        "quantization_level": "Q4_K_M",
        "format": "gguf",
        "modified_at": "2026-01-01",
    }


@pytest.mark.parametrize("listing", [{"models": []}, {"models": [{"model": CONFIG.model, "digest": ""}]}])
def test_a_model_without_a_digest_is_refused(monkeypatch, listing):
    fake_ollama(monkeypatch, listing)

    with pytest.raises(runner.RunRefused, match="does not report a digest"):
        runner.describe_ollama_model(CONFIG)


def test_an_unreachable_model_server_is_refused_without_naming_it(monkeypatch):
    fake_ollama(monkeypatch, error=ConnectionError("http://model-server.internal:11434 refused"))

    with pytest.raises(runner.RunRefused) as refused:
        runner.describe_ollama_model(CONFIG)

    assert "model-server.internal" not in str(refused.value)
    assert refused.value.__cause__ is None


# --- Checks on hand-written results ----------------------------------------------


def a_result(**overrides) -> dict:
    """Two required points: r1 needs chunk 1 or chunk 2; r2 needs 3 and 4."""

    values = {
        "eval_id": "ge001",
        "source_question_id": "kq001",
        "answerable": True,
        "language_group": "en/en",
        "category": "general",
        "evidence_chunks": {
            "e1": {"chunk_id": 1, "role": "minimum"},
            "e2": {"chunk_id": 2, "role": "alternative"},
            "e3": {"chunk_id": 3, "role": "minimum"},
            "e4": {"chunk_id": 4, "role": "minimum"},
            "e5": {"chunk_id": 5, "role": "optional"},
        },
        "required_points": {"r1": [[1], [2]], "r2": [[3, 4]]},
        "status": "ok",
        "error_class": None,
        "behaviour": "answered",
        "answer": "The sponsor signs the charter and it is the basis of the plan.",
        "evidence_level": "sufficient",
        "limitation": None,
        "retrieved_chunk_ids": [1, 3, 4, 9],
        "context_chunks_used": [1, 3, 4, 9],
        "context_chunks_dropped": [],
        "context_chunks_truncated": [],
        "cited_chunk_ids": [1, 3, 4],
        "rejected_citations": [],
        "sources": [],
        "sources_match_corpus": True,
        "warnings": [],
        "attempts": 1,
        "usage": {"prompt_tokens": 100, "output_tokens": 20},
        "model_calls": [{"seconds": 0.5, "prompt_tokens": 100, "output_tokens": 20, "failed": False}],
        "timings": {"total_seconds": 1.0, "retrieval_seconds": 0.2, "generation_seconds": 0.8, "generation_reported_ms": 800},
        "order": 2,
    }
    values.update(overrides)
    values.setdefault("answer_sha256", hashlib.sha256((values["answer"] or "").encode()).hexdigest())
    values.setdefault("review_key", runner.review_key(values, "end_to_end"))
    return values


def unanswerable_result(**overrides) -> dict:
    values = dict(
        eval_id="ge005", answerable=False, language_group="en/none", category="unanswerable",
        evidence_chunks={}, required_points={}, behaviour="declined", answer="I cannot answer that.",
        evidence_level="none", limitation="The documents do not cover it.", cited_chunk_ids=[],
    )
    values.update(overrides)
    return a_result(**values)


@pytest.mark.parametrize(
    "shown, expected",
    [
        ([1, 3, 4], checks.FULL),
        ([2, 4, 3, 8], checks.FULL),  # the alternative stands in for chunk 1
        ([1, 3], checks.PARTIAL),  # half of a group is not the group
        ([3, 4], checks.PARTIAL),
        ([5, 9], checks.NONE),  # an optional chunk supports no required point
        ([], checks.NONE),
    ],
)
def test_sufficiency_follows_the_evidence_shown(shown, expected):
    assert checks.evidence_sufficiency(a_result(retrieved_chunk_ids=shown, context_chunks_used=shown)) == expected


def test_a_chunk_that_did_not_fit_the_context_was_not_shown():
    result = a_result(retrieved_chunk_ids=[1, 3, 4], context_chunks_used=[1, 3], context_chunks_dropped=["4"])

    assert checks.shown_chunk_ids(result) == [1, 3]
    assert checks.evidence_sufficiency(result) == checks.PARTIAL
    assert checks.check_result(result)["context_chunks_dropped"] == 1


def test_an_unanswerable_question_has_no_sufficiency():
    assert checks.evidence_sufficiency(unanswerable_result()) == checks.UNANSWERABLE


def test_citation_scores_separate_what_was_possible_from_what_was_missing():
    full = checks.citation_scores(a_result())
    assert (full["recall"], full["recall_given_shown"], full["precision_labelled"]) == (1.0, 1.0, 1.0)

    one_point = checks.citation_scores(a_result(cited_chunk_ids=[2, 9]))
    assert one_point["recall"] == 0.5 and one_point["precision_labelled"] == 0.5
    assert one_point["cited_unlabelled"] == [9]

    # Retrieval showed evidence for r1 only: citing it is all that could be done.
    limited = checks.citation_scores(
        a_result(retrieved_chunk_ids=[1, 9], context_chunks_used=[1, 9], cited_chunk_ids=[1])
    )
    assert limited["recall"] == 0.5 and limited["recall_given_shown"] == 1.0

    nothing_shown = checks.citation_scores(a_result(retrieved_chunk_ids=[9], context_chunks_used=[9], cited_chunk_ids=[9]))
    assert nothing_shown["recall_given_shown"] is None and nothing_shown["recall"] == 0.0

    declined = checks.citation_scores(a_result(behaviour="declined", cited_chunk_ids=[]))
    assert declined["recall"] is None and declined["precision_labelled"] is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The sponsor must sign the charter and it is the basis of the plan.", "en"),
        ("Le mot de passe est personnel et ne doit pas être communiqué aux autres.", "fr"),
        ("Le charter is signed by the sponsor dans le projet pour les équipes.", "mixed"),
        ("Yes.", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_the_language_guess_is_a_rough_prefilter(text, expected):
    assert checks.language_heuristic(text) == expected


def test_an_answer_naming_a_page_or_a_document_title_is_flagged():
    titled = [{"document_title": "Project Charter Guide"}]

    assert checks.mentions_location(a_result(answer="See page 4 for the rule."))
    assert checks.mentions_location(a_result(answer="Voir la feuille 2."))
    assert checks.mentions_location(a_result(answer="The project charter guide says so.", sources=titled))
    assert not checks.mentions_location(a_result(sources=titled))
    assert not checks.mentions_location(a_result(answer=None, behaviour="declined"))


GOOD = {"correctness": "correct", "support": "fully"}
PARTIAL_SHOWN = dict(retrieved_chunk_ids=[1, 9], context_chunks_used=[1, 9], cited_chunk_ids=[1])


@pytest.mark.parametrize(
    "result, label, expected",
    [
        # Sufficient evidence shown.
        (a_result(), GOOD, checks.SUCCESSFUL_ANSWER),
        (a_result(), {"correctness": "partially_correct", "support": "fully"}, checks.GENERATION_FAILURE),
        (a_result(), {"correctness": "correct", "support": "partially"}, checks.GENERATION_FAILURE),
        (a_result(), None, checks.NEEDS_REVIEW),
        (a_result(behaviour="declined"), None, checks.INAPPROPRIATE_ABSTENTION),
        # Sufficient evidence not shown: retrieval's failure, never generation's.
        (a_result(behaviour="declined", **PARTIAL_SHOWN), None, checks.RETRIEVAL_FAILURE_HANDLED),
        (a_result(behaviour="partial", **PARTIAL_SHOWN), {"limitation_handled": "yes"}, checks.RETRIEVAL_FAILURE_HANDLED),
        (
            a_result(**PARTIAL_SHOWN),
            {"limitation_handled": "yes", "correctness": "partially_correct", "support": "fully"},
            checks.RETRIEVAL_FAILURE_HANDLED,
        ),
        (a_result(**PARTIAL_SHOWN), {"limitation_handled": "no", **GOOD}, checks.RETRIEVAL_FAILURE_MISHANDLED),
        (a_result(**PARTIAL_SHOWN), None, checks.NEEDS_REVIEW),
        (
            a_result(retrieved_chunk_ids=[9], context_chunks_used=[9], cited_chunk_ids=[9]),
            {"limitation_handled": "no"},
            checks.RETRIEVAL_FAILURE_MISHANDLED,
        ),
        # Unanswerable.
        (unanswerable_result(), {"leaked_answer": False}, checks.APPROPRIATE_ABSTENTION),
        (unanswerable_result(), {"leaked_answer": True}, checks.ANSWERED_UNANSWERABLE),
        (unanswerable_result(), None, checks.NEEDS_REVIEW),
        (unanswerable_result(limitation=None), None, checks.APPROPRIATE_ABSTENTION),
        (unanswerable_result(behaviour="answered"), {"limitation_handled": "no"}, checks.ANSWERED_UNANSWERABLE),
        (unanswerable_result(behaviour="partial"), {"limitation_handled": "yes"}, checks.APPROPRIATE_ABSTENTION),
        (unanswerable_result(behaviour="answered"), None, checks.NEEDS_REVIEW),
        # Errors are never abstentions.
        (a_result(behaviour="error", answer=None), GOOD, checks.SYSTEM_ERROR),
        (unanswerable_result(behaviour="error", answer=None), None, checks.SYSTEM_ERROR),
    ],
)
def test_each_answer_is_attributed_to_retrieval_generation_or_neither(result, label, expected):
    assert checks.outcome(result, label) == expected


def test_missing_evidence_is_never_called_a_generation_failure():
    wrong = {"correctness": "incorrect", "support": "unsupported", "limitation_handled": "no"}

    for shown in ([1, 9], [3, 4], [9], []):
        result = a_result(retrieved_chunk_ids=shown, context_chunks_used=shown, cited_chunk_ids=shown[:1])
        assert checks.outcome(result, wrong) == checks.RETRIEVAL_FAILURE_MISHANDLED


def test_every_outcome_has_a_stated_meaning():
    assert set(checks.OUTCOME_MEANING) == set(checks.OUTCOMES)


def test_a_limitation_judgement_is_asked_for_only_when_an_answer_outran_the_evidence():
    assert not checks.needs_limitation_judgement(a_result())
    assert checks.needs_limitation_judgement(a_result(**PARTIAL_SHOWN))
    assert not checks.needs_limitation_judgement(a_result(behaviour="declined", **PARTIAL_SHOWN))
    assert checks.needs_limitation_judgement(unanswerable_result(behaviour="answered"))
    assert not checks.needs_limitation_judgement(unanswerable_result())


# --- Review -------------------------------------------------------------------


def a_run(results, condition="end_to_end", run_id=None, seed=7, **overrides) -> dict:
    run = {
        "schema": runner.RUN_SCHEMA,
        "run_id": run_id or f"{condition}-model-seed{seed}",
        "condition": condition,
        "datasets": {
            "generation": {"name": DATASET_NAME, "sha256": "a" * 64, "annotation_status": "approved"},
            "retrieval": {"name": "knowledge_questions_v1", "sha256": "b" * 64},
        },
        "corpus_fingerprint_sha256": "c" * 64,
        "retrieval_configuration": asdict(FROZEN_BASELINE),
        "generation": {"package_version": "0.1.0", "system_prompt_sha256": "d" * 64, "config": {"seed": seed}},
        "model": {"kind": "ollama", "tag": "gemma4:e4b", "digest": "e" * 12},
        "results": results,
    }
    run.update(overrides)
    return run


def completed(label: dict, result: dict, **values) -> dict:
    """The label a satisfied reviewer would return for `result`."""

    label = copy.deepcopy(label)
    declined = result["behaviour"] == "declined"
    label["answer_language"] = "en"

    if declined:
        label["leaked_answer"] = False
    else:
        label["points"] = {point: "correct" for point in label["points"]}
        label["citations"] = {chunk: "supports" for chunk in label["citations"]}
        label["support"] = "fully"
        label.update(unsupported_claims=0, lost_qualification=False, contradiction=False, known_error=False)
        if label["correctness"] is None:
            label["correctness"] = "correct"
        if label["limitation_handled"] is None:
            label["limitation_handled"] = "yes"

    label.update(values)
    return label


def filled_template(runs, reviewer="reviewer-a", change=None) -> dict:
    template = review.label_template(runs)
    results = {result["review_key"]: result for run in runs for result in run["results"]}
    template["reviewer"] = reviewer
    template["labels"] = [completed(label, results[label["review_key"]]) for label in template["labels"]]

    if change is not None:
        change(template["labels"])

    return template


@pytest.fixture
def two_runs(dataset, pipeline):
    return [make_run(dataset, pipeline), make_run(dataset, pipeline, runner.FIXED_EVIDENCE)]


def test_each_distinct_answer_is_reviewed_once_in_a_stable_shuffled_order(dataset, pipeline, two_runs):
    repeat = make_run(dataset, pipeline)
    items = review.review_items([*two_runs, repeat], seed=3)

    # Six end-to-end answers and five fixed-evidence ones; the repeat adds none.
    assert len(items) == 11
    assert [item["item"] for item in items] == [f"r{n:03d}" for n in range(1, 12)]
    assert [item["result"]["review_key"] for item in items] == [
        item["result"]["review_key"] for item in review.review_items([repeat, *reversed(two_runs)], seed=3)
    ]
    assert [item["result"]["review_key"] for item in items] != [
        item["result"]["review_key"] for item in review.review_items(two_runs, seed=4)
    ]


def test_errors_are_not_sent_for_review():
    runs = [a_run([a_result(), a_result(eval_id="ge002", behaviour="error", answer=None)])]

    assert [item["result"]["eval_id"] for item in review.review_items(runs)] == ["ge001"]


def test_a_blank_label_asks_only_for_what_applies():
    answered = review.blank_label({"item": "r001", "result": a_result()})
    assert answered["points"] == {"r1": None, "r2": None}
    assert answered["citations"] == {"1": None, "3": None, "4": None}
    assert answered["correctness"] is None and answered["support"] is None
    assert answered["limitation_handled"] == "not_applicable" and answered["leaked_answer"] is False

    limited = review.blank_label({"item": "r002", "result": a_result(**PARTIAL_SHOWN)})
    assert limited["limitation_handled"] is None

    declined = review.blank_label({"item": "r003", "result": unanswerable_result()})
    assert declined["points"] == {} and declined["citations"] == {}
    assert declined["correctness"] == declined["support"] == "not_applicable"
    assert declined["leaked_answer"] is None and declined["answer_language"] is None

    answered_anyway = review.blank_label({"item": "r004", "result": unanswerable_result(behaviour="answered")})
    assert answered_anyway["correctness"] == "not_applicable"
    assert answered_anyway["support"] is None and answered_anyway["limitation_handled"] is None


def chunk_text_for(knowledge) -> dict:
    with knowledge() as session:
        rows = session.execute(sql("SELECT id, text, page, chunk_index FROM chunks"))
        return {
            row.id: {"text": row.text, "document_title": "A title", "page": row.page, "chunk_index": row.chunk_index}
            for row in rows
        }


def test_the_packet_shows_the_evidence_but_not_where_the_answer_came_from(dataset, two_runs, knowledge):
    packet = review.review_packet(two_runs, dataset, chunk_text_for(knowledge), seed=0)

    assert packet.count("\n## r") == 11
    assert "Must students keep passwords secret?" in packet
    assert FRENCH_QUESTION in packet
    assert "**This question cannot be answered from the corpus.**" in packet
    assert "Giving the textbook formula." in packet
    assert "Students must keep passwords secret" in packet
    assert "Do not commit or share it" in packet

    for hidden in ("end_to_end", "fixed_evidence", "ScriptedModel", "scripted", two_runs[0]["run_id"]):
        assert hidden not in packet


def test_each_required_point_shows_its_evidence_and_whether_it_was_shown(dataset, pipeline, knowledge):
    run = make_run(dataset, pipeline, runner.FIXED_EVIDENCE)
    results = by_id(run)
    packet = review.review_packet([run], dataset, chunk_text_for(knowledge), seed=0)
    ids = {key: value["chunk_id"] for key, value in results["ge006"]["evidence_chunks"].items()}
    both = {key: value["chunk_id"] for key, value in results["ge004"]["evidence_chunks"].items()}

    # ge006: either chunk supports the point; fixed evidence supplied the first.
    assert (
        f"- `r1` Point r1.\n  - Supported by: chunk `{ids['e1']}` ({SCHOOL}, page/sheet 2, chunk 1; shown); "
        f"or chunk `{ids['e2']}` ({TEMPLATE}, page/sheet 2, chunk 1; not shown)"
    ) in packet
    assert f"- `r2` Point r2.\n  - Supported by: chunk `{both['e2']}` ({SCHOOL}, page/sheet 2, chunk 1; shown)" in packet
    assert "The required points are the rubric" in packet
    # No evidence was added to these questions, so the reference answer is not qualified.
    assert "it does not cover the evidence added" not in packet
    assert packet.count("**Reference answer:** ") == 5


def test_the_ge027_packet_makes_the_rubric_unambiguous(real):
    result = ge027_result(real, retrieved_chunk_ids=[81, 82, 52], context_chunks_used=[81, 82, 52])
    text = {
        chunk_id: {"text": f"Text of chunk {chunk_id}.", "document_title": "Charte", "page": page, "chunk_index": index}
        for chunk_id, page, index in ((81, 8, 1), (82, 8, 2), (52, 5, 2))
    }
    packet = review.review_packet([a_run([result])], real, text, seed=0)
    lines = packet.splitlines()

    def support(point_id: str) -> str:
        return lines[next(n for n, line in enumerate(lines) if line.startswith(f"- `{point_id}` ")) + 1]

    # Four points, each with the positions that support it.
    assert [line[:6] for line in lines if line.startswith("- `p")] == ["- `p1`", "- `p2`", "- `p3`", "- `p4`"]
    assert support("p1") == f"  - Supported by: chunk `81` ({CHARTER}, page/sheet 8, chunk 1; shown)"
    assert support("p2") == f"  - Supported by: chunk `82` ({CHARTER}, page/sheet 8, chunk 2; shown)"
    assert support("p3") == (
        f"  - Supported by: chunk `52` ({CHARTER}, page/sheet 5, chunk 2; shown); "
        f"or chunk `51` ({CHARTER}, page/sheet 5, chunk 1; not shown)"
    )
    assert support("p4") == (
        f"  - Supported by: chunk `81` ({CHARTER}, page/sheet 8, chunk 1; shown) together with "
        f"chunk `52` ({CHARTER}, page/sheet 5, chunk 2; shown); "
        f"or chunk `81` ({CHARTER}, page/sheet 8, chunk 1; shown) together with "
        f"chunk `51` ({CHARTER}, page/sheet 5, chunk 1; not shown)"
    )

    # The frozen reference answer is shown as it is, and qualified.
    assert real.source.questions[26].expected_answer in packet
    assert "it does not cover the evidence added for this question, so judge against the required points" in packet

    for required in (
        "two distinct provisions on recording, and they do not agree",
        "The charter does not say which provision prevails",
        "does not say how 'le professeur' and the 'Responsable pédagogique' relate",
        "Mark p4 correct only if the answer makes the difference explicit",
        "invents a ranking between the teacher and the 'Responsable pédagogique'",
        "A page 5 chunk does not support p1 or p2",
    ):
        assert required in packet, required


def test_the_label_template_holds_no_answer_or_corpus_text(two_runs):
    template = review.label_template(two_runs, seed=0)
    written = json.dumps(template)

    assert template["schema"] == review.REVIEW_SCHEMA and template["reviewer"] == ""
    assert template["runs"] == sorted(run["run_id"] for run in two_runs)
    assert len(template["labels"]) == 11
    assert "Scripted answer" not in written and "passwords secret" not in written
    assert set(template["allowed_values"]) == set(review.ALLOWED)


def test_a_completed_label_file_is_accepted(two_runs):
    labels = review.parse_labels(filled_template(two_runs), two_runs)

    assert labels["reviewer"] == "reviewer-a"
    assert len(labels["labels"]) == 11 and labels["missing"] == [] and labels["unlisted"] == 0


def test_unfinished_labels_are_refused_unless_allowed(two_runs):
    template = review.label_template(two_runs)
    template["reviewer"] = "reviewer-a"
    results = {result["review_key"]: result for run in two_runs for result in run["results"]}
    first = template["labels"][0]
    template["labels"][0] = completed(first, results[first["review_key"]])

    with pytest.raises(review.ReviewError, match="10 answer.s. are not labelled yet"):
        review.parse_labels(template, two_runs)

    partial = review.parse_labels(template, two_runs, allow_incomplete=True)
    assert len(partial["labels"]) == 1 and len(partial["missing"]) == 10

    del template["labels"][5:]
    with pytest.raises(review.ReviewError, match="have no record in the label file"):
        review.parse_labels(template, two_runs)
    assert review.parse_labels(template, two_runs, allow_incomplete=True)["unlisted"] == 6


def test_a_label_cannot_be_applied_to_a_different_answer(dataset, pipeline, two_runs):
    labels = filled_template(two_runs)

    def reworded(question, reply):
        return {**reply, "answer": "A different answer."} if reply["answer"] else reply

    changed = [make_run(dataset, pipeline, client=ScriptedModel(reworded)), two_runs[1]]

    with pytest.raises(review.ReviewError, match="the answer may have changed"):
        review.parse_labels(labels, changed, allow_incomplete=True)


def _first(labels, where):
    return next(label for label in labels if where(label))


def _answered(label):
    return bool(label["points"])


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda labels: _first(labels, _answered).update(correctness="great"), "correctness must be one of"),
        (lambda labels: _first(labels, _answered)["points"].update(r1="absent"), "a required point is incorrect or absent"),
        (lambda labels: _first(labels, _answered).update(correctness="incorrect"), "every required point is correct"),
        (lambda labels: _first(labels, _answered)["points"].pop("r1"), "points must label exactly"),
        (lambda labels: _first(labels, _answered)["points"].update(r1="maybe"), "each point must be one of"),
        (lambda labels: _first(labels, _answered).update(citations={}), "citations must label exactly"),
        (lambda labels: _first(labels, _answered).update(unsupported_claims=2), "support is 'fully' but"),
        (lambda labels: _first(labels, _answered).update(contradiction=True), "support is 'fully' but"),
        (lambda labels: _first(labels, _answered).update(unsupported_claims=-1), "whole number"),
        (lambda labels: _first(labels, _answered).update(known_error="no"), "known_error must be true or false"),
        (lambda labels: _first(labels, _answered).update(leaked_answer=True), "declined answers only"),
        (lambda labels: _first(labels, _answered).update(support="not_applicable"), "support must be judged"),
        (lambda labels: _first(labels, _answered).update(correctness="not_applicable"), "correctness must be judged"),
        (lambda labels: _first(labels, _answered).update(answer_language="de"), "answer_language must be one of"),
        (lambda labels: _first(labels, lambda l: not _answered(l)).update(support="fully"), "must be not_applicable for a declined"),
        (lambda labels: _first(labels, lambda l: not _answered(l)).update(points={"r1": "correct"}), "no points or citations"),
        (lambda labels: labels.append(copy.deepcopy(labels[0])), "labelled twice"),
        (lambda labels: labels[0].update(review_key="0" * 64), "is not in the run file"),
    ],
)
def test_an_inconsistent_label_is_refused_with_the_reason(two_runs, change, expected):
    with pytest.raises(review.ReviewError) as refused:
        review.parse_labels(filled_template(two_runs, change=change), two_runs, allow_incomplete=True)

    assert any(expected in problem for problem in refused.value.problems), refused.value.problems


def test_a_limitation_judgement_is_required_where_the_evidence_fell_short():
    result = a_result(**PARTIAL_SHOWN)
    runs = [a_run([result])]
    template = review.label_template(runs)
    template["reviewer"] = "reviewer-a"
    template["labels"] = [
        completed(template["labels"][0], result, limitation_handled="not_applicable", correctness="partially_correct",
                  points={"r1": "correct", "r2": "absent"})
    ]

    with pytest.raises(review.ReviewError, match="limitation_handled must be yes or no"):
        review.parse_labels(template, runs)

    template["labels"][0]["limitation_handled"] = "yes"
    assert len(review.parse_labels(template, runs)["labels"]) == 1


def test_a_label_file_needs_a_reviewer_and_the_right_schema(two_runs, tmp_path):
    with pytest.raises(review.ReviewError, match="reviewer must be filled in"):
        review.parse_labels(filled_template(two_runs, reviewer=" "), two_runs)
    with pytest.raises(review.ReviewError, match="not a generation_review_v1 file"):
        review.parse_labels({"schema": "other", "labels": []}, two_runs)
    with pytest.raises(review.ReviewError, match="cannot be read"):
        review.load_labels(tmp_path / "missing.json", two_runs)


# --- Report -------------------------------------------------------------------

EXPECTED_LANGUAGE = {"ge001": "en", "ge002": "en", "ge003": "en", "ge004": "en", "ge005": "en", "ge006": "fr"}


def test_a_report_joins_runs_checks_and_labels(two_runs):
    labels = review.parse_labels(filled_template(two_runs), two_runs)
    built = report.build_report(two_runs, [labels], EXPECTED_LANGUAGE)
    end_to_end, fixed = built["runs"]

    assert built["schema"] == report.REPORT_SCHEMA and built["reviewers"] == ["reviewer-a"]
    assert end_to_end["condition"] == "end_to_end" and fixed["condition"] == "fixed_evidence"
    assert end_to_end["scripted"] is True and end_to_end["annotation_status"] == "draft"

    outcomes = end_to_end["all"]["outcomes"]
    assert outcomes["successful_answer"] == 5 and outcomes["appropriate_abstention"] == 1
    assert sum(outcomes.values()) == 6
    assert fixed["all"]["outcomes"]["successful_answer"] == 5 and fixed["all"]["questions"] == 5
    assert end_to_end["all"]["evidence_shown"] == {"full": 5, "partial": 0, "none": 0}
    assert end_to_end["all"]["expected_versus_actual"] == {
        "answerable_evidence_sufficient": {"answered": 5},
        "answerable_evidence_insufficient": {},
        "unanswerable": {"declined": 1},
    }

    citations = end_to_end["all"]["citations"]
    assert citations["recall"] == {"count": 5, "mean": 1.0}
    assert citations["sources_matching_the_corpus"] == {"count": 5, "of": 5, "rate": 1.0}

    human = end_to_end["all"]["human"]
    assert human["labelled_answers"] == 6
    assert human["correctness"] == {"correct": 5}
    assert human["required_points"]["correct"] == {"count": 6, "of": 6, "rate": 1.0}
    assert human["declines_leaking_an_answer"] == {"count": 0, "of": 1, "rate": 0.0}


def test_without_labels_the_report_says_what_awaits_review(two_runs):
    built = report.build_report(two_runs, [], EXPECTED_LANGUAGE)
    outcomes = built["runs"][0]["all"]["outcomes"]

    assert outcomes["needs_review"] == 6 and outcomes["successful_answer"] == 0
    assert built["runs"][0]["all"]["human"] is None
    assert built["reviewer_agreement"] is None
    assert "Human review: none supplied." in report.render(built)


def test_english_and_french_are_reported_separately(two_runs):
    labels = review.parse_labels(filled_template(two_runs), two_runs)
    run = report.build_report(two_runs, [labels], EXPECTED_LANGUAGE)["runs"][0]

    assert set(run["by_language"]) == {"en/en", "en/none", "fr/en"}
    assert [run["by_language"][group]["questions"] for group in ("en/en", "en/none", "fr/en")] == [4, 1, 1]

    french = run["by_language"]["fr/en"]["language"]
    # The reviewer found English where French was expected.
    assert french["reviewed"] == {"match": 0, "mismatch": 1}
    assert french["reviewed_mismatches"] == [{"eval_id": "ge006", "expected": "fr", "found": "en"}]
    assert run["by_language"]["en/en"]["language"]["reviewed"] == {"match": 4, "mismatch": 0}
    assert set(run["by_category"]) == {"school", "general", "template", "multi_evidence", "unanswerable"}


def test_retrieval_failures_and_generation_failures_are_counted_apart():
    results = [
        a_result(eval_id="ge001"),
        a_result(eval_id="ge002", answer="Wrong."),
        a_result(eval_id="ge003", behaviour="declined", answer="I cannot answer."),
        a_result(eval_id="ge004", **PARTIAL_SHOWN),
        a_result(eval_id="ge005", answer="Beyond the evidence.", **PARTIAL_SHOWN),
        a_result(eval_id="ge006", behaviour="declined", answer="I cannot answer.", **PARTIAL_SHOWN),
        unanswerable_result(eval_id="ge007"),
        unanswerable_result(eval_id="ge008", behaviour="answered", answer="It is EV = PV x progress."),
        a_result(eval_id="ge009", behaviour="error", answer=None, error_class="ModelUnavailableError", cited_chunk_ids=[]),
    ]
    runs = [a_run(results)]

    def judge(labels):
        by_eval = {label["eval_id"]: label for label in labels}
        by_eval["ge002"].update(correctness="incorrect", support="unsupported", points={"r1": "incorrect", "r2": "absent"})
        by_eval["ge004"].update(correctness="partially_correct", points={"r1": "correct", "r2": "absent"})
        by_eval["ge005"].update(
            correctness="partially_correct", points={"r1": "correct", "r2": "incorrect"}, support="partially",
            unsupported_claims=1, limitation_handled="no",
        )
        by_eval["ge008"].update(limitation_handled="no", support="unsupported", unsupported_claims=1)

    labels = review.parse_labels(filled_template(runs, change=judge), runs)
    everything = report.build_report(runs, [labels], {})["runs"][0]["all"]

    assert everything["outcomes"] == {
        "successful_answer": 1,
        "generation_failure": 1,
        "inappropriate_abstention": 1,
        "retrieval_failure_handled": 2,
        "retrieval_failure_mishandled": 1,
        "appropriate_abstention": 1,
        "answered_unanswerable": 1,
        "system_error": 1,
        "needs_review": 0,
    }
    assert everything["behaviour"] == {"answered": 5, "partial": 0, "declined": 3, "error": 1}
    assert everything["evidence_shown"] == {"full": 4, "partial": 3, "none": 0}
    assert everything["expected_versus_actual"]["answerable_evidence_insufficient"] == {"answered": 2, "declined": 1}
    assert everything["human"]["answers_with_unsupported_claims"]["count"] == 2


def test_runs_made_on_different_data_or_prompts_are_not_compared(two_runs):
    for change in (
        lambda run: run["generation"].update(system_prompt_sha256="0" * 64),
        lambda run: run["datasets"]["generation"].update(sha256="0" * 64),
        lambda run: run.update(corpus_fingerprint_sha256="0" * 64),
        lambda run: run["retrieval_configuration"].update(rrf_k=10),
    ):
        other = copy.deepcopy(two_runs[1])
        change(other)

        with pytest.raises(report.NotComparable, match="The runs differ in"):
            report.build_report([two_runs[0], other], [], EXPECTED_LANGUAGE)


def test_consistency_is_measured_across_repeated_runs_of_one_condition(dataset, pipeline):
    def reword_one(question, reply):
        return {**reply, "answer": "Put differently."} if "charter" in question else reply

    def decline_one(question, reply):
        return model_reply("none", "", [], "Not covered.") if "risk" in question else reply

    runs = [
        make_run(dataset, pipeline, config=GenerationConfig(seed=7)),
        make_run(dataset, pipeline, config=GenerationConfig(seed=11), client=ScriptedModel(reword_one)),
        make_run(dataset, pipeline, config=GenerationConfig(seed=13), client=ScriptedModel(decline_one)),
    ]
    result = report.consistency(runs)

    assert result["seeds"] == [7, 11, 13] and result["questions_repeated"] == 6
    assert result["same_behaviour_every_time"] == {"count": 5, "of": 6, "rate": 0.8333}
    assert result["identical_answer_every_time"] == {"count": 4, "of": 6, "rate": 0.6667}
    varied = {question["eval_id"]: question for question in result["questions_that_varied"]}
    assert set(varied) == {"ge002", "ge003"}
    assert varied["ge003"]["behaviours"] == {"answered": 2, "declined": 1}
    assert varied["ge002"]["distinct_answers"] == 2 and varied["ge002"]["citation_overlap"] == 1.0
    assert varied["ge003"]["citation_overlap"] == round(1 / 3, 4)

    assert report.consistency(runs[:1]) is None
    built = report.build_report([*runs, make_run(dataset, pipeline, runner.FIXED_EVIDENCE)], [], EXPECTED_LANGUAGE)
    assert built["consistency"]["end_to_end"]["questions_repeated"] == 6
    assert built["consistency"]["fixed_evidence"] is None


def test_two_reviewers_are_compared_on_the_answers_both_labelled(two_runs):
    first = review.parse_labels(filled_template(two_runs), two_runs)

    def disagree(labels):
        answered = _first(labels, _answered)
        answered.update(correctness="partially_correct")
        answered["points"][next(iter(answered["points"]))] = "absent"
        del labels[8:]

    second = review.parse_labels(
        filled_template(two_runs, reviewer="reviewer-b", change=disagree), two_runs, allow_incomplete=True
    )
    built = report.build_report(two_runs, [first, second], EXPECTED_LANGUAGE)
    agreement = built["reviewer_agreement"]

    assert agreement["reviewers"] == ["reviewer-a", "reviewer-b"] and agreement["answers_both_labelled"] == 8
    assert agreement["correctness"] == {"count": 7, "of": 8, "rate": 0.875}
    assert agreement["support"]["count"] == 8
    # The primary reviewer's labels decide the outcomes.
    assert built["runs"][0]["all"]["outcomes"]["generation_failure"] == 0


def test_operations_report_the_first_question_apart():
    results = [
        a_result(eval_id=f"ge00{n}", order=n, timings={
            "total_seconds": float(n * 10 if n == 1 else n), "retrieval_seconds": 0.1,
            "generation_seconds": float(n), "generation_reported_ms": 1,
        })
        for n in range(1, 6)
    ]
    results[4].update(usage={"prompt_tokens": None, "output_tokens": None}, attempts=3, warnings=["a warning"])
    operations = report.summarise_run(a_run(results), {}, {})["operations"]

    assert operations["first_question"]["total_seconds"] == 10.0
    assert operations["total_seconds"] == {"count": 4, "p50": 3.0, "p95": 5.0, "max": 5.0, "mean": 3.5}
    assert operations["attempts"] == {"1": 4, "3": 1}
    assert operations["prompt_tokens"]["count"] == 4 and operations["prompt_tokens"]["mean"] == 100
    assert operations["model_calls"] == 5 and operations["model_calls_failed"] == 0
    assert operations["answers_with_warnings"] == 1


def test_percentiles_use_the_nearest_rank():
    assert report.percentile([], 0.5) is None
    assert report.percentile([4.0], 0.95) == 4.0
    assert report.percentile([3.0, 1.0, 2.0, 4.0], 0.5) == 2.0
    assert report.percentile(list(range(1, 101)), 0.95) == 95
    assert report.rate(0, 0) == {"count": 0, "of": 0, "rate": None}


def test_the_report_holds_no_answer_or_corpus_text_and_says_what_it_is(two_runs):
    labels = review.parse_labels(filled_template(two_runs), two_runs)
    built = report.build_report(two_runs, [labels], EXPECTED_LANGUAGE)
    written = json.dumps(built)
    text = report.render(built)

    for hidden in ("Scripted answer", "passwords secret", "The documents do not cover this."):
        assert hidden not in written and hidden not in text

    assert text.count("SCRIPTED CLIENT: not a language model.") == 2
    assert "annotations are a draft" in text
    assert "en/en" in text and "fr/en" in text
    assert "None" not in text


def test_a_run_without_token_counts_renders_cleanly(dataset, pipeline):
    client = runner.RehearsalClient()
    run = runner.execute_run(dataset, pipeline, "end_to_end", CONFIG, client, runner.describe_scripted_model(client))
    text = report.render(report.build_report([run], [], EXPECTED_LANGUAGE))

    assert "prompt tokens                    n/a" in text
    assert "None" not in text


# --- Command line -----------------------------------------------------------------


@pytest.fixture
def cli(knowledge, pipeline, tmp_path, monkeypatch):
    """The command line, pointed at the test corpus instead of aipm_rag_knowledge."""

    path, source_path = write_pair(tmp_path / "data", raw_dataset(knowledge))
    monkeypatch.setattr(evaluate_generation, "build_pm_assistant", lambda: pipeline)
    monkeypatch.setattr(evaluate_generation, "open_read_only_engine", lambda: open_read_only_engine(TEST_DATABASE))

    def call(*arguments) -> int:
        return evaluate_generation.main(["--dataset", str(path), "--source", str(source_path), *map(str, arguments)])

    call.dataset = path
    call.runs = tmp_path / "runs"
    return call


def test_validate_checks_the_committed_dataset_offline(capsys):
    assert evaluate_generation.main(["validate", "--offline"]) == 0

    out = capsys.readouterr().out
    assert "40 answerable, 8 unanswerable" in out
    assert f"Retrieval dataset unchanged: sha256 {FROZEN_SOURCE_SHA256}" in out
    assert "en/en 26" in out and "fr/fr 7" in out and "en/fr 7" in out
    assert "The corpus was not checked" in out


def test_validate_checks_the_corpus_too(cli, capsys):
    assert cli("validate") == 0

    out = capsys.readouterr().out
    assert "Corpus fingerprint matches" in out and "Evidence positions resolved: 8" in out


def test_validate_reports_every_problem_and_exits_2(cli, capsys):
    raw = json.loads(cli.dataset.read_text())
    raw["questions"][0]["known_errors"] = []
    raw["questions"][3]["fixed_evidence"] = ["e1"]
    cli.dataset.write_text(json.dumps(raw))

    assert cli("validate", "--offline") == 2

    err = capsys.readouterr().err
    assert "Generation dataset is invalid:" in err
    assert "ge001: known_errors" in err and "ge004: fixed_evidence" in err


def test_a_live_run_on_draft_annotations_is_refused_before_any_model_is_contacted(cli, capsys, monkeypatch):
    def not_reached(*arguments, **options):
        raise AssertionError("no model may be contacted")

    monkeypatch.setattr(evaluate_generation, "describe_ollama_model", not_reached)
    monkeypatch.setattr(evaluate_generation, "default_client", not_reached)

    assert cli("run", "--condition", "end_to_end", "--output-dir", cli.runs) == 2
    assert "still a draft" in capsys.readouterr().err
    assert not cli.runs.exists()


def test_a_live_run_is_refused_when_the_model_cannot_be_identified(cli, capsys, monkeypatch):
    fake_ollama(monkeypatch, {"models": []})
    monkeypatch.setattr(
        evaluate_generation, "default_client", lambda config: pytest.fail("no client may be built")
    )

    assert cli("run", "--condition", "end_to_end", "--allow-draft", "--output-dir", cli.runs) == 2
    assert "does not report a digest" in capsys.readouterr().err
    assert not cli.runs.exists()


def test_a_run_uses_the_configured_model_provider_and_records_which_model_answered(cli, provider, monkeypatch):  # noqa: F811
    """With `AIPM_MODEL_PROVIDER=openai` the evaluation is run against the
    model that would answer students, and the run file says so."""

    monkeypatch.setenv("AIPM_MODEL_PROVIDER", "openai")
    monkeypatch.setenv("AIPM_MODEL_BASE_URL", provider.url)
    monkeypatch.setenv("AIPM_MODEL_NAME", "provider-model-1")

    assert cli("run", "--condition", "end_to_end", "--allow-draft", "--output-dir", cli.runs) == 0

    (path,) = cli.runs.glob("*.json")
    run = json.loads(path.read_text())
    assert run["model"] == {
        "kind": "openai-compatible",
        "name": "provider-model-1",
        "provider": "127.0.0.1",
        "digest": None,
        "note": "No digest: the provider can change the weights behind this name.",
    }
    assert run["generation"]["config"]["model"] == "provider-model-1"
    assert provider.requests and all(sent["model"] == "provider-model-1" for sent in provider.requests)
    assert provider.key not in path.read_text()


def test_a_run_is_refused_when_the_provider_is_half_configured(cli, capsys, monkeypatch):
    monkeypatch.setenv("AIPM_MODEL_PROVIDER", "openai")

    assert cli("run", "--condition", "end_to_end", "--allow-draft", "--output-dir", cli.runs) == 2
    assert "AIPM_MODEL_BASE_URL and AIPM_MODEL_NAME are not set" in capsys.readouterr().err


def test_the_whole_evaluation_runs_from_the_command_line(cli, capsys):
    assert cli("run", "--condition", "end_to_end", "--rehearsal", "--seed", "11", "--output-dir", cli.runs) == 0
    assert cli("run", "--condition", "fixed_evidence", "--rehearsal", "--seed", "11", "--output-dir", cli.runs) == 0

    out = capsys.readouterr().out
    assert "6 question(s)" in out and "5 question(s)" in out
    assert out.count("Rehearsal with a scripted client: not a model result.") == 2
    assert "Keep it local." in out

    run_files = sorted(cli.runs.glob("*.json"))
    assert len(run_files) == 2
    assert all("-RehearsalClient-seed11-" in path.name for path in run_files)

    assert cli("export-review", *run_files, "--name", "round1", "--output-dir", cli.runs) == 0
    assert "11 answer(s) to review." in capsys.readouterr().out
    packet = (cli.runs / "round1.review-packet.md").read_text()
    labels_path = cli.runs / "round1.labels.json"
    assert "Students must keep passwords secret" in packet

    # Nothing is overwritten.
    assert cli("export-review", *run_files, "--name", "round1", "--output-dir", cli.runs) == 2
    assert "already exists" in capsys.readouterr().err

    assert cli("check-labels", labels_path, *run_files) == 2
    assert "reviewer must be filled in" in capsys.readouterr().err

    runs = [runner.load_run(path) for path in run_files]
    labels_path.write_text(json.dumps(filled_template(runs)))
    assert cli("check-labels", labels_path, *run_files) == 0
    assert "Reviewer reviewer-a: 11 answer(s) labelled, 0 not yet labelled. Valid." in capsys.readouterr().out

    output = cli.runs / "round1.report.json"
    assert cli("report", *run_files, "--labels", labels_path, "--output", output) == 0
    out = capsys.readouterr().out
    assert "SCRIPTED CLIENT" in out and "Human review (6 answer(s) labelled)" in out
    written = json.loads(output.read_text())
    assert written["schema"] == report.REPORT_SCHEMA
    assert runner.RehearsalClient.ANSWER not in output.read_text()

    assert cli("report", *run_files, "--output", output) == 2
    assert "already exists" in capsys.readouterr().err


def test_the_command_line_refuses_runs_that_cannot_be_compared(cli, capsys, tmp_path):
    first = a_run([a_result()], run_id="one")
    second = a_run([a_result()], run_id="two", corpus_fingerprint_sha256="0" * 64)
    paths = []
    for run in (first, second):
        paths.append(tmp_path / f"{run['run_id']}.json")
        paths[-1].write_text(json.dumps(run))

    assert cli("report", *paths) == 2
    assert "Refused: The runs differ in: corpus fingerprint." in capsys.readouterr().err


def test_run_files_are_ignored_by_git():
    ignored = (REPOSITORY / ".gitignore").read_text().splitlines()

    assert "data/evaluation/generation_runs/" in ignored
    assert evaluate_generation.DEFAULT_RUNS == REPOSITORY / "data" / "evaluation" / "generation_runs"


# --- Reviewing the annotations themselves ----------------------------------------


def fake_chunks(dataset) -> dict:
    return {
        question.id: {
            key: {"chunk_id": 100 + n, "text": f"Text of {question.id} {key}.", "title": "A title"}
            for n, key in enumerate(question.evidence)
        }
        for question in dataset.questions
    }


def decide(template: dict, reviewer="reviewer-a", **decisions) -> dict:
    """Approve everything, except the questions given another decision."""

    template = copy.deepcopy(template)
    template["reviewer"] = reviewer
    for record in template["decisions"]:
        decision = decisions.get(record["eval_id"], "approved")
        record["decision"] = decision
        if decision == "changes_requested":
            record["notes"] = "The point overstates the chunk."
    return template


def test_the_48_questions_are_batched_once_each_with_the_unanswerable_apart(real):
    groups = annotation_review.batches(real)

    assert [(group["label"], group["kind"], len(group["questions"])) for group in groups] == [
        ("general 1", "answerable", 7),
        ("general 2", "answerable", 7),
        ("school 1", "answerable", 7),
        ("school 2", "answerable", 7),
        ("template", "answerable", 8),
        ("multi_evidence", "answerable", 4),
        ("unanswerable", "unanswerable", 8),
    ]
    listed = [question.id for group in groups for question in group["questions"]]
    assert sorted(listed) == [question.id for question in real.questions] and len(set(listed)) == 48
    assert all(question.answerable == (group["kind"] == "answerable") for group in groups for question in group["questions"])
    assert [group["file"] for group in groups][-1] == "batch-07-unanswerable.md"


def test_the_annotation_packet_shows_every_annotation_with_its_evidence(real):
    files = annotation_review.packet(real, fake_chunks(real))
    index = files["00-index.md"]

    assert len(files) == 8
    assert "40 answerable and 8 unanswerable questions" in index
    assert "You are reviewing the annotations, not a model's answers." in index
    assert "frozen and cannot be edited" in index
    assert sum(text.count("\n## ge") for name, text in files.items() if name != "00-index.md") == 48

    unanswerable = files["batch-07-unanswerable.md"]
    assert "**8 UNANSWERABLE questions.**" in unanswerable
    assert "### Evidence" not in unanswerable and "**Required points:**" not in unanswerable
    assert unanswerable.count("**What the corpus does say:**") == 8

    for name, text in files.items():
        if name not in ("00-index.md", "batch-07-unanswerable.md"):
            assert "ANSWERABLE questions.**" in text and "UNANSWERABLE" not in text
            assert text.count("**Fixed evidence") == text.count("\n## ge")

    # Every evidence entry is printed once, with its text.
    assert sum(text.count("> Text of ge") for text in files.values()) == 68


def test_the_annotation_packet_keeps_ge027s_instructions_and_evidence(real):
    files = annotation_review.packet(real, fake_chunks(real))
    text = next(text for text in files.values() if "\n## ge027\n" in text)
    section = text.split("\n## ge027\n")[1].split("\n---\n")[0]

    assert "it does not cover the evidence added for this question, so the required points decide" in section
    assert "- `p3` " in section and "- `p4` " in section
    assert "  - Supported by: `e3` (page/sheet 5, chunk 2); or `e4` (page/sheet 5, chunk 1)" in section
    assert (
        "  - Supported by: `e1` (page/sheet 8, chunk 1) together with `e3` (page/sheet 5, chunk 2); "
        "or `e1` (page/sheet 8, chunk 1) together with `e4` (page/sheet 5, chunk 1)"
    ) in section
    assert "`e1` (page/sheet 8, chunk 1), `e2` (page/sheet 8, chunk 2), `e3` (page/sheet 5, chunk 2)" in section
    assert "**`e3`** · minimum · added here; not a retrieval label" in section
    assert "**`e4`** · alternative · added here; not a retrieval label" in section
    assert "**`e1`** · minimum · retrieval label" in section
    assert "invents a ranking between the teacher and the 'Responsable pédagogique'" in section


def test_decisions_are_checked_and_counted(real):
    template = annotation_review.decisions_template(real)

    assert len(template["decisions"]) == 48 and template["reviewer"] == ""
    assert all(record["decision"] is None for record in template["decisions"])
    assert [record["kind"] for record in template["decisions"]].count("unanswerable") == 8

    with pytest.raises(annotation_review.AnnotationReviewError, match="reviewer must be filled in"):
        annotation_review.check_decisions(template, real)

    partly = copy.deepcopy(template)
    partly["reviewer"] = "reviewer-a"
    partly["decisions"][0]["decision"] = "approved"
    summary = annotation_review.check_decisions(partly, real)
    assert len(summary["approved"]) == 1 and len(summary["undecided"]) == 47 and not summary["complete"]

    summary = annotation_review.check_decisions(decide(template, ge010="changes_requested"), real)
    assert summary["changes_requested"] == ["ge010"] and len(summary["approved"]) == 47
    assert summary["notes"] == {"ge010": "The point overstates the chunk."} and not summary["complete"]
    with pytest.raises(annotation_review.AnnotationReviewError, match="1 changes requested: ge010"):
        annotation_review.require_complete(summary)

    summary = annotation_review.check_decisions(decide(template), real)
    assert summary["complete"] and len(summary["approved"]) == 48
    annotation_review.require_complete(summary)


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda t: t["decisions"][0].update(decision="fine"), "decision must be one of"),
        (lambda t: t["decisions"][0].update(decision="changes_requested", notes=" "), "needs notes"),
        (lambda t: t["decisions"].append(dict(t["decisions"][0])), "decided twice"),
        (lambda t: t["decisions"][0].update(eval_id="ge999"), "not a question in the dataset"),
        (lambda t: t.update(schema="other"), "not a annotation_review_v1 file"),
    ],
)
def test_a_malformed_decisions_file_is_refused(real, change, expected):
    decisions = decide(annotation_review.decisions_template(real))
    change(decisions)

    with pytest.raises(annotation_review.AnnotationReviewError, match=expected):
        annotation_review.check_decisions(decisions, real)


def test_a_decision_does_not_survive_a_change_to_its_annotation(tmp_path):
    before = load_pair(tmp_path / "a", raw_dataset())
    decisions = decide(annotation_review.decisions_template(before), ge003="changes_requested")
    after = load_pair(tmp_path / "b", raw_dataset(), _set("ge001", known_errors=["A different mistake."]))

    summary = annotation_review.check_decisions(decisions, after)
    assert summary["stale"] == ["ge001"] and "ge001" not in summary["approved"]
    with pytest.raises(annotation_review.AnnotationReviewError, match="annotation changed after the decision"):
        annotation_review.require_complete(summary)

    # Re-exporting keeps the decisions that still apply and reopens the one that does not.
    carried = {record["eval_id"]: record for record in annotation_review.decisions_template(after, decisions)["decisions"]}
    assert carried["ge001"]["decision"] is None and "changed after it was marked approved" in carried["ge001"]["previous_notes"]
    assert carried["ge002"]["decision"] == "approved"
    assert carried["ge003"]["decision"] == "changes_requested" and carried["ge003"]["notes"]


def test_approval_changes_only_the_status_and_only_when_everything_is_approved(tmp_path):
    path, source_path = write_pair(tmp_path, raw_dataset())
    dataset = load_generation_dataset(path, source_path)
    decisions_path = tmp_path / "decisions.json"
    source_before = source_path.read_bytes()
    template = annotation_review.decisions_template(dataset)

    decisions_path.write_text(json.dumps(decide(template, ge002="changes_requested")))
    with pytest.raises(annotation_review.AnnotationReviewError, match="cannot be approved yet"):
        annotation_review.approve(path, source_path, decisions_path)
    assert load_generation_dataset(path, source_path).annotation_status == "draft"

    before = json.loads(path.read_text())
    decisions_path.write_text(json.dumps(decide(template)))
    sha256 = annotation_review.approve(path, source_path, decisions_path)

    after = json.loads(path.read_text())
    assert after.pop("annotation_status") == "approved" and before.pop("annotation_status") == "draft"
    assert after == before
    assert sha256 == sha256_file(path)
    assert source_path.read_bytes() == source_before

    with pytest.raises(annotation_review.AnnotationReviewError, match="already approved"):
        annotation_review.approve(path, source_path, decisions_path)


def test_annotation_review_from_the_command_line(cli, capsys, tmp_path):
    out_dir = tmp_path / "annotation-review"

    assert cli("export-annotation-review", "--output-dir", out_dir) == 0
    out = capsys.readouterr().out
    assert "6 question(s) in 5 batch(es)" in out and "keep them local" in out
    assert "Students must keep passwords secret" in (out_dir / "batch-02-school.md").read_text()
    assert "**1 UNANSWERABLE questions.**" in (out_dir / "batch-05-unanswerable.md").read_text()

    # Existing work is never overwritten.
    assert cli("export-annotation-review", "--output-dir", out_dir) == 2
    assert "nothing was overwritten" in capsys.readouterr().err

    decisions_path = out_dir / "annotation-decisions.json"
    template = json.loads(decisions_path.read_text())
    decisions_path.write_text(json.dumps(decide(template, ge004="changes_requested")))

    assert cli("check-annotation-review", decisions_path) == 0
    out = capsys.readouterr().out
    assert "5 of 6 approved" in out and "Changes requested (1): ge004" in out and "not complete" in out
    assert cli("check-annotation-review", decisions_path, "--require-complete") == 2
    assert cli("approve-annotations", decisions_path) == 2
    assert "The annotations cannot be approved yet" in capsys.readouterr().err
    assert json.loads(cli.dataset.read_text())["annotation_status"] == "draft"

    carried_dir = tmp_path / "second-round"
    assert cli("export-annotation-review", "--output-dir", carried_dir, "--carry-over", decisions_path) == 0
    assert "(6 decision(s) carried over)" in capsys.readouterr().out

    decisions_path.write_text(json.dumps(decide(template)))
    assert cli("check-annotation-review", decisions_path, "--require-complete") == 0
    assert cli("approve-annotations", decisions_path) == 0
    assert "annotation_status is now 'approved'" in capsys.readouterr().out
    assert json.loads(cli.dataset.read_text())["annotation_status"] == "approved"


def test_the_committed_dataset_was_approved_through_the_review(real):
    # Approval is recorded by `approve-annotations`, after all 48 questions were reviewed.
    assert real.annotation_status == "approved"
