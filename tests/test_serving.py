"""Tests for the serving safeguards: read-only access, the right database,
approved documents only, and the metadata a served chunk carries.

Everything runs on aipm_rag_test with generated files and fake models.
"""

import inspect

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from aipm_rag.retrieval.chunks import fetch_chunks
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline
from aipm_rag.serving import (
    BENCHMARK_DATABASE,
    KNOWLEDGE_DATABASE,
    ServingConfigurationError,
    build_knowledge_pipeline,
    build_serving_pipeline,
    check_serving_connection,
    open_read_only_engine,
)
from aipm_rag.database import create_session_factory
from conftest import FakeCrossEncoder, FakeEmbeddingModel, write_pdf
from test_ingestion_service import ingest, shared_metadata, write_docx, write_xlsx

TEST_DATABASE = "aipm_rag_test"

CATS = "Cats purr when they are content. Felines sleep for most of the day."
CATS_DRAFT = "Cats purr loudly at night. Felines hunt mice in the barn."
DOGS = "Dogs bark at strangers. Puppies chew on shoes and furniture."
PARROTS = "Parrots mimic human speech. Macaws live for many decades."


@pytest.fixture
def read_only(SessionLocal):
    """A read-only session factory on the test database, as serving uses."""

    engine = open_read_only_engine(TEST_DATABASE)

    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


def serving_pipeline(read_only):
    return build_serving_pipeline(
        read_only,
        TEST_DATABASE,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )


def unfiltered_pipeline(SessionLocal):
    return build_retrieval_pipeline(
        SessionLocal,
        embedding_model=FakeEmbeddingModel(),
        cross_encoder=FakeCrossEncoder(),
    )


# --- The right database, read-only ------------------------------------------


def test_the_knowledge_database_is_the_only_default_target():
    assert KNOWLEDGE_DATABASE == "aipm_rag_knowledge"
    assert BENCHMARK_DATABASE == "aipm_rag"

    # There is no way to point the public builder at another database.
    assert "database" not in inspect.signature(build_knowledge_pipeline).parameters
    assert inspect.signature(open_read_only_engine).parameters["database"].default == (
        KNOWLEDGE_DATABASE
    )


def test_the_benchmark_database_is_refused_before_connecting(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("no connection may be attempted")

    monkeypatch.setattr("aipm_rag.serving.create_database_engine", fail)

    with pytest.raises(ServingConfigurationError, match="frozen benchmark"):
        open_read_only_engine(BENCHMARK_DATABASE)


def test_db_name_cannot_redirect_serving_to_the_benchmark(monkeypatch, SessionLocal):
    monkeypatch.setenv("DB_NAME", BENCHMARK_DATABASE)

    engine = open_read_only_engine(TEST_DATABASE)

    try:
        assert engine.url.database == TEST_DATABASE
    finally:
        engine.dispose()


def test_a_session_on_another_database_is_refused(read_only):
    with pytest.raises(ServingConfigurationError, match="not 'aipm_rag_knowledge'"):
        check_serving_connection(read_only, KNOWLEDGE_DATABASE)

    with pytest.raises(ServingConfigurationError, match="frozen benchmark"):
        check_serving_connection(read_only, BENCHMARK_DATABASE)

    with pytest.raises(ServingConfigurationError, match="not 'aipm_rag_knowledge'"):
        build_serving_pipeline(
            read_only,
            KNOWLEDGE_DATABASE,
            embedding_model=FakeEmbeddingModel(),
            cross_encoder=FakeCrossEncoder(),
        )


def test_a_writable_session_is_refused(SessionLocal):
    with pytest.raises(ServingConfigurationError, match="not read-only"):
        check_serving_connection(SessionLocal, TEST_DATABASE)


def test_the_read_only_connection_rejects_writes(SessionLocal, tmp_path, read_only):
    write_pdf(tmp_path / "cats.pdf", CATS)
    ingest(SessionLocal, tmp_path / "cats.pdf", "cats")

    with pytest.raises(DBAPIError, match="read-only transaction"):
        with read_only.begin() as session:
            session.execute(text("DELETE FROM chunks"))

    with pytest.raises(DBAPIError, match="read-only transaction"):
        with read_only.begin() as session:
            session.execute(text("UPDATE source_documents SET approved = false"))

    with SessionLocal() as session:
        assert session.scalar(text("SELECT count(*) FROM chunks")) == 1


def test_missing_database_settings_are_named_without_their_values(monkeypatch):
    monkeypatch.setenv("DB_USER", "someone")
    monkeypatch.delenv("DB_PASSWORD")

    with pytest.raises(ServingConfigurationError) as raised:
        open_read_only_engine(TEST_DATABASE)

    assert "DB_PASSWORD" in str(raised.value)
    assert "someone" not in str(raised.value)


def test_an_unreachable_database_is_a_configuration_error(monkeypatch):
    monkeypatch.setenv("DB_PORT", "9")

    with pytest.raises(ServingConfigurationError, match="Cannot connect"):
        open_read_only_engine(TEST_DATABASE)


def test_a_corpus_without_embeddings_is_refused_instead_of_written_to(read_only):
    # On an empty database the pipeline would register the embedding model,
    # which is a write. Serving stops first.
    with pytest.raises(ServingConfigurationError, match="no embeddings"):
        serving_pipeline(read_only)


# --- Approved documents only -------------------------------------------------


def ingest_approved_and_unapproved(SessionLocal, tmp_path) -> None:
    write_pdf(tmp_path / "cats.pdf", CATS)
    write_pdf(tmp_path / "draft.pdf", CATS_DRAFT)
    write_pdf(tmp_path / "dogs.pdf", DOGS)

    ingest(SessionLocal, tmp_path / "cats.pdf", "cats", shared_metadata(title="Cats"))
    ingest(
        SessionLocal,
        tmp_path / "draft.pdf",
        "cats-draft",
        shared_metadata(title="Cats draft", approved=False),
    )
    ingest(SessionLocal, tmp_path / "dogs.pdf", "dogs", shared_metadata(title="Dogs"))


def test_approved_documents_are_retrievable(SessionLocal, tmp_path, read_only):
    ingest_approved_and_unapproved(SessionLocal, tmp_path)
    pipeline = serving_pipeline(read_only)

    assert pipeline.retrieve("cats purr felines")[0].document_id == "cats"
    assert pipeline.retrieve("dogs bark puppies")[0].document_id == "dogs"


@pytest.mark.parametrize("stage", ["vector", "bm25", "hybrid", "reranked"])
def test_an_unapproved_document_never_becomes_a_candidate(
    SessionLocal, tmp_path, read_only, stage
):
    ingest_approved_and_unapproved(SessionLocal, tmp_path)

    # The question matches the unapproved draft best, and k covers everything.
    question = "cats purr loudly at night and hunt mice in the barn"

    served = fetch_chunks(
        read_only, getattr(serving_pipeline(read_only), stage)(question, 20)
    )
    assert served
    assert {chunk.document_id for chunk in served} <= {"cats", "dogs"}

    # Without the safeguard the same stage does return it, so the filter is
    # what excludes it.
    unfiltered = fetch_chunks(
        SessionLocal, getattr(unfiltered_pipeline(SessionLocal), stage)(question, 20)
    )
    assert unfiltered[0].document_id == "cats-draft"


def test_retrieve_never_returns_an_unapproved_document(SessionLocal, tmp_path, read_only):
    ingest_approved_and_unapproved(SessionLocal, tmp_path)
    pipeline = serving_pipeline(read_only)

    for question in ("cats purr loudly at night", "hunt mice in the barn", "dogs"):
        assert "cats-draft" not in {
            chunk.document_id for chunk in pipeline.retrieve(question, k=20)
        }


def test_only_unapproved_documents_means_nothing_is_retrieved(
    SessionLocal, tmp_path, read_only
):
    write_pdf(tmp_path / "draft.pdf", CATS_DRAFT)
    ingest(
        SessionLocal,
        tmp_path / "draft.pdf",
        "cats-draft",
        shared_metadata(title="Cats draft", approved=False),
    )

    assert serving_pipeline(read_only).retrieve("cats purr loudly at night") == []


def test_the_default_pipeline_is_unchanged_by_the_safeguard(SessionLocal, tmp_path):
    """The benchmark and the evaluations build the pipeline without the filter."""

    ingest_approved_and_unapproved(SessionLocal, tmp_path)

    found = {
        chunk.document_id
        for chunk in unfiltered_pipeline(SessionLocal).retrieve("cats purr", k=20)
    }

    assert found == {"cats", "cats-draft", "dogs"}


def test_serving_uses_the_latest_version_of_an_approved_document(
    SessionLocal, tmp_path, read_only
):
    path = tmp_path / "animals.pdf"
    write_pdf(path, CATS)
    ingest(SessionLocal, path, "animals")
    write_pdf(path, PARROTS)
    ingest(SessionLocal, path, "animals")

    pipeline = serving_pipeline(read_only)

    replaced = pipeline.retrieve("cats purr felines sleep", k=20)
    assert all("Cats" not in chunk.text for chunk in replaced)

    latest = pipeline.retrieve("parrots mimic macaws")
    assert [chunk.version_number for chunk in latest] == [2]
    assert "Parrots" in latest[0].text


def test_a_newly_ingested_document_is_picked_up_only_if_approved(
    SessionLocal, tmp_path, read_only
):
    write_pdf(tmp_path / "cats.pdf", CATS)
    ingest(SessionLocal, tmp_path / "cats.pdf", "cats")
    pipeline = serving_pipeline(read_only)

    write_pdf(tmp_path / "draft.pdf", CATS_DRAFT)
    ingest(
        SessionLocal, tmp_path / "draft.pdf", "cats-draft", shared_metadata(approved=False)
    )
    assert pipeline.bm25.refresh_if_stale() is False

    write_pdf(tmp_path / "dogs.pdf", DOGS)
    ingest(SessionLocal, tmp_path / "dogs.pdf", "dogs")
    assert pipeline.bm25.refresh_if_stale() is True

    assert pipeline.retrieve("dogs bark puppies")[0].document_id == "dogs"


# --- What a served chunk carries ---------------------------------------------


def test_every_chunk_carries_its_own_documents_title(SessionLocal, tmp_path, read_only):
    write_pdf(tmp_path / "cats.pdf", CATS)
    write_pdf(tmp_path / "dogs.pdf", DOGS)
    ingest(SessionLocal, tmp_path / "cats.pdf", "cats", shared_metadata(title="Cat Care Guide"))
    ingest(SessionLocal, tmp_path / "dogs.pdf", "dogs", shared_metadata(title="Dog Handbook"))

    titles = {"cats": "Cat Care Guide", "dogs": "Dog Handbook"}
    results = serving_pipeline(read_only).retrieve("cats purr and dogs bark", k=20)

    assert {chunk.document_id for chunk in results} == {"cats", "dogs"}
    for chunk in results:
        assert chunk.title == titles[chunk.document_id]


def test_fetch_chunks_keeps_the_ranked_order_with_titles(SessionLocal, tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS)
    write_pdf(tmp_path / "dogs.pdf", DOGS)
    ingest(SessionLocal, tmp_path / "cats.pdf", "cats", shared_metadata(title="Cat Care Guide"))
    ingest(SessionLocal, tmp_path / "dogs.pdf", "dogs", shared_metadata(title="Dog Handbook"))

    with SessionLocal() as session:
        ids = list(session.scalars(text("SELECT id FROM chunks ORDER BY id")))

    forwards = fetch_chunks(SessionLocal, ids)
    backwards = fetch_chunks(SessionLocal, list(reversed(ids)))

    assert [chunk.chunk_id for chunk in backwards] == list(reversed(ids))
    assert [chunk.title for chunk in forwards] == ["Cat Care Guide", "Dog Handbook"]
    assert [chunk.title for chunk in backwards] == ["Dog Handbook", "Cat Care Guide"]


def test_a_word_document_has_a_title_and_no_page(SessionLocal, tmp_path, read_only):
    write_docx(tmp_path / "charter.docx", "Project Charter", [DOGS])
    ingest(
        SessionLocal,
        tmp_path / "charter.docx",
        "charter",
        shared_metadata(title="Project Charter Template", source_type="template"),
    )

    chunk = serving_pipeline(read_only).retrieve("dogs bark puppies")[0]

    assert chunk.title == "Project Charter Template"
    assert chunk.page is None
    assert chunk.chunk_index == 1


def test_a_workbook_chunk_keeps_its_sheet_position(SessionLocal, tmp_path, read_only):
    write_xlsx(
        tmp_path / "workbook.xlsx",
        {
            "Cats": [["Cats purr when they are content"]],
            "Empty": [],
            "Birds": [["Parrots mimic human speech"]],
        },
    )
    ingest(
        SessionLocal,
        tmp_path / "workbook.xlsx",
        "workbook",
        shared_metadata(title="Project Workbook"),
    )

    pipeline = serving_pipeline(read_only)
    cats = pipeline.retrieve("cats purr content")[0]
    birds = pipeline.retrieve("parrots mimic human speech")[0]

    # The position counts every sheet, including the empty one.
    assert (cats.title, cats.page) == ("Project Workbook", 1)
    assert (birds.title, birds.page) == ("Project Workbook", 3)


# --- The final approval check and the pipeline's own record of it -------------


def test_the_pipeline_records_whether_it_is_approved_only(SessionLocal, tmp_path, read_only):
    write_pdf(tmp_path / "cats.pdf", CATS)
    ingest(SessionLocal, tmp_path / "cats.pdf", "cats")

    assert serving_pipeline(read_only).approved_only is True
    # General-purpose pipelines are unchanged: unfiltered unless asked.
    assert unfiltered_pipeline(SessionLocal).approved_only is False


def test_serving_always_builds_an_approved_only_pipeline(monkeypatch, read_only):
    import aipm_rag.serving as serving

    seen = {}

    def fake_build(SessionLocal, **kwargs):
        seen.update(kwargs)
        return "pipeline"

    monkeypatch.setattr(serving, "build_retrieval_pipeline", fake_build)
    monkeypatch.setattr(serving, "_check_corpus_is_embedded", lambda SessionLocal: None)

    assert build_serving_pipeline(read_only, TEST_DATABASE) == "pipeline"
    assert seen["approved_only"] is True


def test_the_knowledge_builder_goes_through_the_serving_builder(monkeypatch):
    import aipm_rag.serving as serving

    calls = []
    monkeypatch.setattr(serving, "open_read_only_engine", lambda database: f"engine:{database}")
    monkeypatch.setattr(serving, "create_session_factory", lambda engine: f"sessions:{engine}")
    monkeypatch.setattr(
        serving,
        "build_serving_pipeline",
        lambda SessionLocal, database, **kwargs: calls.append((SessionLocal, database)) or "p",
    )

    assert build_knowledge_pipeline() == "p"
    assert calls == [("sessions:engine:aipm_rag_knowledge", "aipm_rag_knowledge")]


def chunk_ids_of(SessionLocal) -> dict[str, list[int]]:
    with SessionLocal() as session:
        rows = session.execute(
            text(
                "SELECT dv.document_id, dv.version_number, c.id FROM chunks c "
                "JOIN document_versions dv ON dv.version_id = c.version_id ORDER BY c.id"
            )
        ).all()

    found: dict[str, list[int]] = {}
    for document_id, version_number, chunk_id in rows:
        found.setdefault(f"{document_id}@{version_number}", []).append(chunk_id)
    return found


def test_the_final_check_drops_unapproved_and_replaced_chunks(SessionLocal, tmp_path):
    ingest_approved_and_unapproved(SessionLocal, tmp_path)
    path = tmp_path / "animals.pdf"
    write_pdf(path, CATS)
    ingest(SessionLocal, path, "animals")
    write_pdf(path, PARROTS)
    ingest(SessionLocal, path, "animals")

    ids = chunk_ids_of(SessionLocal)
    asked = (
        ids["cats-draft@1"] + ids["animals@1"] + ids["dogs@1"] + ids["animals@2"] + ids["cats@1"]
    )

    # Default: every existing chunk is returned, as before.
    assert [chunk.chunk_id for chunk in fetch_chunks(SessionLocal, asked)] == asked

    # Serving: the unapproved document and the replaced version are skipped,
    # and the order of the rest is kept.
    checked = fetch_chunks(SessionLocal, asked, approved_only=True)
    assert [chunk.chunk_id for chunk in checked] == (
        ids["dogs@1"] + ids["animals@2"] + ids["cats@1"]
    )


def swap_approval(SessionLocal, withdrawn: str, admitted: str) -> None:
    with SessionLocal.begin() as session:
        session.execute(
            text(
                "UPDATE source_documents SET approved = (document_id = :admitted) "
                "WHERE document_id IN (:withdrawn, :admitted)"
            ),
            {"withdrawn": withdrawn, "admitted": admitted},
        )


ZEBRAS = "Zebras graze on the savanna plains in large herds."
WALRUSES = "Walruses rest on arctic ice floes between dives."


def ingest_for_swap(SessionLocal, tmp_path) -> None:
    write_pdf(tmp_path / "zebras.pdf", ZEBRAS)
    write_pdf(tmp_path / "walruses.pdf", WALRUSES)
    write_pdf(tmp_path / "dogs.pdf", DOGS)
    ingest(SessionLocal, tmp_path / "zebras.pdf", "zebras")
    ingest(SessionLocal, tmp_path / "walruses.pdf", "walruses", shared_metadata(approved=False))
    # Last, so it holds the highest chunk ID throughout.
    ingest(SessionLocal, tmp_path / "dogs.pdf", "dogs")


def test_a_stale_bm25_index_cannot_serve_a_newly_unapproved_document(
    SessionLocal, tmp_path, read_only
):
    ingest_for_swap(SessionLocal, tmp_path)
    pipeline = serving_pipeline(read_only)
    question = "zebras graze savanna plains"
    assert pipeline.retrieve(question)[0].document_id == "zebras"

    swap_approval(SessionLocal, withdrawn="zebras", admitted="walruses")

    # Same chunk count, same highest ID: the staleness check misses it, and
    # BM25 still proposes the withdrawn document.
    assert pipeline.bm25.refresh_if_stale() is False
    stale = fetch_chunks(read_only, pipeline.bm25(question, 20))
    assert "zebras" in {chunk.document_id for chunk in stale}

    served = pipeline.retrieve(question, 20)

    assert "zebras" not in {chunk.document_id for chunk in served}
    assert {chunk.document_id for chunk in served} == {"walruses", "dogs"}

    # Noticing the stale proposal rebuilt the index.
    assert fetch_chunks(read_only, pipeline.bm25(question, 20)) == []


def test_the_final_check_holds_even_if_the_index_cannot_be_rebuilt(
    SessionLocal, tmp_path, read_only, monkeypatch
):
    ingest_for_swap(SessionLocal, tmp_path)
    pipeline = serving_pipeline(read_only)
    swap_approval(SessionLocal, withdrawn="zebras", admitted="walruses")

    # The index stays stale whatever happens.
    monkeypatch.setattr(pipeline.bm25, "refresh", lambda: None)

    for question in ("zebras graze savanna plains", "herds on the plains", "dogs bark"):
        served = pipeline.retrieve(question, 20)
        assert "zebras" not in {chunk.document_id for chunk in served}


def test_the_default_pipeline_does_not_apply_the_final_check(SessionLocal, tmp_path):
    """Outside serving, retrieval returns what it always did."""

    ingest_for_swap(SessionLocal, tmp_path)
    pipeline = unfiltered_pipeline(SessionLocal)

    found = {chunk.document_id for chunk in pipeline.retrieve("zebras walruses dogs", 20)}

    assert found == {"zebras", "walruses", "dogs"}
