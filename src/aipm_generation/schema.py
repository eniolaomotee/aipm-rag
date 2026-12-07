"""Schemas: what we ask the model for, and what we return to the backend."""

from __future__ import annotations

EVIDENCE_LEVELS = ("sufficient", "partial", "none")

# What the MODEL must output (sent to Ollama as the constrained-decoding schema).
# Field order matters: the model decides the evidence level BEFORE writing the answer.
MODEL_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "evidence_level": {"type": "string", "enum": list(EVIDENCE_LEVELS)},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
        "abstention_reason": {"type": "string"},
    },
    "required": ["evidence_level", "answer", "citations", "abstention_reason"],
    "additionalProperties": False,
}

# What the COMPONENT returns to the backend (the contract). chunk_id keeps the type it had in `context`.
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "citations": {
            "type": "array",
            "items": {"type": "object", "properties": {"chunk_id": {}}, "required": ["chunk_id"]},
        },
        "insufficient_evidence": {"type": "boolean"},
        "evidence_level": {"type": "string", "enum": list(EVIDENCE_LEVELS)},
        "abstention_reason": {"type": ["string", "null"]},
        "meta": {"type": "object"},
    },
    "required": ["answer", "citations", "insufficient_evidence", "evidence_level", "abstention_reason", "meta"],
}


def is_valid_response(response: dict) -> bool:
    """Structural and consistency check of a response (used by tests and the evaluation)."""
    try:
        return (
            isinstance(response["answer"], str)
            and isinstance(response["insufficient_evidence"], bool)
            and response["evidence_level"] in EVIDENCE_LEVELS
            and isinstance(response["citations"], list)
            and all(isinstance(c, dict) and "chunk_id" in c for c in response["citations"])
            and (response["abstention_reason"] is None or isinstance(response["abstention_reason"], str))
            and isinstance(response["meta"], dict)
            # consistency rules of the contract
            and response["insufficient_evidence"] == (response["evidence_level"] == "none")
            and (response["evidence_level"] == "none") == (len(response["citations"]) == 0)
        )
    except (KeyError, TypeError):
        return False
