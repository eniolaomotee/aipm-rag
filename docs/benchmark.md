# Retrieval benchmark

This is the frozen retrieval baseline. Any change to a retrieval algorithm or parameter must be justified by a demonstrated defect and re-measured against this table.

## Results

Dataset: `data/evaluation/retrieval_questions_v2.json` (50 manually labelled questions, 502 chunks from one book). All metrics are at k=5 and averaged over questions.

| Retriever | Precision@5 | Recall@5 | F1@5 | MRR@5 |
|---|---:|---:|---:|---:|
| Vector | 0.3520 | 0.6637 | 0.4229 | 0.7757 |
| BM25 | 0.3720 | 0.7287 | 0.4571 | 0.8300 |
| Hybrid RRF (equal weight) | 0.3880 | 0.7377 | 0.4698 | 0.8533 |
| Hybrid + reranker | 0.4200 | 0.8032 | 0.5113 | 0.9067 |

Last verified on 2026-12-05, after the Stage 1 foundation changes, with `python -m scripts.evaluate_all`. The numbers were identical before and after those changes. They were verified again the same day after the document metadata migration was applied to the benchmark database, and were again identical; the migration left the 502 chunks and their IDs unchanged.

## Configuration

| Setting | Value |
|---|---|
| Embedding model | `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions, cosine distance) |
| BM25 | custom implementation, `k1=1.5`, `b=0.75` |
| Fusion | Reciprocal Rank Fusion, `rrf_k=60`, vector and BM25 weights both 1.0 |
| Candidate pool | top 20 from each retriever, top 20 fused candidates to the reranker |
| Reranker | `cross-encoder/ms-marco-MiniLM-L-6-v2` |
| Final results | top 5 chunks |

These values live in `RetrievalConfig` in `src/aipm_rag/retrieval/pipeline.py`. A test (`test_frozen_baseline_parameters_are_unchanged`) fails if any of them is edited.

## Correction to the earlier table

An earlier version of this table reported Hybrid RRF as 0.3760 / 0.7160 / 0.4543 / 0.8550. That row was produced by `scripts/evaluate_hybrid.py` when it used `vector_weight=2.0`, which is not the frozen configuration. The equal-weight result is the row shown above. The reranker row was always measured with equal weights and is unchanged. The script now uses equal weights.

## How to reproduce

```
python -m scripts.validate_evaluation_data   # every labelled chunk ID exists
python -m scripts.evaluate_all               # prints the table above
```

Both need the book ingested and embedded in the main database (see `docs/ingestion.md`).

## How to read the metrics

- **Recall@5** is the share of a question's relevant chunks found in the top 5. It cannot reach 1.0 for questions with more than five relevant chunks.
- **Precision@5** is the share of the top 5 that is relevant. It is capped at 0.2 for questions with a single relevant chunk, so the average looks low by construction.
- **MRR@5** is the average of 1/rank of the first relevant chunk, counting 0 when none is in the top 5.

## Limits on what the benchmark shows

- One document. Results on other documents or domains are unmeasured.
- 50 questions. Differences of a few points between retrievers are within what a handful of questions can move.
- Labels were built by pooling vector top-10 and keyword matches, then reading candidates. A retriever that surfaces a relevant chunk nobody judged is scored as wrong for it.
- Latency has not been recorded here. `scripts/benchmark_retrieval.py` measures it.
