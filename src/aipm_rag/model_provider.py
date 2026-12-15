"""Which model answers: a setting.

The answer path talks to one interface, `complete_json(messages, schema,
config)`. Two things implement it:

- **Ollama**, on this machine or one beside it. The default, unchanged.
- **Any provider with an OpenAI-compatible chat API** (`/chat/completions`):
  a base address, a key and a model name from the environment. Hosted
  services and self-hosted servers such as vLLM or llama.cpp speak it, so
  changing provider is configuration.
- **Claude, through the Anthropic API**, with Anthropic's own SDK: a key
  and a model name.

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
EFFORT_SETTING = "AIPM_MODEL_EFFORT"

OLLAMA = "ollama"
OPENAI_COMPATIBLE = "openai"
ANTHROPIC = "anthropic"
PROVIDERS = (OLLAMA, OPENAI_COMPATIBLE, ANTHROPIC)

# How much Claude works on an answer. It trades thoroughness against time
# and cost; sampling settings (temperature, top_p, seed) are not accepted by
# current Claude models, so this is the one control.
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"

# Room for Claude's reply. Its reasoning counts towards the limit, so the
# answer's own limit (`max_output_tokens`) would cut replies short.
ANTHROPIC_MAX_TOKENS = 8000
ANTHROPIC_HOST = "api.anthropic.com"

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


class ContentRefused(GenerationUnavailable):
    """The provider's own content filter refused the request (Azure answers
    400 `content_filter`, for example when it reads the text as an attempt to
    override the instructions). Still a GenerationUnavailable, so every
    caller that does not ask about it behaves as before."""


def _content_filtered(response) -> bool:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return False

    return isinstance(error, dict) and error.get("code") == "content_filter"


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
    effort: str = DEFAULT_EFFORT

    @property
    def hosted(self) -> bool:
        """Whether answers come from a provider's API and not from Ollama."""

        return self.provider != OLLAMA

    @property
    def external(self) -> bool:
        """Whether questions and passages leave this machine."""

        if self.provider == ANTHROPIC:
            return True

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

        if provider not in PROVIDERS:
            raise ModelProviderConfigurationError(
                f"{name(PROVIDER_SETTING)} must be '{OLLAMA}', '{OPENAI_COMPATIBLE}' or '{ANTHROPIC}'."
            )

        def decided() -> None:
            if os.environ.get(ALLOW_EXTERNAL_SETTING, "").strip().lower() not in ("1", "true", "yes"):
                raise ModelProviderConfigurationError(
                    f"The model provider is not on this machine: every question and the passages "
                    f"retrieved for it would be sent to it. If whoever answers for the documents "
                    f"has agreed, set {ALLOW_EXTERNAL_SETTING}=yes. See docs/model-provider.md."
                )

        if provider == ANTHROPIC:
            settings = cls(
                provider=provider,
                api_key=read(API_KEY_SETTING),
                model=read(NAME_SETTING),
                effort=read(EFFORT_SETTING).lower() or DEFAULT_EFFORT,
            )
            missing = [
                name(setting)
                for setting, value in ((NAME_SETTING, settings.model), (API_KEY_SETTING, settings.api_key))
                if not value
            ]

            if missing:
                raise ModelProviderConfigurationError(
                    f"{name(PROVIDER_SETTING)} is '{ANTHROPIC}' but {' and '.join(missing)} "
                    f"{'is' if len(missing) == 1 else 'are'} not set. See docs/model-provider.md."
                )

            if settings.effort not in EFFORTS:
                raise ModelProviderConfigurationError(
                    f"{name(EFFORT_SETTING)} must be one of {', '.join(EFFORTS)}."
                )

            decided()

            return settings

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

        if settings.external:
            decided()

        return settings


# Azure OpenAI serves a model under a deployment name the account chooses.
AZURE_HOST_SUFFIX = ".azure.com"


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
                "json_schema": {"name": "answer", "schema": _closed(schema), "strict": True},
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

                if response.status_code == 400 and _content_filtered(response):
                    raise ContentRefused("the model provider refused the content of the request")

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

        if self._names_deployments():
            return None  # the list holds base models; a deployment's name is never in it

        if listed and self._settings.model not in listed:
            return "the model provider does not have this model"

        return None

    def _names_deployments(self) -> bool:
        """Whether the model name is a deployment the account chose (Azure
        OpenAI), which the provider's model list cannot confirm or deny."""

        host = urlsplit(self._settings.base_url or "").hostname or ""
        return host.endswith(AZURE_HOST_SUFFIX)


class AnthropicClient:
    """Claude, through the Anthropic API and Anthropic's SDK.

    Sends the same messages and the same answer schema as the other
    clients. The system message becomes the request's `system`; the schema
    is sent as a structured output format, so the reply is JSON that
    follows it. Current Claude models do not accept temperature, top_p or a
    seed, so none is sent: `AIPM_MODEL_EFFORT` is the control there is.
    """

    reports_first_token = True

    def __init__(self, settings: ProviderSettings, timeout: float | None = None, client=None):
        try:
            import anthropic
        except ImportError as error:  # pragma: no cover
            raise GenerationUnavailable("the 'anthropic' package is not installed") from error

        self._anthropic = anthropic
        self._settings = settings
        self._client = client or anthropic.Anthropic(
            api_key=settings.api_key, timeout=timeout or anthropic.NOT_GIVEN
        )

    @property
    def model(self) -> str:
        return self._settings.model

    def _request(self, messages: list, schema: dict) -> dict:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        request = {
            "model": self._settings.model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            "messages": [m for m in messages if m["role"] != "system"],
            "output_config": {
                "effort": self._settings.effort,
                "format": {"type": "json_schema", "schema": _closed(schema)},
            },
        }

        if system:
            request["system"] = system

        return request

    def complete_json(self, messages: list, schema: dict, config: GenerationConfig, on_first_token=None):
        anthropic = self._anthropic
        started = False

        try:
            with self._client.messages.stream(**self._request(messages, schema)) as stream:
                for _piece in stream.text_stream:
                    if not started:
                        started = True

                        if on_first_token is not None:
                            on_first_token()

                message = stream.get_final_message()
        except anthropic.RateLimitError as error:
            raise ProviderThrottled(
                "the model provider is limiting requests for now", _retry_after(error)
            ) from error
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
            raise GenerationUnavailable("the model provider refused the credentials") from error
        except anthropic.NotFoundError as error:
            raise GenerationUnavailable("the model provider does not have this model") from error
        except anthropic.APIStatusError as error:
            # The provider's own message is not repeated: it can name accounts and limits.
            raise GenerationUnavailable(
                f"the model provider answered with an error ({error.status_code})"
            ) from error
        except anthropic.APITimeoutError as error:
            raise GenerationUnavailable("the model provider did not answer in time") from error
        except anthropic.APIConnectionError as error:
            raise GenerationUnavailable("the model provider cannot be reached") from error

        if message.stop_reason == "refusal":
            raise GenerationUnavailable("the model provider declined to answer")

        if message.stop_reason == "max_tokens":
            raise GenerationUnavailable("the model provider's reply was cut short")

        text = next((block.text for block in message.content if block.type == "text"), "")

        return LLMResponse(text, message.usage.input_tokens, message.usage.output_tokens)

    def problem(self) -> str | None:
        """Why Claude cannot answer right now, or None. Looks the model up:
        nothing is generated and nothing is charged. It does not show
        whether the account has credit."""

        anthropic = self._anthropic

        try:
            self._client.models.retrieve(self._settings.model)
        except anthropic.RateLimitError:
            return "the model provider is limiting requests for now"
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
            return "the model provider refused the credentials"
        except anthropic.NotFoundError:
            return "the model provider does not have this model"
        except anthropic.APIStatusError:
            return "the model provider answered with an error"
        except anthropic.APITimeoutError:
            return "the model provider did not answer in time"
        except anthropic.APIConnectionError:
            return "the model provider cannot be reached"

        return None


def _closed(schema):
    """The schema with `additionalProperties: false` on every object that
    does not say. Anthropic refuses a schema that leaves it open, and so does
    an OpenAI-style provider asked to follow one strictly; the
    schemas used here list all their properties, so nothing is lost. The
    schema passed in is not changed: its text is part of a recorded hash."""

    if isinstance(schema, list):
        return [_closed(item) for item in schema]

    if not isinstance(schema, dict):
        return schema

    closed = {key: _closed(value) for key, value in schema.items()}

    if closed.get("type") == "object":
        closed.setdefault("additionalProperties", False)

    return closed


def _retry_after(error) -> float | None:
    try:
        return float(error.response.headers.get("retry-after", ""))
    except (AttributeError, TypeError, ValueError):
        return None


def _hosted_client(settings: ProviderSettings, config: GenerationConfig):
    if settings.provider == ANTHROPIC:
        return AnthropicClient(settings, timeout=config.request_timeout_s)

    return OpenAICompatibleClient(settings, timeout=config.request_timeout_s)


def client_from_settings(settings: ProviderSettings, config: GenerationConfig):
    """The client for a hosted provider, or None for Ollama, whose client
    the answer path builds itself."""

    if not settings.hosted:
        return None

    return _hosted_client(settings, config)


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

    anthropic = settings.provider == ANTHROPIC

    return {
        "kind": "anthropic" if anthropic else "openai-compatible",
        "name": settings.model,
        "provider": ANTHROPIC_HOST if anthropic else urlsplit(settings.base_url).hostname,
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
            client = _hosted_client(settings, config)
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
