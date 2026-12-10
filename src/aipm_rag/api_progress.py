"""Progress of an answer, as server-sent events.

`POST /ask/events` reports which stage an answer has reached. It never sends
answer text before the answer is final: the citation check and the rule for
declining run after the model has finished and can discard what it wrote.

The stages are observed from outside. Nothing in the assistant or the
generation package is changed to report them:

    searching           sent when work starts. For a follow-up this includes
                        turning it into a self-contained question.
    reading             the model client was called with the retrieved
                        passages.
    writing             the model produced its first token. Known only from a
                        client that can say so; otherwise the stage is skipped.
    checking_citations  the model client returned. Generation now validates
                        the output and its citations, and the assistant checks
                        the citations again.

`reading`, `writing` and `checking_citations` repeat, with a higher
`attempt`, each time the model is asked again.

The first token is used to time a stage and is then thrown away with the
rest of the stream: `ProgressClient` hands on only the complete reply, to
the same code that receives it on `POST /ask`.
"""

import functools
import json
import threading
from collections.abc import Callable

from aipm_generation import GenerationConfig
from aipm_generation.clients import OllamaClient
from aipm_rag.followup import REWRITE_SCHEMA

SEARCHING = "searching"
READING = "reading"
WRITING = "writing"
CHECKING_CITATIONS = "checking_citations"
STAGES = (SEARCHING, READING, WRITING, CHECKING_CITATIONS)

# A comment line at least this often keeps proxies from closing the stream.
KEEPALIVE_S = 15.0


def sse(event: str, data: dict) -> str:
    """One server-sent event: an `event:` line and one `data:` line of JSON."""

    # JSON escapes line breaks, so the data is always a single line.
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


KEEPALIVE = ": keep-alive\n\n"


class ProgressClient:
    """A model client that reports the stages of the calls passing through
    it, and changes nothing about them.

    `stage(name, attempt)` is called as each stage begins. The rewrite of a
    follow-up is not an attempt at the answer and reports nothing.
    """

    def __init__(self, client, stage: Callable[[str, int], None]):
        self._client = client
        self._stage = stage
        self._attempt = 0

    def complete_json(self, messages, schema, config):
        if schema is REWRITE_SCHEMA:
            return self._client.complete_json(messages, schema, config)

        self._attempt += 1
        attempt = self._attempt
        self._stage(READING, attempt)

        if getattr(self._client, "reports_first_token", False):
            reply = self._client.complete_json(
                messages, schema, config, on_first_token=lambda: self._stage(WRITING, attempt)
            )
        else:
            reply = self._client.complete_json(messages, schema, config)

        self._stage(CHECKING_CITATIONS, attempt)

        return reply


class _StreamedChat:
    """Stands where the Ollama client stands inside `OllamaClient`.

    With a listener set for the current thread, the chat is requested as a
    stream, the listener is told when the first piece of the reply arrives,
    and the pieces are joined into the response a plain call would have
    returned. Without one, it is a plain call.
    """

    def __init__(self, client, listeners: threading.local):
        self._client = client
        self._listeners = listeners

    def chat(self, **kwargs):
        listener = getattr(self._listeners, "on_first_token", None)

        if listener is None:
            return self._client.chat(**kwargs)

        pieces: list[str] = []
        last = None

        for part in self._client.chat(**kwargs, stream=True):
            message = part["message"] if isinstance(part, dict) else part.message
            piece = (message["content"] if isinstance(message, dict) else message.content) or ""

            if piece and not pieces:
                listener()

            if piece:
                pieces.append(piece)

            last = part

        def count(name: str):
            if last is None:
                return None

            return last.get(name) if isinstance(last, dict) else getattr(last, name, None)

        return {
            "message": {"content": "".join(pieces)},
            "prompt_eval_count": count("prompt_eval_count"),
            "eval_count": count("eval_count"),
        }


class FirstTokenOllamaClient(OllamaClient):
    """The Ollama client, able to say when the model starts its reply.

    Options, schema, error handling and the reply are the parent's: only the
    transport differs, and only when a listener is given.
    """

    reports_first_token = True

    def __init__(self, host: str | None = None, timeout: float | None = None):
        super().__init__(host=host, timeout=timeout)
        self._listeners = threading.local()
        self._client = _StreamedChat(self._client, self._listeners)

    def complete_json(self, messages, schema, config, on_first_token=None):
        self._listeners.on_first_token = on_first_token

        try:
            return super().complete_json(messages, schema, config)
        finally:
            self._listeners.on_first_token = None


@functools.lru_cache(maxsize=4)
def _cached_client(host: str | None, timeout: float) -> FirstTokenOllamaClient:
    return FirstTokenOllamaClient(host=host, timeout=timeout)


def first_token_client(config: GenerationConfig) -> FirstTokenOllamaClient:
    return _cached_client(config.host, config.request_timeout_s)
