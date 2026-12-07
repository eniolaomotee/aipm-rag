"""Configuration of the generation component (model, serving, limits)."""

from __future__ import annotations

import os
from dataclasses import dataclass, fields

DEFAULT_ABSTENTION_MESSAGE = (
    "The available project-management documents do not contain enough information "
    "to answer this question reliably."
)


@dataclass(frozen=True)
class GenerationConfig:
    # ---- model and serving ----
    model: str = "gemma4:e4b"          # Ollama tag. Any model behind an LLMClient can be used instead.
    host: str | None = None            # e.g. "http://localhost:11434"; None = Ollama default
    request_timeout_s: float = 180.0

    # ---- generation parameters ----
    temperature: float = 0.1           # low: faithful, repeatable answers (Google's general-purpose default
    top_p: float = 0.95                #      is 1.0 / 0.95 / 64, which suits open-ended chat better)
    top_k: int = 64
    seed: int | None = 7
    max_output_tokens: int = 700
    think: bool | None = False         # Gemma 4 "thinking" off: faster, cleaner structured output.
                                       # None = do not send the parameter (older Ollama clients)

    # ---- context handling ----
    num_ctx: int = 8192                # context window requested from Ollama (its default is much smaller)
    chars_per_token: float = 3.5       # cheap token estimate, conservative for English/French
    prompt_overhead_tokens: int = 200  # chat template + JSON formatting overhead
    max_question_chars: int = 4000

    # ---- behaviour ----
    max_retries: int = 2               # extra attempts when the output is invalid or has no valid citation
    abstention_message: str = DEFAULT_ABSTENTION_MESSAGE

    # ---- input field names (align with the retrieval component) ----
    id_field: str = "chunk_id"
    text_field: str = "text"
    title_fields: tuple = ("document_title", "source_document", "title")

    @classmethod
    def from_env(cls, **overrides) -> "GenerationConfig":
        """Read AIPM_GEN_<FIELD> environment variables, e.g. AIPM_GEN_MODEL or AIPM_GEN_NUM_CTX."""
        values = {}
        for f in fields(cls):
            raw = os.environ.get(f"AIPM_GEN_{f.name.upper()}")
            if raw is None:
                continue
            kind = str(f.type)
            if kind.startswith("int"):
                values[f.name] = int(raw)
            elif kind.startswith("float"):
                values[f.name] = float(raw)
            elif kind.startswith("bool"):
                values[f.name] = raw.strip().lower() in ("1", "true", "yes")
            elif kind.startswith("tuple"):
                values[f.name] = tuple(x.strip() for x in raw.split(",") if x.strip())
            else:
                values[f.name] = raw
        values.update(overrides)
        return cls(**values)
