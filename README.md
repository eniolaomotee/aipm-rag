# Project Management AI Assistant

A retrieval-augmented generation system for documents, built on PostgreSQL and pgvector. It ingests PDF, Word and Excel files, and retrieves the passages most relevant to a question using vector search, BM25, rank fusion and a cross-encoder reranker.

Ingestion and retrieval are built and benchmarked. A PM Assistant that answers from the knowledge corpus with cited sources is built and tested with a scripted model. Its answers have been evaluated once with a real model, the small `gemma4:e2b-it-qat`: about half of the answerable questions were answered correctly and in full, and most of the labels behind that figure are not human-validated. See [docs/generation-evaluation.md](docs/generation-evaluation.md#results-gemma4e2b-it-qat-8-december-2026). An HTTP API serves it; see [docs/api.md](docs/api.md). To call the scheduler from your own code, start with [docs/developer-api.md](docs/developer-api.md). A web interface for it is in [frontend/](frontend/README.md); it runs on mock data by default and has not yet been run against the live API. See [docs/architecture.md](docs/architecture.md) for status.

## Setup

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and PostgreSQL 15 or newer with the [pgvector](https://github.com/pgvector/pgvector) extension available.

1. Install dependencies:

   ```
   uv sync
   ```

2. Create two databases, one for data and one for tests, and enable pgvector in both:

   ```
   createdb aipm_rag
   createdb aipm_rag_test
   psql -d aipm_rag -c "CREATE EXTENSION vector;"
   psql -d aipm_rag_test -c "CREATE EXTENSION vector;"
   ```

   `CREATE EXTENSION` needs a PostgreSQL superuser; add `-U postgres` (or another superuser) if your own role is not one. The knowledge corpus uses a third database, `aipm_rag_knowledge`, created the same way and migrated with `DB_NAME=aipm_rag_knowledge uv run alembic upgrade head`.

   The HTTP API stores what it keeps in a separate database with its own migrations, and its tests need an empty one. Neither needs pgvector; see [docs/app-database.md](docs/app-database.md):

   ```
   createdb aipm_rag_app
   createdb aipm_rag_app_test
   uv run alembic -c alembic_app.ini upgrade head
   ```

3. Create a `.env` file in the project root:

   ```
   DB_HOST=localhost
   DB_PORT=5432
   DB_NAME=aipm_rag
   DB_USER=your_user
   DB_PASSWORD=your_password
   ```

4. Create the tables:

   ```
   uv run alembic upgrade head
   ```

## First run

Source documents are not in the repository. Put a PDF in `data/samples/` and set its path, a `document_id` and its metadata (title, source type, collection, approval) in `scripts/ingest_sample.py`.

```
uv run python -m scripts.ingest_sample    # prints the new version ID
```

Put that version ID in `scripts/embed_sample.py`, then:

```
uv run python -m scripts.embed_sample
```

Those two scripts are the original PDF path. To ingest a PDF, Word or Excel file from your own code in one step, use `ingest_shared_document`; see [docs/ingestion.md](docs/ingestion.md).

To ingest the knowledge corpus from its manifest, use `scripts/ingest_corpus.py`; see [docs/ingestion.md](docs/ingestion.md#ingesting-a-corpus-from-a-manifest). It ingests only into `aipm_rag_knowledge` and refuses every other database, including the `aipm_rag` benchmark.

Retrieve from Python:

```python
from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline

pipeline = build_retrieval_pipeline(create_session_factory(create_database_engine()))

for chunk in pipeline.retrieve("What is greedy decoding?"):
    print(chunk.page, chunk.text[:100])
```

The first run downloads the embedding and reranker models from Hugging Face.

Ask the PM Assistant a question (needs `uv sync --extra llm` and a running Ollama with the model installed; see [docs/assistant.md](docs/assistant.md)):

```
uv run python -m scripts.ask "What does a project charter contain?"
```

Serve it over HTTP (needs `uv sync --extra api --extra llm`; see [docs/api.md](docs/api.md)):

```
AIPM_AUTH_MODE=disabled uv run python -m scripts.serve   # development only; see docs/sign-in.md
uv run python -m scripts.invite block someone@example.com   # keep an address out; see docs/sign-in.md
uv run python -m scripts.sign_in_check --email you@example.edu   # check sign-in end to end
uv run python -m scripts.load_test                        # time per answer at 1, 2, 4, 8 at once; see docs/api.md
curl -s -X POST localhost:8000/ask -H 'Content-Type: application/json' -d '{"question": "What does a project charter contain?"}'
```

## Tests and evaluation

```
uv run pytest                               # needs the aipm_rag_test and aipm_rag_app_test databases
uv run python -m scripts.evaluate_all       # retrieval benchmark table
uv run python -m scripts.evaluate_knowledge --validate-only   # knowledge corpus dataset check
uv run python -m scripts.evaluate_generation validate         # generation evaluation dataset check
uv run python -m scripts.evaluate_followups validate          # follow-up evaluation cases check
AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_gemma.py -v -s   # opt-in: needs Ollama and the model
```

The evaluation dataset labels chunks of one specific book by database ID, so the benchmark only reproduces with that book ingested first into an empty database.

## Hermes Agent

Hermes is a local agent beside this API, not part of the Railway deploy. It is installed as a command-line agent against Ollama, limited to a sandbox folder, with no messaging platform connected. Its four scheduled jobs are scripts in this repository that use no model and send nothing: three drafts from a Jira project (stand-up, overdue, weekly: `python -m scripts.jira_digest`) and one of this week's critical tasks from a saved schedule (`python -m scripts.weekly_critical_digest`). Credentials are supplied outside this repository. The reproducible steps are in [docs/hermes.md](docs/hermes.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). `main` is protected: every change is a pull request that passes CI and is approved by the owner, because merging to `main` deploys to the live site.

## Documentation

**Start with [docs/project-overview.md](docs/project-overview.md)**: what exists, what the team is building for the demo, and the decisions still open.

- [Architecture](docs/architecture.md)
- [Ingestion](docs/ingestion.md)
- [Retrieval](docs/retrieval.md)
- [PM Assistant](docs/assistant.md)
- [HTTP API](docs/api.md)
- [Read-only serving role](docs/serving-role.md)
- [Sign-in by emailed link](docs/sign-in.md)
- [Which model answers](docs/model-provider.md)
- [Answers kept for identical questions](docs/answer-cache.md)
- [Monitoring](docs/monitoring.md)
- [Running several workers](docs/workers.md)
- [Deploying on one server](docs/deployment.md)
- [Deploying on Railway](docs/deployment-railway.md)
- [Prompt size and token limits](docs/prompt-size.md)
- [Application database](docs/app-database.md)
- [Sign-in and stored data: threat model](docs/auth-threat-model.md)
- [Benchmark](docs/benchmark.md)
- [Knowledge corpus evaluation](docs/knowledge-evaluation.md)
- [Generation evaluation](docs/generation-evaluation.md)
- [Follow-up evaluation](docs/followup-evaluation.md)
- [Connectors (Jira and other outside services)](docs/connectors.md)
- [Hermes Agent](docs/hermes.md)
- [Known limitations](docs/known-limitations.md)
- [Engineering decisions](docs/engineering-decisions.md)

## Known limits

PDF, DOCX and XLSX only, no OCR, answers evaluated once, with one small model and mostly unvalidated labels, and retrieval is sized for small corpora. The full list is in [docs/known-limitations.md](docs/known-limitations.md).
