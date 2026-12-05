# Ingestion

Ingestion turns a PDF into stored chunks and embeddings. Only PDFs with extractable text are supported.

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
)

ingest_pdf(session, pdf_path, document_id, metadata)
```

The database rejects combinations that are not a valid shared document or a valid project file; see `docs/architecture.md`.

Metadata is stored when a document is first created. Ingesting a new version of an existing document does not change its stored metadata, and a mismatch is not reported.

The migration that added these columns marked every document already in the database as an approved `general` document in the `general` collection, with the file name from its stored path as the title.

## Running it

```
python -m scripts.ingest_sample    # ingest the sample book
python -m scripts.embed_sample     # embed one version
```

Both scripts are written for the sample book: the first has the file path and `document_id` in the code, and the second has a version ID in the code that must be replaced with the one printed by the first.

## After ingesting into a running process

The BM25 index is held in memory. `RetrievalPipeline.retrieve` checks whether the searchable chunks have changed and rebuilds the index when they have, so new documents become searchable on the next question. `RetrievalPipeline.refresh()` forces a rebuild immediately.
