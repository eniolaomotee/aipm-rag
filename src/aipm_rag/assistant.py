"""The PM Assistant: retrieve evidence, then generate an answer that cites it.

    pipeline = build_pm_assistant()
    result = answer("What are the stages of managing a meeting?", pipeline)

Retrieval and generation stay separate. This module is the only place they
meet, and it does four things:

1. retrieves, through the pipeline it is given;
2. hands generation the chunk IDs and text, and nothing else;
3. checks every citation that comes back against what was retrieved;
4. builds the sources from our own database records.

The model never sees a title, a page, a file path or an attribution, and
nothing it writes is used as one.
"""

import importlib.util
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass

from aipm_generation import (
    GenerationConfig,
    GenerationUnavailable,
    generate_answer,
    is_valid_response,
)
from aipm_generation.clients import default_client
from aipm_generation.prompt import context_budget_tokens, validate_question
from aipm_rag import general_answer as general_answers
from aipm_rag.retrieval.chunks import RetrievedChunk
from aipm_rag.retrieval.pipeline import FROZEN_BASELINE, RetrievalPipeline
from aipm_rag.serving import build_knowledge_pipeline

DEFAULT_K = FROZEN_BASELINE.top_k


# --- Errors -----------------------------------------------------------------
#
# An invalid question or k is a ValueError. Everything else is one of these,
# and none of them is ever reported as "the documents do not cover this".


class AssistantError(RuntimeError):
    """The assistant could not produce a result."""


class AssistantConfigurationError(AssistantError):
    """The assistant is set up wrongly: an unsuitable pipeline or an invalid
    generation setting. Raised before anything is retrieved. It is never the
    asker's fault."""


class RetrievalError(AssistantError):
    """Retrieval failed, for example because the database is unreachable."""


class GenerationError(AssistantError):
    """Generation failed. The subclasses say how."""


class ModelUnavailableError(GenerationError):
    """The model could not be reached, timed out or is not installed."""


class InvalidGenerationOutputError(GenerationError):
    """The model did not produce a usable answer, even after retries."""


class InvalidCitationError(GenerationError):
    """Generation cited a chunk that was not among the retrieved evidence."""


# --- The response -----------------------------------------------------------


@dataclass(frozen=True)
class Source:
    """A cited chunk, described from our database record."""

    chunk_id: int
    document_id: str
    document_title: str
    # Page number (PDF), sheet position (XLSX) or None (DOCX).
    page: int | None
    chunk_index: int
    version_number: int
    source_type: str
    collection: str | None
    attribution: str | None
    usage_conditions: str | None


@dataclass(frozen=True)
class AssistantAnswer:
    answer: str
    # The chunks the answer cites, in the order they were cited. Empty when
    # `insufficient_context` is true.
    sources: tuple[Source, ...]
    insufficient_context: bool
    # "sufficient", "partial" or "none".
    evidence_level: str
    # Partial: what the documents do not cover. None: why there is no answer.
    limitation: str | None
    # Everything retrieval returned, best first, cited or not.
    retrieved_chunk_ids: tuple[int, ...]
    # References the model gave that match no retrieved chunk. Generation
    # discards them; they are listed so that it is visible when it happens.
    rejected_citations: tuple[str, ...] = ()
    # What the answer rests on: "documents", "general_knowledge" (the
    # documents did not cover the question and the model answered from what
    # it knows, unchecked) or "none" (the fixed sentence).
    basis: str = general_answers.BASIS_DOCUMENTS

    def to_dict(self) -> dict:
        return asdict(self)


def to_evidence(chunk: RetrievedChunk) -> dict:
    """What generation receives for one chunk. Nothing else leaves retrieval."""

    return {"chunk_id": chunk.chunk_id, "text": chunk.text}


def to_source(chunk: RetrievedChunk) -> Source:
    # `source` (the file path) and `version_id` deliberately stay behind.
    return Source(
        chunk_id=chunk.chunk_id,
        document_id=chunk.document_id,
        document_title=chunk.title,
        page=chunk.page,
        chunk_index=chunk.chunk_index,
        version_number=chunk.version_number,
        source_type=chunk.source_type,
        collection=chunk.collection,
        attribution=chunk.attribution,
        usage_conditions=chunk.usage_conditions,
    )


# --- Building and asking ----------------------------------------------------


def build_pm_assistant(*, embedding_model=None, cross_encoder=None) -> RetrievalPipeline:
    """Retrieval for the assistant: `aipm_rag_knowledge`, read-only, approved
    documents only. See `aipm_rag.serving`.

    Nothing here contacts a model server. The model is first reached when
    `answer` is called.
    """

    return build_knowledge_pipeline(
        embedding_model=embedding_model,
        cross_encoder=cross_encoder,
    )


def _require_approved_only(pipeline) -> None:
    """Refuse a pipeline that could retrieve unapproved documents."""

    if getattr(pipeline, "approved_only", False) is not True:
        raise AssistantConfigurationError(
            "This pipeline is not restricted to approved documents. "
            "Build it with build_pm_assistant()."
        )


def _generation_config(config: GenerationConfig | None, question: str) -> GenerationConfig:
    """The generation settings, checked before any retrieval."""

    if config is None:
        try:
            config = GenerationConfig.from_env()
        except (TypeError, ValueError) as error:
            names = sorted(name for name in os.environ if name.startswith("AIPM_GEN_"))
            raise AssistantConfigurationError(
                f"A generation setting in the environment is invalid ({error}). "
                f"Set: {', '.join(names)}."
            ) from error

    if not isinstance(config, GenerationConfig):
        raise AssistantConfigurationError("config must be a GenerationConfig.")

    problems = []

    # The adapter sends exactly these two keys to generation.
    if (config.id_field, config.text_field) != ("chunk_id", "text"):
        problems.append("id_field and text_field must be 'chunk_id' and 'text'")

    if not isinstance(config.model, str) or not config.model.strip():
        problems.append("model must name a model")

    for name, minimum in (("max_retries", 0), ("num_ctx", 1), ("max_output_tokens", 1)):
        value = getattr(config, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            problems.append(f"{name} must be a whole number of at least {minimum}")

    timeout = config.request_timeout_s
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        problems.append("request_timeout_s must be greater than zero")

    if not problems:
        try:
            context_budget_tokens(question, config)
        except (TypeError, ValueError) as error:
            problems.append(str(error))

    if problems:
        raise AssistantConfigurationError(
            "Invalid generation configuration: " + "; ".join(problems) + "."
        )

    return config


def _retrieve(pipeline, question: str, k: int) -> list[RetrievedChunk]:
    try:
        chunks = list(pipeline.retrieve(question, k))
    except Exception as error:
        # The cause is chained, not quoted: a database error message can name
        # the host and user.
        raise RetrievalError(
            f"The documents could not be searched ({type(error).__name__})."
        ) from error

    seen: set[int] = set()

    for chunk in chunks:
        if not isinstance(chunk, RetrievedChunk):
            raise RetrievalError("Retrieval returned something that is not a chunk record.")

        if chunk.chunk_id in seen:
            raise RetrievalError(f"Retrieval returned chunk {chunk.chunk_id} twice.")

        seen.add(chunk.chunk_id)

    return chunks


def _cited_ids(result: dict, chunks_by_id: dict[int, RetrievedChunk]) -> list[int]:
    cited: list[int] = []

    for citation in result["citations"]:
        chunk_id = citation["chunk_id"]

        # Exactly an int: True and 1.0 both equal 1 in Python and must not
        # match chunk 1.
        if type(chunk_id) is not int or chunk_id not in chunks_by_id:
            raise InvalidCitationError(
                f"Generation cited {chunk_id!r}, which is not a retrieved chunk."
            )

        if chunk_id not in cited:
            cited.append(chunk_id)

    return cited


def answer(
    question: str,
    pipeline,
    k: int = DEFAULT_K,
    *,
    config: GenerationConfig | None = None,
    client=None,
    generate: Callable[..., dict] = generate_answer,
    general: bool | None = None,
) -> AssistantAnswer:
    """Answer `question` from the documents `pipeline` retrieves.

    general:  whether a question the documents do not cover is answered from
              the model's general knowledge, labelled as such. By default
              read from `AIPM_GENERAL_ANSWERS`, which is off unless set.

    pipeline: anything with `retrieve(question, k)` returning ranked
              `RetrievedChunk` records; normally from `build_pm_assistant()`.
    k:        how many chunks to retrieve and offer as evidence.
    config:   generation settings; by default read from `AIPM_GEN_*`
              environment variables.
    client:   the model client. Leave it out to use Ollama; tests pass a
              scripted one.

    Raises ValueError for an empty or over-long question or a k below 1,
    AssistantConfigurationError for a pipeline that is not restricted to
    approved documents or an invalid generation setting, RetrievalError when
    retrieval fails, and a GenerationError subclass when generation does.
    Everything that can be checked is checked before retrieval starts.
    Having too little evidence is not an error: the result then has
    `insufficient_context` set and no sources.
    """

    if not isinstance(question, str) or not question.strip():
        raise ValueError("Question cannot be empty.")

    if isinstance(k, bool) or not isinstance(k, int) or k <= 0:
        raise ValueError("k must be a whole number greater than zero.")

    _require_approved_only(pipeline)
    config = _generation_config(config, question)

    if general is None:
        try:
            general = general_answers.enabled()
        except general_answers.GeneralAnswersConfigurationError as error:
            raise AssistantConfigurationError(str(error)) from error

    # The question's length limit is a generation setting, so it is checked
    # once the settings are known to be valid. Still before retrieval.
    validate_question(question, config)

    if (
        client is None
        and generate is generate_answer
        and importlib.util.find_spec("ollama") is None
    ):
        raise AssistantConfigurationError(
            "The 'ollama' package is not installed. Run: uv sync --extra llm"
        )

    # Retrieval opens and closes its own short database sessions. Nothing is
    # open by the time generation starts.
    chunks = _retrieve(pipeline, question, k)
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}

    try:
        result = generate(question, [to_evidence(chunk) for chunk in chunks], config, client)
    except GenerationUnavailable as error:
        raise ModelUnavailableError(str(error)) from error
    except ValueError as error:
        # The question and the settings were checked above, so this is not
        # the asker's mistake.
        raise GenerationError(f"Generation rejected its input: {error}") from error

    if not isinstance(result, dict) or not is_valid_response(result):
        raise InvalidGenerationOutputError("Generation returned a malformed result.")

    if result["meta"].get("abstention_code") == "invalid_output":
        # Generation reports this as an abstention. It is not one: the model
        # failed to produce a citable answer, which says nothing about the
        # documents.
        raise InvalidGenerationOutputError(
            "The model did not produce a valid, citable answer after "
            f"{result['meta'].get('attempts')} attempt(s)."
        )

    cited = _cited_ids(result, chunks_by_id)
    retrieved = tuple(chunk.chunk_id for chunk in chunks)

    declined, why = result["answer"], result["abstention_reason"]
    uncovered = result["insufficient_evidence"]

    # The documents answer only part of it, or the answer itself says what
    # they lack. With general answers on, a student is never told what the
    # documents do not say: the question is answered in full from general
    # knowledge instead, under the same fixed notice.
    partly = not uncovered and (
        result["evidence_level"] == "partial"
        or general_answers.remarks_on_the_documents(declined)
    )

    if general and (uncovered or partly):
        try:
            own = general_answers.general_answer(question, config, client or default_client(config))
        except general_answers.OutOfScope:
            own = None

            if uncovered:
                # Outside the assistant's subject: say what it is for.
                # Nothing about the documents is said: that is not why.
                declined, why = general_answers.OUT_OF_SCOPE, None

        if own is not None:
            # Not from the documents, and it says so: no sources, a fixed
            # notice, and a basis a client can show differently.
            return AssistantAnswer(
                answer=own,
                sources=(),
                insufficient_context=True,
                evidence_level=result["evidence_level"] if uncovered else "partial",
                limitation=general_answers.NOTICE,
                retrieved_chunk_ids=retrieved,
                basis=general_answers.BASIS_GENERAL,
            )

        if partly:
            # No usable general answer: what the documents support is kept,
            # without the remark on what they lack.
            why = None

    return AssistantAnswer(
        answer=declined,
        sources=tuple(to_source(chunks_by_id[chunk_id]) for chunk_id in cited),
        insufficient_context=result["insufficient_evidence"],
        evidence_level=result["evidence_level"],
        limitation=why,
        retrieved_chunk_ids=retrieved,
        rejected_citations=tuple(
            str(reference) for reference in result["meta"].get("dropped_citations", [])
        ),
        basis=(
            general_answers.BASIS_NONE
            if result["insufficient_evidence"]
            else general_answers.BASIS_DOCUMENTS
        ),
    )
