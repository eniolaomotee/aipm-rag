# Engineering decisions

A running log of decisions and their reasons. Newest first within each stage.

## Project-wide

### The retrieval baseline is frozen
Algorithms and parameters do not change unless a concrete defect is demonstrated. This keeps later measurements (generation quality, latency) comparable, and stops retrieval being tuned to the 50-question dataset. A test pins the configuration values.

### No LangChain or LlamaIndex
The pipeline is a few hundred lines of plain Python that the team wrote and benchmarked. A framework would add a dependency and hide the parts we need to measure.

### LLM provider is not chosen yet
Generation will sit behind a provider-independent `LLMClient` interface. The team's proposal is Gemma; the exact model and serving interface are to be agreed with the LLM teammate before an adapter is written.

### Abstention starts at the prompt level
The first version will instruct the model to say when the retrieved evidence is insufficient. A reranker-score threshold will be considered only if end-to-end evaluation shows the prompt rule is not enough, because a threshold needs tuning data we do not have yet.

### Initial scope is PDF and single-question RAG
DOCX support and conversation history are deferred.

## Stage 1: retrieval foundation

### Fixed the duplicate guard in `save_embeddings`
The guard selected two conditions as columns instead of filtering by them, so it reported a duplicate whenever any embedding existed. Embedding a second document always failed. The existing test passed because it ran against an empty table; the new tests embed a second document and a second model.

### Retrieval searches only the newest version of each document
Without this, re-ingesting a changed document would return both old and new text. The alternative was deleting old versions on re-ingestion; filtering was chosen because it loses no data and leaves version history available. The filter is one SQL fragment shared by vector search and BM25 so the two cannot drift apart. With one version per document it changes no results, which the benchmark re-run confirmed.

### BM25 index is an immutable snapshot that is swapped on refresh
The index was built once inside a closure and could not be updated. It is now a frozen snapshot held by a `BM25Retriever`; a refresh builds a new snapshot and replaces the old one in a single assignment, so a query running at the same time sees one complete index. Scoring code is untouched and the retriever is still called as `(question, k)`.

### Staleness is detected by a fingerprint, not only by an explicit call
`pipeline.retrieve()` compares the count and highest ID of searchable chunks with the snapshot and rebuilds on a mismatch. An explicit "refresh after ingestion" call alone would only update the process that did the ingesting; with several API workers the others would stay stale. The cost is one small query per question.

### An empty corpus returns no results instead of raising
Building the BM25 index on an empty database used to raise. The API has to be able to start before any document is ingested.

### One factory builds the pipeline
The same construction code was copied into five scripts with `model_id=1` written in. `build_retrieval_pipeline` holds the frozen parameters in one `RetrievalConfig` and looks the embedding model up by name and revision, registering it if the database is new. Models are injectable so tests run with fakes and need no downloads.

### Existing evaluation scripts were left in place
They still work. `scripts/evaluate_all.py` was added as the single command for the benchmark table. `scripts/evaluate_hybrid.py` was changed from `vector_weight=2.0` to `1.0` so it reports the frozen configuration.

### Integration tests use the test database and generated PDFs
The two-document, duplicate-ingestion and version-replacement tests create small PDFs and run against `aipm_rag_test`, so the real corpus and its chunk IDs (which the evaluation labels depend on) are never touched.

### Chunk metadata is fetched after ranking
Retrievers keep returning IDs, which the evaluator needs. Text and metadata are looked up once for the final five chunks.

## Document metadata (2026-12-05)

### Metadata lives on the document, not on versions or chunks
Title, source type, collection, approval and ownership describe the logical document and do not change when its file is replaced. Storing them once on `source_documents` avoids copying them to every chunk and keeps the chunk table, and therefore the benchmark's chunk IDs, untouched.

### `collection` is separate from `source_type`
The legacy application grouped results by collection (school, general) and labelled them by type (for example template). A template can belong to either collection, so one column cannot carry both.

### The database enforces the two valid shapes
Seven check constraints make a row either a shared document or a project file, never something in between. A project file cannot be stored with a collection or without both owners, so it cannot be mistaken for shared content even if application code has a bug. Search-time filtering is a second, independent guard and comes later.

### `approved` has no default anywhere
Neither the column nor the model nor `DocumentMetadata` supplies a value. Whoever writes a document must state whether it is approved.

### Metadata is a required argument, with every field required
`ingest_pdf` and `save_document_version` take a `DocumentMetadata`. A temporary default inside `ingest_pdf` would have been a smaller change but would have quietly labelled documents. `DocumentMetadata` does not repeat the database rules in Python; the constraints are the single definition.

### The migration backfills, then tightens
Columns are added as nullable, existing rows are filled in, and only then are NOT NULL and the constraints applied, so the migration works on a database that already holds documents. Existing documents become approved `general` documents. The title is the file name from the stored path with the directory removed, so no machine-specific path is used; a path with no file name, or one that is only whitespace, falls back to the document ID. The migration names no database and touches no other table.

### Migration tests run the real migrations
They migrate `aipm_rag_test` with Alembic instead of building tables from the models, and compare every row of the other tables before and after. `alembic/env.py` accepts a connection from the caller so the tests can never run against the database named in `.env`.

## Word and Excel extraction (2026-12-05)

### `page` means page for a PDF, sheet for Excel, and nothing for Word
A Word file has no fixed pages; where a page breaks depends on the program and printer that render it. Reporting "page 1" for every Word chunk would be false, so those chunks have no page. A sheet position is a real, stable locator, so Excel chunks keep one, and the sheet name is in the text. This was agreed before implementation.

### `chunks.page` became nullable instead of adding a second column
The alternative was to keep `page` required and add a column saying what kind of number it is. One nullable column is simpler and the rule can be stated in one sentence. The unique constraint on a chunk's position was recreated with `NULLS NOT DISTINCT` so two page-less chunks at the same index are still rejected as duplicates; without it PostgreSQL would treat every empty page as different. This needs PostgreSQL 15. The migration changes no rows, and the downgrade refuses to run while any chunk has no page rather than inventing page numbers.

### `python-docx` and `openpyxl` were added
Both formats are zipped XML with enough detail (styles, merged cells, shared strings, date encoding) that hand-written parsing would be larger and less reliable than these two small, widely used libraries. They are the same libraries the earlier application used. No framework was added.

### The text format follows the earlier application
Headings as `#` lines, table rows joined by ` | `, and a `## <sheet name>` line per sheet match how the corpus was read before, so retrieved text looks familiar to the team. Two things differ on purpose: there is no cap on rows per sheet, because a cap drops content without saying so, and an Excel file is split into one section per sheet so chunks do not mix sheets.

### A Word file is one section
Chunks never cross a section. With one section per file, the 300-word windows run across headings and paragraphs, as they would within a PDF page. Chunking by heading, as the earlier application did, would be a change to the chunking method and was not made.

### Extraction is separate from ingestion
`extract_docx`, `extract_xlsx` and `extract_document` only turn a file into sections. `ingest_pdf` is unchanged; wiring the new types into storage belongs to the ingestion service.

## Ingestion service (2026-12-05)

### Store and embed in one call, inside the caller's transaction
A version that is stored but not embedded is found by BM25 and missed by vector search. `ingest_shared_document` does both and takes a session rather than opening its own transaction, so either everything from the call is committed or nothing is. Taking a session also lets a caller ingest several files in one transaction, or one per file, without the service deciding for it.

### A duplicate is the same content as the latest version
Previously a file matching any earlier version was ignored, so a file edited and then reverted kept serving the edited text. The database rule that forbade two versions of a document with the same content was removed, and the service compares only with the latest version. A reverted file becomes a new version and the history reads truthfully: A, B, A. The per-document advisory lock still prevents two concurrent ingestions from storing the same content twice. This behaviour was agreed before implementation.

### Conflicting metadata is rejected, never ignored or overwritten
If a document exists, the metadata given must equal what is stored, whatever the content. Ignoring a difference hides a mistake; overwriting would let any re-ingestion relabel or re-approve a document. The same check stops a new version being attached to a project-owned document, because ownership is part of the metadata. The error names the differing fields but not the stored values, which may belong to another owner.

### Shared and project documents have separate entry points
`ingest_shared_document` refuses metadata with an owner, and `delete_shared_document` only deletes documents without one, reporting a project file as if it did not exist. Knowing a document ID is therefore never enough to touch a project file. Project entry points, which will require the user and project, come later.

### Deletion is a hard delete through the database cascade
One `DELETE` on the document removes its versions, chunks and embeddings by foreign-key cascade, without loading them. Retrieval notices through the BM25 fingerprint check. A soft-delete flag was not added: `approved = false` will already be the way to hide a document without removing it.

### `ingest_pdf` was left in place
It is covered by existing tests and is how the benchmark book was ingested. Rewriting it on top of the service would change working code for no functional gain. The cost is two paths with different duplicate and metadata rules, recorded in the known limitations.

## Attribution and usage conditions (2026-12-05)

### Two free-text columns on the document
Source documents carry ownership notices and conditions such as "may be used freely; retain this reference" or "non-commercial use only". They sit in footers and file properties, which extraction does not read, so nothing stored or returned preserved them. `attribution` and `usage_conditions` were added to `source_documents` as nullable text. Structured columns for rights holder or licence type were not added: nothing filters on them, and the notices vary too much to fit fixed categories.

### Source-stated terms are kept apart from the project's basis for use
A document supplied for a course is not thereby licensed for reuse. `usage_conditions` records what the source itself says (or that it says nothing) and, separately, why the project uses it, so the record never overstates the rights held.

### The fields are required arguments and part of the conflict check
`DocumentMetadata` requires both, with `None` allowed, so every writer decides explicitly. Because the ingestion service compares all metadata on re-ingestion, an attribution cannot be dropped or reworded by a later ingestion.

### Returned with every chunk, not enforced
`RetrievedChunk` carries both fields, read in the lookup that already fetched the document's source, so any consumer can show them. The system records conditions; it does not police them. Ranking, scoring and filtering are unchanged.

### Purely additive migration
Two nullable columns, no backfill, no other table touched. Existing rows, including the benchmark book, hold NULL in both.

## Corpus ingestion script (2026-12-06)

### One allowed database, named on the command line
`.env` points at `aipm_rag`, so a script that used the configured database would put corpus documents into the benchmark by default. `ingest_corpus.py` takes a required `--database`, ignores `DB_NAME`, accepts only `aipm_rag_knowledge`, and confirms the name of the database it actually connected to. It does not create databases: creating one is a deliberate, separate step.

### Tests reach the test database through a function argument, not the command line
`main` parses the command line and passes nothing but the manifest and the database name, so no flag or environment variable can widen what it accepts. `run`, which `main` calls, takes the allowed database and the approvals fingerprint as keyword arguments with the production values as defaults; only the tests pass others. The benchmark name is refused even there.

### The approved set is pinned by a fingerprint in the code
The reviewed decision (which IDs are approved, which are held) is recorded beside the manifest, and its SHA256 is a constant in the script. Flipping a held document to approved in the manifest is refused; editing the record as well is refused because the fingerprint no longer matches; changing the fingerprint is a visible, reviewable commit. The IDs stay out of Git, since some derive from school file names; the fingerprint reveals nothing.

### Unapproved documents are skipped, not stored with `approved = false`
No retriever filters on approval yet, so anything stored is searchable. Until that filter exists, keeping a held document out of the database is the only way to keep it out of results.

### Validate everything, then ingest
The whole manifest and the hash inventory are checked before the first write, so a bad entry near the end cannot leave a half-ingested corpus. Missing attribution or usage conditions are an error unless the manifest says `null` explicitly; the script never supplies a value of its own.

### One transaction per document
A failure rolls back one document and the others are kept. The service already treats unchanged content as a no-op, so a second run finishes the job without duplicates.

### Paths are stored relative to the manifest
The script works from the manifest's folder and passes each relative path to the ingestion service unchanged. This kept the service's signature as it was and keeps local paths out of the database.

### A hash inventory beside the manifest
Hashes are recorded once, and every run checks all files against them, including files that will be skipped. Changed files stop the run instead of quietly becoming new versions.

## Source type and collection on retrieval results (2026-12-06)

### Read in the lookup that already joins the document
`RetrievedChunk` gained `source_type` and `collection`, selected in the same query that fetches the chunk's text, source and attribution. The four retrievers still return ranked chunk IDs and were not touched, so every stage carries the fields without any change to ranking, scoring or the evaluation. The search interface will use them for filters, source display and the legacy `type` field.

## Knowledge corpus evaluation framework (2026-12-06)

### A separate evaluator beside the V2 one
The V2 dataset, loader, metrics and scripts are unchanged. The PM corpus gets its own module (`knowledge_evaluation.py`), dataset format and runner. It reuses `evaluate_query` so precision, recall, F1 and reciprocal rank mean the same in both, and adds what V2 lacks: results keyed by question ID, hit rates, categories, and unanswerable questions kept out of the averages.

### Labels are positions, resolved at run time
V2 labels are database chunk IDs, which only hold if the book is the first document ingested into an empty database. PM labels are document, page and chunk index, resolved to IDs on every run.

### The dataset is bound to a fingerprint of the indexed corpus
V2 chunk IDs 1 to 502 and PM chunk IDs 1 to 193 overlap, so a dataset run against the wrong corpus would give plausible numbers instead of an error. The fingerprint covers document IDs, version content hashes, chunk positions, a hash of every chunk's text, the counts and the chunking configuration, and the runner refuses to score on a mismatch. Database IDs are excluded so a faithful re-ingestion still matches.

### Chunk hit and document hit are separate numbers
Finding the right document is not finding the evidence. Both rates are reported, overall and per category, and `relevant_documents` must equal the documents of the relevant chunks so the two are judged against the same labels.

### Unanswerable questions are recorded, not scored
Retrieval returns its top 5 for any question and returns no scores, so there is nothing to measure abstention with. Their retrieved chunks are kept by question ID for inspection and they are left out of every average.

### The evaluation connection is read-only at the server
The runner connects with `default_transaction_read_only=on` and names `aipm_rag_knowledge` in code. As with corpus ingestion, tests reach the test database through keyword arguments of `run`, which `main` never passes.

