"""Chunk text and source metadata for retrieved chunk IDs."""

from dataclasses import dataclass

from sqlalchemy import ARRAY, Integer, bindparam, text

# Retrieval only searches the newest version of each document. This fragment is
# shared by the vector and BM25 queries; it expects `document_versions` to be
# aliased as `dv`.
LATEST_VERSION_FILTER = """
    dv.version_number = (
        SELECT max(newer.version_number)
        FROM document_versions newer
        WHERE newer.document_id = dv.document_id
    )
"""

# Serving only: restricts candidates to documents marked approved. It expects
# `document_versions` aliased as `dv`, like the fragment above. The benchmark
# and the evaluations do not use it.
APPROVED_DOCUMENT_FILTER = """
    EXISTS (
        SELECT 1
        FROM source_documents approved_sd
        WHERE approved_sd.document_id = dv.document_id
            AND approved_sd.approved
    )
"""


def candidate_filter(approved_only: bool = False) -> str:
    """The WHERE condition every candidate query applies to `dv`."""

    if approved_only:
        return f"{LATEST_VERSION_FILTER} AND {APPROVED_DOCUMENT_FILTER}"

    return LATEST_VERSION_FILTER


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    text: str
    # Page number (PDF), sheet position (XLSX) or None (DOCX).
    page: int | None
    chunk_index: int
    document_id: str
    # The document's title as recorded at ingestion (`source_documents.title`).
    title: str
    version_id: str
    version_number: int
    source: str
    # What kind of document the chunk comes from, and which shared collection
    # it belongs to. `collection` is None for a project file.
    source_type: str
    collection: str | None
    # Ownership notice and usage terms recorded for the document, if any.
    attribution: str | None
    usage_conditions: str | None


_FETCH_SQL = """
    SELECT
        c.id AS chunk_id,
        c.text,
        c.page,
        c.chunk_index,
        dv.document_id,
        sd.title,
        dv.version_id,
        dv.version_number,
        sd.source,
        sd.source_type,
        sd.collection,
        sd.attribution,
        sd.usage_conditions
    FROM chunks c
    JOIN document_versions dv ON dv.version_id = c.version_id
    JOIN source_documents sd ON sd.document_id = dv.document_id
    WHERE c.id = ANY(:chunk_ids)"""


def _fetch_statement(approved_only: bool = False):
    condition = f"\n        AND {candidate_filter(approved_only=True)}" if approved_only else ""

    return text(f"{_FETCH_SQL}{condition};\n").bindparams(
        bindparam("chunk_ids", type_=ARRAY(Integer))
    )


def fetch_chunks(
    SessionLocal, chunk_ids: list[int], approved_only: bool = False
) -> list[RetrievedChunk]:
    """Return chunks in the order of `chunk_ids`, skipping IDs that no longer exist.

    With `approved_only`, the database is asked again, at this moment, whether
    each chunk belongs to the latest version of an approved document; any that
    does not is skipped. This does not rely on how the IDs were found, so it
    holds even if they came from an index that is out of date.
    """

    if not chunk_ids:
        return []

    with SessionLocal() as session:
        rows = session.execute(
            _fetch_statement(approved_only),
            {"chunk_ids": list(chunk_ids)},
        ).mappings().all()

    chunks_by_id = {row["chunk_id"]: RetrievedChunk(**row) for row in rows}

    return [
        chunks_by_id[chunk_id]
        for chunk_id in chunk_ids
        if chunk_id in chunks_by_id
    ]
