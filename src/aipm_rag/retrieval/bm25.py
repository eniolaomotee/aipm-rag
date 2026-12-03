import math
import re
from collections import Counter
from collections.abc import Callable

from sqlalchemy import text


def tokenize(text: str) -> list[str]:
    return re.findall(r"\b\w+\b", text.lower())


def make_bm25_retriever(
    SessionLocal,
    k1: float = 1.5,
    b: float = 0.75,
) -> Callable[[str, int], list[int]]:

    statement = text("""
        SELECT id, text
        FROM chunks
        ORDER BY id;
    """)

    with SessionLocal() as session:
        rows = session.execute(statement).all()

    chunk_ids = [row.id for row in rows]
    tokenized_documents = [tokenize(row.text) for row in rows]

    document_count = len(tokenized_documents)

    if document_count == 0:
        raise ValueError("Cannot build BM25 index from an empty corpus.")

    document_lengths = [
        len(document) for document in tokenized_documents
    ]

    average_document_length = (
        sum(document_lengths) / document_count
    )

    document_frequencies = Counter()

    for document in tokenized_documents:
        document_frequencies.update(set(document))

    
    def retrieve_chunks(question: str, k: int) -> list[int]:
        return rank_documents(
        query=question,
        chunk_ids=chunk_ids,
        tokenized_documents=tokenized_documents,
        document_frequencies=document_frequencies,
        average_document_length=average_document_length,
        k=k,
        k1=k1,
        b=b,
    )

    return retrieve_chunks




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
