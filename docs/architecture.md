# Architecture

The system answers questions about ingested documents. Ingestion, retrieval, generation, the adapter that joins them and the HTTP API are built.

## Status

| Part | Status |
|---|---|
| PDF ingestion, chunking, versioning | Built |
| Embeddings in PostgreSQL (pgvector) | Built |
| Vector, BM25, hybrid and reranked retrieval | Built, benchmarked, frozen |
| Retrieval pipeline factory with chunk metadata | Built (Stage 1) |
| Generation behind an `LLMClient` interface (`aipm_generation`) | Built; tested with a scripted model, and run with `gemma4:e2b-it-qat` in one evaluation |
| PM Assistant adapter, read-only serving, approved-only retrieval | Built; see [assistant.md](assistant.md) |
| HTTP API (`POST /ask`, `GET /health`, `GET /ready`) | Built; see [api.md](api.md) |
| Application database (users, conversations, messages, feedback) | Schema, migrations and role check built; the dedicated role not yet created; see [app-database.md](app-database.md) |
| Sign-in by emailed links, open to anyone with an email address or by invitation only, on every route except `/health` and the sign-in routes | Built; a real link was sent through Gmail once; see [sign-in.md](sign-in.md) |
| Conversations: create, list, read, delete one's own | Built |
| Follow-up questions within a conversation | Built; evaluated once on 25 draft cases with unvalidated labels; see [followup-evaluation.md](followup-evaluation.md) |
| Feedback: rate an answer; admin-only list without identities | Built |
| Progress events (`POST /ask/events`): stages only, never answer text | Built; checked once with the real model |
| Bounded queue, one question per user, per-user rate limit | Built; limits are proposals until the deployment hardware is chosen; see [api.md](api.md#concurrency) |
| Library: the approved documents, their attribution and terms | Built; see [api.md](api.md#get-documents) |
| Generation evaluation (answers, support, citations) | Framework built; one run with `gemma4:e2b-it-qat`; see [generation-evaluation.md](generation-evaluation.md) |
| End-to-end evaluation | Planned (Stage 5) |

## Data flow

```
PDF ── extract pages ── chunk ── store version + chunks ── embed ── store vectors
                                        (PostgreSQL)

question ─┬─ vector search (pgvector) ─┐
          └─ BM25 (in memory) ─────────┴─ RRF ── cross-encoder ── top 5 chunks
                                                                  + source metadata
```

## Modules

All code is under `src/aipm_rag/`.

| Module | Responsibility |
|---|---|
| `ingestion.py` | Extract PDF pages, split into chunks, validate both |
| `extraction.py` | Extract Word and Excel files; choose the extractor by file type |
| `ingestion_service.py` | Ingest, re-ingest and delete shared documents in one transaction |
| `identity.py` | File hashing and in-memory version bookkeeping |
| `persistence.py` | Database-backed ingestion, versioning, and embedding storage |
| `embeddings.py` | Load the embedding model, generate and validate vectors |
| `db_models.py` | SQLAlchemy tables |
| `database.py` | Engine and session factory from environment settings |
| `retrieval/vector.py` | Cosine search over stored embeddings |
| `retrieval/bm25.py` | BM25 scoring and the refreshable in-memory index |
| `retrieval/hybrid.py` | Reciprocal Rank Fusion |
| `retrieval/reranker.py` | Cross-encoder reranking |
| `retrieval/chunks.py` | Chunk text and metadata lookup, latest-version and approved-document filters |
| `retrieval/pipeline.py` | Factory that assembles the frozen pipeline |
| `evaluation.py`, `evaluation_data.py` | Retrieval metrics and dataset loading |
| `serving.py` | Read-only access to `aipm_rag_knowledge`, restricted to approved documents |
| `assistant.py` | Retrieve, generate, check citations, build sources |
| `api.py` | The HTTP API: request and response shapes, error codes, readiness |
| `app_models.py` | Tables of the application database: users, conversations, messages, feedback, invites, sign-in links, sessions |
| `sign_in_store.py` | Invites, single-use sign-in links and sessions, stored as hashes |
| `sign_in_email.py` | Sending the sign-in link: an interface, an SMTP sender, and a development sender that writes the link to the log |
| `app_database.py` | Access to the application database: refused names, the application role's check, the readiness check |
| `app_store.py` | What the API reads and writes in the application database, scoped to the owner; the one exception is the admin's feedback list, which selects no identity |
| `api_conversations.py` | The conversation routes |
| `api_saved_schedules.py`, `saved_schedule_store.py` | Saved schedules: a schedule's input kept in the owner's account, checked by `schedule.py` before it is stored. [schedules.md](schedules.md). |
| `api_feedback.py` | The feedback routes and the admin check |
| `api_library.py` | `GET /documents`, admins only: one read-only query over the knowledge database |
| `api_queue.py` | Who may ask now, who waits and who is refused: slots, the queue, one question per user, the rate limit |
| `api_progress.py` | Progress events: stages observed around the model client, and an Ollama client that reports the first token |
| `followup.py` | Rewrites a follow-up into a self-contained question, then answers it as a first question |
| `auth.py` | Sign-in: whose session a request carries, and with which role |
| `model_provider.py` | Which model answers: Ollama, or any provider with an OpenAI-compatible API, chosen by a setting |
| `answer_cache.py` | Answers to identical first questions, kept in the application database and given again without a model call |
| `api_metrics.py` | Counts and timings of what the server has done, and the admin-only route that reports them |
| `shared_limits.py` | The question queue and the limits kept in the application database, for several workers |
| `api_sign_in.py` | The routes: ask for a link, exchange it, sign out, and manage invites; the limits on asking |
| `connectors/` | Outside services on the user's behalf: the connector interface, the argument check, which connectors are on (`AIPM_CONNECTORS`), and what a model's request to use one does: a read runs, a write waits for confirmation. See [connectors.md](connectors.md) |
| `workflows.py` | Guided workflows in a conversation: the fixed questions, reading a conversation's state from its stored answers, the note on a reply and the result. [workflows.md](workflows.md). |
| `draft_plan.py` | A draft task list from a description: the model proposes, `schedule.py` checks and schedules. [schedules.md](schedules.md). |
| `schedule.py` | The critical path method: checks a task list and computes dates, slack and the critical path. No model, no database. [schedules.md](schedules.md). |
| `connector_answer.py` | A connected user's question: the model leaves it to the documents, reads from a connector and answers, or proposes a write |
| `connectors/atlassian_oauth.py` | Atlassian's OAuth 2.0: the authorize address, the code exchange, the rotating renewal and the list of sites. Three fixed addresses; fixed-text failures. |
| `connector_store.py` | Each user's connector credentials, sealed with `AIPM_CONNECTOR_KEY`, and the proposed actions, scoped to the owner; claiming an action to run it once |
| `api_connectors.py` | The routes: list connectors, connect and forget one, read, confirm and cancel an action |
| `aipm_generation/` (separate package) | Prompt, model client, output validation; see its `NOTICE.md` |

`scripts/` holds runnable entry points for ingestion, embedding, evaluation and inspection. `alembic/` holds the migrations.

## Database

| Table | Holds |
|---|---|
| `source_documents` | One row per logical document: `document_id`, original path and the document metadata below |
| `document_versions` | One row per distinct file content of a document, numbered from 1 |
| `chunks` | Text passages of a version, with page and index within the page. `page` is the page number for a PDF, the sheet position for an Excel file, and empty for a Word file |
| `embedding_models` | Registered embedding models (name, revision, dimensions) |
| `chunk_embeddings` | One 384-dimension vector per chunk and model |

Deleting a document cascades to its versions, chunks and embeddings.

### Document metadata

Metadata is stored once per document, on `source_documents`. Versions and chunks reach it through their document, so a new version of a file keeps the same metadata.

| Column | Meaning |
|---|---|
| `title` | Display name. Required, with at least one non-whitespace character. |
| `source_type` | One of `school`, `general`, `template`, `approved_faq`, `project_file`. |
| `collection` | `school` or `general` for shared documents; empty for project files. |
| `approved` | Whether the document is eligible for retrieval within its scope. Required, with no default. |
| `project_id`, `user_id` | The owning project and user of a project file; both empty for shared documents. |
| `attribution` | The ownership or authorship notice as the source states it. Optional. |
| `usage_conditions` | The source's stated terms of use, and separately the project's basis for using it. Optional. |

Check constraints allow exactly two shapes:

- **Shared document:** has a collection, has no owner, and is not a `project_file`.
- **Project file:** has both `user_id` and `project_id`, has no collection, and is a `project_file`.

A title is unique within one user's project (a partial unique index on `user_id, project_id, title`). Shared documents may repeat titles.

`attribution` and `usage_conditions` are returned with every retrieved chunk so a result can always show where its text came from and on what terms. They are recorded, not enforced: nothing in the system blocks a use that the conditions forbid. `approved` means approved for retrieval under the project's corpus policy; it is not a statement about copyright or about whether the content is current.

By default retrieval does not filter on any of these columns, which is how the benchmark and the evaluations run. The assistant builds its pipeline with `approved_only=True`, which keeps unapproved documents out of the candidates. Filtering by the other columns, and keeping project files out of shared searches, is not built.

## How the pieces fit together

Every retriever is a function `(question, k) -> list of chunk IDs`. That shared shape is what lets the hybrid retriever wrap vector and BM25, the reranker wrap the hybrid, and the evaluator score any of them.

`build_retrieval_pipeline(SessionLocal)` assembles all four and returns a `RetrievalPipeline`. Its `retrieve(question)` method runs the reranked retriever and returns `RetrievedChunk` objects (text, page, document, title, version, source). The assistant passes their IDs and text to generation and keeps the rest to describe the sources. Models can be passed in, so tests use small fakes and the API can load each model once.

## Boundaries

- Generation depends only on a list of `{chunk_id, text}` and an `LLMClient` interface. It does not know how chunks were retrieved or which model provider is used.
- `assistant.py` is the only place that calls both retrieval and generation.
- `api.py` calls the assistant and holds no retrieval or prompt logic. It has no ingestion route: the corpus is admitted only by `scripts/ingest_corpus.py`, and a running server picks up what was ingested from the database.
