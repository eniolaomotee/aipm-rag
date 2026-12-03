
from sentence_transformers import CrossEncoder
from sqlalchemy import ARRAY, Integer, bindparam, text

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.hybrid import make_hybrid_retriever
from aipm_rag.retrieval.vector import make_pgvector_retriever


QUESTIONS_TO_INSPECT = {
    "What is the bag-of-words approach to representing text?",
    "What is quantization and why is it useful for LLMs?",
}

CANDIDATE_K = 20
TOP_N = 10


def main():
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        print("Loading retrieval models...")

        embedding_model = load_embedding_model()

        cross_encoder = CrossEncoder(
            "cross-encoder/ms-marco-MiniLM-L-6-v2"
        )

        vector_retriever = make_pgvector_retriever(
            model=embedding_model,
            SessionLocal=SessionLocal,
            model_id=1,
        )

        bm25_retriever = make_bm25_retriever(
            SessionLocal=SessionLocal,
        )

        hybrid_retriever = make_hybrid_retriever(
            vector_retriever=vector_retriever,
            bm25_retriever=bm25_retriever,
            candidate_k=CANDIDATE_K,
            rrf_k=60,
            vector_weight=1.0,
            bm25_weight=1.0,
        )

        statement = text("""
            SELECT id AS chunk_id, text
            FROM chunks
            WHERE id = ANY(:chunk_ids);
        """).bindparams(
            bindparam("chunk_ids", type_=ARRAY(Integer))
        )

        evaluation_data = load_evaluation_data()

        inspected_questions = 0

        print("\nINSPECTING CROSS-ENCODER RANKINGS")

        for item in evaluation_data:
            question = item["question"]

            if question not in QUESTIONS_TO_INSPECT:
                continue

            inspected_questions += 1

            gold_ids = set(item["relevant_chunk_ids"])

            print("\n" + "=" * 90)
            print(f"QUESTION: {question}")
            print(f"ORIGINAL GOLD IDS: {sorted(gold_ids)}")

            # Stage 1: Retrieve the top 20 hybrid candidates.
            candidate_ids = hybrid_retriever(
                question,
                CANDIDATE_K,
            )

            if len(candidate_ids) != len(set(candidate_ids)):
                raise RuntimeError(
                    f"Duplicate candidate IDs for: {question}"
                )

            print(f"\nHYBRID CANDIDATE IDS: {candidate_ids}")

            if not candidate_ids:
                print("No candidates returned.")
                continue

            # Stage 2: Fetch candidate passage text.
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

            # Ensure all candidate IDs exist in the database.
            missing_ids = set(candidate_ids) - set(chunks_by_id)

            if missing_ids:
                raise RuntimeError(
                    f"Candidate IDs missing from database: "
                    f"{sorted(missing_ids)}"
                )

            # Restore the hybrid ranking order.
            candidate_chunks = [
                chunks_by_id[chunk_id]
                for chunk_id in candidate_ids
            ]

            # Stage 3: Score each question-passage pair.
            pairs = [
                (question, chunk["text"])
                for chunk in candidate_chunks
            ]

            scores = cross_encoder.predict(pairs)

            if len(scores) != len(candidate_chunks):
                raise RuntimeError(
                    "Cross-encoder returned an unexpected "
                    "number of scores."
                )

            scored_chunks = sorted(
                [
                    (chunk, float(score))
                    for chunk, score in zip(
                        candidate_chunks,
                        scores,
                        strict=True,
                    )
                ],
                key=lambda item: item[1],
                reverse=True,
            )

            # Validate that reranking preserves the candidate set.
            ranked_ids = [
                chunk["chunk_id"]
                for chunk, score in scored_chunks
            ]

            assert set(ranked_ids) == set(candidate_ids)
            assert len(ranked_ids) == len(candidate_ids)

            # Stage 4: Display the top 10 with complete text.
            print(f"\nCROSS-ENCODER TOP {TOP_N}")

            for rank, (chunk, score) in enumerate(
                scored_chunks[:TOP_N],
                start=1,
            ):
                chunk_id = chunk["chunk_id"]
                is_gold = chunk_id in gold_ids

                print("\n" + "-" * 90)
                print(
                    f"RANK: {rank} | "
                    f"CHUNK ID: {chunk_id} | "
                    f"SCORE: {score:.4f}"
                )
                print(f"IN ORIGINAL GOLD SET: {is_gold}")
                print("\nPASSAGE:")
                print(chunk["text"])

            # Stage 5: Show relevant gold passages that were
            # not included in the cross-encoder top 10.
            top_ids = {
                chunk["chunk_id"]
                for chunk, score in scored_chunks[:TOP_N]
            }

            gold_outside_top10 = gold_ids - top_ids

            print("\n" + "-" * 90)
            print("GOLD IDS OUTSIDE CROSS-ENCODER TOP 10:")
            print(sorted(gold_outside_top10))

        print("\n" + "=" * 90)
        print(
            f"Completed inspection of "
            f"{inspected_questions} questions."
        )

        if inspected_questions != len(QUESTIONS_TO_INSPECT):
            print(
                "WARNING: Not all requested questions were found "
                "in the evaluation dataset."
            )

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
