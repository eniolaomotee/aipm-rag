"""Parsing and validation of the model's output."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .schema import EVIDENCE_LEVELS


class OutputError(ValueError):
    """The model output is unusable (not JSON, wrong shape, or no valid citation). Triggers a retry."""


@dataclass(frozen=True)
class ParsedOutput:
    evidence_level: str
    answer: str
    citations: list          # raw citation references as strings
    reason: str


def extract_json_object(raw: str) -> dict:
    """Parse a JSON object from a model reply, tolerating code fences, stray text and trailing commas."""
    if not isinstance(raw, str) or not raw.strip():
        raise OutputError("the reply was empty")
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE).strip()
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        for fix in (lambda t: t, lambda t: re.sub(r",\s*([}\]])", r"\1", t)):
            try:
                parsed = json.loads(fix(candidate), strict=False)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise OutputError("the reply is not a valid JSON object")


def _citation_ref(item) -> str:
    if isinstance(item, dict):
        item = item.get("chunk_id", item.get("id"))
    if isinstance(item, bool) or item is None:
        raise OutputError("a citation is not a chunk id")
    return _clean_ref(str(item))


_REF_FORMS = (
    re.compile(r"""^<\s*chunk\b[^>]*?\bid\s*=\s*["']?([^"'>\s]+)["']?[^>]*>?.*$""", re.I | re.S),   # <chunk id="3">
    re.compile(r"""^\[\s*([^\]\s]+)\s*\]$"""),                                           # [3]
    re.compile(r"""^id\s*[=:]\s*["']?([^"'\s]+)["']?$""", re.I),                           # id=3
)


def _clean_ref(text: str) -> str:
    """Models sometimes echo the delimiter around the id (<chunk id="3">, [3], id=3): keep only the id."""
    text = text.strip()
    for form in _REF_FORMS:
        match = form.match(text)
        if match:
            return match.group(1)
    return text


def parse_model_output(raw: str) -> ParsedOutput:
    data = extract_json_object(raw)
    level = str(data.get("evidence_level", "")).strip().lower()
    if level not in EVIDENCE_LEVELS:
        raise OutputError(f"evidence_level must be one of {list(EVIDENCE_LEVELS)}")
    answer = data.get("answer", "")
    if not isinstance(answer, str):
        raise OutputError("answer must be a string")
    citations = data.get("citations", [])
    if not isinstance(citations, list):
        raise OutputError("citations must be a list")
    reason = data.get("abstention_reason") or ""
    if not isinstance(reason, str):
        raise OutputError("abstention_reason must be a string")
    return ParsedOutput(level, answer.strip(), [_citation_ref(c) for c in citations], reason.strip())
