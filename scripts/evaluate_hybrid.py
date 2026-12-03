
"""Evaluate hybrid retrieval (Vector + BM25 + RRF)."""

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.evaluation import evaluate_dataset
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.hybrid import make_hybrid_retriever
from aipm_rag.retrieval.vector import make_pgvector_retriever

MODEL_ID = 1
K = 5
CANDIDATE_K = 20
RRF_K = 60


def main() -> None:
    embedding_model = load_embedding_model()
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        # Initialise individual retrievers
        vector_retriever = make_pgvector_retriever(
            model=embedding_model,
            SessionLocal=SessionLocal,
            model_id=MODEL_ID,
        )

        bm25_retriever = make_bm25_retriever(
            SessionLocal=SessionLocal,
        )

        # Combine them using RRF
        hybrid_retriever = make_hybrid_retriever(
            vector_retriever=vector_retriever,
            bm25_retriever=bm25_retriever,
            candidate_k=20,
            rrf_k=60,
            vector_weight=2.0,
            bm25_weight=1.0,
        )

        # Evaluate against the same labelled dataset
        results = evaluate_dataset(
            evaluation_data=load_evaluation_data(),
            retrieve_fn=hybrid_retriever,
            k=K,
        )

        print("HYBRID RETRIEVAL RESULTS PER QUERY")
        for result in results["per_query"]:
            print(result)

        print("\nHYBRID RETRIEVAL SUMMARY")
        for metric, value in results["summary"].items():
            print(f"{metric}: {value:.4f}")

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
