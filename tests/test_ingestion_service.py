"""Tests for the ingestion service, on aipm_rag_test with generated files."""

import docx
import openpyxl
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from aipm_rag.db_models import (
    ChunkDB,
    ChunkEmbeddingDB,
    DocumentVersionDB,
    SourceDocumentDB,
)
from aipm_rag.ingestion_service import (
    IngestionResult,
    MetadataConflictError,
    delete_shared_document,
    ingest_shared_document,
)
from aipm_rag.models import DocumentMetadata
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline
from conftest import FakeCrossEncoder, FakeEmbeddingModel, write_pdf

CATS = "Cats purr when they are content. Felines sleep for most of the day."
PARROTS = "Parrots mimic human speech. Macaws live for many decades."
DOGS = "Dogs bark at strangers. Puppies chew on shoes and furniture."


def shared_metadata(**overrides) -> DocumentMetadata:
    values = {
        "title": "Animals.pdf",
        "source_type": "general",
        "collection": "general",
        "approved": True,
        "project_id": None,
        "user_id": None,
        "attribution": None,
        "usage_conditions": None,
    }
    return DocumentMetadata(**{**values, **overrides})


def write_docx(path, heading: str, paragraphs: list[str]) -> None:
    document = docx.Document()
    document.add_heading(heading, level=1)
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    document.save(path)


def write_xlsx(path, sheets: dict[str, list[list]]) -> None:
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    workbook.save(path)


def ingest(SessionLocal, path, document_id, metadata=None, model=None) -> IngestionResult:
    with SessionLocal.begin() as session:
        return ingest_shared_document(
            session,
            path,
            document_id,
            metadata or shared_metadata(),
            model or FakeEmbeddingModel(),
        )


def delete(SessionLocal, document_id) -> bool:
    with SessionLocal.begin() as session:
        return delete_shared_document(session, document_id)


def count(SessionLocal, model) -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(model))


def row_counts(SessionLocal) -> tuple[int, int, int, int]:
    return tuple(
        count(SessionLocal, model)
        for model in (SourceDocumentDB, DocumentVersionDB, ChunkDB, ChunkEmbeddingDB)
    )


def build_pipeline(SessionLocal):
    return build_retrieval_pipeline(
        SessionLocal,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )


def insert_project_document(SessionLocal, document_id: str) -> None:
    with SessionLocal.begin() as session:
        session.add(
            SourceDocumentDB(
                document_id=document_id,
                source="upload",
                title="notes.docx",
                source_type="project_file",
                collection=None,
                approved=True,
                project_id="p9",
                user_id="u1",
            )
        )


# --- Ingesting each file type ----------------------------------------------------


def test_ingests_a_pdf_with_chunks_embeddings_and_metadata(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)
    metadata = shared_metadata(
        title="Cats.pdf", source_type="school", collection="school", approved=False
    )

    result = ingest(SessionLocal, path, "cats", metadata)

    assert result.document_id == "cats"
    assert result.version_number == 1
    assert result.created is True
    assert result.chunk_count == 1
    assert row_counts(SessionLocal) == (1, 1, 1, 1)

    with SessionLocal() as session:
        document = session.get(SourceDocumentDB, "cats")
        chunk = session.scalar(select(ChunkDB))

        assert document.source == str(path)
        assert (
            document.title,
            document.source_type,
            document.collection,
            document.approved,
            document.project_id,
            document.user_id,
        ) == ("Cats.pdf", "school", "school", False, None, None)
        assert chunk.version_id == result.version_id
        assert chunk.page == 1


def test_ingests_a_docx_as_chunks_without_a_page(SessionLocal, tmp_path):
    path = tmp_path / "charter.docx"
    write_docx(path, "Project Charter", [f"Sentence {n} about scope." for n in range(120)])

    result = ingest(SessionLocal, path, "charter", shared_metadata(title="Charter.docx"))

    assert result.created is True
    assert result.chunk_count > 1

    with SessionLocal() as session:
        chunks = session.scalars(select(ChunkDB).order_by(ChunkDB.chunk_index)).all()

    assert len(chunks) == result.chunk_count
    assert all(chunk.page is None for chunk in chunks)
    assert [chunk.chunk_index for chunk in chunks] == list(range(1, len(chunks) + 1))
    assert chunks[0].text.startswith("# Project Charter")
    assert count(SessionLocal, ChunkEmbeddingDB) == result.chunk_count


def test_ingests_an_xlsx_with_one_page_per_sheet(SessionLocal, tmp_path):
    path = tmp_path / "register.xlsx"
    write_xlsx(
        path,
        {
            "Risks": [["Risk", "Owner"], ["Late delivery", "Ada"]],
            "Empty": [],
            "Issues": [["Issue", "Raised"], ["Scope creep", "Ben"]],
        },
    )

    result = ingest(SessionLocal, path, "register", shared_metadata(title="Register.xlsx"))

    assert result.chunk_count == 2

    with SessionLocal() as session:
        chunks = session.scalars(select(ChunkDB).order_by(ChunkDB.page)).all()

    # The empty second sheet stores nothing, and the third keeps position 3.
    assert [(chunk.page, chunk.chunk_index) for chunk in chunks] == [(1, 1), (3, 1)]
    assert chunks[0].text.startswith("## Risks")
    assert chunks[1].text.startswith("## Issues")
    assert count(SessionLocal, ChunkEmbeddingDB) == 2


def test_all_three_types_are_retrievable_together(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS)
    write_docx(tmp_path / "dogs.docx", "Dogs", [DOGS])
    write_xlsx(tmp_path / "birds.xlsx", {"Birds": [["Parrots mimic human speech"]]})

    ingest(SessionLocal, tmp_path / "cats.pdf", "cats", shared_metadata(title="cats.pdf"))
    ingest(SessionLocal, tmp_path / "dogs.docx", "dogs", shared_metadata(title="dogs.docx"))
    ingest(SessionLocal, tmp_path / "birds.xlsx", "birds", shared_metadata(title="birds.xlsx"))

    pipeline = build_pipeline(SessionLocal)

    cats = pipeline.retrieve("Why do cats purr?")[0]
    dogs = pipeline.retrieve("Why do dogs bark at strangers?")[0]
    birds = pipeline.retrieve("Which parrots mimic human speech?")[0]

    assert (cats.document_id, cats.page) == ("cats", 1)
    assert (dogs.document_id, dogs.page) == ("dogs", None)
    assert (birds.document_id, birds.page) == ("birds", 1)


# --- Atomicity and rejected input ------------------------------------------------


def test_nothing_is_stored_when_embedding_fails(SessionLocal, tmp_path):
    class FailingModel(FakeEmbeddingModel):
        def encode(self, texts, **kwargs):
            raise RuntimeError("Simulated embedding failure")

    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    with pytest.raises(RuntimeError, match="Simulated embedding failure"):
        ingest(SessionLocal, path, "cats", model=FailingModel())

    assert row_counts(SessionLocal) == (0, 0, 0, 0)


def test_failed_new_version_leaves_the_previous_version_in_place(SessionLocal, tmp_path):
    class FailingModel(FakeEmbeddingModel):
        def encode(self, texts, **kwargs):
            raise RuntimeError("Simulated embedding failure")

    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)
    first = ingest(SessionLocal, path, "cats")

    write_pdf(path, PARROTS)

    with pytest.raises(RuntimeError, match="Simulated embedding failure"):
        ingest(SessionLocal, path, "cats", model=FailingModel())

    assert row_counts(SessionLocal) == (1, 1, 1, 1)

    with SessionLocal() as session:
        assert session.scalar(select(DocumentVersionDB.version_id)) == first.version_id


@pytest.mark.parametrize("name", ["notes.txt", "legacy.doc", "legacy.xls"])
def test_unsupported_file_type_is_rejected_and_stores_nothing(SessionLocal, tmp_path, name):
    path = tmp_path / name
    path.write_text("some text")

    with pytest.raises(ValueError, match="Unsupported file type"):
        ingest(SessionLocal, path, "notes")

    assert row_counts(SessionLocal) == (0, 0, 0, 0)


def test_file_with_no_text_is_rejected_and_stores_nothing(SessionLocal, tmp_path):
    path = tmp_path / "empty.docx"
    docx.Document().save(path)

    with pytest.raises(ValueError, match="no extractable text"):
        ingest(SessionLocal, path, "empty")

    assert row_counts(SessionLocal) == (0, 0, 0, 0)


@pytest.mark.parametrize("document_id", ["", "   ", None])
def test_blank_document_id_is_rejected(SessionLocal, tmp_path, document_id):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    with pytest.raises(ValueError, match="document_id cannot be empty"):
        ingest(SessionLocal, path, document_id)

    with pytest.raises(ValueError, match="document_id cannot be empty"):
        delete(SessionLocal, document_id)


def test_metadata_the_database_rejects_stores_nothing(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    # A shared document must have a collection.
    with pytest.raises(IntegrityError, match="ck_source_documents_collection_scope"):
        ingest(SessionLocal, path, "cats", shared_metadata(collection=None))

    assert row_counts(SessionLocal) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    "owner",
    [
        {"project_id": "p9", "user_id": "u1"},
        {"project_id": "p9"},
        {"user_id": "u1"},
    ],
)
def test_shared_ingestion_refuses_project_owned_metadata(SessionLocal, tmp_path, owner):
    path = tmp_path / "notes.pdf"
    write_pdf(path, CATS)
    metadata = shared_metadata(source_type="project_file", collection=None, **owner)

    with pytest.raises(ValueError, match="does not accept project-owned documents"):
        ingest(SessionLocal, path, "notes", metadata)

    assert row_counts(SessionLocal) == (0, 0, 0, 0)


# --- Re-ingestion ------------------------------------------------------------------


def test_same_content_again_is_a_no_op(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    first = ingest(SessionLocal, path, "cats")
    second = ingest(SessionLocal, path, "cats")

    assert second == IngestionResult(
        document_id="cats",
        version_id=first.version_id,
        version_number=1,
        created=False,
        chunk_count=0,
    )
    assert row_counts(SessionLocal) == (1, 1, 1, 1)


def test_changed_content_becomes_the_next_version_and_replaces_search_results(
    SessionLocal, tmp_path
):
    path = tmp_path / "animals.pdf"
    write_pdf(path, CATS)
    first = ingest(SessionLocal, path, "animals")

    pipeline = build_pipeline(SessionLocal)
    assert "Cats purr" in pipeline.retrieve("Why do cats purr?")[0].text

    write_pdf(path, PARROTS)
    second = ingest(SessionLocal, path, "animals")

    assert second.created is True
    assert second.version_number == 2
    assert second.version_id != first.version_id
    # The first version's rows are kept; only search stops using them.
    assert row_counts(SessionLocal) == (1, 2, 2, 2)

    results = pipeline.retrieve("Which birds mimic human speech?")
    assert [chunk.version_number for chunk in results] == [2]
    assert "Parrots mimic" in results[0].text
    assert all("Cats purr" not in c.text for c in pipeline.retrieve("Why do cats purr?"))


def test_reverted_content_becomes_a_new_latest_version(SessionLocal, tmp_path):
    path = tmp_path / "animals.pdf"

    write_pdf(path, CATS)
    original_bytes = path.read_bytes()
    first = ingest(SessionLocal, path, "animals")

    write_pdf(path, PARROTS)
    ingest(SessionLocal, path, "animals")

    pipeline = build_pipeline(SessionLocal)
    assert "Parrots mimic" in pipeline.retrieve("Which birds mimic speech?")[0].text

    with SessionLocal() as session:
        first_hash = session.get(DocumentVersionDB, first.version_id).content_hash

    # Put back the exact bytes of the first version.
    path.write_bytes(original_bytes)
    third = ingest(SessionLocal, path, "animals")

    assert third.created is True
    assert third.version_number == 3

    with SessionLocal() as session:
        versions = session.execute(
            select(DocumentVersionDB.version_number, DocumentVersionDB.content_hash)
            .order_by(DocumentVersionDB.version_number)
        ).all()

    assert [number for number, _ in versions] == [1, 2, 3]
    assert versions[2].content_hash == first_hash == versions[0].content_hash
    assert versions[1].content_hash != first_hash

    results = pipeline.retrieve("Why do cats purr?")
    assert "Cats purr" in results[0].text
    assert results[0].version_number == 3
    assert all(
        "Parrots mimic" not in chunk.text
        for chunk in pipeline.retrieve("Which birds mimic speech?")
    )

    # Ingesting the reverted file once more is a no-op against version 3.
    assert ingest(SessionLocal, path, "animals") == IngestionResult(
        document_id="animals",
        version_id=third.version_id,
        version_number=3,
        created=False,
        chunk_count=0,
    )


def test_same_file_under_another_document_id_is_a_separate_document(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    first = ingest(SessionLocal, path, "cats-a")
    second = ingest(SessionLocal, path, "cats-b")

    assert second.created is True
    assert second.version_number == 1
    assert second.version_id != first.version_id
    assert row_counts(SessionLocal) == (2, 2, 2, 2)


# --- Conflicting metadata and ownership --------------------------------------------


@pytest.mark.parametrize(
    "overrides, named",
    [
        ({"title": "Renamed.pdf"}, "title"),
        ({"approved": False}, "approved"),
        ({"source_type": "template"}, "source_type"),
        ({"source_type": "school", "collection": "school"}, "collection, source_type"),
    ],
)
@pytest.mark.parametrize("content_changed", [False, True])
def test_conflicting_metadata_is_rejected_whether_or_not_content_changed(
    SessionLocal, tmp_path, overrides, named, content_changed
):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)
    ingest(SessionLocal, path, "cats")

    if content_changed:
        write_pdf(path, PARROTS)

    with pytest.raises(MetadataConflictError, match=f"different metadata: {named}$"):
        ingest(SessionLocal, path, "cats", shared_metadata(**overrides))

    # Nothing was added and the stored metadata was not overwritten.
    assert row_counts(SessionLocal) == (1, 1, 1, 1)

    with SessionLocal() as session:
        document = session.get(SourceDocumentDB, "cats")
        assert (document.title, document.source_type, document.collection, document.approved) == (
            "Animals.pdf",
            "general",
            "general",
            True,
        )


def test_new_version_cannot_be_attached_to_a_project_owned_document(SessionLocal, tmp_path):
    insert_project_document(SessionLocal, "notes")

    path = tmp_path / "notes.pdf"
    write_pdf(path, CATS)

    with pytest.raises(MetadataConflictError) as error:
        ingest(SessionLocal, path, "notes", shared_metadata(title="notes.docx"))

    # The message names the differing fields but not the owner's values.
    assert "project_id" in str(error.value) and "user_id" in str(error.value)
    assert "p9" not in str(error.value) and "u1" not in str(error.value)

    assert row_counts(SessionLocal) == (1, 0, 0, 0)

    with SessionLocal() as session:
        document = session.get(SourceDocumentDB, "notes")
        assert (document.source_type, document.project_id, document.user_id) == (
            "project_file",
            "p9",
            "u1",
        )


# --- Deletion ----------------------------------------------------------------------


def test_delete_removes_the_document_and_everything_under_it(SessionLocal, tmp_path):
    cats, dogs = tmp_path / "cats.pdf", tmp_path / "dogs.pdf"
    write_pdf(cats, CATS)
    write_pdf(dogs, DOGS)

    ingest(SessionLocal, cats, "cats")
    write_pdf(cats, PARROTS)
    ingest(SessionLocal, cats, "cats")  # a second version, also to be removed
    kept = ingest(SessionLocal, dogs, "dogs")

    assert row_counts(SessionLocal) == (2, 3, 3, 3)

    assert delete(SessionLocal, "cats") is True

    assert row_counts(SessionLocal) == (1, 1, 1, 1)

    with SessionLocal() as session:
        assert session.get(SourceDocumentDB, "cats") is None
        assert session.scalar(select(DocumentVersionDB.version_id)) == kept.version_id
        # No chunk or embedding is left pointing at a deleted parent.
        assert session.scalar(
            text(
                "SELECT count(*) FROM chunk_embeddings e "
                "LEFT JOIN chunks c ON c.id = e.chunk_id WHERE c.id IS NULL"
            )
        ) == 0


def test_delete_of_an_unknown_document_returns_false(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)
    ingest(SessionLocal, path, "cats")

    assert delete(SessionLocal, "missing") is False
    assert row_counts(SessionLocal) == (1, 1, 1, 1)


def test_delete_never_removes_a_project_owned_document(SessionLocal):
    insert_project_document(SessionLocal, "notes")

    # Reported exactly like a missing document.
    assert delete(SessionLocal, "notes") is False
    assert count(SessionLocal, SourceDocumentDB) == 1


def test_deleted_document_stops_being_retrieved(SessionLocal, tmp_path):
    cats, dogs = tmp_path / "cats.pdf", tmp_path / "dogs.pdf"
    write_pdf(cats, CATS)
    write_pdf(dogs, DOGS)
    ingest(SessionLocal, cats, "cats")
    ingest(SessionLocal, dogs, "dogs")

    # Built before the deletion, so its BM25 index starts out stale.
    pipeline = build_pipeline(SessionLocal)
    assert pipeline.retrieve("Why do cats purr?")[0].document_id == "cats"

    delete(SessionLocal, "cats")

    for question in ["Why do cats purr?", "Why do dogs bark at strangers?"]:
        assert {chunk.document_id for chunk in pipeline.retrieve(question)} == {"dogs"}

    for retriever in (pipeline.vector, pipeline.bm25, pipeline.hybrid):
        assert len(retriever("cats purr felines dogs bark", 10)) == 1


def test_document_can_be_ingested_again_after_deletion(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    first = ingest(SessionLocal, path, "cats")
    delete(SessionLocal, "cats")

    # After deletion the old metadata no longer binds the document ID.
    again = ingest(SessionLocal, path, "cats", shared_metadata(title="Renamed.pdf"))

    assert again.created is True
    assert again.version_number == 1
    assert again.version_id != first.version_id
    assert row_counts(SessionLocal) == (1, 1, 1, 1)

    with SessionLocal() as session:
        assert session.get(SourceDocumentDB, "cats").title == "Renamed.pdf"

    assert build_pipeline(SessionLocal).retrieve("Why do cats purr?")[0].document_id == "cats"


def test_delete_is_undone_when_the_transaction_rolls_back(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)
    ingest(SessionLocal, path, "cats")

    with pytest.raises(RuntimeError, match="abort"):
        with SessionLocal.begin() as session:
            assert delete_shared_document(session, "cats") is True
            raise RuntimeError("abort")

    assert row_counts(SessionLocal) == (1, 1, 1, 1)


@pytest.mark.parametrize("autoflush", [True, False])
def test_delete_keeps_unsaved_changes_to_other_objects_in_the_session(
    SessionLocal, tmp_path, autoflush
):
    cats, dogs = tmp_path / "cats.pdf", tmp_path / "dogs.pdf"
    write_pdf(cats, CATS)
    write_pdf(dogs, DOGS)
    ingest(SessionLocal, cats, "cats")
    ingest(SessionLocal, dogs, "dogs")

    with SessionLocal(autoflush=autoflush) as session:
        with session.begin():
            unrelated = session.get(SourceDocumentDB, "dogs")
            unrelated_chunk = session.scalar(
                select(ChunkDB)
                .join(DocumentVersionDB)
                .where(DocumentVersionDB.document_id == "dogs")
            )

            # Modified but not flushed or committed.
            unrelated.title = "Renamed while deleting.pdf"
            unrelated_chunk.text = "Edited chunk text."

            assert delete_shared_document(session, "cats") is True

            # Still the same live objects, with their changes intact.
            assert unrelated in session and unrelated_chunk in session
            assert unrelated.title == "Renamed while deleting.pdf"
            assert unrelated_chunk.text == "Edited chunk text."

    with SessionLocal() as session:
        assert session.get(SourceDocumentDB, "cats") is None
        assert session.get(SourceDocumentDB, "dogs").title == "Renamed while deleting.pdf"
        assert session.scalar(select(ChunkDB.text)) == "Edited chunk text."

    assert row_counts(SessionLocal) == (1, 1, 1, 1)


def test_delete_forgets_loaded_objects_of_the_deleted_document(SessionLocal, tmp_path):
    cats, dogs = tmp_path / "cats.pdf", tmp_path / "dogs.pdf"
    write_pdf(cats, CATS)
    write_pdf(dogs, DOGS)
    ingest(SessionLocal, cats, "cats")
    ingest(SessionLocal, dogs, "dogs")

    with SessionLocal.begin() as session:
        loaded = {}

        for document_id in ("cats", "dogs"):
            document = session.get(SourceDocumentDB, document_id)
            version = document.versions[0]
            chunk = version.chunks[0]
            loaded[document_id] = [document, version, chunk, chunk.embeddings[0]]

        assert delete_shared_document(session, "cats") is True

        # Every loaded row under the deleted document has left the session...
        assert all(obj not in session for obj in loaded["cats"])
        assert session.get(SourceDocumentDB, "cats") is None
        assert session.get(DocumentVersionDB, loaded["cats"][1].version_id) is None

        # ...and everything under the other document is untouched and usable.
        assert all(obj in session for obj in loaded["dogs"])
        assert loaded["dogs"][0].versions[0].chunks[0].embeddings[0] is loaded["dogs"][3]

    assert row_counts(SessionLocal) == (1, 1, 1, 1)


# --- Attribution and usage conditions -------------------------------------------

ATTRIBUTION = (
    "Template history: origin - Example State PMO. Generic format by "
    "Example Consulting (www.example.com)."
)
FREE_USE = (
    "Source-stated terms: may be used freely; this reference must be retained. "
    "Project basis: supplied by the course lecturer for an academic project."
)
NON_COMMERCIAL = (
    "Source-stated terms: may be used freely for non-commercial purposes only; "
    "commercial use requires permission. Project basis: supplied by the course "
    "lecturer for an academic project."
)


def stored_rights(SessionLocal, document_id) -> tuple[str | None, str | None]:
    with SessionLocal() as session:
        document = session.get(SourceDocumentDB, document_id)
        return document.attribution, document.usage_conditions


def test_attribution_and_usage_conditions_are_stored_exactly(SessionLocal, tmp_path):
    path = tmp_path / "plan.pdf"
    write_pdf(path, CATS)

    ingest(
        SessionLocal,
        path,
        "plan",
        shared_metadata(attribution=ATTRIBUTION, usage_conditions=NON_COMMERCIAL),
    )

    assert stored_rights(SessionLocal, "plan") == (ATTRIBUTION, NON_COMMERCIAL)


def test_documents_without_attribution_store_null(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)

    ingest(SessionLocal, path, "cats")

    assert stored_rights(SessionLocal, "cats") == (None, None)


def test_new_version_with_the_same_rights_keeps_them(SessionLocal, tmp_path):
    path = tmp_path / "plan.pdf"
    metadata = shared_metadata(attribution=ATTRIBUTION, usage_conditions=FREE_USE)

    write_pdf(path, CATS)
    ingest(SessionLocal, path, "plan", metadata)

    # Same content and same metadata: a no-op.
    assert ingest(SessionLocal, path, "plan", metadata).created is False

    write_pdf(path, PARROTS)
    second = ingest(SessionLocal, path, "plan", metadata)

    assert second.created is True and second.version_number == 2
    assert stored_rights(SessionLocal, "plan") == (ATTRIBUTION, FREE_USE)


@pytest.mark.parametrize(
    "overrides, named",
    [
        # Dropping, adding or rewording either field is a conflict.
        ({"attribution": None}, "attribution"),
        ({"attribution": "© Someone Else"}, "attribution"),
        ({"usage_conditions": None}, "usage_conditions"),
        ({"usage_conditions": FREE_USE}, "usage_conditions"),
        (
            {"attribution": None, "usage_conditions": None},
            "attribution, usage_conditions",
        ),
    ],
)
@pytest.mark.parametrize("content_changed", [False, True])
def test_re_ingestion_cannot_change_or_drop_recorded_rights(
    SessionLocal, tmp_path, overrides, named, content_changed
):
    path = tmp_path / "plan.pdf"
    write_pdf(path, CATS)
    original = shared_metadata(attribution=ATTRIBUTION, usage_conditions=NON_COMMERCIAL)
    ingest(SessionLocal, path, "plan", original)

    if content_changed:
        write_pdf(path, PARROTS)

    changed = shared_metadata(
        **{"attribution": ATTRIBUTION, "usage_conditions": NON_COMMERCIAL, **overrides}
    )

    with pytest.raises(MetadataConflictError, match=f"different metadata: {named}$"):
        ingest(SessionLocal, path, "plan", changed)

    assert row_counts(SessionLocal) == (1, 1, 1, 1)
    assert stored_rights(SessionLocal, "plan") == (ATTRIBUTION, NON_COMMERCIAL)


def test_rights_cannot_be_added_to_a_document_ingested_without_them(SessionLocal, tmp_path):
    path = tmp_path / "cats.pdf"
    write_pdf(path, CATS)
    ingest(SessionLocal, path, "cats")

    with pytest.raises(MetadataConflictError, match="attribution, usage_conditions$"):
        ingest(
            SessionLocal,
            path,
            "cats",
            shared_metadata(attribution=ATTRIBUTION, usage_conditions=FREE_USE),
        )

    assert stored_rights(SessionLocal, "cats") == (None, None)


def test_retrieval_results_carry_each_documents_own_rights(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS)
    write_docx(tmp_path / "dogs.docx", "Dogs", [DOGS])
    write_xlsx(tmp_path / "birds.xlsx", {"Birds": [["Parrots mimic human speech"]]})

    ingest(
        SessionLocal,
        tmp_path / "cats.pdf",
        "cats",
        shared_metadata(
            title="cats.pdf", attribution="© Example Publisher", usage_conditions=NON_COMMERCIAL
        ),
    )
    ingest(
        SessionLocal,
        tmp_path / "dogs.docx",
        "dogs",
        shared_metadata(title="dogs.docx", attribution=ATTRIBUTION, usage_conditions=FREE_USE),
    )
    ingest(SessionLocal, tmp_path / "birds.xlsx", "birds", shared_metadata(title="birds.xlsx"))

    pipeline = build_pipeline(SessionLocal)

    def rights(question, document_id):
        chunk = pipeline.retrieve(question)[0]
        assert chunk.document_id == document_id
        return chunk.attribution, chunk.usage_conditions

    assert rights("Why do cats purr?", "cats") == ("© Example Publisher", NON_COMMERCIAL)
    assert rights("Why do dogs bark at strangers?", "dogs") == (ATTRIBUTION, FREE_USE)
    assert rights("Which parrots mimic human speech?", "birds") == (None, None)

    # Every chunk of a document carries that document's rights, in any result.
    for chunk in pipeline.retrieve("cats dogs parrots purr bark mimic", k=3):
        expected = {
            "cats": ("© Example Publisher", NON_COMMERCIAL),
            "dogs": (ATTRIBUTION, FREE_USE),
            "birds": (None, None),
        }[chunk.document_id]
        assert (chunk.attribution, chunk.usage_conditions) == expected


def test_new_version_is_retrieved_with_the_same_rights(SessionLocal, tmp_path):
    path = tmp_path / "animals.pdf"
    metadata = shared_metadata(attribution=ATTRIBUTION, usage_conditions=FREE_USE)

    write_pdf(path, CATS)
    ingest(SessionLocal, path, "animals", metadata)
    write_pdf(path, PARROTS)
    ingest(SessionLocal, path, "animals", metadata)

    chunk = build_pipeline(SessionLocal).retrieve("Which birds mimic human speech?")[0]

    assert chunk.version_number == 2
    assert (chunk.attribution, chunk.usage_conditions) == (ATTRIBUTION, FREE_USE)
