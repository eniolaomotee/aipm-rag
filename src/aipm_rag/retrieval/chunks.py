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


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    text: str
    # Page number (PDF), sheet position (XLSX) or None (DOCX).
    page: int | None
    chunk_index: int
    document_id: str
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


_FETCH_STATEMENT = text("""
    SELECT
        c.id AS chunk_id,
        c.text,
        c.page,
        c.chunk_index,
        dv.document_id,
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
    WHERE c.id = ANY(:chunk_ids);
""").bindparams(bindparam("chunk_ids", type_=ARRAY(Integer)))


def fetch_chunks(SessionLocal, chunk_ids: list[int]) -> list[RetrievedChunk]:
    """Return chunks in the order of `chunk_ids`, skipping IDs that no longer exist."""

    if not chunk_ids:
        return []

    with SessionLocal() as session:
        rows = session.execute(
            _FETCH_STATEMENT,
            {"chunk_ids": list(chunk_ids)},
        ).mappings().all()

    chunks_by_id = {row["chunk_id"]: RetrievedChunk(**row) for row in rows}

    return [
        chunks_by_id[chunk_id]
        for chunk_id in chunk_ids
        if chunk_id in chunks_by_id
    ]
