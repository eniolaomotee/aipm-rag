# PM Assistant

The assistant answers a question from the PM knowledge corpus: it retrieves evidence, asks a language model to answer from that evidence only, checks the citations, and returns the answer with its sources.

Status: built and covered by automated tests that use a scripted model in place of a real one. It has been run against a real model once: the [generation evaluation](generation-evaluation.md#results-gemma4e2b-it-qat-8-december-2026) of 8 December 2026, with `gemma4:e2b-it-qat`, which is now the default model. The larger `gemma4:e4b`, the default at the time, has not been run; it did not load on the 8 GB test machine. Treat what this page says about model behaviour as measured for that one model and run only.

## Architecture

```
                    aipm_rag (this repository's own code)             aipm_generation
                 ┌────────────────────────────────────────┐        ┌──────────────────────┐
 question ──────▶│ assistant.answer()                      │        │                      │
                 │   1. pipeline.retrieve(question, k)     │        │                      │
                 │        │                                │        │                      │
                 │        ▼                                │        │                      │
                 │   aipm_rag_knowledge  (read-only,       │        │                      │
                 │   approved documents, latest versions)  │        │                      │
                 │        │                                │        │                      │
                 │        ▼  ranked chunk records          │        │                      │
                 │   2. keep the records; send only        │ ─────▶ │ generate_answer()    │
                 │      {chunk_id, text}, best first       │        │   prompt → Ollama    │
                 │                                         │        │   → validate output  │
                 │   3. check every cited chunk ID         │ ◀───── │ answer + chunk IDs   │
                 │      against the retrieved records      │        │                      │
                 │   4. build sources from the records     │        └──────────────────────┘
 AssistantAnswer ◀│                                        │
                 └────────────────────────────────────────┘
```

Retrieval and generation stay separate:

| Part | Where | Knows about |
|---|---|---|
| Retrieval | `aipm_rag.retrieval`, `aipm_rag.serving` | The database, ranking, document metadata. Nothing about prompts or models. |
| Generation | `aipm_generation` | The prompt, the model, output validation, the decision to decline. Nothing about the database or how chunks were found. |
| Adapter | `aipm_rag.assistant` | Both, and only through their public functions. It holds no retrieval logic and no prompt. |

`aipm_generation` was written by Nicolas for this project and brought into the repository; `src/aipm_generation/NOTICE.md` records its origin and what was changed.

## Installing

Retrieval, ingestion and evaluation need nothing new. Generating answers needs the optional `llm` extra, which adds the `ollama` Python package:

```
uv sync --extra llm
```

Importing `aipm_rag.assistant` works without it. The package is only needed when a model is actually called.

## Ollama

The model is served by [Ollama](https://ollama.com), which must be installed and running separately. This repository never downloads a model or starts a server.

```
ollama pull gemma4:e2b-it-qat   # once; several gigabytes
ollama serve                # if it is not already running
```

Settings are read from environment variables, all optional:

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_GEN_MODEL` | `gemma4:e2b-it-qat` | Ollama model tag. The default is the model the development machines have the memory to load; the larger `gemma4:e4b` needed 8.8 GiB and did not load there. Set this variable to use any other model. |
| `AIPM_GEN_HOST` | Ollama's default, `http://localhost:11434` | Where Ollama listens |
| `AIPM_GEN_REQUEST_TIMEOUT_S` | `180` | Seconds before one model call is abandoned |
| `AIPM_GEN_MAX_RETRIES` | `2` | Extra attempts when the model's output is unusable |
| `AIPM_GEN_NUM_CTX` | `8192` | Context window requested from Ollama |
| `AIPM_GEN_TEMPERATURE` | `0.1` | Sampling temperature |

Every field of `GenerationConfig` (`src/aipm_generation/config.py`) can be set the same way, as `AIPM_GEN_<FIELD>`. In code, pass `config=GenerationConfig(...)` to `answer`.

## The knowledge database

The assistant reads the PM knowledge corpus in the PostgreSQL database `aipm_rag_knowledge`. Host, port, user and password come from `DB_HOST`, `DB_PORT`, `DB_USER` and `DB_PASSWORD` in `.env`, as for the rest of the project. `DB_NAME` must be set but is not used here: the database name is fixed in `aipm_rag.serving`. Setting both `SERVING_DB_USER` and `SERVING_DB_PASSWORD` makes the assistant connect as a dedicated role instead; setting only one is refused.

`build_pm_assistant()` refuses to start, with a `ServingConfigurationError`, unless all of these hold:

- the server confirms the connection is to `aipm_rag_knowledge`;
- the connection is read-only (`default_transaction_read_only=on`, so PostgreSQL itself rejects any write);
- the embedding model is registered and every searchable chunk has an embedding.

The benchmark database `aipm_rag` is refused by name before any connection is made. There is no argument or environment variable that points the assistant at another database.

The read-only setting is applied by the connection, so it works with the project's ordinary database user, but a session can switch it off again. A dedicated role with only `SELECT` rights is the real boundary and is recommended for any shared deployment. [serving-role.md](serving-role.md) gives the SQL for one and explains how to configure it. Creating the role is an administrator's manual step; this repository does not do it. When a dedicated role is configured, its privileges are checked at startup and the assistant refuses to start if the role can do more than read the five serving tables. Setting `AIPM_ENV=production` makes the dedicated role compulsory; the default, `development`, allows the project's own user and logs a warning that its privileges have not been verified.

## Approved documents only

Every document has an `approved` flag. When the assistant builds its pipeline, vector search and BM25 are both restricted to approved documents, in the same SQL condition that already restricts them to each document's latest version (`candidate_filter` in `retrieval/chunks.py`). An unapproved document's chunks are never scored, so they cannot reach fusion, reranking or the model.

The approval is checked a second time when the retrieved chunk IDs are turned into records: `fetch_chunks(..., approved_only=True)` asks the database, at that moment, whether each chunk belongs to the latest version of an approved document, and skips any that does not. BM25 keeps its index in memory and refreshes it when the chunk count or highest chunk ID changes; an approval changed directly in the database can leave both unchanged. The second check does not depend on the index, so a withdrawn document is not returned even then. When it catches one, the index is rebuilt and the search is run once more.

The pipeline records the setting as `pipeline.approved_only`, and `answer()` refuses any pipeline for which it is not `True`. There is no argument or environment variable that lifts this.

This is a serving safeguard, switched on by `approved_only=True` in `build_retrieval_pipeline`. It is off by default, so the V2 benchmark and the knowledge evaluation search exactly what they did before, and ranking is unchanged. All 42 documents in the current corpus are approved, so today the assistant searches the same 193 chunks as the evaluation.

`approved` means approved for retrieval under the project's corpus policy. It says nothing about copyright or about whether the content is current.

## Running it

From the command line:

```
uv run python -m scripts.ask "What stages does the white paper break meeting management into?"
uv run python -m scripts.ask --k 5 --json "..."
```

Exit status: 0 answered or declined, 2 invalid question or option, 3 retrieval failed, 4 generation failed, 5 configuration error.

From Python:

```python
from aipm_rag.assistant import answer, build_pm_assistant

pipeline = build_pm_assistant()          # loads the retrieval models once; reuse it

result = answer("What stages does the white paper break meeting management into?", pipeline)

print(result.answer)

for source in result.sources:
    print(source.document_title, source.page)
```

The first run downloads the embedding and reranker models from Hugging Face, as retrieval always has.

## Contracts

### Input

```python
answer(question, pipeline, k=5, *, config=None, client=None, generate=generate_answer)
```

| Argument | Meaning |
|---|---|
| `question` | Non-empty text, at most 4,000 characters. |
| `pipeline` | From `build_pm_assistant()`. Anything with `retrieve(question, k)` returning ranked `RetrievedChunk` records works. |
| `k` | How many chunks to retrieve and offer as evidence. Default 5, the benchmarked value. |
| `config` | A `GenerationConfig`. Default: read from the environment. |
| `client` | The model client. Default: Ollama. Tests pass a scripted one. |

### What generation receives

A list, best match first, of exactly:

```python
{"chunk_id": 128, "text": "…"}
```

Nothing else leaves retrieval: no title, page, document ID, file path, attribution, usage conditions or database detail. The model therefore cannot quote or invent any of them.

### Output

`AssistantAnswer`:

| Field | Meaning |
|---|---|
| `answer` | The answer. A fixed message when the assistant declines. |
| `sources` | The cited chunks, in citation order, without duplicates. Empty when declining. |
| `insufficient_context` | `True` when the assistant declined to answer. |
| `evidence_level` | `"sufficient"`, `"partial"` or `"none"`. |
| `limitation` | Partial: what the documents do not cover. None: why there is no answer. Otherwise `None`. |
| `retrieved_chunk_ids` | Every chunk retrieval returned, best first, cited or not. |
| `rejected_citations` | References the model gave that match no retrieved chunk. |

Each `Source` has `chunk_id`, `document_id`, `document_title`, `page`, `chunk_index`, `version_number`, `source_type`, `collection`, `attribution` and `usage_conditions`. `page` is a page number for a PDF, a sheet position for a workbook and `None` for a Word file. The stored file path is never included. `result.to_dict()` gives plain data for JSON.

Show `attribution` and `usage_conditions` wherever a source is displayed.

## Citations

1. The model is told to cite chunk IDs and is shown only IDs and text.
2. Generation keeps a cited ID only if that chunk was shown to the model. Others are discarded and listed in `rejected_citations`.
3. An answer left with no valid citation is retried, and if it still has none it is an error, not an answer.
4. The adapter then checks every ID again against the records it retrieved, exactly (an ID of the wrong type does not match). A mismatch raises `InvalidCitationError`. This second check does not depend on generation behaving.
5. Each source is built from the retrieved database record. No text written by the model is used as a title, page or location.

What this guarantees is that a source is a real chunk that was retrieved for this question and shown to the model. It does not guarantee that the chunk supports the sentence that cites it.

Chunk IDs belong to one ingestion of the corpus. A stored answer's `chunk_id` values stop being meaningful if the corpus is ingested again; `document_id`, `page` and `chunk_index` remain.

### No chunk references in the text

The model is given passages as numbered chunks and cites them by id in a separate field. A student never sees a chunk, so a reference to one in the answer ("(chunk 11)", "According to chunk 11, ...", "[11]") is noise. Two things keep them out:

- The system prompt tells the model not to mention chunks, ids, tags or "the context" in the answer or the limitation, and to say "the documents".
- Whatever the model writes, `aipm_generation.wording.without_chunk_mentions` removes such references from the answer and the limitation before anything is returned, stored or cached. Bracketed and parenthesised references are deleted; a reference used as a noun becomes "the documents" or "one of the documents". A bare bracketed number is removed only when it is the id of a passage that was supplied. An answer that is nothing but references is asked for again. The number removed is logged in the answer's `meta`.

The sources shown with an answer come from the checked citations and are not affected.

This is pattern matching, so it has limits: a phrasing it does not know could get through, the sentence left behind can read a little oddly, and an answer that legitimately needed the words "chunk 3" would lose them. The system prompt changed for this, so its hash differs from the one in earlier evaluation runs, and cached answers from before are no longer served.

## When there is not enough evidence

| Situation | Result |
|---|---|
| Retrieval returns nothing | Declines without calling the model. |
| The model says the context does not answer the question | Declines. Whatever the model wrote is discarded. |
| The model says the context answers part of it | Answers that part; `evidence_level` is `"partial"` and `limitation` says what is missing. |

When declining, `insufficient_context` is `True`, `sources` is empty and `answer` is one fixed English sentence, whatever the language of the question.

Retrieval returns its nearest chunks for every question, relevant or not, and returns no relevance scores. So in practice the decision to decline is made by the model alone. In the one evaluation run, `gemma4:e2b-it-qat` declined 2 of the 8 unanswerable questions, answered 4 while saying the information was missing, and answered 2 without saying so. See [generation-evaluation.md](generation-evaluation.md#results-gemma4e2b-it-qat-8-december-2026).

## Answers from general knowledge

Off by default. With `AIPM_GENERAL_ANSWERS=on`, a question the documents do not cover is no longer met with the fixed sentence: the model is asked a second time, with no passages, to answer from what it knows. The owner decided this on 2026-12-11, so that a student always gets help. It reverses the earlier rule that the assistant never answers from the model's own knowledge.

A general answer is kept apart from a grounded one:

- `basis` is `general_knowledge` (a grounded answer says `documents`, the fixed sentence says `none`).
- `limitation` carries a fixed notice, written in the code and not by the model: "This is general guidance. It does not come from your course documents, so check it against them."
- It has no sources.
- It is given only for project management, studying or working on a project, greetings, and questions about the assistant. For anything else the model is told to say the question is out of scope, and the student reads a fixed sentence saying what the assistant can help with (`basis` is `none`). With general answers off, the earlier fixed sentence about the documents is unchanged.
- If the second call fails or its reply cannot be read, the fixed sentence is returned. The student never gets an error for it.

What does not change: a question the documents do cover is answered from them with the citation check, and gets no second call. The system prompt tells the model to keep what the documents lack out of the answer text and to start with what they do support.

**A partly covered question** (since 2026-12-18). With general answers on, a student is never told what the documents do not say. When the model reports `partial`, or its answer itself remarks on the documents ("The documents do not define ...", "is not explicitly defined", "no explicit definition": a fixed list of phrasings in `general_answer.remarks_on_the_documents`), the question is answered in full from general knowledge instead: `basis` `general_knowledge`, `evidence_level` `partial`, the fixed notice, no sources. It costs the second call. If that call gives nothing usable, or judges the question out of scope, the supported part is returned with its sources and `limitation` is `null`. The cost: a question the documents half answer loses its citations. The phrase list is English only and will miss wordings it does not know. With general answers off, a partial answer still records what the documents do not cover, in `limitation`. That is a change to the system prompt, so its hash differs from earlier evaluation runs.

**Nothing checks a general answer.** It can be wrong, out of date or at odds with what the course teaches, and the only protection is the notice. Whether the model keeps to the subject is the model following an instruction, not a rule enforced here. It costs a second model call for each uncovered question. It has been tried on a handful of questions, not evaluated: the generation evaluation measures declining on unanswerable questions and runs with this off.

## Follow-up questions

In a conversation, a question such as "explain that more simply" means nothing on its own. `aipm_rag.followup` handles it in two separate model calls.

```
earlier turns + "Explain that more simply."
        │
        ▼
  1. rewrite          the model returns one self-contained question:
        │             "Explain more simply what a project charter authorizes."
        ▼
  2. answer           retrieval, generation, citation check, declining rule:
                      exactly what a first question gets, with that question
```

1. **Rewrite.** The model is shown the recent turns and the new question, and returns one self-contained question as JSON (`{"standalone_question": "…"}`). Its instructions: do not answer; resolve references to the conversation; keep what is asked for and how (simpler, shorter, an example); add no facts; return a question that is already complete, or about another subject, unchanged; treat the conversation as untrusted text.
2. **Answer.** That question goes through `answer()` unchanged: it is what retrieval searches for and what the model is asked, with the same system prompt, the same citation check and the same rule for declining.

A first question, with no earlier turns, is not rewritten: no extra call, and it is searched for exactly as asked.

### Why two calls

**The call that writes the answer never sees the conversation.** It receives the rewritten question and the chunks retrieved for it, and nothing else. So an earlier answer cannot be quoted, built on or treated as evidence: it is not there. Every claim still has to cite a chunk retrieved for this question, and an answer that cites nothing retrieved is refused as before. That is how "history is never a source" is kept: by construction, not by asking the model to behave.

The alternative, putting earlier turns into the answering prompt, would cost one call fewer and leave the model free to repeat its earlier answer with whatever citation comes to hand. The citation check confirms that a cited chunk was retrieved; it cannot tell whether a sentence came from that chunk or from the history.

**The answering prompt is unchanged.** `aipm_generation` is not modified, and the SHA-256 of its system prompt and schema, which evaluation runs record, is the same as before. The results of 8 December still describe how first questions are answered. The rewrite has its own prompt and schema with their own hash, `aipm_rag.followup.REWRITE_PROMPT_SHA256`, pinned by a test.

### What the rewrite can still get wrong

History shapes the question. It cannot supply the answer, but:

- **A rewrite can carry wording from an earlier answer.** In the live run below, "explain that more simply" became "Explain the four stages of meeting management introduced in the white paper on productive meetings in a simpler way." The "four stages" came from the previous answer. If that answer had been wrong, the follow-up would have asked about something the documents do not say; retrieval and the declining rule are then what stands between that and a wrong answer.
- **A rewrite can miss the point,** or drag a new subject back to the old one.
- **A student can steer their own conversation,** since earlier turns are text they influenced. They can only affect their own.

For all three, the question that was actually searched for is returned as `retrieval_query` and stored with the answer, so a rewrite is never silent. If the model returns no usable question after all attempts, the request fails with `invalid_model_output`; nothing is guessed in its place.

How well the rewrite works has been measured once, on 25 draft cases with labels no person has checked: see [followup-evaluation.md](followup-evaluation.md). In that run it was what made "explain that more simply" retrievable, it left references unresolved in 5 of 13 follow-ups that needed the conversation, and it translated one French question into English.

### How much history

The model's context is 8,192 tokens (`AIPM_GEN_NUM_CTX`). Only the rewrite sees history, and it is bounded three ways:

| Limit | Value | In `aipm_rag.followup` |
|---|---|---|
| Turns shown | the last 4 | `MAX_HISTORY_TURNS` |
| Each answer | cut to 1,200 characters | `MAX_ANSWER_CHARS` |
| All history together | 3,000 tokens, estimated | `HISTORY_BUDGET_TOKENS` |

Turns are added newest first while they fit, and shown oldest first. The latest turn is always kept, cut down if it alone is too long. Each earlier turn is shown as the question that was searched for in it (already self-contained) and its answer; a declined turn is shown as declined, without the fixed declining sentence.

The largest rewrite prompt, with the default settings and the generation package's estimate of 3.5 characters per token:

| Part | Tokens |
|---|---|
| Rewrite instructions | about 330 |
| History | at most 3,000 |
| The new question (at most 4,000 characters) and its wrapping | about 1,200 |
| Output (`REWRITE_MAX_OUTPUT_TOKENS`) | 300 |
| Chat template overhead (`AIPM_GEN_PROMPT_OVERHEAD_TOKENS`) | 200 |
| **Total** | **about 5,000 of 8,192** |

The margin is deliberate: the estimate is rough, and French uses more tokens per character than English. A test builds the largest possible prompt and fails if it exceeds three quarters of the window.

The answering call's budget is untouched: it has no history, so retrieved chunks get exactly the room they had.

### Cost

A follow-up takes one extra model call. In the live run on the development laptop the first question took 43 seconds and the follow-up 46, so the rewrite, which reads little and writes one sentence, added a few seconds. Three questions on one machine; not a measurement.

## Errors

| Situation | Raised |
|---|---|
| Empty or non-text question, `k` below 1, question too long | `ValueError` |
| A pipeline not restricted to approved documents, an invalid generation setting, or the `ollama` package missing | `AssistantConfigurationError` |
| Database unreachable or any other retrieval failure | `RetrievalError` |
| Ollama not running, timed out, or model not installed | `ModelUnavailableError` |
| Model output unusable after all retries, or a malformed result | `InvalidGenerationOutputError` |
| A citation that is not a retrieved chunk | `InvalidCitationError` |
| Wrong database, writable connection, missing settings, corpus not embedded | `ServingConfigurationError` (from `build_pm_assistant`) |

The three generation errors share the base class `GenerationError`; it, `RetrievalError` and `AssistantConfigurationError` share `AssistantError`.

The question, `k`, the pipeline and the generation settings are all checked before retrieval starts, so a bad `AIPM_GEN_*` value costs no database query and is reported as a configuration error, not as a bad question. The settings checked are: values that cannot be parsed, a context window too small for the prompt, a negative retry count, a timeout of zero or less, an empty model name, and field names other than `chunk_id` and `text`. None of these is ever returned as "not enough evidence": a database outage or a model timeout is not a statement about the documents. The original exception is kept as the cause. A retrieval error's message names the kind of failure and not the database's own message, which can contain a host or user name.

Generation by itself reports unusable model output as a declined answer. The adapter turns that case into `InvalidGenerationOutputError`.

A model call can be retried twice, and each attempt can take up to the timeout, so the worst case is three times `AIPM_GEN_REQUEST_TIMEOUT_S`.

## Database sessions

Retrieval opens short sessions and closes each one before returning. By the time the model is called no connection is checked out, so a slow model never holds a transaction open. A test asserts this.

## Tests

```
uv run pytest
```

needs the `aipm_rag_test` database, as before, and no model. The `llm` extra is optional: without it, the handful of tests that exercise the real Ollama client's error handling are skipped.

| File | Covers |
|---|---|
| `tests/test_assistant.py` | The adapter end to end on generated documents: answers, citations, errors, metadata, prompt content, the session boundary, the command line. |
| `tests/test_serving.py` | Read-only access, the database check, approval filtering, titles, Word and Excel positions. |
| `tests/test_serving_credentials.py` | The `SERVING_DB_*` settings: both, neither, one only; credentials kept out of errors and logs; serving sends only `SELECT` on five tables. |
| `tests/test_serving_privileges.py` | The startup check on the serving role: each excess or missing privilege is refused, and nothing is served when it fails. Development and production behaviour under `AIPM_ENV`. |
| `tests/test_serving_role.py` | Opt-in check of a dedicated serving role's privileges. Skipped unless `AIPM_SERVING_ROLE_TEST=1`. |
| `tests/test_api.py` | The HTTP API; see [api.md](api.md). |
| `tests/test_generation_*.py` | The generation package's own tests. |

These tests replace Gemma with a scripted client that returns whatever each test dictates. They show that the parts are connected correctly and that bad output is caught. They show nothing about the quality of a real model's answers.

### Live smoke test

Opt-in, and skipped in a normal run. It needs Ollama running with the model installed, the `llm` extra, and the knowledge corpus:

```
AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_gemma.py -v -s
```

It asks one question the corpus answers and one it cannot (unrelated to project management), and checks that the model is called, the response is well formed, every citation resolves to a retrieved chunk, and the second question is declined. `-s` prints both answers so they can be read.

Passing it shows that the integration works with a real model. Two questions are not an evaluation.

`tests/test_live_followup.py` is the same kind of check for a follow-up, through the HTTP API with a stored conversation: a question, "Explain that more simply.", then a change of subject. It passed on 9 December 2026 with `gemma4:e2b-it-qat`: the follow-up was rewritten into a question about the meeting stages and answered with three resolved citations, and the change of subject was left unchanged and declined.

```
AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_followup.py -v -s
```

## Known limitations

- **Run against one real model, once.** `gemma4:e2b-it-qat`, one seed. The larger `gemma4:e4b` has not been run.
- **Answers are often incomplete.** In that run, 19 of 40 answerable questions were answered correctly and in full. Most of the rest were partially correct; few contained unsupported claims. Most labels are not human-validated. See [generation-evaluation.md](generation-evaluation.md#results-gemma4e2b-it-qat-8-december-2026).
- **Citation relevance is not checked at run time.** A citation is a real retrieved chunk; whether it supports the claim is not verified when answering. In the evaluation, 109 of 117 citations were labelled as supporting the answer.
- **Follow-ups have one unvalidated evaluation.** 25 draft cases, one run, every label Claude's: [followup-evaluation.md](followup-evaluation.md). 17 of 25 rewrites were labelled faithful. The rewrite can leave a reference unresolved, drop part of a question, reword a question that was already complete, or change its language. Nothing measures what a wrong earlier answer does to the next question. A follow-up also costs an extra model call.
- **Declining depends on the model.** Retrieval always supplies its nearest chunks, and the baseline showed that unanswerable questions retrieve plausible near-misses.
- **Retrieval limits carry over.** English questions about the French school document often retrieve poor evidence (see [knowledge-evaluation.md](knowledge-evaluation.md)); generation cannot repair that.
- **One language for the declining message.** It is English even for a French question.
- **No streaming of answer text.** `answer()` answers each question whole and on its own. Conversations are handled around it (see [Follow-up questions](#follow-up-questions)), and the API reports the stages of an answer, never its text, while it is written (see [api.md](api.md#post-askevents)).
- **Slow in the worst case.** Up to three model calls per question.
- **Not all of the generation package was brought in.** Its evaluation harness and benchmark scripts were left out; see `src/aipm_generation/NOTICE.md`.
