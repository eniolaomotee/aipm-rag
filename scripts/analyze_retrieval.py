
"""Compare vector, BM25, and hybrid retrieval across the evaluation dataset."""

from collections import Counter

from sqlalchemy import bindparam, text

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.hybrid import reciprocal_rank_fusion
from aipm_rag.retrieval.vector import make_pgvector_retriever

MODEL_ID = 1
CANDIDATE_K = 20
RRF_K = 60
FINAL_K = 5


def best_rank(
    relevant_ids: set[int],
    ranking: list[int],
) -> int | None:
    """Return the rank of the first relevant chunk, or None."""
    positions = {
        chunk_id: rank
        for rank, chunk_id in enumerate(ranking, start=1)
    }

    relevant_ranks = [
        positions[chunk_id]
        for chunk_id in relevant_ids
        if chunk_id in positions
    ]

    return min(relevant_ranks) if relevant_ranks else None


def format_rank(rank: int | None) -> str:
    return str(rank) if rank is not None else "—"


def explain_rrf(
    vector_ids: list[int],
    bm25_ids: list[int],
    rrf_k: int = 60,
) -> list[dict]:
    """Explain how each retriever contributes to RRF scores."""

    contributions = {}

    for name, ranking in [
        ("vector", vector_ids),
        ("bm25", bm25_ids),
    ]:
        for rank, chunk_id in enumerate(ranking, start=1):
            if chunk_id not in contributions:
                contributions[chunk_id] = {
                    "chunk_id": chunk_id,
                    "vector_rank": None,
                    "bm25_rank": None,
                    "rrf_score": 0.0,
                }

            contributions[chunk_id][f"{name}_rank"] = rank
            contributions[chunk_id]["rrf_score"] += (
                1 / (rrf_k + rank)
            )

    return sorted(
        contributions.values(),
        key=lambda item: -item["rrf_score"],
    )


def main() -> None:
    evaluation_data = load_evaluation_data()

    all_gold_ids = {
        chunk_id
        for item in evaluation_data
        for chunk_id in item["relevant_chunk_ids"]
    }

    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        # Check whether every labelled chunk ID exists in the corpus.
        statement = text("""
            SELECT id
            FROM chunks
            WHERE id IN :chunk_ids
        """).bindparams(
            bindparam("chunk_ids", expanding=True)
        )

        with SessionLocal() as session:
            existing_gold_ids = set(
                session.execute(
                    statement,
                    {"chunk_ids": list(all_gold_ids)},
                ).scalars().all()
            )

        missing_gold_ids = all_gold_ids - existing_gold_ids

        print("========== GOLD LABEL VALIDATION ==========")
        print(f"Gold chunk IDs: {len(all_gold_ids)}")
        print(f"Existing in corpus: {len(existing_gold_ids)}")
        print(f"Missing from corpus: {len(missing_gold_ids)}")

        if missing_gold_ids:
            print(f"Missing IDs: {sorted(missing_gold_ids)}")

        # Build retrievers once.
        model = load_embedding_model()

        vector_retriever = make_pgvector_retriever(
            model=model,
            SessionLocal=SessionLocal,
            model_id=MODEL_ID,
        )

        bm25_retriever = make_bm25_retriever(
            SessionLocal=SessionLocal,
        )

        category_counts = Counter()
        hybrid_top5_hits = 0
        hybrid_top20_hits = 0

        print("\n========== PER-QUESTION DIAGNOSTICS ==========")

        for item in evaluation_data:
            question = item["question"]
            gold_ids = set(item["relevant_chunk_ids"])
            valid_gold_ids = gold_ids & existing_gold_ids

            vector_ids = vector_retriever(
                question,
                CANDIDATE_K,
            )

            bm25_ids = bm25_retriever(
                question,
                CANDIDATE_K,
            )

            hybrid_ids = reciprocal_rank_fusion(
                rankings=[vector_ids, bm25_ids],
                rrf_k=RRF_K,
                limit=CANDIDATE_K,
            )
            
            
            if (
                "reranker improve nDCG@10" in question
            ):
                print("\n========== RRF SCORE BREAKDOWN ==========")

                breakdown = explain_rrf(
                    vector_ids=vector_ids,
                    bm25_ids=bm25_ids,
                    rrf_k=RRF_K,
                )

                for position, item in enumerate(breakdown[:10], start=1):
                    print(
                        f"Hybrid rank: {position} | "
                        f"Chunk: {item['chunk_id']} | "
                        f"Vector rank: {item['vector_rank']} | "
                        f"BM25 rank: {item['bm25_rank']} | "
                        f"RRF score: {item['rrf_score']:.6f}"
                    )


            if not valid_gold_ids:
                category = "invalid_gold_labels"
            else:
                vector_hit = bool(valid_gold_ids.intersection(vector_ids))
                bm25_hit = bool(valid_gold_ids.intersection(bm25_ids))

                if vector_hit and bm25_hit:
                    category = "both_retrievers"
                elif vector_hit:
                    category = "vector_only"
                elif bm25_hit:
                    category = "bm25_only"
                else:
                    category = "neither_retriever"

            category_counts[category] += 1

            vector_rank = best_rank(valid_gold_ids, vector_ids)
            bm25_rank = best_rank(valid_gold_ids, bm25_ids)
            hybrid_rank = best_rank(valid_gold_ids, hybrid_ids)

            hybrid_top5_hit = (
                hybrid_rank is not None and hybrid_rank <= FINAL_K
            )
            hybrid_top20_hit = hybrid_rank is not None

            hybrid_top5_hits += hybrid_top5_hit
            hybrid_top20_hits += hybrid_top20_hit

            print(f"\nQuestion: {question}")
            print(f"Gold IDs: {sorted(gold_ids)}")
            print(f"Vector best rank: {format_rank(vector_rank)}")
            print(f"BM25 best rank: {format_rank(bm25_rank)}")
            print(f"Hybrid best rank: {format_rank(hybrid_rank)}")
            print(f"Candidate category: {category}")
            print(
                f"Hybrid top {FINAL_K}: "
                f"{'HIT' if hybrid_top5_hit else 'MISS'}"
            )

            if gold_ids - existing_gold_ids:
                print(
                    "Gold IDs missing from corpus: "
                    f"{sorted(gold_ids - existing_gold_ids)}"
                )

        total = len(evaluation_data)

        print("\n========== DIAGNOSTIC SUMMARY ==========")

        for category, count in sorted(category_counts.items()):
            print(f"{category}: {count}/{total}")

        print(
            f"\nHybrid top {FINAL_K} hits: "
            f"{hybrid_top5_hits}/{total} "
            f"({hybrid_top5_hits / total:.1%})"
        )

        print(
            f"Hybrid top {CANDIDATE_K} hits: "
            f"{hybrid_top20_hits}/{total} "
            f"({hybrid_top20_hits / total:.1%})"
        )

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
