
from collections.abc import Callable

from sentence_transformers import CrossEncoder
from sqlalchemy import ARRAY, Integer, bindparam, text


def rerank_chunks(
    question: str,
    candidate_chunks: list[dict],
    model: CrossEncoder,
    limit: int = 5,
) -> list[int]:
    """Rerank candidate chunks using a cross-encoder."""

    if not question.strip():
        raise ValueError("Question cannot be empty.")

    if limit <= 0:
        raise ValueError("Limit must be greater than zero.")

    if not candidate_chunks:
        return []

    for chunk in candidate_chunks:
        if "chunk_id" not in chunk or "text" not in chunk:
            raise ValueError("Each candidate must contain chunk_id and text.")

        if not isinstance(chunk["text"], str) or not chunk["text"].strip():
            raise ValueError("Chunk text cannot be empty.")

    pairs = [
        (question, chunk["text"])
        for chunk in candidate_chunks
    ]

    scores = model.predict(pairs)

    scored_chunks = [
        (chunk["chunk_id"], float(score))
        for chunk, score in zip(candidate_chunks, scores, strict=True)
    ]

    scored_chunks.sort(key=lambda item: item[1], reverse=True)

    return [
        chunk_id
        for chunk_id, score in scored_chunks[:limit]
    ]


def make_reranking_retriever(
    hybrid_retriever: Callable[[str, int], list[int]],
    SessionLocal,
    model: CrossEncoder,
    candidate_k: int = 20,
) -> Callable[[str, int], list[int]]:

    if candidate_k <= 0:
        raise ValueError("candidate_k must be greater than zero.")

    statement = text("""
        SELECT id AS chunk_id, text
        FROM chunks
        WHERE id = ANY(:chunk_ids);
    """).bindparams(
        bindparam("chunk_ids", type_=ARRAY(Integer))
    )

    def retrieve_chunks(question: str, k: int) -> list[int]:
        if not question.strip():
            raise ValueError("Question cannot be empty.")

        if k <= 0:
            raise ValueError("k must be greater than zero.")

        candidate_ids = hybrid_retriever(question, candidate_k)

        if not candidate_ids:
            return []

        with SessionLocal.begin() as session:
            results = session.execute(
                statement,
                {"chunk_ids": candidate_ids},
            ).mappings().all()

        chunks_by_id = {
            row["chunk_id"]: {
                "chunk_id": row["chunk_id"],
                "text": row["text"],
            }
            for row in results
        }

        candidate_chunks = [
            chunks_by_id[chunk_id]
            for chunk_id in candidate_ids
            if chunk_id in chunks_by_id
        ]

        return rerank_chunks(
            question=question,
            candidate_chunks=candidate_chunks,
            model=model,
            limit=k,
        )

    return retrieve_chunks
