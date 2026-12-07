"""Scripted stand-ins for a model, used by the generation and assistant tests.

From the generation package's own tests (see src/aipm_generation/NOTICE.md).
"""

import json

import pytest

from aipm_generation import LLMResponse


class FakeClient:
    """Scripted stand-in for a model. Each item is a dict (sent as JSON), a raw string, or an Exception to raise.
    When the script runs out, the last item is repeated."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    def complete_json(self, messages, schema, config):
        self.calls.append({"messages": messages, "schema": schema, "config": config})
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        return LLMResponse(text, prompt_tokens=100, output_tokens=20)


def model_reply(level="sufficient", answer="An answer.", citations=("1",), reason=""):
    return {"evidence_level": level, "answer": answer, "citations": list(citations), "abstention_reason": reason}


@pytest.fixture
def chunks():
    return [
        {"chunk_id": 1, "text": "A project charter formally authorizes a project.", "source_document": "Doc A", "page_number": 3},
        {"chunk_id": 2, "text": "A risk register lists risks with probability and impact.", "source_document": "Doc B", "page_number": 9},
    ]
