import math
import re
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import text

from aipm_rag.retrieval.chunks import candidate_filter


def tokenize(text: str) -> list[str]:
    return re.findall(r"\b\w+\b", text.lower())


@dataclass(frozen=True)
class BM25Index:
    """An immutable snapshot of the corpus statistics BM25 needs."""

    chunk_ids: list[int]
    tokenized_documents: list[list[str]]
    document_frequencies: Counter
    average_document_length: float
    fingerprint: tuple[int, int]


def _corpus_statement(approved_only: bool = False):
    return text(f"""
    SELECT c.id, c.text
    FROM chunks c
    JOIN document_versions dv ON dv.version_id = c.version_id
    WHERE {candidate_filter(approved_only)}
    ORDER BY c.id;
""")


def _fingerprint_statement(approved_only: bool = False):
    return text(f"""
    SELECT count(*), coalesce(max(c.id), 0)
    FROM chunks c
    JOIN document_versions dv ON dv.version_id = c.version_id
    WHERE {candidate_filter(approved_only)};
""")


def load_bm25_index(SessionLocal, approved_only: bool = False) -> BM25Index:
    """Build the index from the latest version of every document.

    With `approved_only`, documents not marked approved are left out, so their
    chunks can never be scored.
    """

    with SessionLocal() as session:
        rows = session.execute(_corpus_statement(approved_only)).all()

    chunk_ids = [row.id for row in rows]
    tokenized_documents = [tokenize(row.text) for row in rows]

    document_count = len(tokenized_documents)

    average_document_length = (
        sum(len(document) for document in tokenized_documents) / document_count
        if document_count
        else 0.0
    )

    document_frequencies = Counter()

    for document in tokenized_documents:
        document_frequencies.update(set(document))

    return BM25Index(
        chunk_ids=chunk_ids,
        tokenized_documents=tokenized_documents,
        document_frequencies=document_frequencies,
        average_document_length=average_document_length,
        fingerprint=(document_count, max(chunk_ids, default=0)),
    )


class BM25Retriever:
    """BM25 over an in-memory index that can be rebuilt after ingestion.

    Calling the retriever never touches the database. `refresh` swaps in a new
    snapshot in one assignment, so concurrent calls see either the old index or
    the new one, never a mix.
    """

    def __init__(
        self,
        SessionLocal,
        k1: float = 1.5,
        b: float = 0.75,
        approved_only: bool = False,
    ):
        self._SessionLocal = SessionLocal
        self._k1 = k1
        self._b = b
        self._approved_only = approved_only
        self._index = load_bm25_index(SessionLocal, approved_only)

    def __call__(self, question: str, k: int) -> list[int]:
        index = self._index

        return rank_documents(
            query=question,
            chunk_ids=index.chunk_ids,
            tokenized_documents=index.tokenized_documents,
            document_frequencies=index.document_frequencies,
            average_document_length=index.average_document_length,
            k=k,
            k1=self._k1,
            b=self._b,
        )

    def refresh(self) -> None:
        self._index = load_bm25_index(self._SessionLocal, self._approved_only)

    def refresh_if_stale(self) -> bool:
        """Rebuild only if the searchable chunks changed. Returns True if rebuilt."""

        with self._SessionLocal() as session:
            count, max_id = session.execute(
                _fingerprint_statement(self._approved_only)
            ).one()

        if (count, max_id) == self._index.fingerprint:
            return False

        self.refresh()
        return True


def make_bm25_retriever(
    SessionLocal,
    k1: float = 1.5,
    b: float = 0.75,
    approved_only: bool = False,
) -> BM25Retriever:
    return BM25Retriever(SessionLocal, k1=k1, b=b, approved_only=approved_only)


def calculate_bm25_score(
    query_tokens: set[str],
    document_tokens: list[str],
    document_frequencies: dict[str, int],
    document_count: int,
    average_document_length: float,
    k1: float = 1.5,
    b: float = 0.75,
) -> float:

    term_frequencies = Counter(document_tokens)
    document_length = len(document_tokens)

    score = 0.0

    for term in query_tokens:
        frequency = term_frequencies[term]

        if frequency == 0:
            continue

        df = document_frequencies[term]

        idf = math.log(
            1 + (document_count - df + 0.5) / (df + 0.5)
        )

        numerator = frequency * (k1 + 1)

        denominator = frequency + k1 * (
            1 - b + b * document_length / average_document_length
        )

        score += idf * numerator / denominator

    return score



def rank_documents(
    query: str,
    chunk_ids: list[int],
    tokenized_documents: list[list[str]],
    document_frequencies: dict[str, int],
    average_document_length: float,
    k: int = 5,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[int]:

    if k <= 0:
        raise ValueError("k must be greater than zero.")

    if not tokenized_documents:
        return []

    query_tokens = set(tokenize(query))

    if not query_tokens:
        return []

    if average_document_length <= 0:
        return []

    document_count = len(tokenized_documents)
    scores = []

    for chunk_id, document in zip(chunk_ids, tokenized_documents):
        score = calculate_bm25_score(
            query_tokens=query_tokens,
            document_tokens=document,
            document_frequencies=document_frequencies,
            document_count=document_count,
            average_document_length=average_document_length,
            k1=k1,
            b=b,
        )

        scores.append((score, chunk_id))

    ranked_results = sorted(
        scores,
        key=lambda item: (-item[0], item[1]),
    )

    return [
        chunk_id
        for score, chunk_id in ranked_results[:k]
        if score > 0
    ]
