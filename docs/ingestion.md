# Ingestion

Ingestion turns a PDF, Word or Excel file into stored chunks and embeddings.

## The ingestion service

`ingestion_service.py` is the way to ingest and delete shared documents. Both functions work inside the caller's transaction, so a document is stored with its chunks and embeddings together or not at all.

```python
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.ingestion_service import delete_shared_document, ingest_shared_document
from aipm_rag.models import DocumentMetadata

model = load_embedding_model()

with SessionLocal.begin() as session:
    result = ingest_shared_document(
        session,
        "docs/Risk Register.xlsx",
        document_id="risk-register",
        metadata=DocumentMetadata(
            title="Risk Register.xlsx",
            source_type="template",
            collection="general",
            approved=True,
            project_id=None,
            user_id=None,
        ),
        embedding_model=model,
    )

with SessionLocal.begin() as session:
    delete_shared_document(session, "risk-register")
```

`ingest_shared_document` returns the document ID, version ID, version number, whether a version was created, and how many chunks were stored.

| Situation | What happens |
|---|---|
| New `document_id` | Stored as version 1, chunked and embedded |
| Same content as the latest version | Nothing is written; the latest version is returned |
| Content differs from the latest version | Stored as the next version. Search then uses only that version |
| Content matches an older version (a reverted file) | Also stored as the next version, so search serves the reverted text |
| Metadata differs from what is stored | Rejected with `MetadataConflictError`, whether or not the content changed. Nothing is written or overwritten |
| Metadata with a `project_id` or `user_id` | Rejected; project files are not ingested through this function |
| The `document_id` belongs to a project file | Rejected as a metadata conflict; a version is never attached to another owner's document |
| Unsupported type, or a file with no text | Rejected; nothing is written |
| Embedding fails | The error is raised and nothing from this call is kept |

To change a document's metadata, delete it and ingest it again.

`delete_shared_document` removes the document with every version, chunk and embedding, and returns whether a document was deleted. It never deletes a project file; that is reported the same way as a missing document.

Deletion is permanent, and chunk IDs are not reused. Never delete the benchmark book from `aipm_rag`: the evaluation labels refer to its chunk IDs.

## The PDF-only path

`ingest_pdf` and `embed_document_version` are the original two-step path and are still used for the benchmark book. The steps below describe it. The service follows the same steps for all three file types, except that it embeds in the same call and compares content only with the latest version.

## Steps

1. **Hash the file.** `calculate_file_hash` computes the SHA-256 of the file's bytes.
2. **Lock the document.** `ingest_pdf` takes a PostgreSQL advisory lock on the `document_id` for the length of the transaction, so two concurrent ingestions of the same document run one after the other.
3. **Skip duplicates.** If this document already has a version with the same hash, nothing is written and the existing version ID is returned.
4. **Extract.** `extract_pdf` reads each page's text with PyMuPDF. A PDF where no page has text is rejected.
5. **Chunk.** Each page is split into windows of 300 words with a 50-word overlap. Chunks never span pages.
6. **Validate.** Page numbering and chunk contents are checked; rejoining the chunks must reproduce the page's words exactly.
7. **Store.** The new version (numbered one higher than the last) and its chunks are saved.
8. **Embed.** `embed_document_version` embeds every chunk of the version and stores the vectors against the registered embedding model.

Steps 1–7 are `ingest_pdf`; step 8 is a separate call. Run both in the same transaction so a version is never searchable by BM25 without also being searchable by vector search.

## Extraction by file type

`extract_document(path)` in `extraction.py` picks the extractor from the file extension. Each extractor returns a list of sections; chunks never cross a section.

| Type | Sections | `page` of each chunk |
|---|---|---|
| `.pdf` | One per page | The page number |
| `.xlsx` | One per worksheet | The sheet position, starting at 1 |
| `.docx` | One for the whole file | None: a Word file has no fixed pages |

Any other extension, including the older `.doc` and `.xls`, is rejected.

**Word (`extract_docx`).** Paragraphs and tables are read in the order they appear. A title or heading becomes a line starting with `#` (one `#` per level, at most four). Each table row becomes one line with cells joined by ` | `; a merged cell appears once and empty cells are skipped. Headers, footers, footnotes, comments, text boxes and tables nested inside table cells are not extracted. A file with no text is rejected.

**Excel (`extract_xlsx`).** Each sheet's text is a `## <sheet name>` line followed by one line per non-empty row, with non-empty cells joined by ` | `. Formulas contribute the value Excel last calculated; a workbook that has never been opened in Excel has no calculated values and those cells are empty. Whole numbers are written without a decimal point and dates in ISO form. A sheet with no values gives an empty section, so later sheets keep their position. Hidden sheets are included; chart sheets are not counted. A workbook with no values at all is rejected.

Chunking is the same for every type: 300-word windows with a 50-word overlap. Line breaks are not kept inside chunks, so a table row and the next row are separated only by a space.

## Documents and versions

- A **document** is identified by a `document_id` chosen by the caller. It is the stable identity across file changes.
- A **version** is one distinct file content for that document.
- Ingesting the same file again for the same `document_id` is a no-op.
- Ingesting a changed file creates the next version. Retrieval then uses only that newest version. Older versions and their chunks stay in the database.
- The same file under a different `document_id` is treated as a separate document.

## Document metadata

`ingest_pdf` and `save_document_version` require a `DocumentMetadata` value. Every field must be given; there are no defaults.

```python
from aipm_rag.models import DocumentMetadata

metadata = DocumentMetadata(
    title="Risk Register.pdf",
    source_type="general",      # school, general, template, approved_faq, project_file
    collection="general",       # school or general; None for a project file
    approved=True,
    project_id=None,            # both set for a project file,
    user_id=None,               # both None for a shared document
    attribution="© Example Publisher",   # None if the source states none
    usage_conditions=(
        "Source-stated terms: none identified in the document. "
        "Project basis: supplied by the course lecturer for this project."
    ),
)

ingest_pdf(session, pdf_path, document_id, metadata)
```

The database rejects combinations that are not a valid shared document or a valid project file; see `docs/architecture.md`.

### Attribution and usage conditions

Ownership notices are usually in page footers or file properties, which extraction does not read. Record them here so they travel with the document:

- `attribution`: the notice as the source states it, for example a copyright line or a "template source" reference. Use `None` when the source states none.
- `usage_conditions`: what the source says about use, kept distinct from why the project may use it. Do not describe a document as licensed for reuse because someone supplied it; say what the source states (or that it states nothing) and, separately, the project's basis.

Both are part of the metadata the ingestion service compares, so a later ingestion cannot change or drop them; that needs a delete and a fresh ingestion.

Metadata is stored when a document is first created. The ingestion service rejects a later ingestion whose metadata differs. The older `ingest_pdf` does not check: it keeps the stored metadata and reports nothing.

The migration that added these columns marked every document already in the database as an approved `general` document in the `general` collection, with the file name from its stored path as the title.

## Running it

```
python -m scripts.ingest_sample    # ingest the sample book
python -m scripts.embed_sample     # embed one version
```

Both scripts are written for the sample book: the first has the file path and `document_id` in the code, and the second has a version ID in the code that must be replaced with the one printed by the first.

## Ingesting a corpus from a manifest

`scripts/ingest_corpus.py` ingests a folder of documents described by a manifest, using the ingestion service:

```
python -m scripts.corpus_dry_run <manifest.json>                    # extract and chunk only, no database
python -m scripts.ingest_corpus  <manifest.json> --write-inventory  # once: record every file's SHA256
python -m scripts.ingest_corpus  <manifest.json> --write-approvals  # once: record the reviewed approvals
python -m scripts.ingest_corpus  <manifest.json> --database aipm_rag_knowledge
```

The manifest is a JSON file `{"documents": [...]}`. Each entry must give `path` (relative to the manifest), `document_id`, `title`, `source_type`, `collection`, `approved`, `attribution` and `usage_conditions`. Other keys are ignored. The manifest, the two records written beside it and the documents stay out of Git.

The dry run reports a malformed entry or a file it cannot extract as a failure and carries on with the rest. It exits with status 1 if anything failed and 2 if the manifest itself cannot be used.

Before anything is ingested, and before any database connection is opened, the script checks the following, and refuses to start (exit status 2) if any check fails:

- **The whole manifest.** Every entry must have all eight keys with valid values, and every problem is listed at once. `approved` must be exactly `true` or `false`. `attribution` and `usage_conditions` must be `null` or real text; `null` is stored as NULL and nothing is filled in for a missing value.
- **The inventory.** `sha256_inventory.json` beside the manifest must list exactly the manifest's files, and every file must still have its recorded hash. The inventory is never overwritten; delete it by hand to record files that were changed on purpose.
- **The approvals.** The manifest's approved and held document IDs must be exactly those in `reviewed_approvals.json` beside the manifest, and that record must match the fingerprint `REVIEWED_APPROVALS_SHA256` in the script. Approving a held document, holding an approved one, or adding or removing a document is refused and the differing IDs are listed. Editing the record to match is refused too, because its fingerprint no longer matches the code.
- **The database name.** `--database` is required and must be exactly `aipm_rag_knowledge`. `aipm_rag` (the benchmark), `aipm_rag_test` and every other name are refused. `DB_NAME` and `.env` are not used for the name.

The database must already exist with the migrations applied; the script creates nothing and refuses a database with no schema.

To change which documents are approved: review the change, edit the manifest, delete `reviewed_approvals.json`, run `--write-approvals`, and commit the new fingerprint it prints as `REVIEWED_APPROVALS_SHA256`. The fingerprint is a SHA256 of the sorted decisions and reveals no document names.

Then:

- Entries with `approved: false` are skipped and listed. Retrieval does not filter on approval, so a document that must not be retrieved is not stored at all.
- Each approved document is ingested in its own transaction. A failure rolls back that document only, the rest continue, and the script exits with status 1.
- Running it again stores nothing new: unchanged documents are reported as already stored, and only missing or changed ones are ingested. If a manifest entry's metadata no longer matches what is stored, that document fails with a metadata conflict.
- The stored `source` is the manifest-relative path, such as `knowledge/guide.docx`, never a path on the machine that ran the script.

## The Scrum and Kanban guides

Two public guides were added to the corpus on 14 December 2026, at the owner's decision, so that questions about Scrum and Kanban are answered from a source and not from the model's general knowledge:

| `document_id` | Document | Pages | Chunks | Licence stated in the document |
|---|---|---|---|---|
| `agile/scrum-guide-2020` | The Scrum Guide (2020), Ken Schwaber and Jeff Sutherland, from scrumguides.org | 14 | 23 | Creative Commons Attribution-ShareAlike 4.0 |
| `agile/kanban-guide-2020` | The Kanban Guide (December 2020), Orderly Disruption Limited and Daniel S. Vacanti, Inc., from kanbanguides.org | 9 | 15 | Creative Commons Attribution-ShareAlike 4.0 in the page footer; its closing note names Attribution 4.0 |

Both are stored unmodified. Their attribution and licence are in the manifest and are shown with every source and in the library list. `REVIEWED_APPROVALS_SHA256` is the fingerprint of the approvals with these two added: 44 approved, 8 held.

**They are in the production database only.** The live site's knowledge database holds 44 documents and 231 chunks. The development machine's `aipm_rag_knowledge` still holds the first 42 and 193, on purpose: `knowledge_questions_v1` records the fingerprint of that corpus, and `scripts/evaluate_knowledge` refuses to run against any other. Two consequences:

- Running `scripts.ingest_corpus` against the development database now adds the two guides there too. Do that only together with a new version of the knowledge dataset, or the knowledge evaluation can no longer be run.
- Production must not be reloaded from a dump of the development database without ingesting the manifest afterwards, or the guides are lost. Ingesting the manifest into production is safe to repeat: unchanged documents are skipped.

The retrieval evaluations were not re-run with the guides present, so their effect on the existing questions is not measured. On the live site, after adding them, a question about a project charter still cited the charter documents, and questions about the sprint goal, the product backlog and work-in-progress limits cited the guides.

## After ingesting into a running process

The BM25 index is held in memory. `RetrievalPipeline.retrieve` checks whether the searchable chunks have changed and rebuilds the index when they have, so new documents become searchable on the next question. `RetrievalPipeline.refresh()` forces a rebuild immediately.
