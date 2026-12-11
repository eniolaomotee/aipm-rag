"""generate_answer(question, context) -> dict : the public interface of the generation component."""

from __future__ import annotations

import time

from .clients import LLMClient, LLMResponse, default_client
from .config import GenerationConfig
from .parsing import OutputError, ParsedOutput, parse_model_output
from .prompt import (build_messages, context_budget_tokens, normalize_context, retry_feedback, select_context,
                     validate_question)
from .schema import MODEL_OUTPUT_SCHEMA
from .wording import without_chunk_mentions

PARTIAL_DEFAULT_REASON = "Part of the question is not covered by the available documents."


def generate_answer(question: str, context: list, config: GenerationConfig | None = None,
                    client: LLMClient | None = None) -> dict:
    """Answer `question` using ONLY the retrieved `context`.

    context: list of dicts, each with at least a chunk id and its text (field names: config.id_field /
             config.text_field, default "chunk_id" and "text"). Extra keys (source_document, page_number...) are
             ignored and never shown to the model, so it cannot fabricate page numbers or document names.

    Returns a dict:
        answer                 str    the answer (a fixed abstention message when there is no usable evidence)
        citations              list   [{"chunk_id": ...}] - always a subset of the chunks supplied and shown to the model
        insufficient_evidence  bool   True = abstained (no reliable answer from the documents)
        evidence_level         str    "sufficient" | "partial" | "none"
        abstention_reason      str|None  partial: what is not covered; none: why we abstained; else None
        meta                   dict   model, latency, attempts, dropped citations, context usage, warnings

    Raises ValueError for malformed input and GenerationUnavailable when the model cannot be reached.
    Invalid model output never raises: after the retries it becomes an abstention (meta.abstention_code).
    """
    config = config or GenerationConfig()
    started = time.perf_counter()
    question = validate_question(question, config)
    chunks, warnings = normalize_context(context, config)

    meta = {
        "model": config.model, "attempts": 0, "abstention_code": None, "dropped_citations": [],
        "context_chunks_used": [], "context_chunks_dropped": [], "context_chunks_truncated": [],
        "warnings": warnings, "usage": {"prompt_tokens": None, "output_tokens": None},
    }

    def finish(response: dict) -> dict:
        meta["latency_ms"] = round((time.perf_counter() - started) * 1000)
        return response

    if not chunks:                                        # nothing to ground an answer on: do not call the model
        meta["abstention_code"] = "no_context"
        return finish(_abstention(config, "No reference passages were provided for this question.", meta))

    used, dropped, truncated = select_context(chunks, context_budget_tokens(question, config), config.chars_per_token)
    meta["context_chunks_used"] = [c.original_id for c in used]
    meta["context_chunks_dropped"] = [c for c in dropped]
    meta["context_chunks_truncated"] = [c for c in truncated]
    if dropped:
        warnings.append(f"{len(dropped)} chunk(s) did not fit in the context window and were left out")

    client = client or default_client(config)
    base = build_messages(question, used)
    messages, last_problem = base, "unknown"

    for attempt in range(1, config.max_retries + 2):
        meta["attempts"] = attempt
        reply = client.complete_json(messages, MODEL_OUTPUT_SCHEMA, config)
        reply = reply if isinstance(reply, LLMResponse) else LLMResponse(str(reply))
        _add_usage(meta, reply)
        try:
            return finish(_finalize(parse_model_output(reply.text), used, config, meta))
        except OutputError as problem:
            last_problem = str(problem)
            meta["last_raw_output"] = reply.text[:1500]
            messages = base + [{"role": "assistant", "content": reply.text[:2000]},
                               {"role": "user", "content": retry_feedback(last_problem)}]

    meta["abstention_code"] = "invalid_output"
    meta["last_problem"] = last_problem
    return finish(_abstention(config, "The assistant could not produce a valid, citable answer from the documents "
                                      "this time.", meta))


# ------------------------------------------------------------------
def _add_usage(meta: dict, reply: LLMResponse):
    for key, value in (("prompt_tokens", reply.prompt_tokens), ("output_tokens", reply.output_tokens)):
        if value is not None:
            meta["usage"][key] = (meta["usage"][key] or 0) + value


def _abstention(config: GenerationConfig, reason: str, meta: dict) -> dict:
    return {
        "answer": config.abstention_message,
        "citations": [],
        "insufficient_evidence": True,
        "evidence_level": "none",
        "abstention_reason": reason,
        "meta": meta,
    }


def _finalize(parsed: ParsedOutput, used: list, config: GenerationConfig, meta: dict) -> dict:
    """Enforce the contract on a parsed model output: citations must be real, abstentions must be clean."""
    supplied = {chunk.key: chunk for chunk in used}

    # A student never sees a chunk: whatever the model wrote, its references
    # to them leave the text. The sources come from `citations`, checked below.
    answer, in_answer = without_chunk_mentions(parsed.answer, supplied)
    said_reason, in_reason = without_chunk_mentions(parsed.reason, supplied)

    if in_answer or in_reason:
        meta["chunk_mentions_removed"] = in_answer + in_reason
        meta["warnings"].append(f"{in_answer + in_reason} reference(s) to chunks removed from the text")

    if parsed.evidence_level == "none":
        # Never pass through whatever the model wrote: it may be an answer from general knowledge.
        meta["abstention_code"] = "model_abstained"
        reason = said_reason or "The documents do not contain the information needed."
        return _abstention(config, reason, meta)

    if not parsed.answer:
        raise OutputError("the answer is empty while evidence_level is not 'none'")

    if not answer:
        raise OutputError("the answer is only references to chunks: write the answer itself in `answer`")

    cited, dropped = [], []
    for reference in parsed.citations:
        if reference in supplied and reference not in [c.key for c in cited]:
            cited.append(supplied[reference])
        elif reference not in supplied:
            dropped.append(reference)
    meta["dropped_citations"] = dropped

    if not cited:
        suffix = f" (the ids {dropped} are not in the context)" if dropped else ""
        raise OutputError("no valid citation: every claim must cite a chunk id from the context" + suffix)

    reason = None
    if parsed.evidence_level == "partial":
        reason = said_reason or PARTIAL_DEFAULT_REASON
        if not said_reason:
            meta["warnings"].append("partial answer without an explanation; a default one was added")

    return {
        "answer": answer,
        "citations": [{"chunk_id": chunk.original_id} for chunk in cited],
        "insufficient_evidence": False,
        "evidence_level": parsed.evidence_level,
        "abstention_reason": reason,
        "meta": meta,
    }
