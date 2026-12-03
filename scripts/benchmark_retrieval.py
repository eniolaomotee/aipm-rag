
import math
from statistics import mean, median
from time import perf_counter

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


def percentile(values: list[float], percentile_value: float) -> float:
    """Calculate a nearest-rank percentile."""
    ordered = sorted(values)
    index = math.ceil(percentile_value * len(ordered)) - 1
    return ordered[index]


def report_latency(name: str, timings: list[float]) -> None:
    print(f"\n{name}")
    print(f"Average: {mean(timings) * 1000:.2f} ms")
    print(f"Median:  {median(timings) * 1000:.2f} ms")
    print(f"P95:     {percentile(timings, 0.95) * 1000:.2f} ms")


def main():
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        evaluation_data = load_evaluation_data()

        embedding_model = load_embedding_model()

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
            candidate_k=20,
            rrf_k=60,
            vector_weight=1.0,
            bm25_weight=1.0,
        )

        cross_encoder = CrossEncoder(
            "cross-encoder/ms-marco-MiniLM-L-6-v2"
        )

        reranking_retriever = make_reranking_retriever(
            hybrid_retriever=hybrid_retriever,
            SessionLocal=SessionLocal,
            model=cross_encoder,
            candidate_k=20,
        )

        # 1. Warm up both pipelines before timing.
        print("Warming up retrieval pipelines...")

        for item in evaluation_data[:3]:
            question = item["question"]
            hybrid_retriever(question, 20)
            reranking_retriever(question, 5)

        # 2. Measure hybrid candidate coverage at k=20.
        print("\nEvaluating hybrid candidate coverage...")

        coverage_results = evaluate_dataset(
            evaluation_data=evaluation_data,
            retrieve_fn=hybrid_retriever,
            k=20,
        )

        print("\nHYBRID CANDIDATE COVERAGE")
        for metric, score in coverage_results["summary"].items():
            print(f"{metric}: {score:.4f}")

        # 3. Measure latency on the same evaluation questions.
        hybrid_timings = []
        reranking_timings = []

        print("\nBenchmarking latency...")

        for item in evaluation_data:
            question = item["question"]

            start = perf_counter()
            hybrid_retriever(question, 20)
            hybrid_timings.append(perf_counter() - start)

            start = perf_counter()
            reranking_retriever(question, 5)
            reranking_timings.append(perf_counter() - start)

        print("\nLATENCY RESULTS")
        report_latency("Hybrid retrieval (top 20)", hybrid_timings)
        report_latency("Hybrid + cross-encoder (top 5)", reranking_timings)

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
