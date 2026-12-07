# Retrieval

Retrieval takes a question and returns the five most relevant chunks with their source metadata. The algorithms and parameters are frozen; see `docs/benchmark.md` for the measured results and exact settings.

## Using it

```python
from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline

SessionLocal = create_session_factory(create_database_engine())
pipeline = build_retrieval_pipeline(SessionLocal)

for chunk in pipeline.retrieve("What is greedy decoding?"):
    print(chunk.document_id, chunk.page, chunk.text[:80])
```

`build_retrieval_pipeline` loads the embedding model and the cross-encoder, so build it once and reuse it. Pass `embedding_model=` and `cross_encoder=` to supply models that are already loaded.

Each `RetrievedChunk` has `chunk_id`, `text`, `page`, `chunk_index`, `document_id`, `title`, `version_id`, `version_number`, `source`, `source_type`, `collection`, `attribution` and `usage_conditions`. `source_type` and `collection` come from the chunk's document; `collection` is `None` for a project file. They are returned for display and for the planned search filters; retrieval itself does not filter on them. `page` is the page number for a PDF, the sheet position for an Excel file, and `None` for a Word file. Each chunk also has `attribution` and `usage_conditions`, taken from its document and `None` where nothing was recorded; show them wherever a result is presented.

An empty question or `k <= 0` raises `ValueError`. An empty database returns an empty list.

## Stages

1. **Vector search.** The question is embedded with `all-MiniLM-L6-v2` and compared by cosine distance against stored chunk embeddings in PostgreSQL. Top 20.
2. **BM25.** A keyword score computed in memory over all searchable chunks. Top 20, excluding chunks with no matching term.
3. **Reciprocal Rank Fusion.** Each chunk scores `1 / (60 + rank)` in each list it appears in; scores are summed with equal weights. Top 20.
4. **Cross-encoder reranking.** `ms-marco-MiniLM-L-6-v2` scores each (question, chunk) pair and the five highest are returned.

Each stage is also available on its own as `pipeline.vector`, `pipeline.bm25`, `pipeline.hybrid` and `pipeline.reranked`. They take `(question, k)` and return chunk IDs, which is the shape the evaluator expects.

## What is searched

Only the newest version of each document. When a document is re-ingested with new content, its old chunks stop appearing in both vector and BM25 results. The rule is defined once, in `LATEST_VERSION_FILTER` in `retrieval/chunks.py`, and used by both queries.

`build_retrieval_pipeline(..., approved_only=True)` adds a second condition: only documents whose `approved` flag is set. It is applied in the same place, before anything is scored, and does not change ranking. With it set, `retrieve` also re-checks approval and latest version in the database when it resolves the final chunk IDs, and the pipeline's `approved_only` attribute is `True`. It is off by default, so the benchmark and the evaluations are unaffected; the PM Assistant turns it on (see [assistant.md](assistant.md)).

## BM25 index freshness

The BM25 index is a snapshot built from the database. It can go stale when documents are ingested after it was built.

- `pipeline.retrieve()` runs one small query per call that counts the searchable chunks and reads their highest ID. If either differs from the snapshot, the index is rebuilt before retrieving.
- `pipeline.refresh()` rebuilds unconditionally.
- `pipeline.bm25(question, k)` called directly never touches the database and uses whatever snapshot it has.

A rebuild reads and tokenizes every searchable chunk. For the current 502 chunks this is fast; it grows linearly with the corpus.
