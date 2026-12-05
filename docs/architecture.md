# Architecture

The system answers questions about ingested PDF documents. Ingestion and retrieval are built; generation, orchestration and the API are planned.

## Status

| Part | Status |
|---|---|
| PDF ingestion, chunking, versioning | Built |
| Embeddings in PostgreSQL (pgvector) | Built |
| Vector, BM25, hybrid and reranked retrieval | Built, benchmarked, frozen |
| Retrieval pipeline factory with chunk metadata | Built (Stage 1) |
| Generation behind an `LLMClient` interface | Planned (Stage 2) |
| RAG orchestration service | Planned (Stage 3) |
| FastAPI endpoints | Planned (Stage 4) |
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
| `identity.py` | File hashing and in-memory version bookkeeping |
| `persistence.py` | Database-backed ingestion, versioning, and embedding storage |
| `embeddings.py` | Load the embedding model, generate and validate vectors |
| `db_models.py` | SQLAlchemy tables |
| `database.py` | Engine and session factory from environment settings |
| `retrieval/vector.py` | Cosine search over stored embeddings |
| `retrieval/bm25.py` | BM25 scoring and the refreshable in-memory index |
| `retrieval/hybrid.py` | Reciprocal Rank Fusion |
| `retrieval/reranker.py` | Cross-encoder reranking |
| `retrieval/chunks.py` | Chunk text and metadata lookup, latest-version filter |
| `retrieval/pipeline.py` | Factory that assembles the frozen pipeline |
| `evaluation.py`, `evaluation_data.py` | Retrieval metrics and dataset loading |

`scripts/` holds runnable entry points for ingestion, embedding, evaluation and inspection. `alembic/` holds the migrations.

## Database

| Table | Holds |
|---|---|
| `source_documents` | One row per logical document (`document_id`, original path) |
| `document_versions` | One row per distinct file content of a document, numbered from 1 |
| `chunks` | Text passages of a version, with page and index within the page |
| `embedding_models` | Registered embedding models (name, revision, dimensions) |
| `chunk_embeddings` | One 384-dimension vector per chunk and model |

Deleting a document cascades to its versions, chunks and embeddings.

## How the pieces fit together

Every retriever is a function `(question, k) -> list of chunk IDs`. That shared shape is what lets the hybrid retriever wrap vector and BM25, the reranker wrap the hybrid, and the evaluator score any of them.

`build_retrieval_pipeline(SessionLocal)` assembles all four and returns a `RetrievalPipeline`. Its `retrieve(question)` method runs the reranked retriever and returns `RetrievedChunk` objects (text, page, document, version, source), which is what generation will consume. Models can be passed in, so tests use small fakes and the API can load each model once.

## Planned boundaries

- Generation will depend only on a list of `RetrievedChunk` and an `LLMClient` interface. It will not know how chunks were retrieved or which model provider is used.
- The orchestration service will be the only place that calls both retrieval and generation.
- The API will call the service and the ingestion functions; it will hold no retrieval or prompt logic.
