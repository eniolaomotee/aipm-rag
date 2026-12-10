"""Which model answers: a setting.

The answer path talks to one interface, `complete_json(messages, schema,
config)`. Two things implement it:

- **Ollama**, on this machine or one beside it. The default, unchanged.
- **Any provider with an OpenAI-compatible chat API** (`/chat/completions`):
  a base address, a key and a model name from the environment. Hosted
  services and self-hosted servers such as vLLM or llama.cpp speak it, so
  changing provider is configuration.

Whichever answers, the prompt, the answer schema, the citation check and the
rule for declining are the same: they run on this side.

A provider that is not on this machine receives each question and the
passages retrieved for it. That is a decision for whoever answers for the
documents, so it has to be made in so many words
(`AIPM_MODEL_ALLOW_EXTERNAL`), and the server does not start without it.

The key is held by the client only. No error raised here and no log line
contains it, or the provider's address or its reply.
"""

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from aipm_generation import GenerationConfig, GenerationUnavailable, LLMResponse

logger = logging.getLogger(__name__)

PROVIDER_SETTING = "AIPM_MODEL_PROVIDER"
BASE_URL_SETTING = "AIPM_MODEL_BASE_URL"
API_KEY_SETTING = "AIPM_MODEL_API_KEY"
NAME_SETTING = "AIPM_MODEL_NAME"
JSON_MODE_SETTING = "AIPM_MODEL_JSON_MODE"
ALLOW_EXTERNAL_SETTING = "AIPM_MODEL_ALLOW_EXTERNAL"

OLLAMA = "ollama"
OPENAI_COMPATIBLE = "openai"

# A second provider, asked when the first cannot answer. Same settings with
# this prefix; no provider named means no fallback.
FALLBACK_PREFIX = "AIPM_MODEL_FALLBACK_"
COOLDOWN_SETTING = "AIPM_MODEL_FALLBACK_COOLDOWN_S"
DEFAULT_COOLDOWN_S = 60
MAX_COOLDOWN_S = 3600

# How the provider is asked for JSON. `schema`: the answer schema is sent
# and the provider constrains the reply to it. `object`: the provider is
# only asked for a JSON object; the schema is still in the prompt and the
# reply is still validated here. For providers without schema support.
JSON_SCHEMA = "schema"
JSON_OBJECT = "object"

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class ModelProviderConfigurationError(RuntimeError):
    """The model provider cannot be used as configured. Names settings,
    never their values."""


class ProviderThrottled(GenerationUnavailable):
    """The provider refused for now: a rate or quota limit (HTTP 429)."""

    def __init__(self, message: str, retry_after_s: float | None = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class ProviderSettings:
    provider: str = OLLAMA
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    json_mode: str = JSON_SCHEMA

    @property
    def hosted(self) -> bool:
        """Whether answers come over the OpenAI-compatible API."""

        return self.provider == OPENAI_COMPATIBLE

    @property
    def external(self) -> bool:
        """Whether questions and passages leave this machine."""

        return self.hosted and (urlsplit(self.base_url).hostname or "") not in LOCAL_HOSTS

    def __repr__(self) -> str:  # the key must not reach a log through a repr
        return f"ProviderSettings(provider={self.provider!r}, model={self.model!r})"

    @classmethod
    def from_env(cls, prefix: str = "AIPM_MODEL_") -> "ProviderSettings":
        """Read and check the settings named `<prefix>PROVIDER` and so on.
        Raises ModelProviderConfigurationError."""

        def read(setting: str) -> str:
            return os.environ.get(prefix + setting.removeprefix("AIPM_MODEL_"), "").strip()

        def name(setting: str) -> str:
            return prefix + setting.removeprefix("AIPM_MODEL_")

        provider = read(PROVIDER_SETTING).lower() or OLLAMA

        if provider not in (OLLAMA, OPENAI_COMPATIBLE):
            raise ModelProviderConfigurationError(
                f"{name(PROVIDER_SETTING)} must be '{OLLAMA}' or '{OPENAI_COMPATIBLE}'."
            )

        if provider == OLLAMA:
            # For the first provider the Ollama model is `AIPM_GEN_MODEL`. A
            # fallback may name another one.
            return cls(model=read(NAME_SETTING) if prefix != "AIPM_MODEL_" else "")

        settings = cls(
            provider=provider,
            base_url=read(BASE_URL_SETTING).rstrip("/"),
            api_key=read(API_KEY_SETTING),
            model=read(NAME_SETTING),
            json_mode=read(JSON_MODE_SETTING).lower() or JSON_SCHEMA,
        )
        missing = [
            name(setting)
            for setting, value in ((BASE_URL_SETTING, settings.base_url), (NAME_SETTING, settings.model))
            if not value
        ]

        if missing:
            raise ModelProviderConfigurationError(
                f"{name(PROVIDER_SETTING)} is '{OPENAI_COMPATIBLE}' but {' and '.join(missing)} "
                f"{'is' if len(missing) == 1 else 'are'} not set. See docs/model-provider.md."
            )

        parts = urlsplit(settings.base_url)
        local = (parts.hostname or "") in LOCAL_HOSTS

        if (
            parts.scheme not in ("https", "http")
            or not parts.hostname
            or parts.username
            or parts.query
            or parts.fragment
            or (parts.scheme == "http" and not local)
        ):
            # Over plain HTTP the key and every question could be read on the way.
            raise ModelProviderConfigurationError(
                f"{name(BASE_URL_SETTING)} must be an https address (http only for this "
                f"machine), with no account, query or fragment in it."
            )

        if settings.json_mode not in (JSON_SCHEMA, JSON_OBJECT):
            raise ModelProviderConfigurationError(
                f"{name(JSON_MODE_SETTING)} must be '{JSON_SCHEMA}' or '{JSON_OBJECT}'."
            )

        if not local and not settings.api_key:
            raise ModelProviderConfigurationError(
                f"{name(API_KEY_SETTING)} is not set. A provider that is not on this machine needs a key."
            )

        if settings.external and os.environ.get(ALLOW_EXTERNAL_SETTING, "").strip().lower() not in (
            "1", "true", "yes",
        ):
            raise ModelProviderConfigurationError(
                f"The model provider is not on this machine: every question and the passages "
                f"retrieved for it would be sent to it. If whoever answers for the documents "
                f"has agreed, set {ALLOW_EXTERNAL_SETTING}=yes. See docs/model-provider.md."
            )

        return settings


class OpenAICompatibleClient:
    """A model behind an OpenAI-compatible chat API.

    Sends what the Ollama client sends: the same messages, the answer
    schema, and the generation settings that this API has (temperature,
    top_p, seed, output limit). `top_k`, `num_ctx` and `think` have no
    counterpart and are not sent.
    """

    reports_first_token = True

    def __init__(self, settings: ProviderSettings, timeout: float | None = None, transport=None):
        try:
            import httpx
        except ImportError as error:  # pragma: no cover
            raise GenerationUnavailable("the 'httpx' package is not installed") from error

        self._httpx = httpx
        self._settings = settings
        headers = {"Authorization": f"Bearer {settings.api_key}"} if settings.api_key else {}
        self._http = httpx.Client(
            base_url=settings.base_url, headers=headers, timeout=timeout, transport=transport
        )

    @property
    def model(self) -> str:
        return self._settings.model

    def _body(self, messages: list, schema: dict, config: GenerationConfig) -> dict:
        body = {
            "model": self._settings.model,
            "messages": messages,
            "temperature": config.temperature,
            "top_p": config.top_p,
            "max_tokens": config.max_output_tokens,
        }

        if config.seed is not None:
            body["seed"] = config.seed

        if self._settings.json_mode == JSON_SCHEMA:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": schema, "strict": True},
            }
        else:
            body["response_format"] = {"type": "json_object"}

        return body

    def complete_json(self, messages: list, schema: dict, config: GenerationConfig, on_first_token=None):
        body = self._body(messages, schema, config)
        httpx = self._httpx

        try:
            if on_first_token is None:
                response = self._http.post("/chat/completions", json=body)
                self._refuse(response.status_code, response.headers)
                return self._reply(response.json())

            return self._streamed({**body, "stream": True}, on_first_token)
        except httpx.TimeoutException as error:
            raise GenerationUnavailable("the model provider did not answer in time") from error
        except httpx.HTTPError as error:
            raise GenerationUnavailable(
                f"the model provider cannot be reached ({type(error).__name__})"
            ) from error
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise GenerationUnavailable("the model provider's reply could not be read") from error

    def _streamed(self, body: dict, on_first_token) -> LLMResponse:
        """The same call as a stream, to say when the reply starts. The
        pieces are joined into what a plain call would have returned."""

        pieces: list[str] = []
        usage: dict = {}

        with self._http.stream("POST", "/chat/completions", json=body) as response:
            if response.status_code != 200:
                response.read()

            self._refuse(response.status_code, response.headers)

            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue

                data = line[5:].strip()

                if data == "[DONE]":
                    break

                chunk = json.loads(data)
                usage = chunk.get("usage") or usage
                choices = chunk.get("choices") or [{}]
                piece = (choices[0].get("delta") or {}).get("content")

                if piece:
                    if not pieces:
                        on_first_token()

                    pieces.append(piece)

        return LLMResponse("".join(pieces), usage.get("prompt_tokens"), usage.get("completion_tokens"))

    @staticmethod
    def _reply(payload: dict) -> LLMResponse:
        usage = payload.get("usage") or {}
        text = payload["choices"][0]["message"].get("content")

        return LLMResponse(text or "", usage.get("prompt_tokens"), usage.get("completion_tokens"))

    @staticmethod
    def _refuse(status: int, headers) -> None:
        """Raise for a status that is not an answer. The provider's own
        message is not repeated: it can name accounts and limits."""

        if status == 200:
            return

        if status == 429:
            try:
                wait = float(headers.get("retry-after", ""))
            except ValueError:
                wait = None

            raise ProviderThrottled("the model provider is limiting requests for now", wait)

        if status in (401, 403):
            raise GenerationUnavailable("the model provider refused the credentials")

        if status == 404:
            raise GenerationUnavailable("the model provider does not have this model")

        raise GenerationUnavailable(f"the model provider answered with an error ({status})")

    def problem(self) -> str | None:
        """Why the provider cannot answer right now, or None. Lists the
        provider's models: nothing is generated and nothing is charged."""

        httpx = self._httpx

        try:
            response = self._http.get("/models")
        except httpx.TimeoutException:
            return "the model provider did not answer in time"
        except httpx.HTTPError:
            return "the model provider cannot be reached"

        if response.status_code in (401, 403):
            return "the model provider refused the credentials"

        if response.status_code == 429:
            return "the model provider is limiting requests for now"

        if response.status_code != 200:
            return "the model provider answered with an error"

        try:
            listed = {entry.get("id") for entry in response.json().get("data", [])}
        except (ValueError, AttributeError, TypeError):
            return None  # reachable, and the list is not in the usual shape

        if listed and self._settings.model not in listed:
            return "the model provider does not have this model"

        return None


def client_from_settings(settings: ProviderSettings, config: GenerationConfig):
    """The client for a hosted provider, or None for Ollama, whose client
    the answer path builds itself."""

    if not settings.hosted:
        return None

    return OpenAICompatibleClient(settings, timeout=config.request_timeout_s)


def named_for(settings: ProviderSettings, config: GenerationConfig) -> GenerationConfig:
    """The generation settings with the model that will actually answer, so
    that what is logged, reported and stored names it."""

    return replace(config, model=settings.model) if settings.hosted else config


def describe_hosted_model(settings: ProviderSettings) -> dict:
    """What a results file says about a model behind a provider.

    Unlike an Ollama model there is no digest: a provider can change the
    weights behind a name, so a run can only be traced to the name, the
    provider and the date.
    """

    return {
        "kind": "openai-compatible",
        "name": settings.model,
        "provider": urlsplit(settings.base_url).hostname,
        "digest": None,
        "note": "No digest: the provider can change the weights behind this name.",
    }


# --- A second provider ------------------------------------------------------------------


class _OllamaModel:
    """An Ollama client that answers with a model of its own, whatever the
    generation settings name. For an Ollama fallback."""

    reports_first_token = True

    def __init__(self, client, model: str):
        self._client = client
        self._model = model

    def complete_json(self, messages, schema, config, on_first_token=None):
        return self._client.complete_json(
            messages, schema, replace(config, model=self._model), on_first_token=on_first_token
        )


class FallbackClient:
    """Asks the first provider, and the second when the first cannot answer.

    "Cannot answer" is `GenerationUnavailable`: throttled, refused,
    unreachable or timed out. A reply that is merely wrong is not: the
    answer path retries and rejects those itself, whoever wrote them.

    After a failure the first provider is left alone for a while (as long as
    it asked for, when it said, else `cooldown_s`), so that a provider that
    is down does not cost every question a timeout. While it rests, the
    second answers directly; if the second fails then, the first is tried
    after all rather than giving up.
    """

    reports_first_token = True

    def __init__(self, primary, secondary, cooldown_s: float = DEFAULT_COOLDOWN_S,
                 clock: Callable[[], float] = time.monotonic):
        self._primary = primary
        self._secondary = secondary
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._lock = threading.Lock()
        self._resting_until = 0.0

    def resting(self) -> bool:
        with self._lock:
            return self._clock() < self._resting_until

    def _rest(self, error: GenerationUnavailable) -> None:
        asked = getattr(error, "retry_after_s", None)
        rest = min(max(asked or self._cooldown_s, 1.0), MAX_COOLDOWN_S)

        with self._lock:
            self._resting_until = self._clock() + rest

    @staticmethod
    def _ask(client, messages, schema, config, on_first_token):
        if on_first_token is not None and getattr(client, "reports_first_token", False):
            return client.complete_json(messages, schema, config, on_first_token=on_first_token)

        return client.complete_json(messages, schema, config)

    def complete_json(self, messages, schema, config, on_first_token=None):
        if on_first_token is not None:
            # Two providers may each start a reply; the listener hears one.
            heard, listener = [], on_first_token

            def on_first_token():
                if not heard:
                    heard.append(True)
                    listener()

        was_resting = self.resting()

        if not was_resting:
            try:
                return self._ask(self._primary, messages, schema, config, on_first_token)
            except GenerationUnavailable as error:
                self._rest(error)
                logger.warning(
                    "model: the first provider could not answer (%s); asking the fallback",
                    type(error).__name__,
                )

        try:
            reply = self._ask(self._secondary, messages, schema, config, on_first_token)
        except GenerationUnavailable as error:
            if not was_resting:
                raise

            logger.warning(
                "model: the fallback could not answer (%s); trying the first provider again",
                type(error).__name__,
            )
            return self._ask(self._primary, messages, schema, config, on_first_token)

        logger.info("model: answered by the fallback provider")

        return reply


def cooldown_from_env() -> float:
    raw = os.environ.get(COOLDOWN_SETTING, "").strip()

    try:
        value = float(raw) if raw else float(DEFAULT_COOLDOWN_S)
    except ValueError:
        value = -1.0

    if not 1 <= value <= MAX_COOLDOWN_S:
        raise ModelProviderConfigurationError(
            f"{COOLDOWN_SETTING} must be a number of seconds from 1 to {MAX_COOLDOWN_S}."
        )

    return value


def fallback_from_env() -> ProviderSettings | None:
    """The second provider's settings, or None when none is named."""

    if not os.environ.get(FALLBACK_PREFIX + "PROVIDER", "").strip():
        return None

    return ProviderSettings.from_env(prefix=FALLBACK_PREFIX)


@dataclass(frozen=True)
class Resolved:
    """What the API needs to know about the model: the client to use (None
    means the answer path's own Ollama client), the settings naming the
    model, how `/ready` checks it, and whether anything leaves this machine."""

    client: object | None
    config: GenerationConfig
    probe: Callable[[GenerationConfig], str | None] | None
    external: bool


def resolve(
    config: GenerationConfig,
    ollama_client: Callable[[GenerationConfig], object],
    ollama_problem: Callable[[GenerationConfig], str | None],
) -> Resolved:
    """Read the provider settings and build what they describe. Raises
    ModelProviderConfigurationError.

    `ollama_client` and `ollama_problem` are the API's own: the client that
    reports when a reply starts, and the check that loads the model.
    """

    first = ProviderSettings.from_env()
    second = fallback_from_env()
    config = named_for(first, config)

    def build(settings: ProviderSettings, is_fallback: bool):
        """-> (client, probe) for one provider."""

        if settings.hosted:
            client = OpenAICompatibleClient(settings, timeout=config.request_timeout_s)
            return client, (lambda _config: client.problem())

        if is_fallback and settings.model:
            own = replace(config, model=settings.model)
            return _OllamaModel(ollama_client(own), settings.model), (lambda _config: ollama_problem(own))

        return ollama_client(config), ollama_problem

    if second is None:
        if not first.hosted:
            # Ollama alone: nothing changes, the answer path builds its client.
            return Resolved(None, config, None, False)

        client, probe = build(first, False)

        return Resolved(client, config, probe, first.external)

    cooldown = cooldown_from_env()
    primary, primary_probe = build(first, False)
    secondary, secondary_probe = build(second, True)

    def probe(settings: GenerationConfig) -> str | None:
        reason = primary_probe(settings)

        if reason is None:
            return None

        if secondary_probe(settings) is None:
            logger.warning("ready: the first provider cannot answer (%s); the fallback can", reason)
            return None

        return reason

    return Resolved(
        FallbackClient(primary, secondary, cooldown), config, probe, first.external or second.external
    )
