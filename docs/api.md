# HTTP API

The API puts the [PM Assistant](assistant.md) behind HTTP. It adds no behaviour of its own: `POST /ask` calls `aipm_rag.assistant.answer` and returns its result as JSON. What may be searched is decided in `aipm_rag.serving`, exactly as for `scripts.ask`: the `aipm_rag_knowledge` database, read-only, approved documents only.

Status: built and covered by automated tests with a scripted model. The opt-in live tests pass on the development machine with `gemma4:e2b-it-qat`, the knowledge corpus and the dedicated read-only database role. That shows the parts connect. It is not an evaluation of answer quality.

## Running it

```
uv sync --extra api --extra llm
uv run python -m scripts.serve                  # http://127.0.0.1:8000
uv run python -m scripts.serve --host 0.0.0.0 --port 8080
```

Startup builds retrieval once (about 4 seconds: two models, the database and role checks). If serving is misconfigured the reason is printed, the exit status is 5 and nothing listens. Ollama is not contacted at startup, so the API starts while Ollama is down and `GET /ready` says so.

The model is `gemma4:e2b-it-qat` unless `AIPM_GEN_MODEL` names another; see [the assistant's settings](assistant.md#ollama).

Interactive documentation is at `/docs`, and the OpenAPI schema at `/openapi.json`.

```
curl -s localhost:8000/ready
curl -s -X POST localhost:8000/ask -H 'Content-Type: application/json' \
     -d '{"question": "What does a project charter contain?"}'
```

Settings, in addition to those of [the assistant](assistant.md#ollama) and [the serving role](serving-role.md):

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_API_MAX_CONCURRENT` | `2` | Questions answered at the same time. One more is refused with `busy`. |
| `AIPM_API_CORS_ORIGINS` | none | Comma-separated origins a browser may call from, for example `http://localhost:5173`. |

## Contract

All bodies are JSON. Every response carries an `X-Request-ID` header, which also appears in the server's log.

### `POST /ask`

Request:

| Field | Type | |
|---|---|---|
| `question` | string | Required. Not blank, at most 4,000 characters. |
| `k` | integer | Optional, 1 to 20, default 5. How many chunks to retrieve and offer the model. |

Any other field is refused, and types are strict: `"5"` is not accepted for `k`.

Response, status 200. These are the fields of `AssistantAnswer`, unchanged:

| Field | Type | Meaning |
|---|---|---|
| `answer` | string | The answer. A fixed English sentence when the assistant declines. |
| `sources` | array of Source | The cited chunks, in citation order, without duplicates. Empty when declining. |
| `insufficient_context` | boolean | `true` when the assistant declined. |
| `evidence_level` | string | `"sufficient"`, `"partial"` or `"none"`. |
| `limitation` | string or null | Partial: what the documents do not cover. None: why there is no answer. Otherwise null. |
| `retrieved_chunk_ids` | array of integer | Every chunk retrieved, best first, cited or not. |
| `rejected_citations` | array of string | References the model gave that match no retrieved chunk. Normally empty. |

Source:

| Field | Type | Meaning |
|---|---|---|
| `chunk_id` | integer | The cited chunk. Valid for the current ingestion of the corpus only. |
| `document_id` | string | Stable identifier of the document. |
| `document_title` | string | Display title. |
| `page` | integer or null | Page number for a PDF, sheet position for a workbook, null for a Word file. |
| `chunk_index` | integer | Position of the chunk within its page, sheet or file. |
| `version_number` | integer | Version of the document the chunk belongs to. |
| `source_type` | string | `school`, `general`, `template`, `approved_faq` or `project_file`. |
| `collection` | string or null | `school` or `general`. |
| `attribution` | string or null | The source's ownership notice. |
| `usage_conditions` | string or null | The source's stated terms and the project's basis for using it. |

Show `attribution` and `usage_conditions` wherever a source is displayed.

The chunk's text and the stored file path are not returned. There are no relevance scores, because retrieval does not produce any.

**Declining is not an error.** The status is 200, `insufficient_context` is `true`, `sources` is empty and `limitation` says why.

```json
{
  "answer": "The paper introduces four stages of meeting management: planning, preparation, process management, and follow-up.",
  "sources": [
    {
      "chunk_id": 50,
      "document_id": "pm-general/got-to-have-meeting",
      "document_title": "GotToHaveMeeting.pdf",
      "page": 2,
      "chunk_index": 1,
      "version_number": 1,
      "source_type": "general",
      "collection": "general",
      "attribution": "Copyright ©2005 …",
      "usage_conditions": "Source-stated terms: …"
    }
  ],
  "insufficient_context": false,
  "evidence_level": "sufficient",
  "limitation": null,
  "retrieved_chunk_ids": [50, 54, 55, 63, 68],
  "rejected_citations": []
}
```

### Errors

Every error, from any route, has this body:

```json
{"error": {"code": "model_unavailable", "message": "…", "request_id": "…"}}
```

Branch on `code`. `message` is fixed text for display or logging, except for `invalid_request` and `invalid_question`, where it says what to correct. It never contains a host, a user name or a driver's message; those are in the server log under the `request_id`.

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 422 | `invalid_request` | Body is not JSON, a field is missing, of the wrong type or unknown, or `k` is out of range. | No |
| 422 | `invalid_question` | The question is blank or too long. | No |
| 503 | `busy` | The limit of concurrent questions is reached. Has a `Retry-After` header in seconds. | Yes |
| 503 | `model_unavailable` | Ollama is not running, timed out, cannot load the model or does not have it. `GET /ready` says which. | Later |
| 503 | `retrieval_unavailable` | The database could not be searched. | Later |
| 502 | `invalid_model_output` | The model gave no valid, citable answer after all attempts. | Maybe; the same question may succeed |
| 502 | `invalid_citation` | A citation did not match a retrieved chunk at the final check. No answer is returned. | Maybe |
| 502 | `generation_failed` | Generation failed in another way. | Maybe |
| 500 | `configuration_error` | A server setting is invalid. | No |
| 500 | `internal_error` | Anything unexpected. | No |
| 404, 405 | `not_found`, `method_not_allowed` | | No |

None of the 5xx codes says anything about the documents. Do not show them as "no answer found".

### `GET /health`

Always `200 {"status": "ok"}` while the process runs. It touches neither the database nor the model. Use it to tell whether the server is up.

### `GET /ready`

Whether a question can be answered now. 200 when every check passes, 503 otherwise, with the same body shape:

```json
{
  "status": "ready",
  "checks": {"database": {"ok": true}, "model": {"ok": true}},
  "corpus": {"documents": 42, "chunks": 193},
  "model": "gemma4:e2b-it-qat"
}
```

- `status`: `"ready"` or `"not_ready"`.
- `checks.database`: the database can be read and at least one approved document is searchable. On failure, `{"ok": false, "reason": "…"}`.
- `checks.model`: Ollama has the model loaded in memory, with the context window questions use. On failure, `{"ok": false, "reason": "…"}`.
- `corpus`: approved documents and their searchable chunks (latest versions), or null when the database cannot be read.
- `model`: the configured model tag.

Ready means three things have just been verified: the database can be read, at least one approved document is searchable, and the model is in memory. It does not promise that the model's answer to a particular question will be usable; that is `invalid_model_output`, and it depends on the question.

The model check asks Ollama to load the model and waits until it has. Being installed is not enough: a model that needs more memory than the machine has free is installed and cannot answer, and is reported as not ready. Nothing is generated or downloaded.

| `checks.model.reason` | Meaning |
|---|---|
| `the model server cannot be reached` | Ollama is not running, or not at `AIPM_GEN_HOST`. |
| `the model is not installed` | Run `ollama pull` for the model. |
| `the model server could not load the model` | Ollama has the model and could not load it, typically for lack of memory. Ollama's own message is in the server log. |
| `the model did not load in time` | Loading took longer than `AIPM_GEN_REQUEST_TIMEOUT_S`. |
| `the 'ollama' package is not installed` | Run `uv sync --extra llm`. |

Two consequences of loading the model:

- **The first call can be slow.** A loaded model answers the check in milliseconds. One that is not loaded takes as long as loading does (about 13 seconds for the default model on the development laptop), which is what the first question would otherwise wait for. Allow for that in a client's timeout.
- **It keeps the model in memory.** Ollama unloads a model that has been idle for a few minutes. Each `/ready` call counts as use, so polling it keeps the model loaded.

## Timing

A question takes as long as the model does. On the development laptop the two manual questions took 20 and 64 seconds. The worst case is three model attempts of `AIPM_GEN_REQUEST_TIMEOUT_S` (180 seconds) each. A client should allow for that and show progress; there is no streaming. Closing the connection does not stop the work or free the slot.

## Ingestion

There is deliberately no route that ingests, approves or deletes a document, and a test fails if one is added. The corpus is admitted only by `scripts/ingest_corpus.py`, against the reviewed approvals (see [ingestion.md](ingestion.md)), and the serving role cannot write.

A running server needs no restart after ingestion. Vector search reads the database on every question, the BM25 index is rebuilt when the searchable chunks change, and every chunk is checked again against the database before it is returned. Tests ingest a document, replace it with a new version, withdraw its approval and delete it, each time against a running API.

## How it is built

`aipm_rag/api.py`, with FastAPI.

- **One pipeline per process**, built at startup. A pipeline that is not restricted to approved documents is refused at startup, and again by `answer` on every question.
- **Questions run on worker threads.** Searches take turns behind a lock, because the tokenizers of the embedding model and the reranker must not be used by two threads at once. Model calls run in parallel up to `AIPM_API_MAX_CONCURRENT`. A question over the limit is refused at once instead of queueing behind calls that can each take minutes.
- **Logging.** One line per question: request ID, status, error code or evidence level, counts and duration. The question and the answer are not logged. For an expected failure only the types of the exceptions are logged, not their messages.

## Tests

`tests/test_api.py` sends real HTTP requests through the application to real retrieval and the real generation code on `aipm_rag_test`, with a scripted model. It covers answers, declining, each error code, disclosure of hosts and users, the concurrency limit, readiness, startup refusals, CORS, ingestion reaching a running server, and that nothing is written.

`tests/test_live_api.py` is opt-in and skipped in a normal run. It runs the application as `scripts.serve` does, against the knowledge corpus and a real model, and checks that `/ready` and `/ask` agree:

```
AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_api.py tests/test_live_gemma.py -v -s
```

## Known limits

- **No authentication and no rate limit.** This is a development server for one machine, and it listens on `127.0.0.1` by default. Both are required before it is reachable from anywhere else: anyone who can reach it can ask questions, occupy every slot and keep the model busy. `scripts.serve` logs a warning when `--host` is not a local address. CORS is not a substitute; it only tells browsers which pages may call the API, and no origin is allowed unless `AIPM_API_CORS_ORIGINS` lists it.
- **One process.** `scripts.serve` runs a single worker. Each further worker would load its own models and its own BM25 index.
- **No request size limit** beyond the question's 4,000 characters, which is checked after the body is read.
- **Readiness loads the model.** See `GET /ready`.
- **No streaming, no conversation history, no retrieval-only route.**
