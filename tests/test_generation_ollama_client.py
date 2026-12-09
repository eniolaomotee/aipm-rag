"""OllamaClient error handling, using the real `ollama` package against an unreachable address (no server needed)."""

import pytest

pytest.importorskip("ollama")

from aipm_generation import GenerationConfig, GenerationUnavailable, generate_answer  # noqa: E402
from aipm_generation.clients import OllamaClient  # noqa: E402


def test_unreachable_server_is_reported_as_unavailable_not_as_an_abstention():
    config = GenerationConfig(host="http://127.0.0.1:9", request_timeout_s=3)
    ctx = [{"chunk_id": 1, "text": "A milestone is a significant event."}]
    with pytest.raises(GenerationUnavailable, match="cannot reach Ollama"):
        generate_answer("What is a milestone?", ctx, config)


def test_think_parameter_is_dropped_when_the_client_does_not_support_it():
    calls = []

    class OldClient:
        def chat(self, **kwargs):
            calls.append(set(kwargs))
            if "think" in kwargs:
                raise TypeError("chat() got an unexpected keyword argument 'think'")
            return {"message": {"content": "{}"}, "prompt_eval_count": 5, "eval_count": 2}

    client = OllamaClient.__new__(OllamaClient)
    import ollama
    client._ollama, client._client, client._host = ollama, OldClient(), "test"
    reply = client.complete_json([{"role": "user", "content": "x"}], {}, GenerationConfig(think=False))
    assert reply.text == "{}" and reply.prompt_tokens == 5 and reply.output_tokens == 2
    assert "think" in calls[0] and "think" not in calls[1]


def test_model_not_installed_gives_an_actionable_message():
    import ollama

    class MissingModel:
        def chat(self, **kwargs):
            raise ollama.ResponseError("model 'gemma4:e2b-it-qat' not found", 404)

    client = OllamaClient.__new__(OllamaClient)
    client._ollama, client._client, client._host = ollama, MissingModel(), "test"
    with pytest.raises(GenerationUnavailable, match="ollama pull gemma4:e2b-it-qat"):
        client.complete_json([{"role": "user", "content": "x"}], {}, GenerationConfig())
