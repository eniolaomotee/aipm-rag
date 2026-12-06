"""Evaluate the four frozen retrievers on the PM knowledge corpus.

Run with:
    python -m scripts.evaluate_knowledge                     # full evaluation
    python -m scripts.evaluate_knowledge --validate-only     # check the dataset, run no retrieval
    python -m scripts.evaluate_knowledge --print-fingerprint # fingerprint of the indexed corpus

Options: --dataset <path> (default data/evaluation/knowledge_questions_v1.json)
and --output <path> to also write the results as JSON, without any chunk text.

This always targets the `aipm_rag_knowledge` database, whatever DB_NAME or
`.env` say, over a read-only connection. It creates, migrates, ingests and
changes nothing. Before scoring it confirms the database it is connected to,
that the indexed corpus has the fingerprint recorded in the dataset, that every
chunk has an embedding, and that every labelled position resolves to a chunk.

The V2 benchmark on `aipm_rag` has its own scripts and is not touched.
Exit status: 0 on success, 2 if the run was refused.
"""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.knowledge_evaluation import (
    CATEGORIES,
    DatasetError,
    check_corpus_matches,
    corpus_fingerprint,
    evaluate_knowledge_retriever,
    load_corpus_snapshot,
    load_knowledge_dataset,
    metric_names,
    resolve_relevant_chunks,
)
from aipm_rag.retrieval.chunks import LATEST_VERSION_FILTER
from aipm_rag.retrieval.pipeline import FROZEN_BASELINE, build_retrieval_pipeline

KNOWLEDGE_DATABASE = "aipm_rag_knowledge"
# The frozen V2 benchmark. Never evaluated here, even if a caller names it.
BENCHMARK_DATABASE = "aipm_rag"

DEFAULT_DATASET = (
    Path(__file__).resolve().parents[1] / "data" / "evaluation" / "knowledge_questions_v1.json"
)

K = 5
EXIT_OK = 0
EXIT_REFUSED = 2


class Refused(Exception):
    def __init__(self, heading: str, problems: list[str]):
        super().__init__(heading)
        self.heading = heading
        self.problems = problems


def open_read_only(database: str):
    """Connect to `database` so that no statement on the connection can write.

    Every transaction starts read-only at the server, so even a mistake in the
    code below would be rejected by PostgreSQL.
    """

    if database == BENCHMARK_DATABASE:
        raise Refused(
            f"Refusing to evaluate against '{database}'",
            ["it holds the frozen V2 benchmark, which has its own scripts"],
        )

    configured = create_database_engine(database_name=database)
    engine = create_engine(
        configured.url,
        pool_pre_ping=True,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    configured.dispose()

    try:
        with engine.connect() as connection:
            connected_to, read_only = connection.execute(
                text("SELECT current_database(), current_setting('transaction_read_only')")
            ).one()
    except OperationalError as error:
        engine.dispose()
        raise Refused(
            f"Cannot connect to database '{database}'",
            [str(error.orig).strip().splitlines()[0]],
        ) from error

    problems = []
    if connected_to != database:
        problems.append(f"connected to '{connected_to}', not '{database}'")
    if read_only != "on":
        problems.append("the connection is not read-only")

    if problems:
        engine.dispose()
        raise Refused(f"Database '{database}' cannot be used", problems)

    return engine


_MISSING_EMBEDDINGS = text(f"""
    SELECT count(*)
    FROM chunks c
    JOIN document_versions dv ON dv.version_id = c.version_id
    WHERE {LATEST_VERSION_FILTER}
      AND NOT EXISTS (
          SELECT 1
          FROM chunk_embeddings ce
          JOIN embedding_models em ON em.id = ce.model_id
          WHERE ce.chunk_id = c.id
            AND em.model_name = :model_name
            AND em.model_revision = :model_revision
      )
""")


def check_every_chunk_is_embedded(SessionLocal) -> None:
    """A chunk without an embedding is invisible to vector search."""

    with SessionLocal() as session:
        missing = session.scalar(
            _MISSING_EMBEDDINGS,
            {
                "model_name": FROZEN_BASELINE.embedding_model_name,
                "model_revision": FROZEN_BASELINE.embedding_model_revision,
            },
        )

    if missing:
        raise Refused(
            "The corpus is not fully embedded",
            [f"{missing} chunks have no embedding for {FROZEN_BASELINE.embedding_model_name}"],
        )


def print_results(dataset, results: dict) -> None:
    names = metric_names(K)
    headers = ["P@5", "R@5", "F1@5", "MRR@5", "ChunkHit", "DocHit"]

    def row(label: str, summary: dict) -> str:
        return f"{label:<20}{summary['questions']:>4}" + "".join(
            f"{summary[name]:>10.4f}" for name in names
        )

    heading = f"{'':<20}{'n':>4}" + "".join(f"{header:>10}" for header in headers)

    print(f"Dataset: {dataset.name}")
    print(f"Answerable questions scored: {len(dataset.answerable)}")
    print(f"Unanswerable questions, not scored: {len(dataset.unanswerable)}")
    print(
        "\nChunkHit: a labelled relevant chunk is in the top 5 (the evidence was found)."
        "\nDocHit:   a top-5 chunk comes from a labelled relevant document"
        " (the document was found, not necessarily the evidence)."
    )

    print(f"\nAll answerable questions\n{heading}")
    for retriever, result in results.items():
        print(row(retriever, result["summary"]))

    for category in CATEGORIES:
        if not any(category in result["by_category"] for result in results.values()):
            continue
        print(f"\nCategory: {category}\n{heading}")
        for retriever, result in results.items():
            print(row(retriever, result["by_category"][category]))

    if dataset.unanswerable:
        print(
            "\nUnanswerable questions: documents retrieved by the final stage."
            "\nRetrieval always returns its top 5. Nothing here shows whether the"
            " system would decline to answer; there is no abstention mechanism yet."
        )
        final = list(results.values())[-1]["unanswerable"]
        for question_id, retrieved in final.items():
            documents = list(dict.fromkeys(retrieved["retrieved_document_ids"]))
            print(f"  {question_id}: {', '.join(documents) or '(nothing retrieved)'}")


def run(
    dataset_path: Path,
    output_path: Path | None = None,
    *,
    validate_only: bool = False,
    print_fingerprint: bool = False,
    chunk_size: int = 300,
    overlap: int = 50,
    database: str = KNOWLEDGE_DATABASE,
    embedding_model=None,
    cross_encoder=None,
) -> int:
    """Returns the exit status.

    `database`, `embedding_model` and `cross_encoder` exist so tests can use
    the test database and fake models. `main` never passes them.
    """

    engine = None

    try:
        if print_fingerprint:
            engine = open_read_only(database)
            snapshot = load_corpus_snapshot(create_session_factory(engine))
            print(f"Database:    {database}")
            print(f"Documents:   {len(snapshot.documents)}")
            print(f"Chunks:      {len(snapshot.chunks)}")
            print(f"Chunking:    {chunk_size} words, {overlap} overlap")
            print(f"Fingerprint: {corpus_fingerprint(snapshot, chunk_size, overlap)}")
            return EXIT_OK

        # The dataset is checked before any connection is opened.
        dataset = load_knowledge_dataset(dataset_path)

        if dataset.corpus.database != database:
            raise Refused(
                "The dataset was labelled on another database",
                [f"it names '{dataset.corpus.database}'; this run targets '{database}'"],
            )

        engine = open_read_only(database)
        SessionLocal = create_session_factory(engine)

        snapshot = load_corpus_snapshot(SessionLocal)
        check_corpus_matches(dataset, snapshot)
        check_every_chunk_is_embedded(SessionLocal)
        relevant_chunk_ids = resolve_relevant_chunks(dataset, snapshot)

        if validate_only:
            print(f"Dataset: {dataset.name}")
            print(f"Database: {database} (read-only)")
            print(f"Corpus fingerprint matches: {dataset.corpus.fingerprint_sha256}")
            print(
                f"Questions: {len(dataset.answerable)} answerable, "
                f"{len(dataset.unanswerable)} unanswerable"
            )
            print(
                "Relevant chunk positions resolved: "
                f"{sum(len(ids) for ids in relevant_chunk_ids.values())}"
            )
            print("Valid. No retrieval was run.")
            return EXIT_OK

        pipeline = build_retrieval_pipeline(
            SessionLocal,
            embedding_model=embedding_model,
            cross_encoder=cross_encoder,
        )
        chunk_documents = snapshot.chunk_documents()

        results = {
            name: evaluate_knowledge_retriever(
                dataset, relevant_chunk_ids, chunk_documents, retriever, K
            )
            for name, retriever in (
                ("Vector", pipeline.vector),
                ("BM25", pipeline.bm25),
                ("Hybrid RRF", pipeline.hybrid),
                ("Hybrid + reranker", pipeline.reranked),
            )
        }

    except (Refused, DatasetError) as refusal:
        print(f"Refused: {refusal.heading}. Nothing was evaluated.")
        for problem in refusal.problems:
            print(f"  - {problem}")
        return EXIT_REFUSED

    finally:
        if engine is not None:
            engine.dispose()

    print_results(dataset, results)

    if output_path is not None:
        report = {
            "dataset": dataset.name,
            "database": database,
            "corpus_fingerprint_sha256": dataset.corpus.fingerprint_sha256,
            "retrieval_configuration": asdict(FROZEN_BASELINE),
            "k": K,
            "answerable_questions": len(dataset.answerable),
            "unanswerable_questions": len(dataset.unanswerable),
            "unanswerable_note": (
                "Unanswerable questions are excluded from every average. Their "
                "retrieved chunks are recorded for inspection only and are not "
                "evidence of correct abstention."
            ),
            "retrievers": results,
        }
        output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"\nResults written to {output_path}")

    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path, help="also write the results as JSON")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--validate-only", action="store_true")
    mode.add_argument("--print-fingerprint", action="store_true")
    parser.add_argument("--chunk-size", type=int, default=300, help="for --print-fingerprint")
    parser.add_argument("--overlap", type=int, default=50, help="for --print-fingerprint")
    arguments = parser.parse_args(argv)

    return run(
        arguments.dataset,
        arguments.output,
        validate_only=arguments.validate_only,
        print_fingerprint=arguments.print_fingerprint,
        chunk_size=arguments.chunk_size,
        overlap=arguments.overlap,
    )


if __name__ == "__main__":
    raise SystemExit(main())
