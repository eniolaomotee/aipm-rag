"""Ingest, re-ingest and delete shared documents.

Each function works inside the caller's transaction and writes nothing
outside it, so a document is stored with its chunks and embeddings together
or not at all:

    with SessionLocal.begin() as session:
        result = ingest_shared_document(session, path, document_id, metadata, model)

Project files are not handled here; they get their own entry points, which
enforce ownership.
"""

from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from aipm_rag.db_models import (
    ChunkDB,
    ChunkEmbeddingDB,
    DocumentVersionDB,
    SourceDocumentDB,
)
from aipm_rag.embeddings import MODEL_NAME, MODEL_REVISION
from aipm_rag.extraction import extract_document
from aipm_rag.identity import calculate_file_hash
from aipm_rag.ingestion import chunk_documents, validate_chunks
from aipm_rag.models import DocumentMetadata, DocumentVersion
from aipm_rag.persistence import (
    embed_document_version,
    lock_document_ingestion,
    save_chunks,
    save_document_version,
)


class MetadataConflictError(ValueError):
    """The document already exists with different metadata."""


@dataclass(frozen=True)
class IngestionResult:
    document_id: str
    version_id: str
    version_number: int
    # False when the file's content is already the document's latest version.
    created: bool
    # Chunks stored and embedded by this call; 0 when nothing was created.
    chunk_count: int


def _stored_metadata(document: SourceDocumentDB) -> DocumentMetadata:
    return DocumentMetadata(
        title=document.title,
        source_type=document.source_type,
        collection=document.collection,
        approved=document.approved,
        project_id=document.project_id,
        user_id=document.user_id,
        attribution=document.attribution,
        usage_conditions=document.usage_conditions,
    )


def _require_document_id(document_id: str) -> None:
    if not isinstance(document_id, str) or not document_id.strip():
        raise ValueError("document_id cannot be empty")


def ingest_shared_document(
    session: Session,
    path: str | Path,
    document_id: str,
    metadata: DocumentMetadata,
    embedding_model,
    model_name: str = MODEL_NAME,
    model_revision: str = MODEL_REVISION,
    chunk_size: int = 300,
    overlap: int = 50,
) -> IngestionResult:
    """Ingest and embed a shared PDF, DOCX or XLSX file.

    - New document: stored as version 1.
    - Same content as the latest version: nothing is written.
    - Different content from the latest version: stored as the next version,
      even when it matches an older version (a reverted file).
    - Metadata that differs from what is stored: rejected, whatever the content.
      To change a document's metadata, delete it and ingest it again.
    """

    _require_document_id(document_id)

    if metadata.project_id is not None or metadata.user_id is not None:
        raise ValueError(
            "Shared ingestion does not accept project-owned documents"
        )

    # Serialize all work on this document, including the checks below.
    lock_document_ingestion(session=session, document_id=document_id)

    existing_document = session.get(SourceDocumentDB, document_id)

    if existing_document is not None:
        stored = asdict(_stored_metadata(existing_document))
        given = asdict(metadata)
        differing = sorted(name for name in given if given[name] != stored[name])

        if differing:
            # Field names only: stored values may belong to another owner.
            raise MetadataConflictError(
                f"Document '{document_id}' already exists with different "
                f"metadata: {', '.join(differing)}"
            )

    content_hash = calculate_file_hash(path)

    latest_version = session.scalar(
        select(DocumentVersionDB)
        .where(DocumentVersionDB.document_id == document_id)
        .order_by(DocumentVersionDB.version_number.desc())
        .limit(1)
    )

    if latest_version is not None and latest_version.content_hash == content_hash:
        return IngestionResult(
            document_id=document_id,
            version_id=latest_version.version_id,
            version_number=latest_version.version_number,
            created=False,
            chunk_count=0,
        )

    sections = extract_document(path)
    chunks = []

    for section in sections:
        section_chunks = chunk_documents(
            section,
            chunk_size=chunk_size,
            overlap=overlap,
        )
        validate_chunks(section, section_chunks, chunk_size, overlap)
        chunks.extend(section_chunks)

    version = DocumentVersion(
        version_id=str(uuid4()),
        document_id=document_id,
        content_hash=content_hash,
        version_number=(
            1 if latest_version is None else latest_version.version_number + 1
        ),
    )

    save_document_version(session, version, str(path), metadata)
    save_chunks(session, version.version_id, chunks)

    embed_document_version(
        session=session,
        version_id=version.version_id,
        model=embedding_model,
        model_name=model_name,
        model_revision=model_revision,
    )

    return IngestionResult(
        document_id=document_id,
        version_id=version.version_id,
        version_number=version.version_number,
        created=True,
        chunk_count=len(chunks),
    )


def _forget_deleted_rows(
    session: Session,
    document_id: str,
    version_ids: set[str],
    chunk_ids: set[int],
) -> None:
    """Remove this document's already-loaded objects from the session.

    The database cascade deletes rows the session may still hold as objects.
    Only those objects are detached; everything else in the caller's session,
    including unsaved changes, is left exactly as it was.
    """

    for obj in list(session.identity_map.values()):
        # Detaching a parent also detaches its loaded children.
        if obj not in session:
            continue

        key = sa_inspect(obj).identity[0]

        if isinstance(obj, SourceDocumentDB):
            deleted = key == document_id
        elif isinstance(obj, DocumentVersionDB):
            deleted = key in version_ids
        elif isinstance(obj, ChunkDB):
            deleted = key in chunk_ids
        elif isinstance(obj, ChunkEmbeddingDB):
            # Read without triggering a load of a row that no longer exists.
            deleted = obj.__dict__.get("chunk_id") in chunk_ids
        else:
            deleted = False

        if deleted:
            session.expunge(obj)


def delete_shared_document(session: Session, document_id: str) -> bool:
    """Delete a shared document with all its versions, chunks and embeddings.

    Returns False when there is no shared document with this ID. A
    project-owned document is never deleted here and is reported the same way
    as a missing one.

    Objects of the deleted document that the session had loaded are detached
    from it. Other objects in the session are not affected.
    """

    _require_document_id(document_id)

    lock_document_ingestion(session=session, document_id=document_id)

    is_shared_document = (
        SourceDocumentDB.document_id == document_id,
        SourceDocumentDB.project_id.is_(None),
    )

    if session.scalar(
        select(SourceDocumentDB.document_id).where(*is_shared_document)
    ) is None:
        return False

    # IDs of the rows the cascade is about to remove, to tidy the session.
    version_ids = set(
        session.scalars(
            select(DocumentVersionDB.version_id).where(
                DocumentVersionDB.document_id == document_id
            )
        )
    )
    chunk_ids = set(
        session.scalars(select(ChunkDB.id).where(ChunkDB.version_id.in_(version_ids)))
    )

    # The database cascades the delete to versions, chunks and embeddings.
    session.execute(
        delete(SourceDocumentDB)
        .where(*is_shared_document)
        .execution_options(synchronize_session=False)
    )

    _forget_deleted_rows(session, document_id, version_ids, chunk_ids)

    return True
