"""Model access. The generator only talks to the LLMClient interface, so Gemma can be swapped for another model
without touching retrieval, backend or frontend: implement `complete_json` and pass the client to generate_answer."""

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import Protocol

from .config import GenerationConfig


class GenerationUnavailable(RuntimeError):
    """The model cannot be reached or is not installed. This is an infrastructure error, not an abstention:
    the backend should show 'service unavailable' and not 'the documents do not cover this'."""


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int | None = None
    output_tokens: int | None = None


class LLMClient(Protocol):
    def complete_json(self, messages: list, schema: dict, config: GenerationConfig) -> "LLMResponse | str":
        """Return the model's reply (a JSON string that should follow `schema`) for the chat `messages`."""
        ...


class OllamaClient:
    """Local inference through Ollama (default setup: gemma4:e2b-it-qat)."""

    def __init__(self, host: str | None = None, timeout: float | None = None):
        try:
            import ollama
        except ImportError as error:                       # pragma: no cover
            raise GenerationUnavailable("the 'ollama' Python package is not installed (pip install ollama)") from error
        self._ollama = ollama
        self._client = ollama.Client(host=host, timeout=timeout)
        self._host = host or "the default Ollama host"

    def complete_json(self, messages: list, schema: dict, config: GenerationConfig) -> LLMResponse:
        options = {
            "temperature": config.temperature,
            "top_p": config.top_p,
            "top_k": config.top_k,
            "num_ctx": config.num_ctx,
            "num_predict": config.max_output_tokens,
        }
        if config.seed is not None:
            options["seed"] = config.seed
        kwargs = {"model": config.model, "messages": messages, "format": schema, "options": options}
        if config.think is not None:
            kwargs["think"] = config.think

        response = self._chat(kwargs)
        message = response["message"] if isinstance(response, dict) else response.message
        text = message["content"] if isinstance(message, dict) else message.content
        get = response.get if isinstance(response, dict) else (lambda k: getattr(response, k, None))
        return LLMResponse(text or "", get("prompt_eval_count"), get("eval_count"))

    def _chat(self, kwargs: dict):
        import httpx

        try:
            return self._client.chat(**kwargs)
        except TypeError:
            if "think" not in kwargs:
                raise
            kwargs = {k: v for k, v in kwargs.items() if k != "think"}       # older ollama package
            return self._chat(kwargs)
        except self._ollama.ResponseError as error:
            message = str(error).lower()
            if "think" in message and "think" in kwargs:                      # model has no thinking switch
                return self._chat({k: v for k, v in kwargs.items() if k != "think"})
            if getattr(error, "status_code", None) == 404 or "not found" in message:
                raise GenerationUnavailable(
                    f"model '{kwargs['model']}' is not installed. Run: ollama pull {kwargs['model']}") from error
            raise GenerationUnavailable(f"Ollama returned an error: {error}") from error
        except (ConnectionError, httpx.HTTPError) as error:
            raise GenerationUnavailable(
                f"cannot reach Ollama at {self._host}. Is it running? ({error})") from error


@functools.lru_cache(maxsize=4)
def _cached_ollama_client(host: str | None, timeout: float) -> OllamaClient:
    return OllamaClient(host=host, timeout=timeout)


def default_client(config: GenerationConfig) -> OllamaClient:
    return _cached_ollama_client(config.host, config.request_timeout_s)
