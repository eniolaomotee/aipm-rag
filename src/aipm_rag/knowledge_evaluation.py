"""Evaluation of retrieval on the PM knowledge corpus.

This is separate from the V2 benchmark in `evaluation.py` and
`evaluation_data.py`, which it reuses but does not change. The differences:

- Relevant chunks are labelled by position (document, page, chunk index), not
  by database ID, and resolved to IDs when an evaluation runs.
- The dataset records a fingerprint of the indexed corpus it was labelled
  against, and is only scored against that exact corpus.
- Results are keyed by question ID.
- Chunk hit rate and document hit rate are reported beside the V2 metrics.
- Unanswerable questions are kept out of every average.

See docs/knowledge-evaluation.md.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

from aipm_rag.evaluation import evaluate_query
from aipm_rag.retrieval.chunks import LATEST_VERSION_FILTER

FINGERPRINT_FORMAT = "aipm-rag-corpus-fingerprint-v1"

UNANSWERABLE = "unanswerable"
CATEGORIES = ("school", "general", "template", "multi_evidence", UNANSWERABLE)
QUESTION_TYPES = ("fact", "definition", "procedure", "comparison", "locate")
LANGUAGES = ("en", "fr")

_SHA256 = re.compile(r"[0-9a-f]{64}")

# (document_id, page, chunk_index); page is None for a Word document.
Position = tuple[str, int | None, int]


class DatasetError(ValueError):
    """The dataset is malformed or does not fit the corpus. One line per problem."""

    def __init__(self, heading: str, problems: list[str]):
        super().__init__(f"{heading}: " + "; ".join(problems))
        self.heading = heading
        self.problems = problems


# --- The indexed corpus -----------------------------------------------------


@dataclass(frozen=True)
class CorpusChunk:
    chunk_id: int
    document_id: str
    page: int | None
    chunk_index: int
    text_sha256: str

    @property
    def position(self) -> Position:
        return (self.document_id, self.page, self.chunk_index)


@dataclass(frozen=True)
class CorpusSnapshot:
    """What retrieval searches: the latest version of every document."""

    # document_id -> content hash of its latest version
    documents: dict[str, str]
    chunks: tuple[CorpusChunk, ...]

    def chunk_documents(self) -> dict[int, str]:
        return {chunk.chunk_id: chunk.document_id for chunk in self.chunks}


_SNAPSHOT_STATEMENT = text(f"""
    SELECT
        dv.document_id,
        dv.content_hash,
        c.id AS chunk_id,
        c.page,
        c.chunk_index,
        c.text
    FROM document_versions dv
    LEFT JOIN chunks c ON c.version_id = dv.version_id
    WHERE {LATEST_VERSION_FILTER}
""")


def load_corpus_snapshot(SessionLocal) -> CorpusSnapshot:
    """Read the searchable corpus. Chunk text is hashed, not kept."""

    with SessionLocal() as session:
        rows = session.execute(_SNAPSHOT_STATEMENT).all()

    documents = {row.document_id: row.content_hash for row in rows}
    chunks = tuple(
        CorpusChunk(
            chunk_id=row.chunk_id,
            document_id=row.document_id,
            page=row.page,
            chunk_index=row.chunk_index,
            text_sha256=hashlib.sha256(row.text.encode("utf-8")).hexdigest(),
        )
        for row in rows
        if row.chunk_id is not None
    )

    return CorpusSnapshot(documents=documents, chunks=chunks)


def fingerprint_payload(snapshot: CorpusSnapshot, chunk_size: int, overlap: int) -> dict:
    """The exact content that is hashed. See docs/knowledge-evaluation.md.

    Database IDs, version IDs and timestamps are left out on purpose, so the
    same files ingested again with the same chunking give the same fingerprint.
    """

    return {
        "format": FINGERPRINT_FORMAT,
        "chunk_size": chunk_size,
        "overlap": overlap,
        "document_count": len(snapshot.documents),
        "chunk_count": len(snapshot.chunks),
        "documents": [
            [document_id, snapshot.documents[document_id]]
            for document_id in sorted(snapshot.documents)
        ],
        "chunks": [
            [chunk.document_id, chunk.page, chunk.chunk_index, chunk.text_sha256]
            for chunk in sorted(
                snapshot.chunks,
                # Chunks without a page sort before those with one.
                key=lambda c: (c.document_id, c.page is not None, c.page or 0, c.chunk_index),
            )
        ],
    }


def corpus_fingerprint(snapshot: CorpusSnapshot, chunk_size: int, overlap: int) -> str:
    """SHA256 of the canonical JSON form of `fingerprint_payload`."""

    canonical = json.dumps(
        fingerprint_payload(snapshot, chunk_size, overlap),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )

    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- The dataset ------------------------------------------------------------


@dataclass(frozen=True)
class CorpusDescription:
    database: str
    documents: int
    chunks: int
    chunk_size: int
    overlap: int
    fingerprint_sha256: str


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    category: str
    question_type: str
    language: str
    answerable: bool
    expected_answer: str
    relevant_documents: tuple[str, ...]
    relevant_chunks: tuple[Position, ...]
    rationale: str


@dataclass(frozen=True)
class KnowledgeDataset:
    name: str
    corpus: CorpusDescription
    questions: tuple[Question, ...]

    @property
    def answerable(self) -> tuple[Question, ...]:
        return tuple(q for q in self.questions if q.answerable)

    @property
    def unanswerable(self) -> tuple[Question, ...]:
        return tuple(q for q in self.questions if not q.answerable)


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_count(value, minimum: int = 0) -> bool:
    # bool is an int in Python; it is not a count.
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _corpus_problems(corpus) -> list[str]:
    if not isinstance(corpus, dict):
        return ["corpus must be an object"]

    problems = []

    if not _is_text(corpus.get("database")):
        problems.append("corpus.database must be a non-empty string")
    for key, minimum in (("documents", 1), ("chunks", 1), ("chunk_size", 1), ("overlap", 0)):
        if not _is_count(corpus.get(key), minimum):
            problems.append(f"corpus.{key} must be a whole number of at least {minimum}")
    fingerprint = corpus.get("fingerprint_sha256")
    if not isinstance(fingerprint, str) or not _SHA256.fullmatch(fingerprint):
        problems.append("corpus.fingerprint_sha256 must be 64 lowercase hex characters")

    return problems


def _position_problems(item) -> list[str]:
    if not isinstance(item, dict):
        return ["each relevant chunk must be an object"]

    problems = []

    if set(item) != {"document_id", "page", "chunk_index"}:
        problems.append("a relevant chunk needs exactly document_id, page and chunk_index")
        return problems
    if not _is_text(item["document_id"]):
        problems.append("relevant chunk document_id must be a non-empty string")
    if item["page"] is not None and not _is_count(item["page"], 1):
        problems.append("relevant chunk page must be null or a whole number of at least 1")
    if not _is_count(item["chunk_index"], 1):
        problems.append("relevant chunk chunk_index must be a whole number of at least 1")

    return problems


_QUESTION_KEYS = (
    "id",
    "question",
    "category",
    "question_type",
    "language",
    "answerable",
    "expected_answer",
    "relevant_documents",
    "relevant_chunks",
    "rationale",
)


def _question_problems(item) -> list[str]:
    if not isinstance(item, dict):
        return ["is not an object"]

    missing = [key for key in _QUESTION_KEYS if key not in item]
    if missing:
        return [f"missing {', '.join(missing)}"]

    problems = []

    for key in ("id", "question", "expected_answer", "rationale"):
        if not _is_text(item[key]):
            problems.append(f"{key} must be a non-empty string")
    for key, allowed in (
        ("category", CATEGORIES),
        ("question_type", QUESTION_TYPES),
        ("language", LANGUAGES),
    ):
        if item[key] not in allowed:
            problems.append(f"{key} must be one of {', '.join(allowed)}")
    if item["answerable"] is not True and item["answerable"] is not False:
        problems.append("answerable must be true or false")

    documents = item["relevant_documents"]
    chunks = item["relevant_chunks"]

    if not isinstance(documents, list) or not all(_is_text(d) for d in documents):
        problems.append("relevant_documents must be a list of document IDs")
        documents = None
    elif len(set(documents)) != len(documents):
        problems.append("relevant_documents contains a duplicate")

    if not isinstance(chunks, list):
        problems.append("relevant_chunks must be a list")
        chunks = None
    else:
        position_problems = [p for chunk in chunks for p in _position_problems(chunk)]
        problems.extend(dict.fromkeys(position_problems))
        if position_problems:
            chunks = None

    if problems or documents is None or chunks is None:
        return problems

    positions = [(c["document_id"], c["page"], c["chunk_index"]) for c in chunks]

    if len(set(positions)) != len(positions):
        problems.append("relevant_chunks contains a duplicate")

    if (item["category"] == UNANSWERABLE) == item["answerable"]:
        problems.append("the unanswerable category is for exactly the questions with answerable false")

    if item["answerable"]:
        if not chunks:
            problems.append("an answerable question needs at least one relevant chunk")
        # The two lists must agree, so a document hit and a chunk hit are
        # judged against the same evidence.
        if set(documents) != {position[0] for position in positions}:
            problems.append(
                "relevant_documents must be exactly the documents of the relevant chunks"
            )
        if item["category"] == "multi_evidence" and len(set(positions)) < 2:
            problems.append("a multi_evidence question needs at least two relevant chunks")
    elif documents or chunks:
        problems.append("an unanswerable question must have no relevant documents or chunks")

    return problems


def parse_knowledge_dataset(raw) -> KnowledgeDataset:
    """Validate the dataset's form. Raises DatasetError listing every problem.

    This needs no database. `resolve_relevant_chunks` and the fingerprint
    check tie the dataset to an actual corpus.
    """

    if not isinstance(raw, dict):
        raise DatasetError("Dataset is invalid", ["expected a JSON object"])

    problems = []

    if not _is_text(raw.get("dataset")):
        problems.append("dataset must be a non-empty name")

    problems.extend(_corpus_problems(raw.get("corpus")))

    questions = raw.get("questions")

    if not isinstance(questions, list) or not questions:
        problems.append("questions must be a non-empty list")
        questions = []

    for position, item in enumerate(questions, start=1):
        label = f"question {position}"
        if isinstance(item, dict) and _is_text(item.get("id")):
            label += f" ({item['id']})"
        problems.extend(f"{label}: {problem}" for problem in _question_problems(item))

    for key in ("id", "question"):
        seen = set()
        for item in questions:
            value = item.get(key) if isinstance(item, dict) else None
            if isinstance(value, str) and value.strip() in seen:
                problems.append(f"duplicate {key}: {value.strip()}")
            if isinstance(value, str):
                seen.add(value.strip())

    if problems:
        raise DatasetError("Dataset is invalid", problems)

    corpus = raw["corpus"]

    return KnowledgeDataset(
        name=raw["dataset"],
        corpus=CorpusDescription(
            database=corpus["database"],
            documents=corpus["documents"],
            chunks=corpus["chunks"],
            chunk_size=corpus["chunk_size"],
            overlap=corpus["overlap"],
            fingerprint_sha256=corpus["fingerprint_sha256"],
        ),
        questions=tuple(
            Question(
                id=item["id"],
                question=item["question"],
                category=item["category"],
                question_type=item["question_type"],
                language=item["language"],
                answerable=item["answerable"],
                expected_answer=item["expected_answer"],
                relevant_documents=tuple(item["relevant_documents"]),
                relevant_chunks=tuple(
                    (c["document_id"], c["page"], c["chunk_index"])
                    for c in item["relevant_chunks"]
                ),
                rationale=item["rationale"],
            )
            for item in questions
        ),
    )


def load_knowledge_dataset(path: Path) -> KnowledgeDataset:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise DatasetError("Dataset cannot be read", [str(error)]) from error

    return parse_knowledge_dataset(raw)


# --- Tying the dataset to the corpus ---------------------------------------


def check_corpus_matches(dataset: KnowledgeDataset, snapshot: CorpusSnapshot) -> None:
    """Raise DatasetError unless the corpus is the one the dataset was labelled on."""

    described = dataset.corpus
    actual = corpus_fingerprint(snapshot, described.chunk_size, described.overlap)

    if actual == described.fingerprint_sha256:
        return

    problems = []

    if len(snapshot.documents) != described.documents:
        problems.append(
            f"documents: the dataset expects {described.documents}, "
            f"the database has {len(snapshot.documents)}"
        )
    if len(snapshot.chunks) != described.chunks:
        problems.append(
            f"chunks: the dataset expects {described.chunks}, "
            f"the database has {len(snapshot.chunks)}"
        )
    if not problems:
        problems.append(
            "the counts match, so a document version, a chunk's text or position, "
            "or the chunking configuration differs"
        )
    problems.append(f"expected fingerprint {described.fingerprint_sha256}")
    problems.append(f"actual fingerprint   {actual}")

    raise DatasetError("Corpus does not match the dataset's fingerprint", problems)


def _describe(position: Position) -> str:
    document_id, page, chunk_index = position
    return f"{document_id}, page {'none' if page is None else page}, chunk {chunk_index}"


def resolve_relevant_chunks(
    dataset: KnowledgeDataset, snapshot: CorpusSnapshot
) -> dict[str, list[int]]:
    """Map each answerable question ID to the database IDs of its relevant chunks.

    Raises DatasetError if a labelled document or position is not in the corpus.
    """

    chunk_ids = {chunk.position: chunk.chunk_id for chunk in snapshot.chunks}
    problems = []
    resolved = {}

    for question in dataset.answerable:
        for document_id in question.relevant_documents:
            if document_id not in snapshot.documents:
                problems.append(f"{question.id}: no document {document_id}")

        missing = [p for p in question.relevant_chunks if p not in chunk_ids]
        problems.extend(
            f"{question.id}: no chunk at {_describe(position)}"
            for position in missing
            if position[0] in snapshot.documents
        )

        if not missing:
            resolved[question.id] = [chunk_ids[p] for p in question.relevant_chunks]

    if problems:
        raise DatasetError("Labels do not resolve to chunks in the corpus", problems)

    return resolved


# --- Scoring ----------------------------------------------------------------


def metric_names(k: int) -> list[str]:
    return [
        f"precision@{k}",
        f"recall@{k}",
        f"f1_score@{k}",
        f"mrr@{k}",
        f"chunk_hit_rate@{k}",
        f"document_hit_rate@{k}",
    ]


def score_question(
    retrieved_ids: list[int],
    relevant_ids: list[int],
    relevant_documents: tuple[str, ...],
    chunk_documents: dict[int, str],
    k: int,
) -> dict:
    """Metrics for one answerable question.

    Precision, recall, F1 and reciprocal rank come from the V2 `evaluate_query`,
    so they mean the same thing in both benchmarks.

    - chunk_hit: a labelled relevant chunk is in the top k. The evidence was found.
    - document_hit: a chunk in the top k belongs to a labelled relevant document.
      The right document was found, possibly through a chunk that does not hold
      the evidence. A chunk hit implies a document hit; the reverse does not hold.
    """

    top = retrieved_ids[:k]
    metrics = evaluate_query(retrieved_ids, relevant_ids, k)

    return {
        f"precision@{k}": metrics[f"precision@{k}"],
        f"recall@{k}": metrics[f"recall@{k}"],
        f"f1_score@{k}": metrics[f"f1_score@{k}"],
        f"reciprocal_rank@{k}": metrics[f"reciprocal_rank@{k}"],
        "chunk_hit": bool(set(top) & set(relevant_ids)),
        "document_hit": any(
            chunk_documents[chunk_id] in relevant_documents for chunk_id in top
        ),
    }


def _summarise(per_question: list[dict], k: int) -> dict:
    count = len(per_question)

    def mean(key: str) -> float:
        return sum(result[key] for result in per_question) / count

    return {
        "questions": count,
        f"precision@{k}": mean(f"precision@{k}"),
        f"recall@{k}": mean(f"recall@{k}"),
        f"f1_score@{k}": mean(f"f1_score@{k}"),
        f"mrr@{k}": mean(f"reciprocal_rank@{k}"),
        f"chunk_hit_rate@{k}": mean("chunk_hit"),
        f"document_hit_rate@{k}": mean("document_hit"),
    }


def evaluate_knowledge_retriever(
    dataset: KnowledgeDataset,
    relevant_chunk_ids: dict[str, list[int]],
    chunk_documents: dict[int, str],
    retrieve_fn: Callable[[str, int], list[int]],
    k: int = 5,
) -> dict:
    """Run one retriever over the dataset.

    Returns:
        summary: averages over the answerable questions only.
        by_category: the same averages per question category.
        per_question: every answerable question's results, keyed by question ID.
        unanswerable: what was retrieved for each unanswerable question, keyed
            by question ID, with no score. Retrieval returns its top k whatever
            the question, so these results say nothing about whether the system
            would decline to answer.
    """

    if k <= 0:
        raise ValueError("k must be a positive integer")

    if not dataset.answerable:
        raise ValueError("The dataset has no answerable questions to score")

    def retrieve(question: Question) -> tuple[list[int], list[str]]:
        retrieved = list(retrieve_fn(question.question, k))[:k]
        unknown = [chunk_id for chunk_id in retrieved if chunk_id not in chunk_documents]

        if unknown:
            raise ValueError(
                f"{question.id}: retrieved chunk IDs {unknown} are not in the corpus snapshot"
            )

        return retrieved, [chunk_documents[chunk_id] for chunk_id in retrieved]

    per_question = {}
    unanswerable = {}

    for question in dataset.questions:
        retrieved, retrieved_documents = retrieve(question)

        if not question.answerable:
            unanswerable[question.id] = {
                "retrieved_chunk_ids": retrieved,
                "retrieved_document_ids": retrieved_documents,
            }
            continue

        relevant = relevant_chunk_ids[question.id]

        per_question[question.id] = {
            "category": question.category,
            "relevant_chunk_ids": relevant,
            "retrieved_chunk_ids": retrieved,
            "retrieved_document_ids": retrieved_documents,
            **score_question(
                retrieved, relevant, question.relevant_documents, chunk_documents, k
            ),
        }

    by_category = {
        category: _summarise(results, k)
        for category in CATEGORIES
        if (results := [r for r in per_question.values() if r["category"] == category])
    }

    return {
        "k": k,
        "summary": _summarise(list(per_question.values()), k),
        "by_category": by_category,
        "per_question": per_question,
        "unanswerable": unanswerable,
    }
