"""Ask every evaluation question and record what the assistant returned.

Two conditions:

- `end_to_end`:     the real assistant; evidence is whatever retrieval returns.
- `fixed_evidence`: the question's minimum evidence is supplied directly, so
                    the answer shows what generation does when retrieval is
                    perfect. Answerable questions only.

Nothing in the assistant or the generation package is changed to measure
them. Everything recorded comes through interfaces they already offer:

- the `generate` argument of `assistant.answer` hands back generation's whole
  result, including its `meta` (attempts, tokens, which chunks fitted the
  context, its own latency), which `AssistantAnswer` does not carry;
- a pipeline wrapper times retrieval;
- a client wrapper times each model call and counts its tokens.

A run file holds answers and chunk IDs but no chunk text, no prompt, no host
name and no path. It still quotes the corpus through the answers, so run
files are kept local; see docs/generation-evaluation.md.
"""

import hashlib
import json
import platform
import re
import subprocess
import time
from dataclasses import asdict
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

import aipm_generation
from aipm_generation import (
    MODEL_OUTPUT_SCHEMA,
    GenerationConfig,
    LLMResponse,
    generate_answer,
)
from aipm_generation.prompt import SYSTEM_PROMPT
from aipm_rag.assistant import (
    AssistantConfigurationError,
    AssistantError,
    answer,
)
from aipm_rag.generation_evaluation.dataset import (
    EvalQuestion,
    GenerationDataset,
    resolve_evidence,
)
from aipm_rag.knowledge_evaluation import load_corpus_snapshot
from aipm_rag.retrieval.chunks import fetch_chunks
from aipm_rag.retrieval.pipeline import FROZEN_BASELINE

RUN_SCHEMA = "generation_run_v1"
END_TO_END = "end_to_end"
FIXED_EVIDENCE = "fixed_evidence"
CONDITIONS = (END_TO_END, FIXED_EVIDENCE)

REPOSITORY = Path(__file__).resolve().parents[3]

RECORDED_PACKAGES = (
    "ollama",
    "sentence-transformers",
    "transformers",
    "torch",
    "numpy",
    "sqlalchemy",
    "pgvector",
    "psycopg",
)

# Errors whose message is safe and useful to keep. A model-unavailable
# message can name the server's address, so only its class is recorded.
_KEEP_ERROR_DETAIL = ("InvalidGenerationOutputError", "InvalidCitationError", "RetrievalError")


class RunRefused(Exception):
    """The run cannot start. The message says why."""


# --- Measuring without changing what is measured -----------------------------


class TimedPipeline:
    """The real pipeline, with its retrieval timed.

    `approved_only` is the wrapped pipeline's own value, so the assistant's
    check on it still means what it says.
    """

    def __init__(self, pipeline):
        self._pipeline = pipeline
        self.seconds: float | None = None
        # What retrieval returned, kept even if generation then fails.
        self.chunk_ids: list[int] = []

    @property
    def approved_only(self):
        return getattr(self._pipeline, "approved_only", False)

    def retrieve(self, question: str, k: int):
        started = time.perf_counter()
        try:
            chunks = self._pipeline.retrieve(question, k)
        finally:
            self.seconds = time.perf_counter() - started

        self.chunk_ids = [chunk.chunk_id for chunk in chunks]
        return chunks


class FixedEvidencePipeline:
    """Returns one question's chosen chunks, in the chosen order.

    The chunks are read with the same approval check serving uses, and the
    run stops if one of them is no longer the latest version of an approved
    document. That is what makes `approved_only` true here.
    """

    approved_only = True

    def __init__(self, SessionLocal, chunk_ids: list[int]):
        self._SessionLocal = SessionLocal
        self._chunk_ids = list(chunk_ids)
        self.seconds: float | None = None
        self.chunk_ids: list[int] = []

    def retrieve(self, question: str, k: int):
        started = time.perf_counter()
        try:
            chunks = fetch_chunks(self._SessionLocal, self._chunk_ids, approved_only=True)
        finally:
            self.seconds = time.perf_counter() - started

        if len(chunks) != len(self._chunk_ids):
            raise RuntimeError("fixed evidence is not all approved and current")

        self.chunk_ids = [chunk.chunk_id for chunk in chunks]
        return chunks


class RecordingClient:
    """Times each model call and keeps its token counts. Passes the reply on
    untouched."""

    def __init__(self, client):
        self._client = client
        self.calls: list[dict] = []

    def complete_json(self, messages, schema, config):
        started = time.perf_counter()
        call = {"seconds": None, "prompt_tokens": None, "output_tokens": None, "failed": True}
        self.calls.append(call)

        try:
            reply = self._client.complete_json(messages, schema, config)
        finally:
            call["seconds"] = round(time.perf_counter() - started, 6)

        call["failed"] = False

        if isinstance(reply, LLMResponse):
            call["prompt_tokens"] = reply.prompt_tokens
            call["output_tokens"] = reply.output_tokens

        return reply


class CapturingGenerate:
    """`generate_answer`, keeping its full result and how long it took."""

    def __init__(self, generate=generate_answer):
        self._generate = generate
        self.result: dict | None = None
        self.seconds: float | None = None

    def __call__(self, question, context, config=None, client=None):
        started = time.perf_counter()
        try:
            self.result = self._generate(question, context, config, client)
        finally:
            self.seconds = time.perf_counter() - started

        return self.result


class RehearsalClient:
    """Not a model. Returns a fixed, well-formed reply citing the first chunk
    it was shown, so the whole evaluation can be rehearsed on the real corpus
    before a model is installed. Runs made with it are marked as scripted and
    say nothing about answer quality."""

    ANSWER = "[Rehearsal reply. This text was not written by a language model.]"

    def complete_json(self, messages, schema, config):
        shown = re.findall(r'<chunk id="([^"]+)">', messages[-1]["content"])
        reply = {
            "evidence_level": "sufficient" if shown else "none",
            "answer": self.ANSWER,
            "citations": shown[:1],
            "abstention_reason": "",
        }
        return LLMResponse(json.dumps(reply), prompt_tokens=None, output_tokens=None)


# --- What produced the run ---------------------------------------------------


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


def prompt_sha256() -> str:
    """Identifies the instructions the model is given: the system prompt and
    the output schema. The generation package has no prompt version."""

    payload = SYSTEM_PROMPT + "\n" + json.dumps(MODEL_OUTPUT_SCHEMA, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def describe_generation(config: GenerationConfig) -> dict:
    settings = asdict(config)
    # Where the model server is does not belong in a results file.
    settings.pop("host", None)
    settings["title_fields"] = list(settings["title_fields"])

    return {
        "package_version": aipm_generation.__version__,
        "system_prompt_sha256": prompt_sha256(),
        "config": settings,
    }


def describe_scripted_model(client) -> dict:
    return {
        "kind": "scripted",
        "name": type(client).__name__,
        "note": "Not a language model. This run says nothing about answer quality.",
    }


def describe_ollama_model(config: GenerationConfig) -> dict:
    """The exact model behind the tag: its digest, size and quantisation.

    A tag such as `gemma4:e4b` can be re-pointed at different weights, so a
    run is refused unless the server reports a digest for it. Written from the
    `ollama` library's documented response types; it has not been exercised
    against a live server yet.
    """

    try:
        import ollama
    except ImportError as error:
        raise RunRefused("The 'ollama' package is not installed. Run: uv sync --extra llm") from error

    try:
        listing = ollama.Client(host=config.host, timeout=config.request_timeout_s).list()
    except Exception as error:
        raise RunRefused(f"The model server could not be asked which models it has ({type(error).__name__}).") from None

    models = listing["models"] if isinstance(listing, dict) else listing.models

    def field(item, name):
        return item.get(name) if isinstance(item, dict) else getattr(item, name, None)

    wanted = {config.model, f"{config.model}:latest"}
    match = next((m for m in models if field(m, "model") in wanted or field(m, "name") in wanted), None)

    if match is None or not field(match, "digest"):
        raise RunRefused(
            f"The model server does not report a digest for '{config.model}'. "
            "Without one the run could not be traced to exact model weights."
        )

    details = field(match, "details")
    modified = field(match, "modified_at")

    return {
        "kind": "ollama",
        "tag": config.model,
        "digest": field(match, "digest"),
        "family": field(details, "family") if details is not None else None,
        "parameter_size": field(details, "parameter_size") if details is not None else None,
        "quantization_level": field(details, "quantization_level") if details is not None else None,
        "format": field(details, "format") if details is not None else None,
        "modified_at": str(modified) if modified is not None else None,
    }


def environment() -> dict:
    """No paths, host names, user names or environment values."""

    status = _git("status", "--porcelain")

    return {
        "git_commit": _git("rev-parse", "HEAD"),
        # False means the code differs from the commit.
        "git_working_tree_clean": None if status is None else status == "",
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.machine()}",
        "packages": package_versions(),
    }


# --- One question ------------------------------------------------------------


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def review_key(result: dict, condition: str) -> str:
    """Identifies an answer for review: the same question, answered the same
    way from the same evidence, gets one review however often it recurs."""

    payload = [
        result["eval_id"],
        condition,
        result["behaviour"],
        result.get("answer"),
        result.get("evidence_level"),
        result.get("limitation"),
        result.get("cited_chunk_ids"),
        result.get("context_chunks_used"),
    ]
    return sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _behaviour(outcome) -> str:
    if outcome.insufficient_context:
        return "declined"

    return "partial" if outcome.evidence_level == "partial" else "answered"


def run_question(
    question: EvalQuestion,
    pipeline,
    k: int,
    config: GenerationConfig,
    client,
    evidence_ids: dict[str, int],
    positions: dict[int, tuple],
    titles: dict[str, str],
    condition: str,
) -> dict:
    """Ask one question and return its record. Never raises for a failure of
    retrieval or generation: that is a result. A configuration error is not,
    and is raised."""

    recording = RecordingClient(client)
    capture = CapturingGenerate()

    result = {
        "eval_id": question.id,
        "source_question_id": question.source_question_id,
        "answerable": question.answerable,
        "language_group": question.language_group,
        "category": question.category,
        # The dataset's evidence, as chunk IDs in this corpus.
        "evidence_chunks": {
            key: {"chunk_id": evidence_ids[key], "role": question.roles[key]} for key in question.evidence
        },
        "required_points": {
            point.id: [[evidence_ids[key] for key in group] for group in point.evidence]
            for point in question.required_points
        },
    }

    started = time.perf_counter()
    error = None
    outcome = None

    try:
        outcome = answer(question.question, pipeline, k, config=config, client=recording, generate=capture)
    except AssistantConfigurationError:
        raise
    except AssistantError as raised:
        error = raised

    total = time.perf_counter() - started
    meta = (capture.result or {}).get("meta", {}) if isinstance(capture.result, dict) else {}
    usage = meta.get("usage") or {}

    result.update(
        {
            "status": "ok" if error is None else "error",
            "error_class": None if error is None else type(error).__name__,
            "error_detail": (
                str(error) if error is not None and type(error).__name__ in _KEEP_ERROR_DETAIL else None
            ),
            "timings": {
                "total_seconds": round(total, 6),
                "retrieval_seconds": None if pipeline.seconds is None else round(pipeline.seconds, 6),
                "generation_seconds": None if capture.seconds is None else round(capture.seconds, 6),
                # What generation measured for itself, across all its attempts.
                "generation_reported_ms": meta.get("latency_ms"),
            },
            "model_calls": recording.calls,
            "attempts": meta.get("attempts"),
            "usage": {
                "prompt_tokens": usage.get("prompt_tokens"),
                "output_tokens": usage.get("output_tokens"),
            },
            "context_chunks_used": list(meta.get("context_chunks_used") or []),
            "context_chunks_dropped": [str(item) for item in meta.get("context_chunks_dropped") or []],
            "context_chunks_truncated": [str(item) for item in meta.get("context_chunks_truncated") or []],
            "warnings": list(meta.get("warnings") or []),
            "abstention_code": meta.get("abstention_code"),
            "last_problem": meta.get("last_problem"),
        }
    )

    if outcome is None:
        result.update(
            {
                "behaviour": "error",
                "answer": None,
                "evidence_level": None,
                "limitation": None,
                # Retrieval's result is known even when generation failed.
                "retrieved_chunk_ids": list(getattr(pipeline, "chunk_ids", None) or []),
                "cited_chunk_ids": [],
                "rejected_citations": [],
                "sources": [],
                "sources_match_corpus": None,
            }
        )
    else:
        sources = [
            {
                "chunk_id": source.chunk_id,
                "document_id": source.document_id,
                "document_title": source.document_title,
                "page": source.page,
                "chunk_index": source.chunk_index,
            }
            for source in outcome.sources
        ]
        result.update(
            {
                "behaviour": _behaviour(outcome),
                "answer": outcome.answer,
                "evidence_level": outcome.evidence_level,
                "limitation": outcome.limitation,
                "retrieved_chunk_ids": list(outcome.retrieved_chunk_ids),
                "cited_chunk_ids": [source["chunk_id"] for source in sources],
                "rejected_citations": list(outcome.rejected_citations),
                "sources": sources,
                # Each source's document, page, chunk position and title,
                # checked against an independent read of the corpus.
                "sources_match_corpus": all(
                    positions.get(source["chunk_id"])
                    == (source["document_id"], source["page"], source["chunk_index"])
                    and titles.get(source["document_id"]) == source["document_title"]
                    for source in sources
                ),
            }
        )

    result["answer_sha256"] = None if result["answer"] is None else sha256_text(result["answer"])
    result["review_key"] = review_key(result, condition)

    return result


# --- A whole run -------------------------------------------------------------


def load_document_titles(SessionLocal) -> dict[str, str]:
    from sqlalchemy import text

    with SessionLocal() as session:
        return {
            row.document_id: row.title
            for row in session.execute(text("SELECT document_id, title FROM source_documents"))
        }


def _run_id(condition: str, model: dict, seed, started: datetime) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "-", str(model.get("tag") or model.get("name") or "model")).strip("-")
    return f"{condition}-{name}-seed{seed}-{started.strftime('%Y%m%dT%H%M%SZ')}"


def execute_run(
    dataset: GenerationDataset,
    pipeline,
    condition: str,
    config: GenerationConfig,
    client,
    model: dict,
    *,
    k: int = FROZEN_BASELINE.top_k,
    progress=None,
) -> dict:
    """Run every question of `dataset` under `condition` and return the run.

    `pipeline` is the serving pipeline from `build_pm_assistant()` (or its
    test equivalent): its sessions are read-only, and it is used as it is for
    the end-to-end condition. `client` is the model client; `model` describes
    it (`describe_ollama_model` or `describe_scripted_model`).
    """

    if condition not in CONDITIONS:
        raise RunRefused(f"Unknown condition '{condition}'. Use one of: {', '.join(CONDITIONS)}.")

    if getattr(pipeline, "approved_only", False) is not True:
        raise RunRefused("The pipeline is not restricted to approved documents.")

    SessionLocal = pipeline.SessionLocal
    snapshot = load_corpus_snapshot(SessionLocal)
    # Also confirms the corpus fingerprint.
    evidence_ids = resolve_evidence(dataset, snapshot)
    positions = {chunk.chunk_id: chunk.position for chunk in snapshot.chunks}
    titles = load_document_titles(SessionLocal)

    started = datetime.now(timezone.utc)
    questions = dataset.answerable if condition == FIXED_EVIDENCE else dataset.questions
    results = []

    for order, question in enumerate(questions, start=1):
        ids = evidence_ids[question.id]

        if condition == FIXED_EVIDENCE:
            chosen = [ids[key] for key in question.fixed_evidence]
            question_pipeline = FixedEvidencePipeline(SessionLocal, chosen)
            question_k = len(chosen)
        else:
            question_pipeline = TimedPipeline(pipeline)
            question_k = k

        result = run_question(
            question, question_pipeline, question_k, config, client, ids, positions, titles, condition
        )
        # The first call usually includes loading the model into memory.
        result["order"] = order
        results.append(result)

        if progress is not None:
            progress(order, len(questions), result)

    return {
        "schema": RUN_SCHEMA,
        "run_id": _run_id(condition, model, config.seed, started),
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "condition": condition,
        "k": k if condition == END_TO_END else None,
        "datasets": {
            "generation": {
                "name": dataset.name,
                "sha256": dataset.sha256,
                "annotation_status": dataset.annotation_status,
            },
            "retrieval": {"name": dataset.source.name, "sha256": dataset.source_sha256},
        },
        "corpus_fingerprint_sha256": dataset.source.corpus.fingerprint_sha256,
        "retrieval_configuration": asdict(FROZEN_BASELINE),
        "generation": describe_generation(config),
        "model": model,
        "environment": environment(),
        "questions": len(results),
        "results": results,
    }


def write_run(run: dict, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run['run_id']}.json"

    if path.exists():
        raise RunRefused(f"A run file named {path.name} already exists; it was not overwritten.")

    path.write_text(json.dumps(run, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_run(path: Path) -> dict:
    try:
        run = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RunRefused(f"{Path(path).name} cannot be read as a run file ({type(error).__name__}).") from error

    if not isinstance(run, dict) or run.get("schema") != RUN_SCHEMA or not isinstance(run.get("results"), list):
        raise RunRefused(f"{Path(path).name} is not a {RUN_SCHEMA} file.")

    return run
