# Which model answers

The model is a setting. The answer path is the same whichever model is behind it: the same prompt, the same answer schema, the same citation check and the same rule for declining, all of which run in this backend and not at the provider.

Status: the OpenAI-compatible client is built and tested against a stand-in provider on the test machine. **Claude through the Anthropic API has answered real questions**: on 2026-12-11, on a development machine with `claude-haiku-5-5`, a question the documents cover was answered in about 7 seconds with four checked sources, and a question they do not cover was declined. That is two questions, not an evaluation: the generation evaluation has only been run on Gemma through Ollama. Before relying on a hosted model's answers, run the evaluation against it (below) and compare.

## The three providers

| `AIPM_MODEL_PROVIDER` | What answers |
|---|---|
| `ollama` (default) | A model served by Ollama, on this machine or one beside it. Unchanged: `AIPM_GEN_MODEL`, `AIPM_GEN_HOST` and the rest of `AIPM_GEN_*`. |
| `anthropic` | Claude, through the Anthropic API and Anthropic's own SDK. |
| `openai` | Any service with an OpenAI-compatible chat API (`POST <base>/chat/completions`). Most hosted model services offer one, and so do self-hosted servers such as vLLM and llama.cpp, so changing provider is a change of the settings below. |

## Settings for `anthropic`

| Variable | Meaning |
|---|---|
| `AIPM_MODEL_NAME` | The Claude model, for example `claude-haiku-5-5`. Required. |
| `AIPM_MODEL_API_KEY` | The Anthropic API key. Required. Never logged, never in an error. |
| `AIPM_MODEL_EFFORT` | `low`, `medium` (default), `high`, `xhigh` or `max`: how much Claude works on an answer. More costs more and takes longer. |
| `AIPM_MODEL_ALLOW_EXTERNAL` | Must be `yes`. See below. |

There is no address to set. The system part of the prompt is sent as the request's system text, and the answer schema as a structured output format, so the reply is JSON that follows it. Current Claude models refuse `temperature`, `top_p` and a seed, so none of the sampling settings is sent, and answers cannot be made repeatable with a seed. Claude's reasoning counts towards its reply limit, so the request allows 8,000 tokens and not `max_output_tokens`; the answer's length is governed by the prompt. A reply that Claude declined or that was cut short is treated as the model being unavailable, never passed on as an answer.

`/ready` looks the model up, which costs nothing. It shows that the key and the model name are right, not that the account has credit.

## Settings for `openai`

| Variable | Meaning |
|---|---|
| `AIPM_MODEL_BASE_URL` | The API's base address, up to and including `/v1` or whatever comes before `/chat/completions`. Must be `https`; `http` is accepted only for this machine. Required. |
| `AIPM_MODEL_NAME` | The provider's name for the model. Required. It replaces `AIPM_GEN_MODEL` in logs, in `/ready` and in evaluation results. |
| `AIPM_MODEL_API_KEY` | The key. Required unless the provider is on this machine. Never logged, never in an error. |
| `AIPM_MODEL_JSON_MODE` | `schema` (default): the answer schema is sent and the provider constrains the reply to it. `object`: the provider is only asked for a JSON object, for services without schema support; the reply is validated here either way. |
| `AIPM_MODEL_ALLOW_EXTERNAL` | Must be `yes` when the provider is not on this machine. See below. |

Of the generation settings, `temperature`, `top_p`, `seed`, `max_output_tokens` and `request_timeout_s` are used. `top_k`, `num_ctx` and `think` have no counterpart in this API and are not sent; `num_ctx` still bounds how many passages fit the prompt.

A setting that is missing or malformed stops the server at startup with a message that names the setting and not its value.

### Azure OpenAI

Azure OpenAI (Microsoft Foundry) is used through this provider; there is no separate one.

| Variable | Value for Azure |
|---|---|
| `AIPM_MODEL_BASE_URL` | `https://<resource>.openai.azure.com/openai/v1`. The resource's `services.ai.azure.com` address with `/openai/v1` works too. Not the project address the portal shows (`/api/projects/...`), and nothing after `/v1` such as `/responses` or `?api-version=`. |
| `AIPM_MODEL_NAME` | The **deployment** name chosen when the model was deployed, not the model's own name. |
| `AIPM_MODEL_API_KEY` | A key of the resource. |

Azure's model list holds the base models and never a deployment name, so for an address ending in `.azure.com` `GET /ready` checks only that the service answers and accepts the key. A deployment name that is wrong shows up on the first question, as 503 `model_unavailable`.

Checked on 2026-12-12 against a `gpt-4.1-mini` deployment: a plain reply, a reply constrained to a schema, a tool call, and through the API a question answered from the documents with sources, two follow-ups in the same conversation, and one answer from general knowledge. It has not been run on the evaluation set.

A schema is sent with `additionalProperties: false` on every object, because a provider that follows a schema strictly refuses one that leaves it open. The schema itself is not changed.

## A second provider to fall back on

Optional. When the first provider cannot answer, the same request goes to the second, so a rate limit or an outage at one provider does not become an error for the student.

| Variable | Meaning |
|---|---|
| `AIPM_MODEL_FALLBACK_PROVIDER` | `openai`, `anthropic` or `ollama`. Unset (the default) means no fallback, whatever else is set. |
| `AIPM_MODEL_FALLBACK_BASE_URL`, `AIPM_MODEL_FALLBACK_NAME`, `AIPM_MODEL_FALLBACK_API_KEY`, `AIPM_MODEL_FALLBACK_JSON_MODE` | As for the first provider. For an `ollama` fallback only the name is used, and it is optional: without it the fallback is `AIPM_GEN_MODEL`. |
| `AIPM_MODEL_FALLBACK_COOLDOWN_S` | Default `60`. How long the first provider is left alone after it failed. |

Either provider can be first. Typical shapes: a hosted free tier first and another hosted provider second; or Ollama on the server first and a hosted provider second.

- **What counts as "cannot answer":** throttled (429), refused, unreachable or timed out. A reply that is merely invalid does not: the answer path retries and rejects those itself, whichever model wrote them.
- **The first provider rests after a failure**, for as long as it asked (`Retry-After`), otherwise the cooldown, and never more than an hour. Meanwhile questions go straight to the second, so a provider that is down does not cost every question a timeout. If the second fails during that time, the first is tried after all.
- **Both failing** is 503 `model_unavailable`, as before.
- **`GET /ready`** is ready while either can answer; when only the fallback can, the log says so.
- **The log** records each time the fallback answered (`model: answered by the fallback provider`) and why the first could not, by the type of failure only.
- **The two models are different models.** An answer from the fallback has passed the same citation check, but its quality is the fallback's. Evaluate both ([below](#evaluating-a-hosted-model)); the evaluation scripts use the first provider only, so point `AIPM_MODEL_*` at each in turn.
- `AIPM_MODEL_ALLOW_EXTERNAL=yes` is needed if either provider is not on this machine.

## Sending questions to someone else's server

With a provider that is not on this machine, every question a student asks, and the passages retrieved from the documents to answer it, are sent to that provider. For a follow-up, the earlier turns of the conversation are sent too, to the step that rewrites the question. Nothing else is: no user identifier, no address, no session.

Whether that is acceptable is not a technical question. It depends on the terms the documents were shared under ([library route](api.md), `usage conditions`), on what students are told, and on the provider's own terms about retention and training. So the server refuses to start with such a provider unless `AIPM_MODEL_ALLOW_EXTERNAL=yes` is set, and it logs a warning at every start when it is. **Get the institution's agreement before setting it.**

## Readiness and failures

- `GET /ready` asks the provider for its list of models. Nothing is generated. It reports `the model provider cannot be reached`, `refused the credentials`, `is limiting requests for now` or `does not have this model`, never the address or the provider's own message. On Azure OpenAI the last of these cannot be told from the list; see above.
- A question that the provider throttles (HTTP 429), refuses or fails gets 503 `model_unavailable`, as when Ollama is down. The provider's message is not passed on: it can name accounts and limits.
- Progress events are the same, including `writing`: the reply is read as a stream only to notice when it starts.

## Evaluating a hosted model

The evaluation scripts read the same settings, so they test the model that would answer students:

```
AIPM_MODEL_PROVIDER=openai AIPM_MODEL_BASE_URL=... AIPM_MODEL_NAME=... AIPM_MODEL_API_KEY=... \
AIPM_MODEL_ALLOW_EXTERNAL=yes uv run python -m scripts.evaluate_generation run --condition end_to_end
```

The run file records the model's name and the provider's host. Unlike an Ollama model it has no digest: a provider can change the weights behind a name, so a result can only be traced to the name, the provider and the date. Labels and the report work as for any run ([generation-evaluation.md](generation-evaluation.md)). Results from Gemma do not carry over to another model.

## Known limits

- **Claude has answered two real questions and has not been evaluated.** See Status.
- **One OpenAI-compatible hosted provider has answered questions: Azure OpenAI, on 2026-12-12, and it has not been evaluated.** Before that: Two were tried on 2026-12-11 and both refused before answering: one for an account without API credit, one for an upstream rate limit on a free model. Providers differ in how strictly they follow the API: whether `json_schema` is supported, whether `seed` is honoured, whether usage is reported in a stream. `AIPM_MODEL_JSON_MODE=object` is the first thing to try if a provider rejects the request.
- **Token counts are the provider's**, when it reports them, and the prompt budget is still estimated from characters.
- **Which provider answered a given question is in the log, not in the answer** or the stored conversation.
- **The rest period is in one process's memory.** With several workers ([workers.md](workers.md)) each learns separately that a provider is down.
- **Costs and quotas are not tracked.** The per-user limits bound requests, not tokens.
