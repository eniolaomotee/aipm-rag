"""Team-facing contract layer.

    answer_question(question, chunks)  ->
        {"answer": str,
         "sources": [{"document_title": str, "chunk_id": int | str}],
         "insufficient_context": bool}

It wraps generate_answer(), so the grounding rules are unchanged: every citation is checked against
the chunks that were supplied, and the model's own text is discarded when it says the context is not enough.
Document titles are read from the chunk metadata, never written by the model.
"""

from .config import GenerationConfig
from .generator import generate_answer

UNKNOWN_TITLE = "Unknown document"


def _title(chunk: dict, config: GenerationConfig) -> str:
    for name in config.title_fields:
        value = chunk.get(name)
        if value not in (None, ""):
            return str(value)
    return UNKNOWN_TITLE


def answer_question(question: str, chunks: list, config: GenerationConfig | None = None,
                    client=None, detailed: bool = False) -> dict:
    """Answer `question` from `chunks` (dicts with chunk_id, text, document_title...).

    Raises GenerationUnavailable if the model cannot be reached; that is an outage, not an
    "insufficient context" situation, so it is not hidden inside the response.
    """
    config = config or GenerationConfig.from_env()
    result = generate_answer(question, chunks, config, client)

    by_id = {str(c.get(config.id_field)): c for c in chunks if isinstance(c, dict)}
    insufficient = bool(result["insufficient_evidence"])

    sources, seen = [], set()
    if not insufficient:
        for citation in result["citations"]:
            key = citation["chunk_id"]
            if str(key) in seen:
                continue
            seen.add(str(key))
            chunk = by_id.get(str(key), {})
            sources.append({"document_title": _title(chunk, config), "chunk_id": key})

    answer = result["answer"]
    if not insufficient and result["evidence_level"] == "partial" and result.get("abstention_reason"):
        answer = f"{answer}\n\nLimitation: {result['abstention_reason']}"

    response = {"answer": answer, "sources": sources, "insufficient_context": insufficient}
    if detailed:
        response["details"] = {
            "evidence_level": result["evidence_level"],
            "abstention_reason": result["abstention_reason"],
            "meta": result["meta"],
        }
    return response


def answer_with_retriever(question: str, retriever, k: int = 5, config: GenerationConfig | None = None,
                          client=None, detailed: bool = False) -> dict:
    """Retrieve then answer. `retriever` is a callable (question, k) -> chunks, or has .retrieve(question, k)."""
    search = retriever.retrieve if hasattr(retriever, "retrieve") else retriever
    return answer_question(question, search(question, k), config, client, detailed)
