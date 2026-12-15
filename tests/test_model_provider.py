"""The model provider as a setting, and the OpenAI-compatible client.

A provider is played here by a small server on this machine that speaks the
same HTTP API, so the client's real requests are what is tested. No test
calls a hosted provider.
"""

import json
import logging
import secrets
import threading
import time

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

from aipm_generation import GenerationConfig, GenerationUnavailable
from aipm_rag import api
from aipm_rag.api import create_app
from aipm_rag.assistant import AssistantConfigurationError
from aipm_rag.model_provider import (
    FallbackClient,
    ModelProviderConfigurationError,
    OpenAICompatibleClient,
    ProviderSettings,
    ProviderThrottled,
    client_from_settings,
    named_for,
)
from generation_fakes import model_reply
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    chunk_of,
    corpus,
    pipeline,
    read_only,
)
from test_progress import ask_events, parse, stages

MODEL = "provider-model-1"
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}
MESSAGES = [{"role": "system", "content": "Answer from the passages."}, {"role": "user", "content": "Q"}]


class Provider:
    """A stand-in provider: an OpenAI-compatible server on this machine."""

    def __init__(self):
        # Made up for each run; it must never appear in a log or an error.
        self.key = "key-" + secrets.token_hex(12)
        self.reply = json.dumps(model_reply("sufficient", "An answer.", ["1"]))
        self.status = 200
        self.headers: dict = {}
        self.models = [MODEL]
        self.models_status = 200
        self.requests: list[dict] = []
        self.authorizations: list[str | None] = []
        self.usage = {"prompt_tokens": 321, "completion_tokens": 45}
        self.app = FastAPI()

        @self.app.get("/v1/models")
        def models(request: Request):
            self.authorizations.append(request.headers.get("authorization"))

            if self.models_status != 200:
                return JSONResponse({"error": {"message": f"account acct-secret for {self.key}"}},
                                    status_code=self.models_status)

            return {"data": [{"id": name} for name in self.models]}

        @self.app.post("/v1/chat/completions")
        async def chat(request: Request):
            body = await request.json()
            self.requests.append(body)
            self.authorizations.append(request.headers.get("authorization"))

            if self.status != 200:
                return JSONResponse(
                    {"error": {"message": f"limit reached for account acct-secret, key {self.key}"}},
                    status_code=self.status, headers=self.headers,
                )

            if body.get("stream"):
                half = len(self.reply) // 2

                def pieces():
                    yield 'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
                    for text in (self.reply[:half], self.reply[half:]):
                        yield "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n"
                    yield "data: " + json.dumps({"choices": [], "usage": self.usage}) + "\n\n"
                    yield "data: [DONE]\n\n"

                return StreamingResponse(pieces(), media_type="text/event-stream")

            return {"choices": [{"message": {"role": "assistant", "content": self.reply}}], "usage": self.usage}


def running_provider():
    uvicorn = pytest.importorskip("uvicorn")
    played = Provider()
    server = uvicorn.Server(uvicorn.Config(played.app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30

    while not (server.started and server.servers) and time.monotonic() < deadline:
        time.sleep(0.02)

    played.url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/v1"

    yield played

    server.should_exit = True
    thread.join(timeout=30)


@pytest.fixture
def provider():
    yield from running_provider()


@pytest.fixture
def second_provider():
    yield from running_provider()


def client_for(provider, **settings) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        ProviderSettings(provider="openai", base_url=provider.url, api_key=provider.key, model=MODEL, **settings),
        timeout=10,
    )


def configure(monkeypatch, provider=None, **values):
    defaults = {
        "AIPM_MODEL_PROVIDER": "openai",
        "AIPM_MODEL_BASE_URL": provider.url if provider else "https://models.provider.example/v1",
        "AIPM_MODEL_API_KEY": provider.key if provider else "key-" + secrets.token_hex(8),
        "AIPM_MODEL_NAME": MODEL,
    }
    defaults.update(values)

    for name, value in defaults.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


# --- Settings ------------------------------------------------------------------------


def test_the_provider_is_ollama_unless_another_is_chosen(monkeypatch):
    assert ProviderSettings.from_env() == ProviderSettings()
    assert not ProviderSettings().hosted and not ProviderSettings().external

    # The other settings are ignored while the provider is Ollama.
    configure(monkeypatch, AIPM_MODEL_PROVIDER="ollama")
    assert not ProviderSettings.from_env().hosted
    assert client_from_settings(ProviderSettings(), GenerationConfig()) is None
    assert named_for(ProviderSettings(), CONFIG) is CONFIG


@pytest.mark.parametrize("value", ["openai-compatible", "groq", "gemini", "none", "olama"])
def test_a_provider_that_is_not_known_is_refused(monkeypatch, value):
    configure(monkeypatch, AIPM_MODEL_PROVIDER=value)

    with pytest.raises(ModelProviderConfigurationError, match="must be 'ollama', 'openai' or 'anthropic'"):
        ProviderSettings.from_env()


def test_a_hosted_provider_needs_an_address_and_a_model(monkeypatch):
    configure(monkeypatch, AIPM_MODEL_BASE_URL=None, AIPM_MODEL_NAME=None)

    with pytest.raises(ModelProviderConfigurationError) as raised:
        ProviderSettings.from_env()

    assert "AIPM_MODEL_BASE_URL and AIPM_MODEL_NAME are not set" in str(raised.value)


@pytest.mark.parametrize(
    "address",
    ["http://models.provider.example/v1", "models.provider.example/v1", "ftp://models.provider.example",
     "https://user:pw@models.provider.example/v1", "https://models.provider.example/v1?key=x", "https://"],
)
def test_the_address_must_be_https_with_nothing_extra(monkeypatch, address):
    configure(monkeypatch, AIPM_MODEL_BASE_URL=address, AIPM_MODEL_ALLOW_EXTERNAL="yes")

    with pytest.raises(ModelProviderConfigurationError) as raised:
        ProviderSettings.from_env()

    assert "AIPM_MODEL_BASE_URL must be an https address" in str(raised.value)
    assert address not in str(raised.value)


def test_a_provider_elsewhere_needs_a_key(monkeypatch):
    configure(monkeypatch, AIPM_MODEL_API_KEY=None, AIPM_MODEL_ALLOW_EXTERNAL="yes")

    with pytest.raises(ModelProviderConfigurationError, match="AIPM_MODEL_API_KEY is not set"):
        ProviderSettings.from_env()


def test_sending_questions_off_this_machine_has_to_be_said_in_so_many_words(monkeypatch):
    configure(monkeypatch)

    with pytest.raises(ModelProviderConfigurationError) as raised:
        ProviderSettings.from_env()

    assert "AIPM_MODEL_ALLOW_EXTERNAL=yes" in str(raised.value)
    assert "every question and the passages" in str(raised.value)

    for no in ("no", "0", "false", "maybe"):
        configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL=no)
        with pytest.raises(ModelProviderConfigurationError):
            ProviderSettings.from_env()

    configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL="yes")
    settings = ProviderSettings.from_env()
    assert settings.hosted and settings.external and settings.model == MODEL


def test_a_provider_on_this_machine_needs_neither_a_key_nor_that_decision(monkeypatch):
    configure(monkeypatch, AIPM_MODEL_BASE_URL="http://localhost:8001/v1/", AIPM_MODEL_API_KEY=None)

    settings = ProviderSettings.from_env()

    assert settings.hosted and not settings.external
    assert settings.base_url == "http://localhost:8001/v1"


def test_the_json_mode_is_schema_unless_object_is_chosen(monkeypatch):
    configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL="yes")
    assert ProviderSettings.from_env().json_mode == "schema"

    configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL="yes", AIPM_MODEL_JSON_MODE="Object")
    assert ProviderSettings.from_env().json_mode == "object"

    configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL="yes", AIPM_MODEL_JSON_MODE="text")
    with pytest.raises(ModelProviderConfigurationError, match="AIPM_MODEL_JSON_MODE"):
        ProviderSettings.from_env()


def test_the_key_is_not_in_the_settings_repr(monkeypatch):
    configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL="yes")
    settings = ProviderSettings.from_env()

    assert settings.api_key and settings.api_key not in repr(settings) and settings.api_key not in str(settings)
    assert "provider.example" not in repr(settings)


def test_another_set_of_settings_can_be_read_with_a_prefix(monkeypatch):
    """What a second provider will be configured with."""

    monkeypatch.setenv("AIPM_MODEL_FALLBACK_PROVIDER", "openai")
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_BASE_URL", "http://127.0.0.1:9000/v1")
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_NAME", "second")

    settings = ProviderSettings.from_env(prefix="AIPM_MODEL_FALLBACK_")

    assert settings.hosted and settings.model == "second"
    monkeypatch.delenv("AIPM_MODEL_FALLBACK_NAME")
    with pytest.raises(ModelProviderConfigurationError, match="AIPM_MODEL_FALLBACK_NAME is not set"):
        ProviderSettings.from_env(prefix="AIPM_MODEL_FALLBACK_")


# --- The client ------------------------------------------------------------------------


def test_the_request_carries_the_messages_the_schema_and_the_settings_this_api_has(provider):
    config = GenerationConfig(temperature=0.1, top_p=0.9, seed=7, max_output_tokens=700, model="gemma4:e2b-it-qat")

    reply = client_for(provider).complete_json(MESSAGES, SCHEMA, config)

    (sent,) = provider.requests
    assert sent == {
        "model": MODEL,                      # the provider's model, not the Ollama tag
        "messages": MESSAGES,
        "temperature": 0.1,
        "top_p": 0.9,
        "max_tokens": 700,
        "seed": 7,
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "answer", "strict": True,
                                            "schema": {**SCHEMA, "additionalProperties": False}}},
    }
    assert provider.authorizations == [f"Bearer {provider.key}"]
    assert reply.text == provider.reply
    assert (reply.prompt_tokens, reply.output_tokens) == (321, 45)


def test_without_a_seed_none_is_sent_and_object_mode_sends_no_schema(provider):
    client_for(provider, json_mode="object").complete_json(MESSAGES, SCHEMA, GenerationConfig(seed=None))

    (sent,) = provider.requests
    assert "seed" not in sent and sent["response_format"] == {"type": "json_object"}


def test_a_streamed_call_says_when_the_reply_starts_and_returns_the_same_reply(provider):
    started = []

    plain = client_for(provider).complete_json(MESSAGES, SCHEMA, GenerationConfig())
    streamed = client_for(provider).complete_json(
        MESSAGES, SCHEMA, GenerationConfig(), on_first_token=lambda: started.append(1)
    )

    assert started == [1]
    assert streamed.text == plain.text == provider.reply
    assert (streamed.prompt_tokens, streamed.output_tokens) == (321, 45)
    assert provider.requests[1]["stream"] is True and "stream" not in provider.requests[0]


@pytest.mark.parametrize("streamed", [False, True])
def test_a_throttled_request_says_so_and_how_long_to_wait(provider, streamed):
    provider.status, provider.headers = 429, {"Retry-After": "12"}
    listener = (lambda: None) if streamed else None

    with pytest.raises(ProviderThrottled) as raised:
        client_for(provider).complete_json(MESSAGES, SCHEMA, GenerationConfig(), on_first_token=listener)

    assert raised.value.retry_after_s == 12
    assert isinstance(raised.value, GenerationUnavailable)


@pytest.mark.parametrize(
    ("status", "says"),
    [(401, "refused the credentials"), (403, "refused the credentials"), (404, "does not have this model"),
     (500, "answered with an error (500)"), (503, "answered with an error (503)"), (429, "limiting requests")],
)
def test_a_refusal_never_repeats_the_providers_message_the_key_or_the_address(provider, status, says):
    provider.status = status

    with pytest.raises(GenerationUnavailable) as raised:
        client_for(provider).complete_json(MESSAGES, SCHEMA, GenerationConfig())

    message = str(raised.value)
    assert says in message
    for secret in (provider.key, "acct-secret", "127.0.0.1", provider.url):
        assert secret not in message


def test_a_provider_that_is_not_there_is_unavailable_without_its_address():
    gone = OpenAICompatibleClient(
        ProviderSettings(provider="openai", base_url="http://127.0.0.1:9/v1", api_key="k", model=MODEL), timeout=5
    )

    with pytest.raises(GenerationUnavailable) as raised:
        gone.complete_json(MESSAGES, SCHEMA, GenerationConfig())

    assert "cannot be reached" in str(raised.value) and "127.0.0.1" not in str(raised.value)
    assert gone.problem() == "the model provider cannot be reached"


def test_a_reply_that_is_not_in_the_expected_shape_is_unavailable(provider):
    provider.reply = None  # `content` is null: read as an empty reply, which the answer path rejects itself
    assert client_for(provider).complete_json(MESSAGES, SCHEMA, GenerationConfig()).text == ""

    import httpx

    client = OpenAICompatibleClient(
        ProviderSettings(provider="openai", base_url="http://provider.test/v1", model=MODEL),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"unexpected": True})),
    )

    with pytest.raises(GenerationUnavailable, match="reply could not be read"):
        client.complete_json(MESSAGES, SCHEMA, GenerationConfig())


def test_the_readiness_check_lists_models_and_generates_nothing(provider):
    client = client_for(provider)

    assert client.problem() is None
    assert provider.requests == [] and provider.authorizations == [f"Bearer {provider.key}"]

    provider.models = ["another-model"]
    assert client.problem() == "the model provider does not have this model"

    provider.models = []          # a provider that lists nothing is not held against the model
    assert client.problem() is None

    for status, reason in ((401, "refused the credentials"), (429, "limiting requests"), (500, "answered with an error")):
        provider.models_status = status
        assert reason in client.problem()
        assert provider.key not in client.problem() and "acct-secret" not in client.problem()


def test_a_schema_left_open_is_sent_closed_and_is_not_changed(provider):
    """A provider following a schema strictly refuses one whose objects do
    not say `additionalProperties: false`; the follow-up rewrite's does not."""

    from aipm_rag.followup import REWRITE_SCHEMA

    before = json.dumps(REWRITE_SCHEMA, sort_keys=True)
    client_for(provider).complete_json(MESSAGES, REWRITE_SCHEMA, GenerationConfig())

    (sent,) = provider.requests
    schema = sent["response_format"]["json_schema"]["schema"]

    assert schema["additionalProperties"] is False
    assert {key: value for key, value in schema.items() if key != "additionalProperties"} == REWRITE_SCHEMA
    assert json.dumps(REWRITE_SCHEMA, sort_keys=True) == before  # its text is part of a recorded hash


def test_a_deployment_name_is_not_held_against_a_list_of_base_models():
    """Azure OpenAI lists base models, never the deployment name the account chose."""

    import httpx

    def listing(request):
        assert request.url.path.endswith("/models") and request.method == "GET"
        return httpx.Response(listing.status, json={"data": [{"id": "base-model-a"}, {"id": "base-model-b"}]})

    listing.status = 200

    def client(base_url):
        return OpenAICompatibleClient(
            ProviderSettings(provider="openai", base_url=base_url, model="our-deployment", api_key=secrets.token_hex(8)),
            transport=httpx.MockTransport(listing),
        )

    for host in ("example-resource.openai.azure.com", "example-resource.services.ai.azure.com"):
        assert client(f"https://{host}/openai/v1").problem() is None

    assert client("https://provider.test/v1").problem() == "the model provider does not have this model"
    assert client("https://azure.com.provider.test/v1").problem() == "the model provider does not have this model"

    listing.status = 401  # the credentials are still checked on Azure
    assert "refused the credentials" in client("https://example-resource.openai.azure.com/openai/v1").problem()


# --- Through the API -------------------------------------------------------------------------


@pytest.fixture
def served(pipeline, provider, monkeypatch):  # noqa: F811
    """The API as `scripts.serve` builds it, with the provider from the environment."""

    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    provider.reply = json.dumps(model_reply("sufficient", "It authorizes the project.", [str(charter.chunk_id)]))
    configure(monkeypatch, provider)

    return TestClient(create_app(pipeline=pipeline, config=CONFIG))


def test_a_question_is_answered_by_the_configured_provider_with_checked_citations(served, provider):
    response = served.post("/ask", json={"question": CHARTER_QUESTION})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "It authorizes the project." and body["insufficient_context"] is False
    assert len(body["sources"]) == 1
    (sent,) = provider.requests
    assert sent["model"] == MODEL
    # The same prompt as for any model: the passages are in it.
    assert "charter" in json.dumps(sent["messages"]).lower()


def test_a_citation_the_documents_do_not_support_is_still_refused(served, provider):
    """The citation check runs here, whoever generated the answer."""

    provider.reply = json.dumps(model_reply("sufficient", "Made up.", ["999999"]))

    response = served.post("/ask", json={"question": CHARTER_QUESTION})

    # As with any model: the invented citation is dropped, the model is asked
    # again, and no answer is returned.
    assert response.status_code == 502 and response.json()["error"]["code"] == "invalid_model_output"
    assert "Made up." not in response.text
    assert len(provider.requests) >= 2


def test_progress_events_include_writing_with_a_hosted_provider(served):
    events = parse(ask_events(served))

    assert [stage for stage, _ in stages(events)] == ["searching", "reading", "writing", "checking_citations"]
    assert events[-1][0] == "answer" and events[-1][1]["answer"] == "It authorizes the project."


def test_ready_checks_the_provider_and_names_its_model(served, provider):
    ready = served.get("/ready")

    assert ready.status_code == 200
    assert ready.json()["checks"]["model"] == {"ok": True}
    assert MODEL in json.dumps(ready.json())
    assert provider.requests == []

    provider.models_status = 401
    refused = served.get("/ready")
    assert refused.status_code == 503
    assert refused.json()["checks"]["model"] == {"ok": False, "reason": "the model provider refused the credentials"}


@pytest.mark.parametrize("status", [429, 500, 401])
def test_a_provider_failure_is_model_unavailable_and_leaks_nothing(served, provider, status, caplog):
    provider.status = status

    with caplog.at_level(logging.DEBUG):
        response = served.post("/ask", json={"question": CHARTER_QUESTION})
        on_events = parse(ask_events(served))

    assert response.status_code == 503 and response.json()["error"]["code"] == "model_unavailable"
    assert on_events[-1][0] == "error" and on_events[-1][1]["error"]["code"] == "model_unavailable"

    for secret in (provider.key, "acct-secret"):
        assert secret not in response.text and secret not in caplog.text
    assert provider.url not in response.text and "127.0.0.1" not in response.text


def test_the_key_is_never_logged(served, provider, caplog):
    with caplog.at_level(logging.DEBUG):
        served.post("/ask", json={"question": CHARTER_QUESTION})
        served.get("/ready")

    assert provider.key not in caplog.text


def test_the_app_does_not_start_with_a_provider_that_is_half_configured(pipeline, monkeypatch):  # noqa: F811
    configure(monkeypatch, AIPM_MODEL_NAME=None, AIPM_MODEL_ALLOW_EXTERNAL="yes")

    with pytest.raises(AssistantConfigurationError, match="AIPM_MODEL_NAME is not set"):
        create_app(pipeline=pipeline, config=CONFIG)


def test_the_app_does_not_send_questions_elsewhere_without_the_decision(pipeline, monkeypatch, caplog):  # noqa: F811
    configure(monkeypatch)

    with pytest.raises(AssistantConfigurationError, match="AIPM_MODEL_ALLOW_EXTERNAL"):
        create_app(pipeline=pipeline, config=CONFIG)

    configure(monkeypatch, AIPM_MODEL_ALLOW_EXTERNAL="yes")
    with caplog.at_level(logging.WARNING, logger="aipm_rag.api"):
        create_app(pipeline=pipeline, config=CONFIG)

    assert "not on this machine" in caplog.text and "provider.example" not in caplog.text


def test_a_client_passed_in_wins_over_the_environment(pipeline, monkeypatch):  # noqa: F811
    """Tests and scripts that bring their own model are not redirected."""

    from test_assistant import cite

    configure(monkeypatch, AIPM_MODEL_NAME=None)      # would not even start
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    http = TestClient(create_app(pipeline=pipeline, client=cite(charter.chunk_id), config=CONFIG))

    assert http.post("/ask", json={"question": CHARTER_QUESTION}).status_code == 200


def test_with_ollama_nothing_about_the_app_changes(pipeline, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(api, "ollama_model_problem", lambda config: seen.append(config.model))

    http = TestClient(create_app(pipeline=pipeline, config=CONFIG))
    http.get("/ready")

    assert seen == [CONFIG.model]


# --- A second provider to fall back on ---------------------------------------------------------


class Scripted:
    """A client that answers, or fails the way a provider does."""

    reports_first_token = True

    def __init__(self, name, error=None):
        self.name, self.error, self.calls = name, error, 0

    def complete_json(self, messages, schema, config, on_first_token=None):
        self.calls += 1

        if on_first_token is not None:
            on_first_token()

        if self.error is not None:
            raise self.error

        return f"reply from {self.name}"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_the_first_provider_answers_when_it_can():
    first, second = Scripted("first"), Scripted("second")

    assert FallbackClient(first, second).complete_json([], {}, CONFIG) == "reply from first"
    assert (first.calls, second.calls) == (1, 0)


@pytest.mark.parametrize(
    "error", [ProviderThrottled("limited"), GenerationUnavailable("down"), GenerationUnavailable("timeout")]
)
def test_when_the_first_cannot_answer_the_second_does(error, caplog):
    first, second = Scripted("first", error), Scripted("second")

    with caplog.at_level(logging.INFO, logger="aipm_rag.model_provider"):
        reply = FallbackClient(first, second).complete_json([], {}, CONFIG)

    assert reply == "reply from second"
    assert f"the first provider could not answer ({type(error).__name__})" in caplog.text
    assert "answered by the fallback provider" in caplog.text
    assert "limited" not in caplog.text and "down" not in caplog.text


def test_a_failed_provider_is_left_alone_for_the_cooldown_then_tried_again():
    clock = Clock()
    first, second = Scripted("first", GenerationUnavailable("down")), Scripted("second")
    client = FallbackClient(first, second, cooldown_s=60, clock=clock)

    client.complete_json([], {}, CONFIG)
    for _ in range(5):
        clock.now += 10
        assert client.complete_json([], {}, CONFIG) == "reply from second"

    # Five more questions did not each wait for the provider that is down.
    assert first.calls == 1 and second.calls == 6 and client.resting()

    clock.now += 11
    first.error = None
    assert client.complete_json([], {}, CONFIG) == "reply from first"
    assert not client.resting()


def test_a_throttled_provider_rests_for_as_long_as_it_asked():
    clock = Clock()
    first, second = Scripted("first", ProviderThrottled("limited", retry_after_s=300)), Scripted("second")
    client = FallbackClient(first, second, cooldown_s=60, clock=clock)

    client.complete_json([], {}, CONFIG)
    clock.now += 299
    assert client.resting()
    clock.now += 2
    assert not client.resting()


def test_a_wait_the_provider_asks_for_is_capped():
    clock = Clock()
    first = Scripted("first", ProviderThrottled("limited", retry_after_s=10 ** 9))
    client = FallbackClient(first, Scripted("second"), clock=clock)

    client.complete_json([], {}, CONFIG)
    clock.now += 3601

    assert not client.resting()


def test_when_both_fail_the_question_is_unavailable():
    first, second = Scripted("first", GenerationUnavailable("a")), Scripted("second", GenerationUnavailable("b"))

    with pytest.raises(GenerationUnavailable):
        FallbackClient(first, second).complete_json([], {}, CONFIG)

    assert (first.calls, second.calls) == (1, 1)


def test_while_the_first_rests_a_failing_fallback_sends_the_question_back_to_the_first():
    clock = Clock()
    first, second = Scripted("first", GenerationUnavailable("down")), Scripted("second")
    client = FallbackClient(first, second, cooldown_s=60, clock=clock)
    client.complete_json([], {}, CONFIG)

    first.error, second.error = None, GenerationUnavailable("now this one is down")

    assert client.complete_json([], {}, CONFIG) == "reply from first"


def test_a_reply_that_is_merely_wrong_is_not_a_reason_to_fall_back():
    """Invalid output is the answer path's to retry and reject."""

    class Wrong(Scripted):
        def complete_json(self, messages, schema, config, on_first_token=None):
            self.calls += 1
            raise ValueError("not JSON")

    first, second = Wrong("first"), Scripted("second")

    with pytest.raises(ValueError):
        FallbackClient(first, second).complete_json([], {}, CONFIG)

    assert second.calls == 0


def test_the_listener_hears_the_reply_start_once_even_when_both_providers_started():
    heard = []
    first, second = Scripted("first", GenerationUnavailable("died mid-reply")), Scripted("second")

    FallbackClient(first, second).complete_json([], {}, CONFIG, on_first_token=lambda: heard.append(1))

    assert heard == [1]


def test_a_client_that_cannot_report_the_start_is_called_plainly():
    class Plain:
        def complete_json(self, messages, schema, config):
            return "plain"

    assert FallbackClient(Plain(), Plain()).complete_json([], {}, CONFIG, on_first_token=lambda: None) == "plain"


# Through the API, with two stand-in providers.


def fall_back_to(monkeypatch, second, **values):
    defaults = {
        "AIPM_MODEL_FALLBACK_PROVIDER": "openai",
        "AIPM_MODEL_FALLBACK_BASE_URL": second.url,
        "AIPM_MODEL_FALLBACK_API_KEY": second.key,
        "AIPM_MODEL_FALLBACK_NAME": "second-model",
    }
    defaults.update(values)

    for name, value in defaults.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, str(value))


@pytest.fixture
def with_fallback(pipeline, provider, second_provider, monkeypatch):  # noqa: F811
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    provider.reply = json.dumps(model_reply("sufficient", "From the first.", [str(charter.chunk_id)]))
    second_provider.reply = json.dumps(model_reply("sufficient", "From the second.", [str(charter.chunk_id)]))
    second_provider.models = ["second-model"]
    configure(monkeypatch, provider)
    fall_back_to(monkeypatch, second_provider)

    return TestClient(create_app(pipeline=pipeline, config=CONFIG))


def test_a_throttled_provider_does_not_become_an_error_for_the_student(with_fallback, provider, second_provider, caplog):
    assert with_fallback.post("/ask", json={"question": CHARTER_QUESTION}).json()["answer"] == "From the first."

    provider.status, provider.headers = 429, {"Retry-After": "120"}

    with caplog.at_level(logging.INFO):
        response = with_fallback.post("/ask", json={"question": CHARTER_QUESTION})
        again = with_fallback.post("/ask", json={"question": CHARTER_QUESTION})

    assert response.status_code == again.status_code == 200
    assert response.json()["answer"] == again.json()["answer"] == "From the second."
    assert len(response.json()["sources"]) == 1
    assert second_provider.requests[0]["model"] == "second-model"
    # The second question did not go back to the provider that asked for two minutes.
    assert len(provider.requests) == 2 and len(second_provider.requests) == 2
    assert "the first provider could not answer (ProviderThrottled)" in caplog.text
    for secret in (provider.key, second_provider.key, "acct-secret"):
        assert secret not in caplog.text and secret not in response.text


def test_progress_events_survive_a_fallback(with_fallback, provider):
    provider.status = 503

    events = parse(ask_events(with_fallback))

    assert [stage for stage, _ in stages(events)] == ["searching", "reading", "writing", "checking_citations"]
    assert events[-1][1]["answer"] == "From the second."


def test_when_both_providers_fail_the_answer_is_model_unavailable(with_fallback, provider, second_provider):
    provider.status = second_provider.status = 500

    response = with_fallback.post("/ask", json={"question": CHARTER_QUESTION})

    assert response.status_code == 503 and response.json()["error"]["code"] == "model_unavailable"


def test_ready_is_ready_while_either_provider_can_answer(with_fallback, provider, second_provider, caplog):
    assert with_fallback.get("/ready").status_code == 200

    provider.models_status = 500
    with caplog.at_level(logging.WARNING):
        degraded = with_fallback.get("/ready")
    assert degraded.status_code == 200 and degraded.json()["checks"]["model"] == {"ok": True}
    assert "the first provider cannot answer" in caplog.text and "the fallback can" in caplog.text

    second_provider.models_status = 401
    down = with_fallback.get("/ready")
    assert down.status_code == 503
    assert down.json()["checks"]["model"] == {"ok": False, "reason": "the model provider answered with an error"}


def test_no_fallback_is_configured_unless_one_is_named(pipeline, provider, monkeypatch):  # noqa: F811
    configure(monkeypatch, provider)
    # The other fallback settings alone do nothing.
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_NAME", "second-model")
    provider.status = 429

    http = TestClient(create_app(pipeline=pipeline, config=CONFIG))

    assert http.post("/ask", json={"question": CHARTER_QUESTION}).status_code == 503


@pytest.mark.parametrize(
    ("values", "says"),
    [
        ({"AIPM_MODEL_FALLBACK_NAME": None}, "AIPM_MODEL_FALLBACK_NAME is not set"),
        ({"AIPM_MODEL_FALLBACK_PROVIDER": "backup"}, "AIPM_MODEL_FALLBACK_PROVIDER must be"),
        ({"AIPM_MODEL_FALLBACK_COOLDOWN_S": "0"}, "AIPM_MODEL_FALLBACK_COOLDOWN_S"),
        ({"AIPM_MODEL_FALLBACK_COOLDOWN_S": "soon"}, "AIPM_MODEL_FALLBACK_COOLDOWN_S"),
        ({"AIPM_MODEL_FALLBACK_BASE_URL": "https://models.other.example/v1"}, "AIPM_MODEL_ALLOW_EXTERNAL"),
    ],
)
def test_a_fallback_that_is_misconfigured_stops_the_app(pipeline, provider, second_provider, monkeypatch, values, says):  # noqa: F811
    configure(monkeypatch, provider)
    fall_back_to(monkeypatch, second_provider, **values)

    with pytest.raises(AssistantConfigurationError, match=says):
        create_app(pipeline=pipeline, config=CONFIG)


def test_ollama_can_be_first_with_a_hosted_fallback(pipeline, second_provider, monkeypatch):  # noqa: F811
    """The usual shape on a server that holds the model: Ollama answers,
    and a hosted provider stands in when it cannot."""

    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    second_provider.reply = json.dumps(model_reply("sufficient", "From the second.", [str(charter.chunk_id)]))
    second_provider.models = ["second-model"]
    fall_back_to(monkeypatch, second_provider)
    asked = []

    class DownOllama:
        reports_first_token = True

        def complete_json(self, messages, schema, config, on_first_token=None):
            asked.append(config.model)
            raise GenerationUnavailable("cannot reach Ollama at http://secret-host:11434")

    monkeypatch.setattr(api, "first_token_client", lambda config: DownOllama())
    monkeypatch.setattr(api, "ollama_model_problem", lambda config: "the model server cannot be reached")

    http = TestClient(create_app(pipeline=pipeline, config=CONFIG))
    response = http.post("/ask", json={"question": CHARTER_QUESTION})

    assert response.status_code == 200 and response.json()["answer"] == "From the second."
    assert asked == [CONFIG.model]
    assert http.get("/ready").status_code == 200
    assert http.get("/ready").json()["model"] == CONFIG.model


def test_an_ollama_fallback_answers_with_its_own_model(pipeline, provider, monkeypatch):  # noqa: F811
    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    configure(monkeypatch, provider)
    provider.status = 429
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_PROVIDER", "ollama")
    monkeypatch.setenv("AIPM_MODEL_FALLBACK_NAME", "gemma4:e2b-it-qat")
    used = []

    class LocalGemma:
        reports_first_token = True

        def complete_json(self, messages, schema, config, on_first_token=None):
            used.append(config.model)
            return json.dumps(model_reply("sufficient", "From Gemma.", [str(charter.chunk_id)]))

    monkeypatch.setattr(api, "first_token_client", lambda config: LocalGemma())

    http = TestClient(create_app(pipeline=pipeline, config=CONFIG))

    assert http.post("/ask", json={"question": CHARTER_QUESTION}).json()["answer"] == "From Gemma."
    assert used == ["gemma4:e2b-it-qat"]


def test_a_request_the_providers_content_filter_refuses_is_told_apart():
    """Azure answers 400 `content_filter`, for example for text it reads as
    an attempt to override the instructions. It is still unavailable to
    every caller that does not ask, and its message is not repeated."""

    import httpx

    from aipm_rag.model_provider import ContentRefused

    def client(status, body):
        return OpenAICompatibleClient(
            ProviderSettings(provider="openai", base_url="http://provider.test/v1", model=MODEL),
            transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)),
        )

    filtered = {"error": {"code": "content_filter", "message": "The response was filtered: account 1234"}}

    with pytest.raises(ContentRefused) as refused:
        client(400, filtered).complete_json(MESSAGES, SCHEMA, GenerationConfig())

    assert isinstance(refused.value, GenerationUnavailable)
    assert "1234" not in str(refused.value)

    # Any other 400 is as before.
    with pytest.raises(GenerationUnavailable, match=r"answered with an error \(400\)") as other:
        client(400, {"error": {"code": "invalid_request_error"}}).complete_json(MESSAGES, SCHEMA, GenerationConfig())

    assert not isinstance(other.value, ContentRefused)
