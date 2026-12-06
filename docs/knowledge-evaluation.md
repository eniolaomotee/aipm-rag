# Knowledge corpus evaluation

How retrieval is evaluated on the PM knowledge corpus in `aipm_rag_knowledge`. This is separate from the V2 benchmark in [benchmark.md](benchmark.md): different database, different dataset, different scripts. Nothing here reads or changes the V2 data, scripts or results.

Status: the framework and the v1 question dataset (`data/evaluation/knowledge_questions_v1.json`) exist. No baseline has been run on it yet.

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
