
"""Evaluate BM25 retrieval against the labelled dataset."""

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.evaluation import evaluate_dataset
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.bm25 import make_bm25_retriever


def main() -> None:

    # 1. Create database engine
    engine = create_database_engine()

    # 2. Create session factory
    SessionLocal = create_session_factory(engine)

    try:
        # 3. Create BM25 retriever
        retriever = make_bm25_retriever(SessionLocal)

        # 4. Evaluate dataset
        results = evaluate_dataset(
            evaluation_data=load_evaluation_data(),
            retrieve_fn=retriever,
            k=5,
        )

        # 5. Display results
        print("BM25 RESULTS PER QUERY")

        for result in results["per_query"]:
            print(result)

        print("\nBM25 SUMMARY")

        for metric, value in results["summary"].items():
            print(f"{metric}: {value:.4f}")

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
