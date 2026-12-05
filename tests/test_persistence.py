import os
import threading
from uuid import uuid4
import numpy as np

import pymupdf
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from aipm_rag.database import create_database_engine
from aipm_rag.db_models import Base, ChunkDB, DocumentVersionDB, SourceDocumentDB, EmbeddingModelDB, ChunkEmbeddingDB
from aipm_rag.models import Chunk, DocumentMetadata, DocumentVersion
from aipm_rag.persistence import (
    find_existing_version,
    ingest_pdf,
    lock_document_ingestion,
    save_chunks,
    save_document_version,
    register_embedding_model,
    save_embeddings,
)

from unittest.mock import Mock

from aipm_rag.persistence import embed_document_version

GENERAL_METADATA = DocumentMetadata(
    title="test-document.pdf",
    source_type="general",
    collection="general",
    approved=True,
    project_id=None,
    user_id=None,
    attribution=None,
    usage_conditions=None,
)


def create_mock_embedding_model():
    model = Mock()
    
    model.get_sentence_embedding_dimension.return_value = 384
    
    model.encode.side_effect = lambda texts, **kwargs: np.zeros(
        (len(texts), 384),
        dtype=np.float32,
    )
    
    return model

def test_embed_document_version(session):
    chunks, _ = create_test_chunks_and_model(session)

    version_id = chunks[0].version_id
    model = create_mock_embedding_model()

    saved_embeddings = embed_document_version(
        session=session,
        version_id=version_id,
        model=model,
        model_name="test-model",
        model_revision="revision-1",
    )

    assert len(saved_embeddings) == len(chunks)

    assert saved_embeddings[0].chunk_id == chunks[0].id
    assert saved_embeddings[1].chunk_id == chunks[1].id

    assert all(
        embedding.model_id == saved_embeddings[0].model_id
        for embedding in saved_embeddings
    )

    model.encode.assert_called_once()

@pytest.fixture
def session():
    "provide a session connected only to the test DB"
    engine = create_database_engine(database_name="aipm_rag_test")
    
    if engine.url.database != "aipm_rag_test":
        engine.dispose()
        pytest.fail("Persistence test may only run against aipm_rag_test")
    
    Base.metadata.create_all(engine)
    
    try:
        with Session(engine) as db_session:
            with db_session.begin():
                yield db_session
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def create_test_chunks_and_model(session):
    document_id = f"test-document-{uuid4()}"
    version_id = str(uuid4())
    
    version = DocumentVersion(
        version_id=version_id,
        document_id=document_id,
        content_hash="a" * 64,
        version_number=1,
    )
    
    save_document_version(session, version, "test-document.pdf", GENERAL_METADATA)
    
    chunks = [
        Chunk(
            chunk_id="page-001-chunk-001",
            source="test-document.pdf",
            page=1,
            text="First test chunk",
        ),
        Chunk(
            chunk_id="page-001-chunk-002",
            source="test-document.pdf",
            page=1,
            text="Second test chunk.",
        )
    ]
    
    save_chunks(session, version_id, chunks)
    
    database_chunks = session.scalars(
        select(ChunkDB)
        .where(ChunkDB.version_id == version_id)
        .order_by(ChunkDB.chunk_index)
    ).all()
    
    model = register_embedding_model(
        session=session,
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_revision="main",
        dimension=384,
        configuration={"normalize_embeddings": True},
    )
    
    return database_chunks, model

def test_save_embeddings_persists_vectors(session):
    "Save embedddings successfully"
    chunks, model = create_test_chunks_and_model(session)
    
    embeddings = np.zeros((2,384), dtype=np.float32)
    embeddings[0, 0] = 0.5
    embeddings[1, 0] = 0.9
    
    saved_embeddings = save_embeddings(
        session=session,
        chunk_ids=[chunk.id for chunk in chunks],
        model_id=model.id,
        embeddings=embeddings,
    )
    
    assert len(saved_embeddings) == 2
    
    assert saved_embeddings[0].chunk_id == chunks[0].id
    assert saved_embeddings[0].model_id == model.id
    assert np.isclose(saved_embeddings[0].embedding[0], 0.5)
    
    assert saved_embeddings[1].chunk_id == chunks[1].id
    assert np.isclose(saved_embeddings[1].embedding[0], 0.9)

def test_save_embeddings_rejects_mismatched_counts(session):
    "Rejects mismatched counts"
    chunks, model = create_test_chunks_and_model(session)
    
    embeddings = np.zeros((1,384), dtype=np.float32)
    
    with pytest.raises(ValueError, match="count"):
        save_embeddings(session=session,chunk_ids=[chunk.id for chunk in chunks],
                        model_id=model.id,embeddings=embeddings,)
        
def test_save_embeddings_rejects_missing_chunks(session):
    "Reject nonexistent chunks"
    _, model = create_test_chunks_and_model(session)
    
    embeddings = np.zeros((1,384), dtype=np.float32)
    
    with pytest.raises(ValueError, match="chunk"):
        save_embeddings(
            session=session,
            chunk_ids=[999999],
            model_id=model.id,
            embeddings=embeddings,
        )

def test_save_embeddings_rejects_duplicates(session):
    "Prevent duplicate embeddings"
    
    chunks, model = create_test_chunks_and_model(session)
    
    embeddings = np.zeros((2,384), dtype=np.float32)
    chunk_ids = [chunk.id for chunk in chunks]
    
    save_embeddings(session=session, chunk_ids=chunk_ids,model_id=model.id, embeddings=embeddings,)
    
    with pytest.raises(ValueError, match="already exist"):
        save_embeddings(session=session, chunk_ids=chunk_ids,model_id=model.id,embeddings=embeddings)
    

def test_save_embeddings_accepts_second_document(session):
    "Embeddings for one document must not block embedding another document"

    first_chunks, model = create_test_chunks_and_model(session)
    second_chunks, _ = create_test_chunks_and_model(session)

    embeddings = np.zeros((2, 384), dtype=np.float32)

    save_embeddings(
        session=session,
        chunk_ids=[chunk.id for chunk in first_chunks],
        model_id=model.id,
        embeddings=embeddings,
    )

    saved = save_embeddings(
        session=session,
        chunk_ids=[chunk.id for chunk in second_chunks],
        model_id=model.id,
        embeddings=embeddings,
    )

    assert len(saved) == 2


def test_save_embeddings_allows_same_chunks_for_another_model(session):
    "The duplicate guard is per chunk and model, not per chunk"

    chunks, model = create_test_chunks_and_model(session)

    other_model = register_embedding_model(
        session=session,
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_revision="other-revision",
        dimension=384,
        configuration={},
    )

    embeddings = np.zeros((2, 384), dtype=np.float32)
    chunk_ids = [chunk.id for chunk in chunks]

    save_embeddings(session=session, chunk_ids=chunk_ids, model_id=model.id, embeddings=embeddings)
    saved = save_embeddings(session=session, chunk_ids=chunk_ids, model_id=other_model.id, embeddings=embeddings)

    assert len(saved) == 2


def test_register_embedding_model(session):
    configuration = {
        "normalize_embeddings": True,
        "batch_size": 32,
    }
    
    model = register_embedding_model(
        session=session,
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_revision="main",
        dimension=384,
        configuration=configuration,
    )
    
    saved_model = session.get(EmbeddingModelDB,model.id)
    
    assert saved_model is not None
    assert saved_model.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    assert saved_model.model_revision == "main"
    assert saved_model.dimensions == 384
    assert saved_model.configuration == configuration
    
def test_register_embedding_model_is_idempotent(session):
    arguments = {
        "session": session,
        "model_name": "sentence-transformers/all-MiniLM-L6-v2",
        "model_revision": "main",
        "dimension":384,
        "configuration": {"normalize_embeddings": True},
    }
    
    first_model = register_embedding_model(**arguments)
    second_model = register_embedding_model(**arguments)
    
    saved_models = session.scalars(
        select(EmbeddingModelDB).where(
            EmbeddingModelDB.model_name == "sentence-transformers/all-MiniLM-L6-v2"
        )
    ).all()
    
    assert first_model.id == second_model.id
    assert len(saved_models) == 1
    
def test_register_embedding_model_allows_new_revision(session):
    first_model = register_embedding_model(
        session=session,
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_revision="revision-a",
        dimension=384,
        configuration={"normalize_embeddings": True},
    ) 
    
    second_model = register_embedding_model(
            session=session,
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            model_revision="revision-b",
            dimension=384,
            configuration={"normalize_embeddings": True},
        ) 
    
    assert first_model.id != second_model.id
    
    saved_models = session.scalars(select(EmbeddingModelDB).where(
        EmbeddingModelDB.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    )).all()
    
    assert len(saved_models) == 2

def test_register_embedding_model_rejects_conflicting_metadata(session):
    register_embedding_model(
        session=session,
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_revision="main",
        dimension=384,
        configuration={"normalize_embeddings": True},
    )
    
    with pytest.raises(ValueError, match="metadata"):
        register_embedding_model(
            session=session,
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            model_revision="main",
            dimension=384,
            configuration={"normalize_embeddings": False},
        )

def test_save_document_version_and_chunks(session):
    document_id=f"test-document-{uuid4()}"
    version_id = str(uuid4())
    source = "data/samples/example.pdf"
    
    version = DocumentVersion(
        version_id=version_id,
        document_id=document_id,
        content_hash="a" * 64,
        version_number=1,
    )

    chunks = [
        Chunk(
            chunk_id="page-001-chunk-001",
            source=source,
            page=1,
            text="First test chunk.",
        ),
        Chunk(
            chunk_id="page-001-chunk-002",
            source=source,
            page=1,
            text="Second test chunk.",  
        ),
    ]
    
    save_document_version(session, version, source, GENERAL_METADATA)
    save_chunks(session, version.version_id, chunks)
    
    # Flush pending sql so we can query the inserted records
    session.flush()
    
    saved_document = session.get(SourceDocumentDB, document_id)
    saved_version = session.get(DocumentVersionDB, version_id)
    
    
    saved_chunks = session.scalars(
        select(ChunkDB).where(ChunkDB.version_id == version_id).order_by(ChunkDB.chunk_index)
    ).all()
    
    existing_version = find_existing_version(
        session,
        document_id,
        "a" * 64,
    )

    assert existing_version is not None
    assert existing_version.version_id == version_id

    missing_version = find_existing_version(
        session,
        document_id,
        "b" * 64,
    )

    assert missing_version is None
    
    assert saved_document is not None
    assert saved_document.source == source
    
    assert saved_version is not None
    assert saved_version.content_hash == "a" * 64
    assert saved_version.version_number == 1

    assert len(saved_chunks) == 2
    assert saved_chunks[0].text == "First test chunk."
    assert saved_chunks[0].chunk_index == 1
    assert saved_chunks[1].text == "Second test chunk."
    assert saved_chunks[1].chunk_index == 2


def test_ingest_pdf_is_idempotent(session):
    
    pdf_path = "data/samples/example.pdf"
    document_id = f"test-document-{uuid4()}"
    
    first_result = ingest_pdf(session, pdf_path, document_id, GENERAL_METADATA)
    
    saved_version = session.get(DocumentVersionDB, first_result[1],)
    
    assert saved_version is not None
    assert saved_version.document_id == document_id
    assert saved_version.version_number == 1
    
    assert first_result[0] is True
    assert first_result[2] > 0
    
    second_result = ingest_pdf(session, pdf_path, document_id, GENERAL_METADATA)
    
    assert second_result[0] is False
    assert second_result[1] == first_result[1]
    assert second_result[2] == 0
    
    saved_chunks = session.scalars(select(ChunkDB).where(
        ChunkDB.version_id == first_result[1]
    )).all()
    
    assert len(saved_chunks) == first_result[2]
    
    
def test_ingest_updated_pdf_creates_new_version(session,tmp_path):
    pdf_path = tmp_path / "changing_document.pdf"    
    document_id = f"test-document-{uuid4()}"
    
    # Create the original PDF
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72,72), "This is the original document.")
    pdf.save(pdf_path)
    pdf.close()

    # Ingest the original PDF.
    first_result = ingest_pdf(
        session,
        pdf_path,
        document_id,
        GENERAL_METADATA,
    )

    assert first_result[0] is True

    first_version_id = first_result[1]
    first_chunk_count = first_result[2]

    # Replace the PDF contents with an updated document.
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text(
        (72, 72),
        "This is the updated document with different content.",
    )
    pdf.save(pdf_path)
    pdf.close()

    # Ingest the updated PDF using the same document identity.
    second_result = ingest_pdf(
        session,
        pdf_path,
        document_id,
        GENERAL_METADATA,
    )

    assert second_result[0] is True
    assert second_result[1] != first_version_id

    second_version_id = second_result[1]

    # Retrieve both versions from the database.
    versions = session.scalars(
        select(DocumentVersionDB)
        .where(DocumentVersionDB.document_id == document_id)
        .order_by(DocumentVersionDB.version_number)
    ).all()

    assert len(versions) == 2
    assert versions[0].version_number == 1
    assert versions[1].version_number == 2

    # Verify that both versions still have their chunks.
    first_chunks = session.scalars(
        select(ChunkDB).where(
            ChunkDB.version_id == first_version_id
        )
    ).all()

    second_chunks = session.scalars(
        select(ChunkDB).where(
            ChunkDB.version_id == second_version_id
        )
    ).all()

    assert len(first_chunks) == first_chunk_count
    assert len(second_chunks) == second_result[2]
    assert len(first_chunks) > 0
    assert len(second_chunks) > 0


def test_ingest_pdf_rolls_back_when_chunk_saving_fails(session, monkeypatch):
    document_id = f"test-document-{uuid4()}"
    
    def fail_saving_chunks(session, version_id, chunks):
        raise RuntimeError("Simulated chunk saving failure")
    
    monkeypatch.setattr(
        "aipm_rag.persistence.save_chunks",
        fail_saving_chunks,
    )
    
    with pytest.raises(RuntimeError, match="Simulated chunk saving failure"):
        with session.begin_nested():
            ingest_pdf(
                session,
                "data/samples/example.pdf",
                document_id,
                GENERAL_METADATA,
            )
    
    saved_version = session.scalar(select(DocumentVersionDB).where(
        DocumentVersionDB.document_id == document_id
    ))
    
    saved_document = session.get(SourceDocumentDB, document_id)
    
    assert saved_version is None
    assert saved_document is None
    
    
def test_concurrent_ingestion_creates_sequential_versions(
    session, tmp_path, monkeypatch,
):
    document_id = f"concurrent-document-{uuid4()}"
    engine = session.get_bind()
    
    # Create 2 pdfs containing different content
    pdf_paths = [
        tmp_path / "revision_a.pdf",
        tmp_path / "revision_b.pdf",
    ]
    
    for path, content in zip(
        pdf_paths, 
        ["Original PM handbook.", "Updated PM handbook."],
    ):
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72,72), content)
        pdf.save(path)
        pdf.close()
    
    # Events let us control the order of the two workers.
    worker_a_acquired_lock = threading.Event()
    worker_b_requested_lock = threading.Event()
    worker_b_acquired_lock = threading.Event()
    release_worker_a = threading.Event()
    
    original_lock = lock_document_ingestion
    def controlled_lock(session, document_id):
        if threading.current_thread().name == "worker-a":
            original_lock(session, document_id)
            worker_a_acquired_lock.set()

            if not release_worker_a.wait(timeout=10):
                raise TimeoutError("Worker A was not released")

        elif threading.current_thread().name == "worker-b":
            worker_b_requested_lock.set()
            original_lock(session, document_id)
            worker_b_acquired_lock.set()
            
            
    monkeypatch.setattr(
        "aipm_rag.persistence.lock_document_ingestion",
        controlled_lock,
    )
    
    results = []
    errors = []
    
    def run_ingestion(pdf_path):
        try:
            # Each woorker gets its own session and tracnsaction
            with Session(engine) as worker_session:
                with worker_session.begin():
                    result = ingest_pdf(
                        worker_session, 
                        pdf_path, 
                        document_id,
                        GENERAL_METADATA,
                    )
                    results.append(result)
                    
        except Exception as error:
            errors.append(error)
    
    worker_a = threading.Thread(
        target=run_ingestion,
        args=(pdf_paths[0],),
        name="worker-a",
    )
    
    worker_b = threading.Thread(
        target=run_ingestion,
        args=(pdf_paths[1],),
        name="worker-b",
    )
    
    worker_a_started = False
    worker_b_started = False
    
    try:
        # A acquires the lock first and deliberately hols it
        worker_a.start()
        worker_a_started = True

        assert worker_a_acquired_lock.wait(timeout=5)

        # B now requests the same lock.
        worker_b.start()
        worker_b_started = True


        assert worker_b_requested_lock.wait(timeout=5)

        # B must not acquire the lock while A holds it.
        assert not worker_b_acquired_lock.wait(timeout=0.2)
    finally:
        # Allow A to finish and release its transaction lock.
        release_worker_a.set()

        if worker_a_started:
            worker_a.join(timeout=10)
        
        if worker_b_started:
            worker_b.join(timeout=10)

    assert not worker_a.is_alive()
    assert not worker_b.is_alive()
    assert errors == []
    
    # Both ingestions should have succeeded.
    assert len(results) == 2
    assert all(result[0] is True for result in results)

    # Verify the database contains sequential versions.
    with Session(engine) as verification_session:
        versions = verification_session.scalars(
            select(DocumentVersionDB)
            .where(
                DocumentVersionDB.document_id == document_id
            )
            .order_by(DocumentVersionDB.version_number)
        ).all()

        assert [version.version_number for version in versions] == [1, 2]

    # Clean up records created by these independently committed workers.
    with Session(engine) as cleanup_session:
        with cleanup_session.begin():
            version_ids = select(DocumentVersionDB.version_id).where(
                DocumentVersionDB.document_id == document_id
            )

            cleanup_session.execute(
                delete(ChunkDB).where(
                    ChunkDB.version_id.in_(version_ids)
                )
            )

            cleanup_session.execute(
                delete(DocumentVersionDB).where(
                    DocumentVersionDB.document_id == document_id
                )
            )

            cleanup_session.execute(
                delete(SourceDocumentDB).where(
                    SourceDocumentDB.document_id == document_id
                )
            )
            


def test_ingest_empty_pdf_does_not_persist_version(
    session, tmp_path
):
    pdf_path = tmp_path / "empty_document.pdf"
    document_id = f"empty-document-{uuid4()}"

    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(pdf_path)

    with pytest.raises(ValueError, match="no extractable text"):
        ingest_pdf(
            session,
            pdf_path,
            document_id,
            GENERAL_METADATA,
        )

    saved_document = session.get(
        SourceDocumentDB,
        document_id,
    )

    saved_versions = session.scalars(
        select(DocumentVersionDB).where(
            DocumentVersionDB.document_id == document_id
        )
    ).all()

    assert saved_document is None
    assert saved_versions == []


def test_save_document_version_stores_the_given_metadata(session):
    project_metadata = DocumentMetadata(
        title="notes.docx",
        source_type="project_file",
        collection=None,
        approved=True,
        project_id="p9",
        user_id="u1",
        attribution="Uploaded by the project owner.",
        usage_conditions="Private to the project.",
    )

    for document_id, metadata in [
        ("shared-document", GENERAL_METADATA),
        ("project-document", project_metadata),
    ]:
        version = DocumentVersion(
            version_id=str(uuid4()),
            document_id=document_id,
            content_hash="a" * 64,
            version_number=1,
        )

        save_document_version(session, version, "upload", metadata)

        saved = session.get(SourceDocumentDB, document_id)

        assert DocumentMetadata(
            title=saved.title,
            source_type=saved.source_type,
            collection=saved.collection,
            approved=saved.approved,
            project_id=saved.project_id,
            user_id=saved.user_id,
            attribution=saved.attribution,
            usage_conditions=saved.usage_conditions,
        ) == metadata


def test_ingest_pdf_requires_and_stores_metadata(session):
    document_id = f"test-document-{uuid4()}"

    with pytest.raises(TypeError, match="metadata"):
        ingest_pdf(session, "data/samples/example.pdf", document_id)

    metadata = DocumentMetadata(
        title="example.pdf",
        source_type="template",
        collection="school",
        approved=False,
        project_id=None,
        user_id=None,
        attribution="© Example Publisher",
        usage_conditions="Source-stated terms: none identified.",
    )

    ingest_pdf(session, "data/samples/example.pdf", document_id, metadata)

    saved = session.get(SourceDocumentDB, document_id)

    assert saved.title == "example.pdf"
    assert saved.source_type == "template"
    assert saved.collection == "school"
    assert saved.approved is False
    assert saved.project_id is None
    assert saved.user_id is None
    assert saved.attribution == "© Example Publisher"
    assert saved.usage_conditions == "Source-stated terms: none identified."


def test_chunks_without_a_page_are_saved_and_embedded(session):
    """A Word file's chunks have no page; they must still store and embed."""

    version = DocumentVersion(
        version_id=str(uuid4()),
        document_id=f"test-document-{uuid4()}",
        content_hash="a" * 64,
        version_number=1,
    )
    save_document_version(session, version, "plan.docx", GENERAL_METADATA)

    save_chunks(
        session,
        version.version_id,
        [
            Chunk(chunk_id="chunk-001", source="plan.docx", page=None, text="First."),
            Chunk(chunk_id="chunk-002", source="plan.docx", page=None, text="Second."),
        ],
    )

    saved_chunks = session.scalars(
        select(ChunkDB)
        .where(ChunkDB.version_id == version.version_id)
        .order_by(ChunkDB.chunk_index)
    ).all()

    assert [(chunk.page, chunk.chunk_index, chunk.text) for chunk in saved_chunks] == [
        (None, 1, "First."),
        (None, 2, "Second."),
    ]

    saved_embeddings = embed_document_version(
        session=session,
        version_id=version.version_id,
        model=create_mock_embedding_model(),
        model_name="test-model",
        model_revision="revision-1",
    )

    assert [embedding.chunk_id for embedding in saved_embeddings] == [
        chunk.id for chunk in saved_chunks
    ]
