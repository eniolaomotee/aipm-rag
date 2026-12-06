# Knowledge corpus evaluation

How retrieval is evaluated on the PM knowledge corpus in `aipm_rag_knowledge`. This is separate from the V2 benchmark in [benchmark.md](benchmark.md): different database, different dataset, different scripts. Nothing here reads or changes the V2 data, scripts or results.

Status: the framework, the v1 question dataset (`data/evaluation/knowledge_questions_v1.json`) and a first baseline (`data/evaluation/results/knowledge_baseline_v1.json`) exist. The numbers are in [Baseline results](#baseline-results-v1).

## Running it

```
python -m scripts.evaluate_knowledge --print-fingerprint   # fingerprint of the indexed corpus
python -m scripts.evaluate_knowledge --validate-only       # check the dataset against the corpus
python -m scripts.evaluate_knowledge --output results.json # evaluate the four retrievers
```

`--dataset <path>` selects another dataset file; the default is `data/evaluation/knowledge_questions_v1.json`.

The four retrievers are the frozen ones from `build_retrieval_pipeline`: vector, BM25, hybrid RRF, and hybrid RRF with the cross-encoder, each asked for its top 5. Their signatures and parameters are not changed by the evaluation.

## Safety

The runner:

- always targets `aipm_rag_knowledge`. There is no command-line option or environment variable for the database, and `DB_NAME` is not used;
- refuses `aipm_rag`, which holds the V2 benchmark, even if code names it as the target;
- refuses a dataset that names a different database;
- connects with `default_transaction_read_only=on`, so PostgreSQL itself rejects any write, and confirms `current_database()` and the read-only setting before doing anything else;
- never creates, migrates, ingests, deletes or updates anything;
- checks, before any retrieval, that the corpus fingerprint matches, that every chunk has an embedding for the frozen embedding model, and that every labelled position resolves to a chunk.

Any failed check prints what is wrong and exits with status 2 without evaluating.

## Dataset format

One JSON object:

```json
{
  "dataset": "knowledge_questions_v1",
  "corpus": {
    "database": "aipm_rag_knowledge",
    "documents": 42,
    "chunks": 193,
    "chunk_size": 300,
    "overlap": 50,
    "fingerprint_sha256": "<64 hex characters>"
  },
  "questions": [
    {
      "id": "kq001",
      "question": "…",
      "category": "general",
      "question_type": "fact",
      "language": "en",
      "answerable": true,
      "expected_answer": "The evidence, described in the labeller's own words.",
      "relevant_documents": ["pm-general/example"],
      "relevant_chunks": [
        {"document_id": "pm-general/example", "page": null, "chunk_index": 1}
      ],
      "rationale": "Why these chunks hold the evidence, in the labeller's own words."
    }
  ]
}
```

| Field | Rule |
|---|---|
| `id` | Unique. Every result is keyed by it, never by the question text. |
| `question` | Unique, non-empty. |
| `category` | `school`, `general`, `template`, `multi_evidence` or `unanswerable`. |
| `question_type` | `fact`, `definition`, `procedure`, `comparison` or `locate`. |
| `language` | `en` or `fr`. |
| `answerable` | `true` or `false`. It is `false` exactly for the `unanswerable` category. |
| `expected_answer`, `rationale` | Non-empty, written in the labeller's own words. No passages copied from the documents. |
| `relevant_chunks` | Positions: `document_id`, `page` (page for a PDF, sheet position for Excel, `null` for Word) and `chunk_index`. At least one for an answerable question, at least two for `multi_evidence`, none for an unanswerable one. |
| `relevant_documents` | Exactly the documents of the relevant chunks, so a document hit and a chunk hit are judged against the same evidence. Empty for an unanswerable question. |

Relevant chunks are positions, not database IDs. They are resolved to chunk IDs each time an evaluation runs, against the latest version of each document, so the labels survive a re-ingestion that assigns new IDs. A position that matches no chunk is an error.

Validation reports every problem at once and needs no database.

## Corpus fingerprint

The dataset is only valid for the corpus it was labelled on. The fingerprint identifies that corpus as it is actually indexed, not only the original files.

**What is covered.** For the latest version of every document (which is what retrieval searches):

- every document ID and its version's content hash;
- every chunk's document, page and chunk index;
- the SHA256 of every chunk's stored text;
- the number of documents and the number of chunks;
- the chunking configuration: chunk size and overlap.

**What is left out, on purpose:** database chunk IDs, version IDs and timestamps. The same files ingested again with the same chunking give the same fingerprint.

**Procedure.**

1. Read every chunk of the latest version of every document.
2. Hash each chunk's text: SHA256 of the text exactly as stored, encoded as UTF-8, as lowercase hex. No trimming or other normalisation.
3. Build this object:

   ```json
   {
     "format": "aipm-rag-corpus-fingerprint-v1",
     "chunk_size": 300,
     "overlap": 50,
     "document_count": 42,
     "chunk_count": 193,
     "documents": [["<document_id>", "<content_hash>"], …],
     "chunks": [["<document_id>", <page or null>, <chunk_index>, "<text sha256>"], …]
   }
   ```

   `documents` is sorted by document ID. `chunks` is sorted by document ID, then chunks without a page before chunks with one, then page, then chunk index.
4. Serialise it as JSON with keys sorted, separators `,` and `:` with no spaces, and non-ASCII characters written as themselves.
5. The fingerprint is the SHA256 of that text encoded as UTF-8, as lowercase hex.

The chunk size and overlap come from the dataset's `corpus` block. The database does not record how a chunk was produced, so the configuration is a declared value: changing it changes the fingerprint, and the text hashes detect any corpus actually chunked differently.

If the fingerprint does not match, the runner refuses to score and says whether the document count or chunk count differs, or that the counts match and something inside changed.

`tests/test_knowledge_evaluation.py` pins the procedure with a hand-written example and checks that changing a chunk's text, index or page, removing a chunk, changing a content hash, adding a version or a document, or changing the chunking configuration each produces a different fingerprint.

## Metrics

All metrics are at k = 5 and are averaged over the **answerable questions only**.

| Metric | Meaning |
|---|---|
| Precision@5 | Share of the retrieved chunks that are labelled relevant. |
| Recall@5 | Share of the labelled relevant chunks that were retrieved. |
| F1@5 | Harmonic mean of the two. |
| MRR@5 | Mean of 1 / rank of the first relevant chunk; 0 when none is in the top 5. |
| Chunk hit rate@5 | Share of answerable questions with at least one labelled relevant chunk in the top 5. The evidence was found. |
| Document hit rate@5 | Share of answerable questions with at least one top-5 chunk from a labelled relevant document. The right document was found. |

Precision, recall, F1 and reciprocal rank are computed by the V2 function `evaluate_query`, so they mean the same in both benchmarks. As there, precision divides by the number of chunks actually returned.

**Document hit is not evidence hit.** A retriever can return a chunk from the right document that does not contain the answer. That counts as a document hit and not as a chunk hit. A chunk hit always implies a document hit. The two rates are reported side by side, overall and per category, and should never be merged into one "accuracy" figure.

**Reading precision.** A question with one relevant chunk can score at most 0.2 on precision@5. Many documents in this corpus are a single chunk, so recall, MRR and the hit rates are the informative numbers.

Results are reported overall, per category, and per question keyed by question ID.

## Results file

`--output <path>` writes everything the run produced as JSON. It holds no question text and no chunk text.

For each of the four retrievers:

- `summary` and `by_category`: the averages above.
- `per_question`, keyed by question ID: the six per-question values, `relevant_chunk_ids` with `relevant_positions`, and `retrieved_chunk_ids` with `retrieved_document_ids` and `retrieved_positions`, all in rank order.
- `unanswerable`, keyed by question ID: the retrieved IDs, documents and positions, and no score.
- `latency` and a `latency_seconds` on every question.

**Positions.** A position is `{document_id, page, chunk_index}`, the same form the dataset's labels use. Chunk IDs belong to one ingestion; positions stay meaningful if the corpus is ingested again. They come from the same corpus snapshot that resolves the labels. The run is refused, before any retrieval, if a chunk ID appears twice in the snapshot or two chunks share a position, and it is refused if a retrieved or relevant chunk has no position.

**Latency.** Each retriever call is timed with `time.perf_counter`, and the file gives the mean, median and maximum per retriever over all 40 questions.

- Loading the two models and building the BM25 index happen before the first call and are **not** included.
- The first calls include model warm-up.
- Hybrid RRF calls vector search and BM25 itself, and the reranker calls Hybrid RRF itself, so their times include those stages.
- These are wall-clock times from one pass on one machine. They show the relative cost of the stages, not a performance guarantee.

The timer wraps the retriever from outside. The retrievers, the order in which they are called and the scores are unchanged; a test compares the runner's results with the evaluator's own.

**What produced the results** (`run`, `k`, `retrieval_configuration`, `corpus_fingerprint_sha256`):

| Field | Content |
|---|---|
| `git_commit`, `git_working_tree_clean` | The commit of the code that ran, and whether the working tree matched it. |
| `dataset_sha256` | SHA256 of the dataset file's bytes. |
| `python`, `platform`, `packages` | Python version, operating system and architecture, and the versions of sentence-transformers, transformers, torch, huggingface-hub, numpy, sqlalchemy, pgvector and psycopg. |
| `postgresql`, `pgvector_extension` | Server and extension versions. |
| `embedding_model`, `cross_encoder` | Model identifier, the snapshot revision the library actually loaded, and the device it ran on. |

No file path, host name, user name, credential or environment value is recorded.

The model revisions are recorded, not pinned: the code loads the embedding model at `main` and the cross-encoder at its default revision, as the V2 benchmark does. A run on another machine can therefore load a different snapshot; the recorded revision shows whether it did. Scores from different devices (CPU, GPU) can differ in the last decimal places, which can reorder near-ties.

## Unanswerable questions

Questions the corpus cannot answer are kept in the dataset with `answerable: false` and no relevant chunks or documents.

- They are excluded from every average and every category breakdown.
- The runner still retrieves for them and records, per question ID, which chunks and documents came back, for later inspection.
- No score is given. Retrieval always returns its top 5 and returns no relevance scores, so these results say nothing about whether the system would decline to answer. There is no abstention mechanism yet, calibrated or otherwise, and the output says so.

## Sampling rules for the v1 dataset

The dataset has 40 questions: 32 answerable and 8 unanswerable.

| Category | Questions |
|---|---:|
| General PM documents | 14 |
| Templates | 8 |
| School document | 6 |
| Multiple chunks or documents (`multi_evidence`) | 4 |
| Unanswerable | 8 |

- At most 4 questions may have the same document among their relevant documents.
- **Exception:** the corpus contains one school document, and it has 6 questions, 3 asked in French and 3 in English. Results for the `school` category therefore describe that one French document, not school documents in general.
- At least 25 of the 42 documents should be covered.

As written, v1 has relevant chunks in 26 of the 42 documents and labels 53 chunk positions: 15 questions have one relevant chunk, 13 have two and 4 have three. The answerable questions are 11 facts, 8 procedures, 6 comparisons, 5 definitions and 2 that ask where something is recorded. `tests/test_knowledge_dataset.py` checks the counts and the per-document limits from the file alone.

The three English school questions are answered by French text, so they also measure cross-language retrieval. One further question in French is among the unanswerable ones.

The unanswerable questions are near-misses: each asks about something the corpus names (an abbreviation, a column heading, a document it refers to) without giving enough to answer. Their `rationale` says what is missing and how the absence was checked.

## Labelling principles

- Labels are made by reading the chunks, not from what a retriever returns.
- A chunk is relevant only if it contains evidence that answers the question or materially contributes to the answer. Being in the right document is not enough.
- Where the same evidence appears in several chunks (overlapping chunks, duplicated text across documents), every such chunk is labelled.
- `expected_answer` and `rationale` are written in the labeller's own words.

For v1, every chunk of the indexed corpus was read before any question was written. For each question, the labelled chunks were chosen by reading, and plain keyword searches over the chunk text were then used to look for the same evidence elsewhere (overlapping neighbours, near-identical forms in two documents). No retriever was run at any point, so the labels cannot favour one. A rationale also names nearby chunks that were considered and left out, and why.

The dataset holds no passages from the corpus. It was checked for runs of consecutive words shared with any chunk; the longest are short lists of terms that an answer has to name.

## Baseline results (v1)

The four frozen retrievers, measured once on the v1 dataset with no change to any algorithm, parameter or model. The full output is `data/evaluation/results/knowledge_baseline_v1.json`.

This is a baseline to compare later changes against. It does not show that retrieval is ready for production use, and it does not show that retrieval works across languages.

### Overall

32 answerable questions, top 5.

| Configuration | P@5 | R@5 | F1@5 | MRR@5 | Chunk hit | Doc hit |
|---|---:|---:|---:|---:|---:|---:|
| Vector | 0.2500 | 0.8125 | 0.3713 | 0.6937 | 0.9062 | 1.0000 |
| BM25 | 0.2438 | 0.7708 | 0.3586 | 0.7344 | 0.8750 | 0.9062 |
| Hybrid RRF | 0.2500 | 0.8021 | 0.3690 | 0.7016 | 0.9062 | 0.9688 |
| Hybrid + reranker | 0.2687 | 0.8646 | 0.3973 | 0.8594 | 0.9688 | 0.9688 |

Hybrid RRF with the reranker is the best configuration on every metric except document hit rate, where vector search reaches the right document for all 32 questions. Unlike on the V2 benchmark, hybrid RRF without the reranker does not beat vector search; the school category below is why.

**A reference point for precision.** The dataset labels 53 positions across the 32 answerable questions. Every retriever returned five chunks for every question in this run, so 160 chunks were scored per retriever. If all 53 labelled chunks had been returned, mean P@5 would have been 53 / 160 ≈ 0.33. That figure holds for this dataset and for runs that return five chunks per question. It is not a general ceiling: precision divides by the number of chunks actually returned, so a retriever that returned fewer could score higher.

### By category

| Category (questions) | Configuration | P@5 | R@5 | F1@5 | MRR@5 | Chunk hit | Doc hit |
|---|---|---:|---:|---:|---:|---:|---:|
| General (14) | Vector | 0.3000 | 0.8690 | 0.4328 | 0.7286 | 0.9286 | 1.0000 |
| | BM25 | 0.2714 | 0.7738 | 0.3912 | 0.7440 | 0.9286 | 1.0000 |
| | Hybrid RRF | 0.3000 | 0.8690 | 0.4328 | 0.6869 | 1.0000 | 1.0000 |
| | Hybrid + reranker | 0.3000 | 0.8810 | 0.4354 | 0.9167 | 1.0000 | 1.0000 |
| Templates (8) | Vector | 0.2250 | 0.9375 | 0.3571 | 0.6771 | 1.0000 | 1.0000 |
| | BM25 | 0.2500 | 1.0000 | 0.3929 | 1.0000 | 1.0000 | 1.0000 |
| | Hybrid RRF | 0.2250 | 0.9375 | 0.3571 | 0.9375 | 1.0000 | 1.0000 |
| | Hybrid + reranker | 0.2250 | 0.9375 | 0.3571 | 0.9375 | 1.0000 | 1.0000 |
| School (6) | Vector | 0.1667 | 0.6667 | 0.2619 | 0.5972 | 0.8333 | 1.0000 |
| | BM25 | 0.1000 | 0.5000 | 0.1667 | 0.3750 | 0.5000 | 0.5000 |
| | Hybrid RRF | 0.1000 | 0.5000 | 0.1667 | 0.4167 | 0.5000 | 0.8333 |
| | Hybrid + reranker | 0.1667 | 0.7500 | 0.2698 | 0.6389 | 0.8333 | 0.8333 |
| Multi-evidence (4) | Vector | 0.2500 | 0.5833 | 0.3482 | 0.7500 | 0.7500 | 1.0000 |
| | BM25 | 0.3500 | 0.7083 | 0.4643 | 0.7083 | 1.0000 | 1.0000 |
| | Hybrid RRF | 0.3500 | 0.7500 | 0.4732 | 0.7083 | 1.0000 | 1.0000 |
| | Hybrid + reranker | 0.4000 | 0.8333 | 0.5357 | 0.8333 | 1.0000 | 1.0000 |

The school category has three questions in French and three in English, all answered by the same French document:

| School questions | Vector | BM25 | Hybrid RRF | Hybrid + reranker |
|---|---|---|---|---|
| French (kq023–kq025): mean recall, chunk hits | 1.00, 3 of 3 | 1.00, 3 of 3 | 1.00, 3 of 3 | 1.00, 3 of 3 |
| English (kq026–kq028): mean recall, chunk hits | 0.33, 2 of 3 | 0.00, 0 of 3 | 0.00, 0 of 3 | 0.50, 2 of 3 |

With three questions per row, these describe one document and should not be read as rates.

Questions with no labelled chunk in the top 5: vector kq002, kq026, kq031; BM25 kq001, kq026, kq027, kq028; hybrid RRF kq026, kq027, kq028; hybrid with the reranker kq027 only.

### Latency

Median time per retriever call over the 40 questions:

| Configuration | Median |
|---|---:|
| Vector | 9.6 ms |
| BM25 | 2.3 ms |
| Hybrid RRF | 12.8 ms |
| Hybrid + reranker | 350.5 ms |

These come from one pass on one laptop, with both models on the Apple GPU (`mps:0`), over a 193-chunk corpus. They show the relative cost of the stages and are not a production latency guarantee. The caveats under [Results file](#results-file) apply: model loading and BM25 index construction are excluded, the first calls include warm-up (which is why the medians are quoted and not the means), and the hybrid and reranker times include the stages they call.

### What the failures show

After the baseline, six questions were retrieved for again at the same commit, with the intermediate rankings and cross-encoder scores printed, to see where evidence was lost. The stage rankings matched the saved results for every retriever. The scores quoted below come from that inspection; the results file holds rankings only. Nothing in the dataset, the results or the retrieval code was changed as a result.

1. **English questions against the French school document are the main weakness.** The three questions above account for three of BM25's four misses, all three of hybrid RRF's, and the reranker's only one.
2. **BM25 finds no evidence for them.** No word of two of the questions occurs anywhere in the school document, and for the third only "a" and "on" do, in chunks that are not labelled. Every labelled chunk scores zero, and BM25 drops zero-score chunks. BM25 has no stopword list, so it still returns 20 English chunks that match on common words.
3. **RRF fusion can push useful vector candidates down.** When the vector and BM25 lists share few chunks (1 to 4 of 20 for these questions), equal-weight fusion interleaves them, and a chunk at vector rank r lands near hybrid rank 2r. Only about the first ten vector results then reach the 20-chunk candidate pool.
4. **The cross-encoder only reranks the hybrid candidate pool.** It scores each (question, chunk text) pair for the 20 chunks hybrid RRF returns and keeps the best five. It does not search the corpus and cannot return a chunk that is not in the pool. Two labelled chunks for these questions, at vector ranks 40 and 50, never entered the pool.
5. **kq027: the evidence enters the pool and falls outside the top five.** One labelled chunk is at vector rank 4 and hybrid rank 8, and the reranker places it 7th. The cross-encoder scored every candidate for the three English school questions between −9.8 and −11.5, labelled chunks included, where clearly relevant same-language pairs scored +1.7 to +3.6. In that band, differences of less than 0.1 decide the order.
6. **kq003: reranking loses one labelled chunk.** All three labelled chunks are in hybrid RRF's top five. The reranker moves one from hybrid rank 4 to rank 6, behind three chunks of the same document that carry stage headings, so recall falls from 1.00 to 0.67. This follows from the scores alone; no filter or deduplication is involved. The chunk that answers the question on its own stays at rank 1.
7. **kq026: reranking can also recover evidence.** The labelled chunk is at vector rank 9 and hybrid rank 16, outside every earlier top five, and the reranker moves it to rank 2. It was promoted from within the pool, not found by a new search.
8. **The unanswerable questions do not show abstention.** For each of them the reranker's first result is a chunk from the near-miss source the question was written around, so the near-misses work as distractors. Retrieval still returns five chunks for every question and discards its scores, so this run says nothing about whether the system would decline to answer.

Why the cross-encoder and the embedding model behave this way across languages was not tested. Both are presumed to have been trained mainly on English text; that is a likely explanation, not a finding.

**kq003, page 5, chunk 1.** The inspection raised this chunk as possibly relevant: it says the paper's four stages are outlined below and carries the first stage heading. It was reviewed and stays unlabelled. It gives supporting context and cannot answer the question by itself, since it names one stage as a stage and never mentions the last one. The dataset's rationale for kq003 had already considered and excluded it, so the inspection overstated it as an open question. The labels are unchanged.

### Reproducing it

| | |
|---|---|
| Dataset SHA256 | `fa09355822aceca8334cd892a9cde2ede7e93f80b25f6f19ed683357bcd96e31` |
| Corpus fingerprint | `603d5f45c9cc63a80e27d6b95badf9ae967b4a7167870cb035452ed4d77e55b2` |
| Runner commit | `f57fa11` |
| Python | 3.12.8, on macOS arm64 |
| PostgreSQL, pgvector extension | 16.15, 0.8.7 |
| Embedding model snapshot | `sentence-transformers/all-MiniLM-L6-v2` at `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` |
| Cross-encoder snapshot | `cross-encoder/ms-marco-MiniLM-L-6-v2` at `233902d25c440f23af6f7d6e94d2946bac0bee0a` |
| Device | `mps:0` for both models |

Library versions are in the results file.

- **The working tree was not clean.** The file records `git_working_tree_clean: false`. The only difference from the commit was an uncommitted import-order change in `src/aipm_rag/db_models.py`, unrelated to retrieval and evaluation.
- **A second run gave the same rankings.** All 160 retriever-question results (4 retrievers × 40 questions) were compared: ranked chunk IDs, positions, documents, per-question scores and averages were identical. Only the latency values differed.
- **Nothing was written.** Row-level snapshots of `aipm_rag` and `aipm_rag_knowledge` taken before and after the run were identical, and the V2 datasets and results were unchanged.
