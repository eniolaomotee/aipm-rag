"""Claude as the model provider, through Anthropic's SDK.

Anthropic is never called here: the SDK's client is replaced by a stand-in
that records the request and replies, or raises the SDK's own errors.
"""

import logging
import secrets
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from aipm_generation import GenerationConfig, GenerationUnavailable
from aipm_generation.schema import MODEL_OUTPUT_SCHEMA
from aipm_rag import model_provider
from aipm_rag.model_provider import (
    ANTHROPIC,
    AnthropicClient,
    ModelProviderConfigurationError,
    ProviderSettings,
    ProviderThrottled,
    describe_hosted_model,
    named_for,
)

MODEL = "claude-haiku-5-5"
REPLY = '{"evidence_level": "sufficient", "answer": "A charter names the sponsor [1].", "citations": ["1"], "abstention_reason": ""}'
MESSAGES = [
    {"role": "system", "content": "Answer from the context only."},
    {"role": "user", "content": "What does a charter contain?"},
]


def error(kind, status: int, headers: dict | None = None):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request, headers=headers or {})

    return kind("account acct-123 at host.internal is over its limit", response=response, body=None)


class Stream:
    def __init__(self, sdk):
        self._sdk = sdk

    def __enter__(self):
        if self._sdk.fails is not None:
            raise self._sdk.fails

        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        yield from self._sdk.pieces

    def get_final_message(self):
        return SimpleNamespace(
            stop_reason=self._sdk.stop_reason,
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text="".join(self._sdk.pieces)),
            ],
            usage=SimpleNamespace(input_tokens=812, output_tokens=64),
        )


class Sdk:
    """What `anthropic.Anthropic()` is to the client: `messages.stream` and `models.retrieve`."""

    def __init__(self):
        self.requests: list[dict] = []
        self.looked_up: list[str] = []
        self.pieces = [REPLY[:40], REPLY[40:]]
        self.stop_reason = "end_turn"
        self.fails: Exception | None = None
        self.messages = SimpleNamespace(stream=self._stream)
        self.models = SimpleNamespace(retrieve=self._retrieve)

    def _stream(self, **request):
        self.requests.append(request)

        return Stream(self)

    def _retrieve(self, model):
        self.looked_up.append(model)

        if self.fails is not None:
            raise self.fails


@pytest.fixture
def sdk():
    return Sdk()


@pytest.fixture
def key():
    return "test-" + secrets.token_urlsafe(18)


def client_for(sdk, key, **settings) -> AnthropicClient:
    return AnthropicClient(
        ProviderSettings(provider=ANTHROPIC, api_key=key, model=MODEL, **settings), client=sdk
    )


def configure(monkeypatch, key, **values):
    settings = {
        "AIPM_MODEL_PROVIDER": "anthropic",
        "AIPM_MODEL_NAME": MODEL,
        "AIPM_MODEL_API_KEY": key,
        "AIPM_MODEL_ALLOW_EXTERNAL": "yes",
        **values,
    }

    for name, value in settings.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


# --- settings ------------------------------------------------------------------------------


def test_claude_needs_a_model_name_and_a_key_and_no_address(monkeypatch, key):
    configure(monkeypatch, key)
    settings = ProviderSettings.from_env()

    assert (settings.provider, settings.model, settings.effort) == (ANTHROPIC, MODEL, "medium")
    assert settings.hosted and settings.external

    for missing in ("AIPM_MODEL_NAME", "AIPM_MODEL_API_KEY"):
        configure(monkeypatch, key, **{missing: None})

        with pytest.raises(ModelProviderConfigurationError, match=missing):
            ProviderSettings.from_env()


def test_sending_questions_to_anthropic_has_to_be_said_in_so_many_words(monkeypatch, key):
    configure(monkeypatch, key, AIPM_MODEL_ALLOW_EXTERNAL=None)

    with pytest.raises(ModelProviderConfigurationError, match="AIPM_MODEL_ALLOW_EXTERNAL"):
        ProviderSettings.from_env()


def test_the_effort_is_medium_unless_another_level_is_chosen(monkeypatch, key):
    configure(monkeypatch, key, AIPM_MODEL_EFFORT="LOW")
    assert ProviderSettings.from_env().effort == "low"

    configure(monkeypatch, key, AIPM_MODEL_EFFORT="a lot")

    with pytest.raises(ModelProviderConfigurationError, match="AIPM_MODEL_EFFORT"):
        ProviderSettings.from_env()


def test_the_key_is_not_in_the_settings_repr(monkeypatch, key):
    configure(monkeypatch, key)

    assert key not in repr(ProviderSettings.from_env())


def test_claude_can_be_the_fallback(monkeypatch, key):
    monkeypatch.setenv("AIPM_MODEL_ALLOW_EXTERNAL", "yes")
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_PROVIDER", "anthropic")
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_NAME", MODEL)
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_API_KEY", key)

    assert model_provider.fallback_from_env().provider == ANTHROPIC


def test_results_and_logs_name_the_claude_model(key):
    settings = ProviderSettings(provider=ANTHROPIC, api_key=key, model=MODEL)

    assert named_for(settings, GenerationConfig()).model == MODEL
    described = describe_hosted_model(settings)
    assert (described["kind"], described["name"], described["provider"]) == (
        "anthropic", MODEL, "api.anthropic.com",
    )


# --- the request ---------------------------------------------------------------------------


def test_the_request_carries_the_system_text_the_question_and_the_answer_schema(sdk, key):
    reply = client_for(sdk, key, effort="low").complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig())

    (request,) = sdk.requests
    assert request["model"] == MODEL
    assert request["system"] == "Answer from the context only."
    assert request["messages"] == [MESSAGES[1]]
    assert request["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": MODEL_OUTPUT_SCHEMA},
    }
    assert (reply.text, reply.prompt_tokens, reply.output_tokens) == (REPLY, 812, 64)


def test_a_schema_that_leaves_objects_open_is_closed_for_claude_and_not_changed(sdk, key):
    # The step that rewrites a follow-up question sends this schema. Anthropic
    # answers 400 unless every object sets additionalProperties to false.
    from aipm_rag.followup import REWRITE_SCHEMA

    before = repr(REWRITE_SCHEMA)
    assert "additionalProperties" not in REWRITE_SCHEMA

    nested = {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "object", "properties": {}}}}}

    for schema in (REWRITE_SCHEMA, nested):
        client_for(sdk, key).complete_json(MESSAGES, schema, GenerationConfig())

    sent, sent_nested = (request["output_config"]["format"]["schema"] for request in sdk.requests)
    assert sent == {**REWRITE_SCHEMA, "additionalProperties": False}
    assert sent_nested["additionalProperties"] is False
    assert sent_nested["properties"]["rows"]["items"]["additionalProperties"] is False
    assert repr(REWRITE_SCHEMA) == before


def test_no_sampling_setting_is_sent_because_claude_refuses_them(sdk, key):
    client_for(sdk, key).complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig(seed=7))

    assert not {"temperature", "top_p", "top_k", "seed", "thinking"} & set(sdk.requests[0])


def test_the_reply_has_room_for_reasoning_beyond_the_answers_own_limit(sdk, key):
    config = GenerationConfig()
    client_for(sdk, key).complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, config)

    assert sdk.requests[0]["max_tokens"] > config.max_output_tokens


def test_it_says_once_when_the_reply_starts(sdk, key):
    started = []
    client_for(sdk, key).complete_json(
        MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig(), on_first_token=lambda: started.append(1)
    )

    assert started == [1]


# --- failures ------------------------------------------------------------------------------


def test_a_throttled_request_says_so_and_how_long_to_wait(sdk, key):
    sdk.fails = error(anthropic.RateLimitError, 429, {"retry-after": "12"})

    with pytest.raises(ProviderThrottled) as raised:
        client_for(sdk, key).complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig())

    assert raised.value.retry_after_s == 12


@pytest.mark.parametrize(
    ("kind", "status", "says"),
    [
        (anthropic.AuthenticationError, 401, "refused the credentials"),
        (anthropic.PermissionDeniedError, 403, "refused the credentials"),
        (anthropic.NotFoundError, 404, "does not have this model"),
        (anthropic.BadRequestError, 400, "answered with an error (400)"),
        (anthropic.InternalServerError, 529, "answered with an error (529)"),
    ],
)
def test_a_refusal_never_repeats_anthropics_message_or_the_key(sdk, key, kind, status, says, caplog):
    sdk.fails = error(kind, status)

    with caplog.at_level(logging.DEBUG), pytest.raises(GenerationUnavailable) as raised:
        client_for(sdk, key).complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig())

    assert says in str(raised.value)

    for text in (str(raised.value), caplog.text):
        assert key not in text and "acct-123" not in text and "host.internal" not in text


def test_no_connection_and_no_answer_in_time_are_told_apart(sdk, key):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    client = client_for(sdk, key)

    sdk.fails = anthropic.APITimeoutError(request=request)
    with pytest.raises(GenerationUnavailable, match="did not answer in time"):
        client.complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig())

    sdk.fails = anthropic.APIConnectionError(request=request)
    with pytest.raises(GenerationUnavailable, match="cannot be reached"):
        client.complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig())


@pytest.mark.parametrize(("stop_reason", "says"), [("refusal", "declined"), ("max_tokens", "cut short")])
def test_a_declined_or_cut_off_reply_is_not_passed_on_as_an_answer(sdk, key, stop_reason, says):
    sdk.stop_reason = stop_reason

    with pytest.raises(GenerationUnavailable, match=says):
        client_for(sdk, key).complete_json(MESSAGES, MODEL_OUTPUT_SCHEMA, GenerationConfig())


# --- readiness -----------------------------------------------------------------------------


def test_the_readiness_check_looks_the_model_up_and_generates_nothing(sdk, key):
    client = client_for(sdk, key)

    assert client.problem() is None
    assert sdk.looked_up == [MODEL] and sdk.requests == []

    sdk.fails = error(anthropic.NotFoundError, 404)
    assert client.problem() == "the model provider does not have this model"

    sdk.fails = error(anthropic.AuthenticationError, 401)
    assert client.problem() == "the model provider refused the credentials"
