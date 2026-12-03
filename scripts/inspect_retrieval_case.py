
"""Inspect vector, BM25, and hybrid results for one evaluation question."""

from sqlalchemy import bindparam, text

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.hybrid import make_hybrid_retriever
from aipm_rag.retrieval.vector import make_pgvector_retriever

MODEL_ID = 1
CANDIDATE_K = 20

TARGET_QUESTION = (
    "How much did a reranker improve nDCG@10 on the MIRACL benchmark?"
)


def main() -> None:
    evaluation_data = load_evaluation_data()

    item = next(
        entry
        for entry in evaluation_data
        if entry["question"] == TARGET_QUESTION
    )

    relevant_ids = set(item["relevant_chunk_ids"])

    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        model = load_embedding_model()

        vector_retriever = make_pgvector_retriever(
            model=model,
            SessionLocal=SessionLocal,
            model_id=MODEL_ID,
        )

        bm25_retriever = make_bm25_retriever(
            SessionLocal=SessionLocal,
        )

        hybrid_retriever = make_hybrid_retriever(
            vector_retriever=vector_retriever,
            bm25_retriever=bm25_retriever,
            candidate_k=CANDIDATE_K,
            rrf_k=60,
        )

        vector_ids = vector_retriever(TARGET_QUESTION, CANDIDATE_K)
        bm25_ids = bm25_retriever(TARGET_QUESTION, CANDIDATE_K)
        hybrid_ids = hybrid_retriever(TARGET_QUESTION, CANDIDATE_K)

        print(f"\nQUESTION: {TARGET_QUESTION}")
        print(f"GOLD CHUNK IDS: {sorted(relevant_ids)}")

        rankings = {
            "VECTOR": vector_ids,
            "BM25": bm25_ids,
            "HYBRID": hybrid_ids,
        }

        for name, ids in rankings.items():
            found = relevant_ids.intersection(ids)

            print(f"\n{name}")
            print(f"Top 5: {ids[:5]}")
            print(f"Relevant chunks found in top 20: {sorted(found)}")
            print(f"Relevant chunks missing: {sorted(relevant_ids - set(ids))}")

        all_ids = set(vector_ids + bm25_ids + hybrid_ids) | relevant_ids

        statement = text("""
            SELECT id, text
            FROM chunks
            WHERE id IN :chunk_ids
        """).bindparams(
            bindparam("chunk_ids", expanding=True)
        )

        with SessionLocal() as session:
            rows = session.execute(
                statement,
                {"chunk_ids": list(all_ids)},
            ).all()

        chunk_texts = {row.id: row.text for row in rows}

        # Show the top five from each retriever.
        for name, ids in rankings.items():
            print(f"\n{'=' * 20} {name} TOP 5 {'=' * 20}")

            for rank, chunk_id in enumerate(ids[:5], start=1):
                marker = "GOLD" if chunk_id in relevant_ids else ""
                content = chunk_texts.get(chunk_id, "[Chunk not found]")

                print(f"\nRank: {rank} | Chunk: {chunk_id} | {marker}")
                print(content[:500])

        # Show the complete text of every gold chunk.
        print("\n========== GOLD CHUNKS ==========")

        for chunk_id in sorted(relevant_ids):
            print(f"\nChunk ID: {chunk_id}")
            print(chunk_texts.get(chunk_id, "[Chunk not found]"))

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
