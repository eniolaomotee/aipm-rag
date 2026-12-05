"""Integration tests for the retrieval pipeline.

These run against the aipm_rag_test database with small generated PDFs and
fake models, so they never touch the real corpus and need no model downloads.
"""

import re
import zlib
from dataclasses import fields

import numpy as np
import pymupdf
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from aipm_rag.database import create_database_engine
from aipm_rag.db_models import Base, ChunkDB, ChunkEmbeddingDB, DocumentVersionDB
from aipm_rag.embeddings import MODEL_NAME, MODEL_REVISION
from aipm_rag.models import DocumentMetadata
from aipm_rag.persistence import embed_document_version, ingest_pdf
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.chunks import RetrievedChunk, fetch_chunks
from aipm_rag.retrieval.pipeline import (
    FROZEN_BASELINE,
    build_retrieval_pipeline,
)

CATS_V1 = "Cats purr when they are content. Felines sleep for most of the day."
CATS_V2 = "Parrots mimic human speech. Macaws live for many decades."
DOGS = "Dogs bark at strangers. Puppies chew on shoes and furniture."


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


class FakeEmbeddingModel:
    """Deterministic bag-of-words vectors: shared words give closer vectors."""

    def get_sentence_embedding_dimension(self) -> int:
        return 384

    def encode(self, texts, **kwargs):
        vectors = np.zeros((len(texts), 384), dtype=np.float32)

        for row, text in enumerate(texts):
            for word in words(text):
                vectors[row, zlib.crc32(word.encode()) % 384] += 1.0

            if not vectors[row].any():
                vectors[row, 0] = 1.0

        return vectors


class FakeCrossEncoder:
    """Scores a passage by how many question words it contains."""

    def predict(self, pairs):
        return [
            len(set(words(question)) & set(words(passage)))
            for question, passage in pairs
        ]


def write_pdf(path, text: str) -> None:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), text)
        pdf.save(path)


@pytest.fixture
def SessionLocal():
    engine = create_database_engine(database_name="aipm_rag_test")

    if engine.url.database != "aipm_rag_test":
        engine.dispose()
        pytest.fail("Retrieval tests may only run against aipm_rag_test")

    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    try:
        yield sessionmaker(bind=engine)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def ingest_and_embed(SessionLocal, pdf_path, document_id) -> tuple[bool, str, int]:
    """Ingest and embed in one transaction, as the application will."""

    with SessionLocal.begin() as session:
        created, version_id, chunk_count = ingest_pdf(
            session=session,
            pdf_path=pdf_path,
            document_id=document_id,
            metadata=DocumentMetadata(
                title=pdf_path.name,
                source_type="general",
                collection="general",
                approved=True,
                project_id=None,
                user_id=None,
            ),
        )

        if created:
            embed_document_version(
                session=session,
                version_id=version_id,
                model=FakeEmbeddingModel(),
                model_name=MODEL_NAME,
                model_revision=MODEL_REVISION,
            )

    return created, version_id, chunk_count


def build_pipeline(SessionLocal):
    return build_retrieval_pipeline(
        SessionLocal,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )


def count(SessionLocal, model) -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_frozen_baseline_parameters_are_unchanged():
    """Guards the benchmarked configuration against accidental edits."""

    assert {
        field.name: getattr(FROZEN_BASELINE, field.name)
        for field in fields(FROZEN_BASELINE)
    } == {
        "embedding_model_name": "sentence-transformers/all-MiniLM-L6-v2",
        "embedding_model_revision": "main",
        "reranker_model_name": "cross-encoder/ms-marco-MiniLM-L-6-v2",
        "candidate_k": 20,
        "rrf_k": 60,
        "vector_weight": 1.0,
        "bm25_weight": 1.0,
        "bm25_k1": 1.5,
        "bm25_b": 0.75,
        "top_k": 5,
    }


def test_pipeline_on_empty_database_returns_no_chunks(SessionLocal):
    pipeline = build_pipeline(SessionLocal)

    assert pipeline.retrieve("Why do cats purr?") == []


def test_pipeline_rejects_empty_question_and_invalid_k(SessionLocal):
    pipeline = build_pipeline(SessionLocal)

    with pytest.raises(ValueError, match="Question cannot be empty"):
        pipeline.retrieve("   ")

    with pytest.raises(ValueError, match="k must be greater than zero"):
        pipeline.retrieve("Why do cats purr?", k=0)


def test_two_documents_are_both_embedded_and_retrievable(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS_V1)
    write_pdf(tmp_path / "dogs.pdf", DOGS)

    cats = ingest_and_embed(SessionLocal, tmp_path / "cats.pdf", "cats")
    # Embedding the second document is what the save_embeddings bug broke.
    dogs = ingest_and_embed(SessionLocal, tmp_path / "dogs.pdf", "dogs")

    assert cats[0] is True and dogs[0] is True
    assert count(SessionLocal, ChunkEmbeddingDB) == count(SessionLocal, ChunkDB) == 2

    pipeline = build_pipeline(SessionLocal)

    cat_results = pipeline.retrieve("Why do cats purr?")
    dog_results = pipeline.retrieve("Why do dogs bark at strangers?")

    assert all(isinstance(chunk, RetrievedChunk) for chunk in cat_results)

    top = cat_results[0]
    assert top.document_id == "cats"
    assert top.version_id == cats[1]
    assert top.version_number == 1
    assert top.page == 1
    assert top.chunk_index == 1
    assert top.source == str(tmp_path / "cats.pdf")
    assert "Cats purr" in top.text

    assert dog_results[0].document_id == "dogs"


def test_duplicate_ingestion_changes_nothing(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS_V1)

    first = ingest_and_embed(SessionLocal, tmp_path / "cats.pdf", "cats")
    second = ingest_and_embed(SessionLocal, tmp_path / "cats.pdf", "cats")

    assert first[0] is True
    assert second == (False, first[1], 0)

    assert count(SessionLocal, DocumentVersionDB) == 1
    assert count(SessionLocal, ChunkDB) == 1
    assert count(SessionLocal, ChunkEmbeddingDB) == 1


def test_replaced_version_is_no_longer_retrieved(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS_V1)
    write_pdf(tmp_path / "dogs.pdf", DOGS)

    ingest_and_embed(SessionLocal, tmp_path / "cats.pdf", "cats")
    ingest_and_embed(SessionLocal, tmp_path / "dogs.pdf", "dogs")

    # Built before the replacement, so its BM25 index starts out stale.
    pipeline = build_pipeline(SessionLocal)
    assert "Cats purr" in pipeline.retrieve("Why do cats purr?")[0].text

    write_pdf(tmp_path / "cats.pdf", CATS_V2)
    created, new_version_id, _ = ingest_and_embed(
        SessionLocal, tmp_path / "cats.pdf", "cats"
    )

    assert created is True
    # The old version's rows are kept; only retrieval stops using them.
    assert count(SessionLocal, DocumentVersionDB) == 3
    assert count(SessionLocal, ChunkDB) == 3

    for question in ["Why do cats purr?", "Which birds mimic human speech?"]:
        for chunk in pipeline.retrieve(question):
            assert "Cats purr" not in chunk.text
            if chunk.document_id == "cats":
                assert chunk.version_id == new_version_id
                assert chunk.version_number == 2

    # Each stage on its own also ignores the old version.
    with SessionLocal() as session:
        old_chunk_ids = set(
            session.scalars(
                select(ChunkDB.id)
                .join(DocumentVersionDB)
                .where(
                    DocumentVersionDB.document_id == "cats",
                    DocumentVersionDB.version_number == 1,
                )
            )
        )

    assert old_chunk_ids
    for retriever in (pipeline.vector, pipeline.bm25, pipeline.hybrid):
        assert not old_chunk_ids & set(retriever("cats purr felines", 10))

    parrots = pipeline.retrieve("Which birds mimic human speech?")
    assert parrots[0].document_id == "cats"
    assert "Parrots mimic" in parrots[0].text

    # The other document is unaffected.
    assert pipeline.retrieve("Why do dogs bark at strangers?")[0].document_id == "dogs"


def test_bm25_index_refreshes_only_when_the_corpus_changes(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS_V1)
    ingest_and_embed(SessionLocal, tmp_path / "cats.pdf", "cats")

    bm25 = make_bm25_retriever(SessionLocal)

    assert bm25.refresh_if_stale() is False
    assert bm25("dogs bark", 5) == []

    write_pdf(tmp_path / "dogs.pdf", DOGS)
    ingest_and_embed(SessionLocal, tmp_path / "dogs.pdf", "dogs")

    # Stale until refreshed: the new document is not searchable yet.
    assert bm25("dogs bark", 5) == []

    assert bm25.refresh_if_stale() is True
    assert len(bm25("dogs bark", 5)) == 1
    assert bm25.refresh_if_stale() is False


def test_fetch_chunks_preserves_order_and_skips_missing_ids(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS_V1)
    write_pdf(tmp_path / "dogs.pdf", DOGS)
    ingest_and_embed(SessionLocal, tmp_path / "cats.pdf", "cats")
    ingest_and_embed(SessionLocal, tmp_path / "dogs.pdf", "dogs")

    with SessionLocal() as session:
        ids = list(session.scalars(select(ChunkDB.id).order_by(ChunkDB.id)))

    reversed_ids = list(reversed(ids))

    fetched = fetch_chunks(SessionLocal, [reversed_ids[0], 999_999, reversed_ids[1]])

    assert [chunk.chunk_id for chunk in fetched] == reversed_ids
    assert fetch_chunks(SessionLocal, []) == []
