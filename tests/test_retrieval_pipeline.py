"""Integration tests for the retrieval pipeline.

These run against the aipm_rag_test database with small generated PDFs and
fake models, so they never touch the real corpus and need no model downloads.
"""

from dataclasses import fields

import pytest
from sqlalchemy import func, select

from aipm_rag.db_models import ChunkDB, ChunkEmbeddingDB, DocumentVersionDB
from aipm_rag.embeddings import MODEL_NAME, MODEL_REVISION
from aipm_rag.models import DocumentMetadata
from aipm_rag.persistence import embed_document_version, ingest_pdf
from aipm_rag.retrieval.bm25 import make_bm25_retriever
from aipm_rag.retrieval.chunks import RetrievedChunk, fetch_chunks
from aipm_rag.retrieval.pipeline import (
    FROZEN_BASELINE,
    build_retrieval_pipeline,
)
from conftest import FakeCrossEncoder, FakeEmbeddingModel, write_pdf

CATS_V1 = "Cats purr when they are content. Felines sleep for most of the day."
CATS_V2 = "Parrots mimic human speech. Macaws live for many decades."
DOGS = "Dogs bark at strangers. Puppies chew on shoes and furniture."


def ingest_and_embed(
    SessionLocal, pdf_path, document_id, **metadata_overrides
) -> tuple[bool, str, int]:
    """Ingest and embed in one transaction, as the application will."""

    metadata = {
        "title": pdf_path.name,
        "source_type": "general",
        "collection": "general",
        "approved": True,
        "project_id": None,
        "user_id": None,
        "attribution": None,
        "usage_conditions": None,
    }

    with SessionLocal.begin() as session:
        created, version_id, chunk_count = ingest_pdf(
            session=session,
            pdf_path=pdf_path,
            document_id=document_id,
            metadata=DocumentMetadata(**{**metadata, **metadata_overrides}),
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
    assert top.source_type == "general"
    assert top.collection == "general"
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


HAMSTERS = "Hamsters run on wheels at night. Gerbils dig long tunnels."

# document_id -> (text, source_type, collection, project_id, user_id)
TYPED_DOCUMENTS = {
    "school-doc": (CATS_V1, "school", "school", None, None),
    "general-doc": (DOGS, "general", "general", None, None),
    "template-doc": (CATS_V2, "template", "general", None, None),
    "faq-doc": ("Owls hunt at night. Barn owls nest in old buildings.", "approved_faq", "school", None, None),
    # A project file belongs to no shared collection.
    "project-doc": (HAMSTERS, "project_file", None, "project-1", "user-1"),
}

TYPED_QUESTIONS = {
    "school-doc": "cats purr felines",
    "general-doc": "dogs bark puppies",
    "template-doc": "parrots mimic macaws",
    "faq-doc": "owls hunt barn",
    "project-doc": "hamsters wheels gerbils",
}


def ingest_typed_documents(SessionLocal, tmp_path) -> None:
    for document_id, (body, source_type, collection, project_id, user_id) in (
        TYPED_DOCUMENTS.items()
    ):
        write_pdf(tmp_path / f"{document_id}.pdf", body)
        ingest_and_embed(
            SessionLocal,
            tmp_path / f"{document_id}.pdf",
            document_id,
            source_type=source_type,
            collection=collection,
            project_id=project_id,
            user_id=user_id,
        )


def test_retrieved_chunk_has_source_type_and_collection_fields():
    names = [field.name for field in fields(RetrievedChunk)]

    assert "source_type" in names
    assert "collection" in names


def test_pipeline_results_carry_each_documents_source_type_and_collection(
    SessionLocal, tmp_path
):
    ingest_typed_documents(SessionLocal, tmp_path)
    pipeline = build_pipeline(SessionLocal)

    for document_id, question in TYPED_QUESTIONS.items():
        _, source_type, collection, _, _ = TYPED_DOCUMENTS[document_id]

        results = pipeline.retrieve(question)
        top = results[0]

        assert top.document_id == document_id
        assert top.source_type == source_type
        assert top.collection == collection

        # Every hit carries its own document's values, not the top hit's.
        for chunk in results:
            expected = TYPED_DOCUMENTS[chunk.document_id]
            assert (chunk.source_type, chunk.collection) == (expected[1], expected[2])

    project_hit = pipeline.retrieve(TYPED_QUESTIONS["project-doc"])[0]
    assert project_hit.source_type == "project_file"
    assert project_hit.collection is None


@pytest.mark.parametrize("stage", ["vector", "bm25", "hybrid", "reranked"])
def test_every_retriever_stage_preserves_source_type_and_collection(
    SessionLocal, tmp_path, stage
):
    ingest_typed_documents(SessionLocal, tmp_path)
    retriever = getattr(build_pipeline(SessionLocal), stage)

    for document_id, question in TYPED_QUESTIONS.items():
        _, source_type, collection, _, _ = TYPED_DOCUMENTS[document_id]

        chunk_ids = retriever(question, 5)

        # The stage still returns plain chunk IDs, as the evaluation expects.
        assert chunk_ids and all(isinstance(chunk_id, int) for chunk_id in chunk_ids)

        chunks = fetch_chunks(SessionLocal, chunk_ids)
        assert [chunk.chunk_id for chunk in chunks] == chunk_ids

        assert chunks[0].document_id == document_id
        assert chunks[0].source_type == source_type
        assert chunks[0].collection == collection


def test_source_type_and_collection_follow_the_document_across_versions(
    SessionLocal, tmp_path
):
    write_pdf(tmp_path / "form.pdf", CATS_V1)
    ingest_and_embed(
        SessionLocal, tmp_path / "form.pdf", "form", source_type="template"
    )

    write_pdf(tmp_path / "form.pdf", CATS_V2)
    ingest_and_embed(
        SessionLocal, tmp_path / "form.pdf", "form", source_type="template"
    )

    top = build_pipeline(SessionLocal).retrieve("parrots mimic macaws")[0]

    assert top.version_number == 2
    assert (top.source_type, top.collection) == ("template", "general")
