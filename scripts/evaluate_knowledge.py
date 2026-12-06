"""Evaluate the four frozen retrievers on the PM knowledge corpus.

Run with:
    python -m scripts.evaluate_knowledge                     # full evaluation
    python -m scripts.evaluate_knowledge --validate-only     # check the dataset, run no retrieval
    python -m scripts.evaluate_knowledge --print-fingerprint # fingerprint of the indexed corpus

Options: --dataset <path> (default data/evaluation/knowledge_questions_v1.json)
and --output <path> to also write the results as JSON, without any chunk text.
The results file records, per question, the retrieved chunk IDs with their
positions, how long each retriever call took, and what the run was made with
(commit, dataset hash, library versions, model revisions, device).

This always targets the `aipm_rag_knowledge` database, whatever DB_NAME or
`.env` say, over a read-only connection. It creates, migrates, ingests and
changes nothing. Before scoring it confirms the database it is connected to,
that the indexed corpus has the fingerprint recorded in the dataset, that every
chunk has an embedding, and that every labelled position resolves to a chunk.

The V2 benchmark on `aipm_rag` has its own scripts and is not touched.
Exit status: 0 on success, 2 if the run was refused.
"""

import argparse
import hashlib
import json
import platform
import statistics
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict
from importlib import metadata
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.knowledge_evaluation import (
    CATEGORIES,
    CorpusSnapshot,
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

REPOSITORY = Path(__file__).resolve().parents[1]

# Recorded with the results so a run can be traced to what produced it.
RECORDED_PACKAGES = (
    "sentence-transformers",
    "transformers",
    "torch",
    "huggingface-hub",
    "numpy",
    "sqlalchemy",
    "pgvector",
    "psycopg",
)

LATENCY_NOTE = (
    "Wall-clock seconds for each retriever call, from time.perf_counter. Loading "
    "the models and building the BM25 index happen before the first call and are "
    "not included. The first calls include model warm-up. Hybrid RRF runs vector "
    "search and BM25 itself, and the reranker runs Hybrid RRF itself, so their "
    "times include those stages. Indicative only: one machine, one pass."
)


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


def chunk_positions(snapshot: CorpusSnapshot) -> dict[int, dict]:
    """The position of every chunk in the snapshot, keyed by chunk ID.

    Positions are how results stay meaningful after a re-ingestion, so a chunk
    ID listed twice or a position shared by two chunks is refused, not guessed.
    """

    positions: dict[int, dict] = {}
    chunk_at: dict[tuple, int] = {}
    problems = []

    for chunk in snapshot.chunks:
        if chunk.chunk_id in positions:
            problems.append(f"chunk {chunk.chunk_id} appears more than once in the corpus")
            continue

        if chunk.position in chunk_at:
            page = "none" if chunk.page is None else chunk.page
            problems.append(
                f"chunks {chunk_at[chunk.position]} and {chunk.chunk_id} share the position "
                f"{chunk.document_id}, page {page}, chunk {chunk.chunk_index}"
            )
            continue

        chunk_at[chunk.position] = chunk.chunk_id
        positions[chunk.chunk_id] = {
            "document_id": chunk.document_id,
            "page": chunk.page,
            "chunk_index": chunk.chunk_index,
        }

    if problems:
        raise Refused("Chunk positions are ambiguous", problems)

    return positions


def positions_of(chunk_ids: list[int], positions: dict[int, dict], where: str) -> list[dict]:
    """Positions in the order of `chunk_ids`. An ID with no position is refused."""

    missing = [chunk_id for chunk_id in chunk_ids if chunk_id not in positions]

    if missing:
        raise Refused(
            "A chunk has no position in the corpus",
            [f"{where}: chunk IDs {missing} are not in the corpus snapshot"],
        )

    return [positions[chunk_id] for chunk_id in chunk_ids]


def add_positions(name: str, result: dict, positions: dict[int, dict]) -> None:
    """Add positions beside the chunk IDs of one retriever's results, in rank order."""

    for question_id, entry in result["per_question"].items():
        where = f"{name}, {question_id}"
        entry["relevant_positions"] = positions_of(entry["relevant_chunk_ids"], positions, where)
        entry["retrieved_positions"] = positions_of(entry["retrieved_chunk_ids"], positions, where)

    for question_id, entry in result["unanswerable"].items():
        entry["retrieved_positions"] = positions_of(
            entry["retrieved_chunk_ids"], positions, f"{name}, {question_id}"
        )


def timed(retrieve_fn: Callable[[str, int], list[int]], seconds: list[float]):
    """Wrap a retriever so each call's duration is appended to `seconds`.

    The retriever is called with the same arguments and its result is returned
    unchanged.
    """

    def retrieve(question: str, k: int) -> list[int]:
        started = time.perf_counter()
        retrieved = retrieve_fn(question, k)
        seconds.append(time.perf_counter() - started)
        return retrieved

    return retrieve


def summarise_latency(seconds: list[float]) -> dict:
    return {
        "calls": len(seconds),
        "mean_seconds": round(statistics.fmean(seconds), 6),
        "median_seconds": round(statistics.median(seconds), 6),
        "max_seconds": round(max(seconds), 6),
    }


def add_latency(name: str, result: dict, dataset, seconds: list[float]) -> None:
    """Record each question's retrieval time and the retriever's summary.

    The evaluator calls the retriever once per question, in dataset order.
    """

    if len(seconds) != len(dataset.questions):
        raise Refused(
            "Latency could not be matched to questions",
            [f"{name}: {len(seconds)} retriever calls for {len(dataset.questions)} questions"],
        )

    for question, duration in zip(dataset.questions, seconds, strict=True):
        group = "per_question" if question.answerable else "unanswerable"
        result[group][question.id]["latency_seconds"] = round(duration, 6)

    result["latency"] = summarise_latency(seconds)


def _git(*arguments: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=REPOSITORY,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    return completed.stdout.strip()


def package_versions() -> dict[str, str | None]:
    versions = {}

    for package in RECORDED_PACKAGES:
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None

    return versions


def describe_model(name: str, model) -> dict:
    """The model's identifier, the snapshot actually loaded, and where it runs.

    The revision is the commit hash the library resolved when it loaded the
    model. It is None when the model does not report one (a test fake).
    """

    card = getattr(model, "model_card_data", None)
    revision = getattr(card, "base_model_revision", None)
    device = getattr(model, "device", None)

    return {
        "name": name,
        "loaded_revision": revision if isinstance(revision, str) else None,
        "device": str(device) if device is not None else None,
    }


def run_metadata(dataset_path: Path, SessionLocal, embedding_model, cross_encoder) -> dict:
    """What produced these results. No paths, credentials or environment values."""

    status = _git("status", "--porcelain")

    with SessionLocal() as session:
        server_version = session.scalar(text("SHOW server_version"))
        pgvector_version = session.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )

    return {
        "git_commit": _git("rev-parse", "HEAD"),
        # False means the results were produced by code that differs from the commit.
        "git_working_tree_clean": None if status is None else status == "",
        "dataset_sha256": hashlib.sha256(dataset_path.read_bytes()).hexdigest(),
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.machine()}",
        "packages": package_versions(),
        "postgresql": server_version,
        "pgvector_extension": pgvector_version,
        "embedding_model": {
            **describe_model(FROZEN_BASELINE.embedding_model_name, embedding_model),
            "configured_revision": FROZEN_BASELINE.embedding_model_revision,
        },
        "cross_encoder": describe_model(FROZEN_BASELINE.reranker_model_name, cross_encoder),
    }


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

    print(
        f"\nSeconds per retriever call (model loading and BM25 index build excluded)"
        f"\n{'':<20}{'n':>4}{'mean':>10}{'median':>10}{'max':>10}"
    )
    for retriever, result in results.items():
        latency = result["latency"]
        print(
            f"{retriever:<20}{latency['calls']:>4}{latency['mean_seconds']:>10.4f}"
            f"{latency['median_seconds']:>10.4f}{latency['max_seconds']:>10.4f}"
        )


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

        positions = chunk_positions(snapshot)

        # Loaded here, exactly as the pipeline would, so the results can record
        # which snapshot of each model was used and on which device.
        if embedding_model is None:
            embedding_model = load_embedding_model()

        if cross_encoder is None:
            from sentence_transformers import CrossEncoder

            cross_encoder = CrossEncoder(FROZEN_BASELINE.reranker_model_name)

        pipeline = build_retrieval_pipeline(
            SessionLocal,
            embedding_model=embedding_model,
            cross_encoder=cross_encoder,
        )
        chunk_documents = snapshot.chunk_documents()

        results = {}

        for name, retriever in (
            ("Vector", pipeline.vector),
            ("BM25", pipeline.bm25),
            ("Hybrid RRF", pipeline.hybrid),
            ("Hybrid + reranker", pipeline.reranked),
        ):
            seconds: list[float] = []
            result = evaluate_knowledge_retriever(
                dataset, relevant_chunk_ids, chunk_documents, timed(retriever, seconds), K
            )
            add_positions(name, result, positions)
            add_latency(name, result, dataset, seconds)
            results[name] = result

        run_information = run_metadata(dataset_path, SessionLocal, embedding_model, cross_encoder)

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
            "run": run_information,
            "latency_note": LATENCY_NOTE,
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
