# Known limitations

Current as of Stage 1 (2026-12-05).

## Scope

- **PDF, DOCX and XLSX only.** No HTML, Markdown, plain text, or the older `.doc` and `.xls` formats.
- **Word and Excel extraction is partial.** Headers, footers, footnotes, comments, text boxes, images and nested tables in Word files are skipped. Excel formulas give their last calculated value, which is empty if the file was never opened in Excel. Table structure is flattened to text.
- **Word hits have no page.** A Word file has no fixed pages, so its chunks carry no locator. Excel chunks carry the sheet position, not a row.
- **No OCR.** Scanned PDFs with no text layer are rejected.
- **Answers have been evaluated once, with one small model.** On 8 December 2026 the PM Assistant was run with `gemma4:e2b-it-qat` on the 48-question generation dataset. 19 of the 40 answerable questions (48%) were answered correctly and fully supported by the evidence; most failures were incomplete answers, not invented ones. 76 of the 88 labels behind these figures are Claude's and were not checked by a person, there was one run with one seed, and the larger `gemma4:e4b`, the default at the time, has not been evaluated because it did not load on the 8 GB test machine. `gemma4:e2b-it-qat` is now the default. See `docs/generation-evaluation.md`.
- **The serving role is created by hand, per server.** Creating the dedicated read-only role is a manual administrative step. It has been carried out on the development machine, where the startup privilege check and the opt-in role test (`tests/test_serving_role.py`) pass against the real role; the two privileges inherited from `PUBLIC` remain, as documented. On a server without the role, development mode connects as the project's own user, whose read-only setting a session can switch off. See `docs/serving-role.md`.
- **Sign-in is open to anyone with an email address** (by the owner's decision; invitation only is a setting), so anyone who can reach the server can use the model, and the server will email a sign-in link to any address it is given; see `docs/auth-threat-model.md`. **It has sent one real email.** Sign-in is by emailed links; a link was sent through Gmail and used on 2026-12-10, from one address. Delivery to students' inboxes at scale, and from the network the server will be deployed on, is untested. Questions are queued and limited per user, in one process's memory and with default limits not yet tuned to any deployment hardware; failed sign-ins are not limited. TLS in front is still required before it is exposed. See `docs/sign-in.md` and `docs/api.md`.
- **Follow-up questions have one unvalidated evaluation.** Within a conversation a follow-up is rewritten by the model into a self-contained question and then answered like any other, from retrieved chunks with checked citations. One run of 25 draft cases with `gemma4:e2b-it-qat` had 17 rewrites labelled faithful and 13 of 19 answerable follow-ups answered correctly; the cases and every label are Claude's and no person has reviewed them. One French question was translated into English by the rewrite and answered in English. What a wrong earlier answer does to the next question is not measured. See `docs/followup-evaluation.md`.
- **The application database's dedicated role has not been created or exercised.** See `docs/app-database.md`.

## Ingestion

- **Chunks never span pages or sheets.** An answer split across a page break is split across two chunks.
- **Fixed-size word windows.** Chunking ignores headings, paragraphs and tables. Extracted text includes page headers, footers and footnotes.
- **Two ingestion paths.** The ingestion service stores and embeds together and rejects conflicting metadata. The older `ingest_pdf` does neither: it embeds in a separate call, ignores a metadata mismatch, and treats content matching any earlier version as a duplicate. It is kept for the benchmark book.
- **Usage conditions are recorded, not enforced.** A condition such as "non-commercial use only" is stored and returned with results, but nothing checks how results are used.
- **Attribution is entered by hand.** Notices in footers and file properties are not extracted; whoever ingests a document must supply them.
- **Metadata cannot be edited.** The only way to change a document's title, type, collection or approval is to delete it and ingest it again, which gives its chunks new IDs.
- **No project-file ingestion or deletion yet.** The service handles shared documents only.
- **Old versions are kept until the document is deleted.** Replaced versions are excluded from retrieval but stay in the database; there is no way to remove one version on its own.
- **The stored path is the first one.** `source` records the path of the first ingestion and is not updated when a later version comes from another location.
- **Document IDs are chosen by the caller.** Two different files given the same ID become versions of one document.
- **Scripts are specific to the sample book.** `ingest_sample.py` and `embed_sample.py` have the file path, document ID and version ID written in the code.
- **Corpus ingestion trusts the manifest's wording.** `ingest_corpus.py` checks that the manifest is well formed, that the approved set is the reviewed one and that files match the recorded hashes. It cannot check that a title or attribution is correct, and the inventory only detects changes made after it was written.
- **The corpus script serves one corpus.** It accepts only the `aipm_rag_knowledge` database and one reviewed approval set, whose fingerprint is in the code.

## Retrieval

- **BM25 lives in memory.** The whole searchable corpus is tokenized and held in each process, and every query scores every chunk. This is fine for hundreds of chunks and will not scale to very large corpora.
- **No vector index.** Vector search scans all embeddings exactly. Results are exact; cost grows linearly with the corpus.
- **Embedding dimension is fixed at 384** in the table definition. A model with a different dimension needs a migration.
- **Filtering is by approval only, and only for the assistant.** The PM Assistant searches approved documents. Nothing filters by source type, collection or owner, and the default pipeline used by the benchmark and the evaluations searches every ingested document.
- **Questions in one language do not reliably find text in another.** On the knowledge corpus, English questions about the French school document get nothing from BM25, and the reranker's scores for them barely separate relevant from irrelevant chunks. Neither model was chosen for multilingual use. See `docs/knowledge-evaluation.md`.
- **BM25 has no stopword list.** When no content word of a question matches, it still fills its candidates with chunks that share common words, and fusion gives those the same weight as vector results.
- **The reranker only reorders 20 candidates.** Evidence that hybrid RRF ranks below 20 cannot be returned, however relevant.
- **Reranker scores are discarded.** The pipeline returns ranked chunks without scores, so nothing downstream can yet tell a strong match from a weak one.

## Evaluation

- **One document, 50 questions.** See `docs/benchmark.md` for what that does and does not support.
- **The knowledge corpus baseline is one run on a small dataset.** See `docs/knowledge-evaluation.md`. Category figures rest on 4 to 14 questions each, and latency was measured once on one laptop over 193 chunks.
- **The knowledge dataset is small and labelled by one reader.** 32 answerable questions over 26 of 42 documents, with no second labeller. The school category rests on a single French document.
- **The chunking configuration in a fingerprint is declared, not measured.** The database does not record how chunks were produced; the fingerprint's text hashes detect a corpus that was chunked differently.
- **Model revisions are recorded, not pinned.** Both models are loaded at their default revision. The knowledge evaluation records which snapshot was loaded; nothing stops a later run from loading a newer one.
- **Unanswerable questions cannot be scored.** Retrieval returns no scores, so nothing measures whether the system would decline to answer.
- **Chunk IDs in the dataset are database IDs.** Re-ingesting the book into a fresh database gives the same IDs only if it is the first document ingested. Otherwise the labels no longer match.

## Operations

- **No logging, no configuration module, no CI.** Settings are read from `.env` when `database.py` is imported.
- **PostgreSQL 15 or newer is required**, because the chunk position constraint uses `NULLS NOT DISTINCT`.
- **The migrations do not create the `vector` extension.** It must be created by hand before the first migration.
- **Tests need a live PostgreSQL** with a second database, `aipm_rag_test`, that also has the `vector` extension.
