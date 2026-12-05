"""Evaluate all four retrievers of the frozen pipeline on the V2 dataset.

Run with: python -m scripts.evaluate_all
"""

from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.evaluation import evaluate_dataset
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline

K = 5


def main() -> None:
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        pipeline = build_retrieval_pipeline(SessionLocal)
        evaluation_data = load_evaluation_data()

        retrievers = [
            ("Vector", pipeline.vector),
            ("BM25", pipeline.bm25),
            ("Hybrid RRF", pipeline.hybrid),
            ("Hybrid + reranker", pipeline.reranked),
        ]

        print(f"Questions: {len(evaluation_data)}")
        print(f"\n{'Retriever':<20}{'P@5':>9}{'R@5':>9}{'F1@5':>9}{'MRR@5':>9}")

        for name, retriever in retrievers:
            summary = evaluate_dataset(
                evaluation_data=evaluation_data,
                retrieve_fn=retriever,
                k=K,
            )["summary"]

            print(
                f"{name:<20}"
                f"{summary[f'precision@{K}']:>9.4f}"
                f"{summary[f'recall@{K}']:>9.4f}"
                f"{summary[f'f1_score@{K}']:>9.4f}"
                f"{summary[f'mrr@{K}']:>9.4f}"
            )

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
