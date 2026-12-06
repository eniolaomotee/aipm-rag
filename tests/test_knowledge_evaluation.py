"""Tests for the PM knowledge evaluation, on aipm_rag_test with a generated corpus."""

import copy
import hashlib
import inspect
import json

import pymupdf
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from aipm_rag import evaluation, evaluation_data
from aipm_rag.db_models import ChunkDB, DocumentVersionDB
from aipm_rag.ingestion_service import delete_shared_document, ingest_shared_document
from aipm_rag.knowledge_evaluation import (
    CorpusChunk,
    CorpusSnapshot,
    DatasetError,
    check_corpus_matches,
    corpus_fingerprint,
    evaluate_knowledge_retriever,
    fingerprint_payload,
    load_corpus_snapshot,
    load_knowledge_dataset,
    parse_knowledge_dataset,
    resolve_relevant_chunks,
    score_question,
)
from aipm_rag.models import DocumentMetadata
from conftest import FakeCrossEncoder, FakeEmbeddingModel
from scripts import evaluate_knowledge
from test_ingestion_service import write_docx, write_xlsx

TEST_DATABASE = "aipm_rag_test"

PASSWORDS = "Students must keep passwords secret. Accounts are personal."
PRINTING = "Printing is limited to coursework. Misuse leads to suspension."
CHARTER = "A project charter names the sponsor and states the objectives."
RISKS = "The risk register lists each risk with its probability and impact."
COSTS = "The budget worksheet totals labour and material costs."

SCHOOL = "school/rules"
GENERAL = "pm-general/charter-guide"
TEMPLATE = "templates/registers"


def write_two_page_pdf(path, first: str, second: str) -> None:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), first)
        pdf.new_page().insert_text((72, 72), second)
        pdf.save(path)


def ingest(SessionLocal, path, document_id, source_type, collection) -> None:
    with SessionLocal.begin() as session:
        ingest_shared_document(
            session,
            path,
            document_id,
            DocumentMetadata(
                title=document_id,
                source_type=source_type,
                collection=collection,
                approved=True,
                project_id=None,
                user_id=None,
                attribution=None,
                usage_conditions=None,
            ),
            FakeEmbeddingModel(),
        )


def write_files(tmp_path) -> None:
    write_two_page_pdf(tmp_path / "rules.pdf", PASSWORDS, PRINTING)
    write_docx(tmp_path / "guide.docx", "Charter", [CHARTER])
    write_xlsx(tmp_path / "registers.xlsx", {"Risks": [[RISKS]], "Costs": [[COSTS]]})


def ingest_corpus(SessionLocal, tmp_path) -> None:
    ingest(SessionLocal, tmp_path / "rules.pdf", SCHOOL, "school", "school")
    ingest(SessionLocal, tmp_path / "guide.docx", GENERAL, "general", "general")
    ingest(SessionLocal, tmp_path / "registers.xlsx", TEMPLATE, "template", "general")


@pytest.fixture
def corpus(SessionLocal, tmp_path):
    """Three documents, five chunks: PDF pages, a Word file with no page, two sheets."""

    write_files(tmp_path)
    ingest_corpus(SessionLocal, tmp_path)
    return SessionLocal


def question(question_id, text_, category, chunks, **overrides) -> dict:
    values = {
        "id": question_id,
        "question": text_,
        "category": category,
        "question_type": "fact",
        "language": "en",
        "answerable": True,
        "expected_answer": "Described in the labeller's own words.",
        "relevant_documents": list(dict.fromkeys(chunk[0] for chunk in chunks)),
        "relevant_chunks": [
            {"document_id": d, "page": page, "chunk_index": index} for d, page, index in chunks
        ],
        "rationale": "Why these chunks hold the evidence.",
    }
    return {**values, **overrides}


def raw_dataset(SessionLocal=None, **corpus_overrides) -> dict:
    corpus_ = {
        "database": TEST_DATABASE,
        "documents": 3,
        "chunks": 5,
        "chunk_size": 300,
        "overlap": 50,
        "fingerprint_sha256": "0" * 64,
    }
    corpus_.update(corpus_overrides)

    if SessionLocal is not None and "fingerprint_sha256" not in corpus_overrides:
        corpus_["fingerprint_sha256"] = corpus_fingerprint(
            load_corpus_snapshot(SessionLocal), corpus_["chunk_size"], corpus_["overlap"]
        )

    return {
        "dataset": "synthetic_v1",
        "corpus": corpus_,
        "questions": [
            question("kq001", "Must students keep passwords secret?", "school", [(SCHOOL, 1, 1)]),
            question(
                "kq002",
                "What does a project charter state about objectives?",
                "general",
                [(GENERAL, None, 1)],
            ),
            question(
                "kq003",
                "Where are risk probability and impact listed?",
                "template",
                [(TEMPLATE, 1, 1)],
                question_type="locate",
            ),
            question(
                "kq004",
                "What are the rules on passwords and on printing?",
                "multi_evidence",
                [(SCHOOL, 1, 1), (SCHOOL, 2, 1)],
            ),
            question(
                "kq005",
                "How is earned value calculated?",
                "unanswerable",
                [],
                answerable=False,
                expected_answer="The corpus has nothing on earned value.",
            ),
        ],
    }


def write_dataset(tmp_path, raw):
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(raw))
    return path


def run(dataset_path, output_path=None, **options) -> int:
    """Run the evaluation against the test database with fake models.

    The command line (`main`) cannot do this: it always targets
    aipm_rag_knowledge.
    """

    return evaluate_knowledge.run(
        dataset_path,
        output_path,
        database=options.pop("database", TEST_DATABASE),
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
        **options,
    )


def table_checksums(SessionLocal) -> dict:
    with SessionLocal() as session:
        return {
            table: tuple(
                session.execute(
                    text(
                        f"SELECT count(*), md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), ''))"
                        f" FROM {table} t"
                    )
                ).one()
            )
            for table in (
                "source_documents",
                "document_versions",
                "chunks",
                "chunk_embeddings",
                "embedding_models",
            )
        }


# --- Corpus fingerprint ------------------------------------------------------


def test_fingerprint_follows_the_documented_procedure():
    snapshot = CorpusSnapshot(
        documents={"b-doc": "hash-b", "a-doc": "hash-a"},
        chunks=(
            CorpusChunk(9, "b-doc", 2, 1, "t3"),
            CorpusChunk(7, "b-doc", 1, 2, "t2"),
            CorpusChunk(8, "b-doc", 1, 1, "t1"),
            CorpusChunk(5, "a-doc", None, 1, "t0"),
        ),
    )

    # Written out by hand: sorted keys, no spaces, documents and chunks in
    # order, and no database IDs.
    canonical = (
        '{"chunk_count":4,"chunk_size":300,'
        '"chunks":[["a-doc",null,1,"t0"],["b-doc",1,1,"t1"],["b-doc",1,2,"t2"],["b-doc",2,1,"t3"]],'
        '"document_count":2,'
        '"documents":[["a-doc","hash-a"],["b-doc","hash-b"]],'
        '"format":"aipm-rag-corpus-fingerprint-v1","overlap":50}'
    )

    assert corpus_fingerprint(snapshot, 300, 50) == hashlib.sha256(canonical.encode()).hexdigest()


def test_snapshot_hashes_the_stored_chunk_text(corpus):
    snapshot = load_corpus_snapshot(corpus)

    with corpus() as session:
        stored = {chunk.id: chunk.text for chunk in session.scalars(select(ChunkDB))}
        hashes = set(session.scalars(select(DocumentVersionDB.content_hash)))

    assert len(snapshot.documents) == 3
    assert set(snapshot.documents.values()) == hashes
    assert len(snapshot.chunks) == 5
    for chunk in snapshot.chunks:
        assert chunk.text_sha256 == hashlib.sha256(stored[chunk.chunk_id].encode()).hexdigest()

    assert {chunk.position for chunk in snapshot.chunks} == {
        (SCHOOL, 1, 1),
        (SCHOOL, 2, 1),
        (GENERAL, None, 1),
        (TEMPLATE, 1, 1),
        (TEMPLATE, 2, 1),
    }


def fingerprint(SessionLocal, chunk_size=300, overlap=50) -> str:
    return corpus_fingerprint(load_corpus_snapshot(SessionLocal), chunk_size, overlap)


def test_fingerprint_is_stable_and_ignores_database_ids(SessionLocal, tmp_path):
    write_files(tmp_path)
    ingest_corpus(SessionLocal, tmp_path)
    first = fingerprint(SessionLocal)
    first_ids = {chunk.chunk_id for chunk in load_corpus_snapshot(SessionLocal).chunks}

    assert fingerprint(SessionLocal) == first

    # The same files ingested again get new chunk and version IDs.
    with SessionLocal.begin() as session:
        for document_id in (SCHOOL, GENERAL, TEMPLATE):
            delete_shared_document(session, document_id)
    ingest_corpus(SessionLocal, tmp_path)

    assert first_ids.isdisjoint(c.chunk_id for c in load_corpus_snapshot(SessionLocal).chunks)
    assert fingerprint(SessionLocal) == first


@pytest.mark.parametrize(
    "statement",
    [
        # One character of one chunk's text.
        "UPDATE chunks SET text = text || '.' WHERE id = (SELECT min(id) FROM chunks)",
        # A chunk's index.
        "UPDATE chunks SET chunk_index = 9 WHERE id = (SELECT min(id) FROM chunks)",
        # A chunk's page.
        "UPDATE chunks SET page = 7 WHERE page = 2 AND version_id IN "
        "(SELECT version_id FROM document_versions WHERE document_id = 'school/rules')",
        # A page where there was none.
        "UPDATE chunks SET page = 1 WHERE page IS NULL",
        # A chunk removed.
        "DELETE FROM chunks WHERE id = (SELECT max(id) FROM chunks)",
        # A version's content hash.
        "UPDATE document_versions SET content_hash = 'changed' "
        "WHERE document_id = 'pm-general/charter-guide'",
        # Two chunks swapping text keeps every count the same.
        "UPDATE chunks c SET text = o.text FROM chunks o "
        "WHERE c.id IN (SELECT min(id) FROM chunks) AND o.id IN (SELECT max(id) FROM chunks)",
    ],
)
def test_fingerprint_changes_when_the_indexed_corpus_changes(corpus, statement):
    before = fingerprint(corpus)

    with corpus.begin() as session:
        assert session.execute(text(statement)).rowcount >= 1

    assert fingerprint(corpus) != before


def test_fingerprint_changes_with_documents_and_versions(corpus, tmp_path):
    before = fingerprint(corpus)

    # A new version of an existing document.
    write_docx(tmp_path / "guide.docx", "Charter", [CHARTER, "It also sets the budget."])
    ingest(corpus, tmp_path / "guide.docx", GENERAL, "general", "general")
    with_new_version = fingerprint(corpus)
    assert with_new_version != before

    # An added document.
    write_docx(tmp_path / "extra.docx", "Extra", ["Lessons learned are recorded at closure."])
    ingest(corpus, tmp_path / "extra.docx", "pm-general/extra", "general", "general")
    with_added = fingerprint(corpus)
    assert with_added not in (before, with_new_version)

    # A removed document.
    with corpus.begin() as session:
        delete_shared_document(session, "pm-general/extra")
    assert fingerprint(corpus) == with_new_version


def test_fingerprint_changes_with_the_chunking_configuration(corpus):
    base = fingerprint(corpus, 300, 50)

    assert fingerprint(corpus, 200, 50) != base
    assert fingerprint(corpus, 300, 0) != base
    assert fingerprint(corpus, 300, 50) == base


def test_fingerprint_payload_states_counts_and_configuration(corpus):
    payload = fingerprint_payload(load_corpus_snapshot(corpus), 300, 50)

    assert payload["document_count"] == 3
    assert payload["chunk_count"] == 5
    assert (payload["chunk_size"], payload["overlap"]) == (300, 50)
    assert [document for document, _ in payload["documents"]] == sorted([SCHOOL, GENERAL, TEMPLATE])
    # No chunk text and no database IDs are part of what is hashed.
    assert all(len(chunk) == 4 and len(chunk[3]) == 64 for chunk in payload["chunks"])


def test_corpus_mismatch_names_what_differs(corpus):
    dataset = parse_knowledge_dataset(raw_dataset(corpus))
    check_corpus_matches(dataset, load_corpus_snapshot(corpus))

    with corpus.begin() as session:
        session.execute(text("DELETE FROM chunks WHERE id = (SELECT max(id) FROM chunks)"))

    with pytest.raises(DatasetError) as error:
        check_corpus_matches(dataset, load_corpus_snapshot(corpus))

    assert "chunks: the dataset expects 5, the database has 4" in error.value.problems

    with corpus.begin() as session:
        session.execute(text("UPDATE chunks SET text = text || '!'"))

    dataset = parse_knowledge_dataset(raw_dataset(chunks=4))
    with pytest.raises(DatasetError, match="the counts match"):
        check_corpus_matches(dataset, load_corpus_snapshot(corpus))


# --- Dataset validation ------------------------------------------------------


def test_valid_dataset_is_parsed():
    dataset = parse_knowledge_dataset(raw_dataset())

    assert dataset.name == "synthetic_v1"
    assert dataset.corpus.database == TEST_DATABASE
    assert [q.id for q in dataset.answerable] == ["kq001", "kq002", "kq003", "kq004"]
    assert [q.id for q in dataset.unanswerable] == ["kq005"]
    assert dataset.questions[1].relevant_chunks == ((GENERAL, None, 1),)
    assert dataset.questions[3].relevant_documents == (SCHOOL,)


def change_question(index, **changes):
    def apply(raw):
        for key, value in changes.items():
            if value is ...:
                del raw["questions"][index][key]
            else:
                raw["questions"][index][key] = value

    return apply


def change_corpus(**changes):
    def apply(raw):
        raw["corpus"].update(changes)

    return apply


CHUNK = {"document_id": SCHOOL, "page": 1, "chunk_index": 1}


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda raw: raw.pop("dataset"), "dataset must be a non-empty name"),
        (lambda raw: raw.pop("corpus"), "corpus must be an object"),
        (lambda raw: raw.update(questions=[]), "questions must be a non-empty list"),
        (lambda raw: raw.update(questions=["x"]), "question 1: is not an object"),
        (change_corpus(database=""), "corpus.database must be"),
        (change_corpus(chunks=0), "corpus.chunks must be"),
        (change_corpus(documents="42"), "corpus.documents must be"),
        (change_corpus(chunk_size=True), "corpus.chunk_size must be"),
        (change_corpus(overlap=-1), "corpus.overlap must be"),
        (change_corpus(fingerprint_sha256="abc"), "corpus.fingerprint_sha256 must be"),
        (change_question(0, id=...), "question 1: missing id"),
        (change_question(0, rationale=...), "question 1 (kq001): missing rationale"),
        (change_question(0, question="  "), "question must be a non-empty string"),
        (change_question(0, expected_answer=""), "expected_answer must be a non-empty string"),
        (change_question(0, category="other"), "category must be one of"),
        (change_question(0, question_type="essay"), "question_type must be one of"),
        (change_question(0, language="de"), "language must be one of"),
        (change_question(0, answerable="yes"), "answerable must be true or false"),
        (change_question(0, id="kq002"), "duplicate id: kq002"),
        (
            change_question(0, question="How is earned value calculated?"),
            "duplicate question: How is earned value calculated?",
        ),
        (change_question(0, relevant_documents="x"), "relevant_documents must be a list"),
        (change_question(0, relevant_documents=[SCHOOL, SCHOOL]), "relevant_documents contains a duplicate"),
        (change_question(0, relevant_chunks={}), "relevant_chunks must be a list"),
        (change_question(0, relevant_chunks=[1]), "each relevant chunk must be an object"),
        (change_question(0, relevant_chunks=[{"document_id": SCHOOL}]), "needs exactly document_id"),
        (change_question(0, relevant_chunks=[{**CHUNK, "chunk_id": 4}]), "needs exactly document_id"),
        (change_question(0, relevant_chunks=[{**CHUNK, "page": 0}]), "page must be null or"),
        (change_question(0, relevant_chunks=[{**CHUNK, "page": "1"}]), "page must be null or"),
        (change_question(0, relevant_chunks=[{**CHUNK, "chunk_index": 0}]), "chunk_index must be"),
        (change_question(0, relevant_chunks=[CHUNK, CHUNK]), "relevant_chunks contains a duplicate"),
        (change_question(0, relevant_chunks=[]), "needs at least one relevant chunk"),
        # The documents must be exactly those of the chunks: no more, no fewer.
        (change_question(0, relevant_documents=[SCHOOL, GENERAL]), "must be exactly the documents"),
        (change_question(0, relevant_documents=[GENERAL]), "must be exactly the documents"),
        (change_question(0, relevant_documents=[]), "must be exactly the documents"),
        (change_question(0, category="unanswerable"), "the unanswerable category is for exactly"),
        (change_question(0, answerable=False), "the unanswerable category is for exactly"),
        (change_question(4, category="general"), "the unanswerable category is for exactly"),
        (change_question(4, relevant_documents=[SCHOOL]), "must have no relevant documents or chunks"),
        (change_question(4, relevant_chunks=[CHUNK]), "must have no relevant documents or chunks"),
        (change_question(0, category="multi_evidence"), "needs at least two relevant chunks"),
    ],
)
def test_malformed_dataset_is_rejected(change, problem):
    raw = raw_dataset()
    change(raw)

    with pytest.raises(DatasetError) as error:
        parse_knowledge_dataset(raw)

    assert any(problem in line for line in error.value.problems), error.value.problems


def test_every_dataset_problem_is_reported_at_once():
    raw = raw_dataset()
    raw["questions"][0]["category"] = "other"
    raw["questions"][1]["language"] = "de"
    raw["corpus"]["chunks"] = 0

    with pytest.raises(DatasetError) as error:
        parse_knowledge_dataset(raw)

    assert len(error.value.problems) == 3


@pytest.mark.parametrize("content", ["not json", "[]", "null"])
def test_unreadable_dataset_file_is_rejected(tmp_path, content):
    path = tmp_path / "dataset.json"
    path.write_text(content)

    with pytest.raises(DatasetError):
        load_knowledge_dataset(path)

    with pytest.raises(DatasetError, match="cannot be read"):
        load_knowledge_dataset(tmp_path / "missing.json")


# --- Position resolution -----------------------------------------------------


def test_positions_resolve_to_the_chunk_ids_of_the_current_corpus(corpus):
    dataset = parse_knowledge_dataset(raw_dataset(corpus))
    resolved = resolve_relevant_chunks(dataset, load_corpus_snapshot(corpus))

    with corpus() as session:
        rows = session.execute(
            select(ChunkDB.id, DocumentVersionDB.document_id, ChunkDB.page, ChunkDB.chunk_index)
            .join(DocumentVersionDB)
        ).all()
    ids = {(row.document_id, row.page, row.chunk_index): row.id for row in rows}

    assert resolved == {
        "kq001": [ids[(SCHOOL, 1, 1)]],
        "kq002": [ids[(GENERAL, None, 1)]],
        "kq003": [ids[(TEMPLATE, 1, 1)]],
        "kq004": [ids[(SCHOOL, 1, 1)], ids[(SCHOOL, 2, 1)]],
    }
    # Unanswerable questions have nothing to resolve.
    assert "kq005" not in resolved


def test_resolution_survives_reingestion_with_new_chunk_ids(SessionLocal, tmp_path):
    write_files(tmp_path)
    ingest_corpus(SessionLocal, tmp_path)
    dataset = parse_knowledge_dataset(raw_dataset(SessionLocal))
    before = resolve_relevant_chunks(dataset, load_corpus_snapshot(SessionLocal))

    with SessionLocal.begin() as session:
        delete_shared_document(session, SCHOOL)
    ingest(SessionLocal, tmp_path / "rules.pdf", SCHOOL, "school", "school")

    snapshot = load_corpus_snapshot(SessionLocal)
    check_corpus_matches(dataset, snapshot)
    after = resolve_relevant_chunks(dataset, snapshot)

    assert after["kq001"] != before["kq001"]
    assert after["kq002"] == before["kq002"]


def test_only_the_latest_version_is_resolved(corpus, tmp_path):
    write_docx(tmp_path / "guide.docx", "Charter", [CHARTER, "It also sets the budget."])
    ingest(corpus, tmp_path / "guide.docx", GENERAL, "general", "general")

    snapshot = load_corpus_snapshot(corpus)
    resolved = resolve_relevant_chunks(parse_knowledge_dataset(raw_dataset()), snapshot)

    with corpus() as session:
        latest = session.scalar(
            select(ChunkDB.id)
            .join(DocumentVersionDB)
            .where(DocumentVersionDB.document_id == GENERAL, DocumentVersionDB.version_number == 2)
        )

    assert resolved["kq002"] == [latest]
    assert len(snapshot.chunks) == 5


def test_unresolvable_labels_are_all_reported(corpus):
    raw = raw_dataset()
    raw["questions"][0] = question("kq001", "Q one?", "school", [(SCHOOL, 3, 1)])
    raw["questions"][1] = question("kq002", "Q two?", "general", [(GENERAL, 1, 1)])
    raw["questions"][2] = question("kq003", "Q three?", "template", [("templates/none", 1, 1)])

    with pytest.raises(DatasetError) as error:
        resolve_relevant_chunks(parse_knowledge_dataset(raw), load_corpus_snapshot(corpus))

    assert error.value.problems == [
        "kq001: no chunk at school/rules, page 3, chunk 1",
        # A Word chunk has no page, so page 1 does not match it.
        "kq002: no chunk at pm-general/charter-guide, page 1, chunk 1",
        "kq003: no document templates/none",
    ]


# --- Metrics -----------------------------------------------------------------

# Chunk IDs 1-2 are in document A, 3-4 in B, 5-9 in C.
CHUNK_DOCUMENTS = {1: "A", 2: "A", 3: "B", 4: "B", 5: "C", 6: "C", 7: "C", 8: "C", 9: "C"}


def test_question_metrics_match_the_v2_definitions():
    retrieved, relevant = [5, 1, 6, 2, 7], [1, 2, 3]

    scored = score_question(retrieved, relevant, ("A", "B"), CHUNK_DOCUMENTS, 5)
    v2 = evaluation.evaluate_query(retrieved, relevant, 5)

    assert scored["precision@5"] == v2["precision@5"] == 0.4
    assert scored["recall@5"] == v2["recall@5"] == pytest.approx(2 / 3)
    assert scored["f1_score@5"] == v2["f1_score@5"] == pytest.approx(0.5)
    assert scored["reciprocal_rank@5"] == v2["reciprocal_rank@5"] == 0.5
    assert scored["chunk_hit"] is True
    assert scored["document_hit"] is True


def test_document_hit_without_chunk_hit():
    # Chunk 2 is from the right document but is not the labelled evidence.
    scored = score_question([5, 2, 6, 7, 8], [1], ("A",), CHUNK_DOCUMENTS, 5)

    assert scored["document_hit"] is True
    assert scored["chunk_hit"] is False
    assert scored["recall@5"] == 0
    assert scored["reciprocal_rank@5"] == 0


def test_neither_hit_when_the_document_is_not_retrieved():
    scored = score_question([5, 6, 7, 8, 9], [1], ("A",), CHUNK_DOCUMENTS, 5)

    assert scored["document_hit"] is False
    assert scored["chunk_hit"] is False


def test_hits_only_count_the_top_k():
    scored = score_question([5, 6, 7, 8, 9, 1], [1], ("A",), CHUNK_DOCUMENTS, 5)

    assert (scored["chunk_hit"], scored["document_hit"]) == (False, False)


def metrics_dataset():
    def item(question_id, category, chunks, **overrides):
        return question(question_id, f"Question {question_id}?", category, chunks, **overrides)

    raw = raw_dataset()
    raw["questions"] = [
        item("s1", "school", [("A", 1, 1)]),
        item("s2", "school", [("A", 1, 1)]),
        item("g1", "general", [("B", 1, 1)]),
        item("m1", "multi_evidence", [("A", 1, 1), ("B", 1, 1)]),
        item("u1", "unanswerable", [], answerable=False),
        item("u2", "unanswerable", [], answerable=False),
    ]
    return parse_knowledge_dataset(raw)


RELEVANT = {"s1": [1], "s2": [1], "g1": [3], "m1": [1, 3]}
RETRIEVED = {
    "Question s1?": [1, 5, 6, 7, 8],  # evidence at rank 1
    "Question s2?": [5, 2, 6, 7, 8],  # right document, wrong chunk
    "Question g1?": [5, 6, 7, 8, 9],  # nothing
    "Question m1?": [5, 3, 6, 7, 8],  # one of two, at rank 2
    "Question u1?": [5, 6, 7, 8, 9],
    "Question u2?": [1, 3],
}


def evaluate_metrics_dataset():
    asked = []

    def retrieve(text_, k):
        asked.append((text_, k))
        return RETRIEVED[text_]

    result = evaluate_knowledge_retriever(
        metrics_dataset(), RELEVANT, CHUNK_DOCUMENTS, retrieve, 5
    )
    return result, asked


def test_summary_averages_only_the_answerable_questions():
    result, _ = evaluate_metrics_dataset()

    assert result["summary"] == {
        "questions": 4,
        "precision@5": pytest.approx((0.2 + 0 + 0 + 0.2) / 4),
        "recall@5": pytest.approx((1 + 0 + 0 + 0.5) / 4),
        "f1_score@5": pytest.approx((1 / 3 + 0 + 0 + 2 * 0.2 * 0.5 / 0.7) / 4),
        "mrr@5": pytest.approx((1 + 0 + 0 + 0.5) / 4),
        "chunk_hit_rate@5": 0.5,
        "document_hit_rate@5": 0.75,
    }


def test_chunk_and_document_hit_rates_are_reported_separately_per_category():
    result, _ = evaluate_metrics_dataset()
    by_category = result["by_category"]

    assert set(by_category) == {"school", "general", "multi_evidence"}
    assert by_category["school"]["questions"] == 2
    assert by_category["school"]["chunk_hit_rate@5"] == 0.5
    assert by_category["school"]["document_hit_rate@5"] == 1.0
    assert by_category["school"]["mrr@5"] == 0.5
    assert by_category["general"]["chunk_hit_rate@5"] == 0
    assert by_category["general"]["document_hit_rate@5"] == 0
    assert by_category["multi_evidence"]["recall@5"] == 0.5
    assert by_category["multi_evidence"]["chunk_hit_rate@5"] == 1.0


def test_results_are_keyed_by_question_id():
    result, _ = evaluate_metrics_dataset()

    assert list(result["per_question"]) == ["s1", "s2", "g1", "m1"]
    assert result["per_question"]["s2"] == {
        "category": "school",
        "relevant_chunk_ids": [1],
        "retrieved_chunk_ids": [5, 2, 6, 7, 8],
        "retrieved_document_ids": ["C", "A", "C", "C", "C"],
        "precision@5": 0,
        "recall@5": 0,
        "f1_score@5": 0,
        "reciprocal_rank@5": 0,
        "chunk_hit": False,
        "document_hit": True,
    }
    # No question text anywhere in the results.
    assert "Question" not in json.dumps(result)


def test_unanswerable_questions_are_retrieved_but_never_scored():
    result, asked = evaluate_metrics_dataset()

    assert ("Question u1?", 5) in asked and ("Question u2?", 5) in asked
    assert result["unanswerable"] == {
        "u1": {
            "retrieved_chunk_ids": [5, 6, 7, 8, 9],
            "retrieved_document_ids": ["C", "C", "C", "C", "C"],
        },
        "u2": {"retrieved_chunk_ids": [1, 3], "retrieved_document_ids": ["A", "B"]},
    }
    assert "u1" not in result["per_question"]
    assert "unanswerable" not in result["by_category"]
    # Nothing that could be read as a verdict on abstention.
    assert not any(
        word in key
        for entry in result["unanswerable"].values()
        for key in entry
        for word in ("hit", "score", "correct", "abstain", "precision", "recall")
    )


def test_removing_unanswerable_questions_does_not_change_any_average():
    with_unanswerable, _ = evaluate_metrics_dataset()

    full = metrics_dataset()
    only_answerable = type(full)(name=full.name, corpus=full.corpus, questions=full.answerable)

    without = evaluate_knowledge_retriever(
        only_answerable, RELEVANT, CHUNK_DOCUMENTS, lambda q, k: RETRIEVED[q], 5
    )

    assert without["summary"] == with_unanswerable["summary"]
    assert without["by_category"] == with_unanswerable["by_category"]


def test_retrieved_chunk_outside_the_corpus_is_an_error():
    with pytest.raises(ValueError, match="s1: retrieved chunk IDs \\[404\\]"):
        evaluate_knowledge_retriever(
            metrics_dataset(), RELEVANT, CHUNK_DOCUMENTS, lambda q, k: [404], 5
        )


# --- The runner --------------------------------------------------------------


@pytest.fixture
def no_connection(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("no database connection may be opened")

    monkeypatch.setattr(evaluate_knowledge, "create_database_engine", refuse)


@pytest.fixture
def no_retrieval(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("retrieval must not be run")

    monkeypatch.setattr(evaluate_knowledge, "build_retrieval_pipeline", refuse)


def test_runner_evaluates_all_four_retrievers(corpus, tmp_path, capsys):
    dataset_path = write_dataset(tmp_path, raw_dataset(corpus))
    output_path = tmp_path / "results.json"
    before = table_checksums(corpus)

    assert run(dataset_path, output_path) == 0

    report = json.loads(output_path.read_text())

    assert report["dataset"] == "synthetic_v1"
    assert report["database"] == TEST_DATABASE
    assert report["k"] == 5
    assert (report["answerable_questions"], report["unanswerable_questions"]) == (4, 1)
    assert report["retrieval_configuration"]["rrf_k"] == 60
    assert report["retrieval_configuration"]["candidate_k"] == 20
    assert "not evidence of correct abstention" in report["unanswerable_note"]
    assert list(report["retrievers"]) == ["Vector", "BM25", "Hybrid RRF", "Hybrid + reranker"]

    for result in report["retrievers"].values():
        assert list(result["per_question"]) == ["kq001", "kq002", "kq003", "kq004"]
        assert list(result["unanswerable"]) == ["kq005"]
        assert result["summary"]["questions"] == 4
        assert set(result["by_category"]) == {"school", "general", "template", "multi_evidence"}
        for name in (
            "precision@5",
            "recall@5",
            "f1_score@5",
            "mrr@5",
            "chunk_hit_rate@5",
            "document_hit_rate@5",
        ):
            assert 0 <= result["summary"][name] <= 1
        assert result["summary"]["document_hit_rate@5"] >= result["summary"]["chunk_hit_rate@5"]

    # Word overlap is enough for the fakes to find this small corpus's evidence.
    bm25 = report["retrievers"]["BM25"]
    assert bm25["summary"]["chunk_hit_rate@5"] == 1.0
    assert bm25["per_question"]["kq004"]["recall@5"] == 1.0

    # The results file and the printed report contain no document text.
    printed = capsys.readouterr().out
    for passage in (PASSWORDS, PRINTING, CHARTER, RISKS, COSTS):
        assert passage not in output_path.read_text()
        assert passage not in printed

    assert "Unanswerable questions, not scored: 1" in printed
    assert "there is no abstention mechanism yet" in printed
    assert "Category: school" in printed

    # Nothing in the database changed.
    assert table_checksums(corpus) == before


def test_runner_connection_cannot_write(corpus):
    engine = evaluate_knowledge.open_read_only(TEST_DATABASE)

    try:
        for statement in (
            "DELETE FROM chunks",
            "UPDATE source_documents SET approved = false",
            "CREATE TABLE should_not_exist (id integer)",
            "INSERT INTO embedding_models (model_name, model_revision, dimensions, configuration)"
            " VALUES ('m', 'r', 384, '{}')",
        ):
            with pytest.raises(DBAPIError, match="read-only transaction"):
                with engine.begin() as connection:
                    connection.execute(text(statement))
    finally:
        engine.dispose()

    with corpus() as session:
        assert session.scalar(select(func.count()).select_from(ChunkDB)) == 5


def test_runner_refuses_the_benchmark_database(tmp_path, capsys, no_connection):
    # Refused even when a caller names it as the target.
    name = "aipm_rag"
    dataset_path = write_dataset(tmp_path, raw_dataset(database=name))

    assert run(dataset_path, database=name) == 2
    assert "Refusing to evaluate against 'aipm_rag'" in capsys.readouterr().out

    with pytest.raises(evaluate_knowledge.Refused):
        evaluate_knowledge.open_read_only(name)


def test_command_line_always_targets_the_knowledge_database(tmp_path, capsys, monkeypatch, no_connection):
    assert evaluate_knowledge.KNOWLEDGE_DATABASE == "aipm_rag_knowledge"
    assert list(inspect.signature(evaluate_knowledge.main).parameters) == ["argv"]
    assert (
        inspect.signature(evaluate_knowledge.run).parameters["database"].default
        == "aipm_rag_knowledge"
    )

    # A dataset labelled on any other database is refused before connecting,
    # whatever DB_NAME says.
    for name in ("aipm_rag", TEST_DATABASE):
        monkeypatch.setenv("DB_NAME", name)
        dataset_path = write_dataset(tmp_path, raw_dataset(database=name))

        assert evaluate_knowledge.main(["--dataset", str(dataset_path)]) == 2
        output = capsys.readouterr().out
        assert "The dataset was labelled on another database" in output
        assert "this run targets 'aipm_rag_knowledge'" in output

    with pytest.raises(SystemExit):
        evaluate_knowledge.main(["--database", TEST_DATABASE])


def test_command_line_connects_only_to_the_knowledge_database(tmp_path, monkeypatch):
    requested = []

    def record(database_name=None):
        requested.append(database_name)
        raise RuntimeError("stop here")

    monkeypatch.setattr(evaluate_knowledge, "create_database_engine", record)
    monkeypatch.setenv("DB_NAME", "aipm_rag")
    dataset_path = write_dataset(tmp_path, raw_dataset(database="aipm_rag_knowledge"))

    for arguments in (["--dataset", str(dataset_path)], ["--print-fingerprint"]):
        with pytest.raises(RuntimeError, match="stop here"):
            evaluate_knowledge.main(arguments)

    assert requested == ["aipm_rag_knowledge", "aipm_rag_knowledge"]


def test_invalid_dataset_is_refused_before_connecting(tmp_path, capsys, no_connection):
    raw = raw_dataset()
    raw["questions"][0]["category"] = "other"

    assert run(write_dataset(tmp_path, raw)) == 2

    output = capsys.readouterr().out
    assert "Refused: Dataset is invalid. Nothing was evaluated." in output
    assert "question 1 (kq001): category must be one of" in output


def test_fingerprint_mismatch_is_refused_before_retrieval(corpus, tmp_path, capsys, no_retrieval):
    dataset_path = write_dataset(tmp_path, raw_dataset(corpus))

    with corpus.begin() as session:
        session.execute(
            text("UPDATE chunks SET text = text || ' Edited.' WHERE id = (SELECT min(id) FROM chunks)")
        )

    assert run(dataset_path, tmp_path / "results.json") == 2

    output = capsys.readouterr().out
    assert "Refused: Corpus does not match the dataset's fingerprint. Nothing was evaluated." in output
    assert not (tmp_path / "results.json").exists()


def test_changed_chunking_configuration_is_refused(corpus, tmp_path, capsys, no_retrieval):
    raw = raw_dataset(corpus)
    raw["corpus"]["chunk_size"] = 200

    assert run(write_dataset(tmp_path, raw)) == 2
    assert "Corpus does not match the dataset's fingerprint" in capsys.readouterr().out


def test_unresolvable_position_is_refused_before_retrieval(corpus, tmp_path, capsys, no_retrieval):
    raw = raw_dataset(corpus)
    raw["questions"][0] = question("kq001", "Q?", "school", [(SCHOOL, 9, 1)])

    assert run(write_dataset(tmp_path, raw)) == 2
    assert "kq001: no chunk at school/rules, page 9, chunk 1" in capsys.readouterr().out


def test_missing_embeddings_are_refused_before_retrieval(corpus, tmp_path, capsys, no_retrieval):
    dataset_path = write_dataset(tmp_path, raw_dataset(corpus))

    with corpus.begin() as session:
        session.execute(
            text("DELETE FROM chunk_embeddings WHERE id = (SELECT min(id) FROM chunk_embeddings)")
        )

    assert run(dataset_path) == 2
    assert "1 chunks have no embedding" in capsys.readouterr().out


def test_validate_only_checks_everything_and_runs_no_retrieval(corpus, tmp_path, capsys, no_retrieval):
    dataset_path = write_dataset(tmp_path, raw_dataset(corpus))

    assert run(dataset_path, validate_only=True) == 0

    output = capsys.readouterr().out
    assert "Questions: 4 answerable, 1 unanswerable" in output
    assert "Relevant chunk positions resolved: 5" in output
    assert "No retrieval was run." in output


def test_print_fingerprint_reports_the_indexed_corpus(corpus, tmp_path, capsys, no_retrieval):
    assert run(tmp_path / "unused.json", print_fingerprint=True) == 0

    output = capsys.readouterr().out
    assert "Documents:   3" in output
    assert "Chunks:      5" in output
    assert f"Fingerprint: {fingerprint(corpus)}" in output


def test_missing_database_is_refused(tmp_path, capsys):
    name = "aipm_rag_does_not_exist"
    dataset_path = write_dataset(tmp_path, raw_dataset(database=name))

    assert run(dataset_path, database=name) == 2
    assert f"Cannot connect to database '{name}'" in capsys.readouterr().out


# --- The V2 benchmark is untouched -------------------------------------------


def test_v2_loader_and_dataset_are_unchanged():
    data = evaluation_data.load_evaluation_data()

    assert len(data) == 50
    assert sorted(data[0]) == ["id", "question", "rationale", "relevant_chunk_ids", "type"]
    assert list(inspect.signature(evaluation.evaluate_dataset).parameters) == [
        "evaluation_data",
        "retrieve_fn",
        "k",
    ]

    result = evaluation.evaluate_dataset(copy.deepcopy(data[:2]), lambda q, k: [50, 53], 5)
    assert set(result["per_query"][0]) == {
        "question",
        "precision@5",
        "recall@5",
        "f1_score@5",
        "reciprocal_rank@5",
    }
