from pathlib import Path
from uuid import uuid4
import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aipm_rag.db_models import (
    ChunkDB,
    DocumentVersionDB,
    SourceDocumentDB,
    EmbeddingModelDB,
    ChunkEmbeddingDB,
)
from aipm_rag.identity import calculate_file_hash
from aipm_rag.ingestion import chunk_documents, extract_pdf, validate_chunks, validate_documents
from aipm_rag.models import Chunk, DocumentMetadata, DocumentVersion
from aipm_rag.embeddings import EMBEDDING_CONFIGURATION, SentenceTransformer, generate_embeddings


def register_embedding_model(
    session: Session,
    model_name: str,
    model_revision: str,
    dimension: int,
    configuration: dict,
) -> EmbeddingModelDB:
    """Register an embedding model or return its existing registration. """
    existing_model = session.scalar(
        select(EmbeddingModelDB).where(
            EmbeddingModelDB.model_name == model_name,
            EmbeddingModelDB.model_revision == model_revision,
        )
    )
    
    if existing_model is not None:
        if(existing_model.dimensions != dimension or existing_model.configuration != configuration):
            raise ValueError("Embedding model metadata conflicts with existing metadata.")
        
        return existing_model
    
    
    new_model = EmbeddingModelDB(
        model_name=model_name,
        model_revision=model_revision,
        dimensions=dimension,
        configuration=configuration,
    )
    
    session.add(new_model)
    session.flush()
    
    return new_model

def save_embeddings(
    session: Session,
    chunk_ids: list[int],
    model_id: int,
    embeddings: np.ndarray,
) -> list[ChunkEmbeddingDB]:
    """ Persist embeddings and associate each vector with each chunk and model."""
    
    # Validate chunk IDs.
    if not isinstance(chunk_ids, list):
        raise TypeError("chunk_ids must be a list")
    
    if not chunk_ids:
        raise ValueError("chunk_ids cannot be empty")
    
    if any(
        not isinstance(chunk_id, int) or isinstance(chunk_id, bool)
        for chunk_id in chunk_ids
    ):
        raise TypeError("Every chunk ID must be an integer")
    
    if len(set(chunk_ids)) != len(chunk_ids):
        raise ValueError("chunk_ids cannot contain duplicates")
    
    # Validate model ID.
    if not isinstance(model_id, int) or isinstance(model_id, bool):
        raise TypeError("model_id must be an integer")
    
    model = session.get(EmbeddingModelDB, model_id)
    
    if model is None:
        raise ValueError(f"Embedding model {model_id} does not exist")
    
    # Validate embedding array
    if not isinstance(embeddings, np.ndarray):
        raise TypeError("embeddings must be a NumPy array")
    
    if embeddings.ndim != 2:
        raise ValueError("embeddings must be a two dimensional array")
    
    if embeddings.shape[0] != len(chunk_ids):
        raise ValueError(
            "Embedding count must match the number of chunk IDs"
        )
    
    if embeddings.shape[1] != model.dimensions:
        raise ValueError(
            "Embedding dimensions do not match the registered model"
        )

    if not np.isfinite(embeddings).all():
        raise ValueError("Embeddings must contain only finite values")
    
    # Confirm that all chunks exist.
    existing_chunk_ids = set(
        session.scalars(select(ChunkDB.id).where(ChunkDB.id.in_(chunk_ids))
    ).all()
    )
    
    missing_chunk_ids = set(chunk_ids) - existing_chunk_ids
    
    if missing_chunk_ids:
        raise ValueError(
            f"The following chunk IDs do not exist: {missing_chunk_ids}"
        )
    
    # Prevent accidental overwriting.
    existing_embedding_id = session.scalar(
        select(ChunkEmbeddingDB.id)
        .where(
            ChunkEmbeddingDB.chunk_id.in_(chunk_ids),
            ChunkEmbeddingDB.model_id == model_id,
        )
        .limit(1)
    )

    if existing_embedding_id is not None:
        raise ValueError("Embeddings for this chunk and model already exist")
    
    # Build databse records, preserving chunk/vector correspondence
    records = [
        ChunkEmbeddingDB(
            chunk_id=chunk_id,
            model_id=model_id,
            embedding=embedding.tolist(),
        )
        for chunk_id, embedding in zip(chunk_ids, embeddings)
    ]
    
    session.add_all(records)
    session.flush()

    return records

def save_document_version(
    session: Session,
    version: DocumentVersion,
    source: str,
    metadata: DocumentMetadata,
) -> None:
    """Save a source document and its version in the current transaction.

    `metadata` is stored when the document is first created. Like `source`, it
    is not applied to a document that already exists.
    """
    source_document = session.get(SourceDocumentDB, version.document_id)
    
    if source_document is None:
        source_document = SourceDocumentDB(
            document_id=version.document_id,
            source=source,
            title=metadata.title,
            source_type=metadata.source_type,
            collection=metadata.collection,
            approved=metadata.approved,
            project_id=metadata.project_id,
            user_id=metadata.user_id,
            attribution=metadata.attribution,
            usage_conditions=metadata.usage_conditions,
        )
        
        session.add(source_document)
        session.flush()
        
    database_version = DocumentVersionDB(
        version_id=version.version_id,
        document_id=version.document_id,
        content_hash=version.content_hash,
        version_number=version.version_number,
    )
    
    session.add(database_version)
    session.flush()
    
    
def save_chunks(
    session: Session,
    version_id: str,
    chunks: list[Chunk],
) -> None:
    "Save chunks belonging to a document version"
    
    database_chunks = [
        ChunkDB(
            version_id=version_id,
            page=chunk.page,
            chunk_index=int(chunk.chunk_id.rsplit("-",1)[1]),
            text=chunk.text
        )
        for chunk in chunks
    ]
    
    session.add_all(database_chunks)
    session.flush()
    
    
def find_existing_version(
    session: Session,
    document_id: str,
    content_hash: str,
) -> DocumentVersionDB | None:
    "find a stored version by document identity and file hash"
    
    statement = select(DocumentVersionDB).where(
        DocumentVersionDB.document_id == document_id,
        DocumentVersionDB.content_hash == content_hash,
    )
    
    return session.scalar(statement=statement)

def ingest_pdf(
    session: Session,
    pdf_path: str | Path,
    document_id: str,
    metadata: DocumentMetadata,
    chunk_size: int = 300,
    overlap: int = 50,
) -> tuple[bool, str, int]:
    "Ingest a pdf unles its content already exists in the DB"
    source = str(pdf_path)
    content_hash = calculate_file_hash(pdf_path)
    
    # 1. serialize ingestion for this logical document
    lock_document_ingestion(session=session, document_id=document_id)
    
    # 1b. check whether this exact version already exists
    existing_version = find_existing_version(session,document_id, content_hash)
    
    if existing_version is not None:
        return False, existing_version.version_id, 0
    
    # 2. Determine the next version number for this document
    latest_version_number = session.scalar(
        select(func.max(DocumentVersionDB.version_number)).where(
            DocumentVersionDB.document_id == document_id
        )
    )
    
    version_number = (1 if latest_version_number is None else latest_version_number + 1)
    
    # 3. Extract pages and chunk their text
    documents = extract_pdf(pdf_path)
    
    chunks = [
        chunk 
        for document in documents
        for chunk in chunk_documents(
            document,
            chunk_size=chunk_size,
            overlap=overlap,
        )
    ]
    
    expected_page_count = len(documents)
    
    validate_documents(documents,source, expected_page_count)
    
    for document in documents:
        document_chunks = [
            chunk for chunk in chunks 
            if chunk.source == document.source 
            and chunk.page == document.page
        ]
    
        validate_chunks(document, document_chunks,chunk_size, overlap)
        
    # 4. Create the version record
    version = DocumentVersion(
        version_id=str(uuid4()),
        document_id=document_id,
        content_hash=content_hash,
        version_number=version_number,
    )
    
    # 5. Save the version and its chunks 
    save_document_version(session, version, source, metadata)
    save_chunks(session, version.version_id, chunks)
    
    
    # so the order is extract the pdf pages, validate the extracted pages, generate chunks
    # Validate the chunks and save the version and chunks.
    return True, version.version_id, len(chunks)


# In the event of 2 workers ingesting the same document id
def lock_document_ingestion(
    session: Session,
    document_id: str
    ) -> None:
    "Serialize ingestion operations for the same logical document"
    session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(document_id, 0)
            )
        )
    )



def embed_document_version(
    session: Session,
    version_id: str,
    model: SentenceTransformer,
    model_name: str,
    model_revision: str,
    batch_size: int = 32,
) -> list[ChunkEmbeddingDB]:
    """Generate and persist embeddings for a document version """
    
    # 1. Retrieve persisted chunk
    database_chunks = session.scalars(
        select(ChunkDB)
        .where(ChunkDB.version_id == version_id)
        .order_by(ChunkDB.page, ChunkDB.chunk_index)
    ).all()
    
    if not database_chunks:
        raise ValueError(f"No chunks found for document version {version_id}")
    
    # 2. Sepereate database Ids from the text
    chunks_id = [chunk.id for chunk in database_chunks]
    texts = [chunk.text for chunk in database_chunks]
    
    # 3. Register the embedding model
    dimensions = model.get_sentence_embedding_dimension()
    
    
    if dimensions is None:
        raise ValueError("Could not determine embedding dimensions")

    embedding_model = register_embedding_model(
        session=session,
        model_name=model_name,
        model_revision=model_revision,
        dimension=dimensions,
        configuration=EMBEDDING_CONFIGURATION,
    )
    
    # 4. Generate embedding
    embeddings = generate_embeddings(
        model=model,
        texts=texts,
        batch_size=batch_size
    )
    
    # 5. Persist embeddings
    saved_embeddings = save_embeddings(
        session=session,
        chunk_ids=chunks_id,
        model_id=embedding_model.id,
        embeddings=embeddings,
    )
    
    return saved_embeddings