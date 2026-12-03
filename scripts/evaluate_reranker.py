
from sentence_transformers import CrossEncoder

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.evaluation import evaluate_dataset
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.hybrid import make_hybrid_retriever
from aipm_rag.retrieval.reranker import make_reranking_retriever
from aipm_rag.retrieval.vector import make_pgvector_retriever


def main():
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        # Load the embedding model
        embedding_model = load_embedding_model()

        # Build individual retrievers
        vector_retriever = make_pgvector_retriever(
            model=embedding_model,
            SessionLocal=SessionLocal,
            model_id=1,
        )

        bm25_retriever = make_bm25_retriever(
            SessionLocal=SessionLocal,
        )

        # Standard equal-weight RRF
        hybrid_retriever = make_hybrid_retriever(
            vector_retriever=vector_retriever,
            bm25_retriever=bm25_retriever,
            candidate_k=20,
            rrf_k=60,
            vector_weight=1.0,
            bm25_weight=1.0,
        )

        # Load cross-encoder once
        cross_encoder = CrossEncoder(
            "cross-encoder/ms-marco-MiniLM-L-6-v2"
        )

        # Build reranking retriever
        reranking_retriever = make_reranking_retriever(
            hybrid_retriever=hybrid_retriever,
            SessionLocal=SessionLocal,
            model=cross_encoder,
            candidate_k=20,
        )

        # Load evaluation dataset
        evaluation_data = load_evaluation_data()

        # Evaluate
        results = evaluate_dataset(
            evaluation_data=evaluation_data,
            retrieve_fn=reranking_retriever,
            k=5,
        )

        print("\nCROSS-ENCODER RERANKING RESULTS")
        print("\nSUMMARY")

        for metric, score in results["summary"].items():
            print(f"{metric}: {score:.4f}")

        print("\nPER-QUESTION RESULTS")

        for result in results["per_query"]:
            print(result)

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
