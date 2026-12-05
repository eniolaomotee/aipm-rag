"""Tests for the migration that lets a chunk have no page."""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from conftest import migrate

PREVIOUS_REVISION = "7b3e9c41a2f6"
PAGE_REVISION = "c5a1f08d3b72"

TABLES = {
    "source_documents": "document_id",
    "document_versions": "version_id",
    "chunks": "id",
    "embedding_models": "id",
    "chunk_embeddings": "id",
}


def snapshot(engine) -> dict[str, list[tuple]]:
    with engine.connect() as connection:
        return {
            table: [
                tuple(row)
                for row in connection.execute(
                    text(f"SELECT t.*, t::text FROM {table} t ORDER BY {key}")
                )
            ]
            for table, key in TABLES.items()
        }


def insert_document_with_chunks(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO source_documents (document_id, source, title, "
                "source_type, collection, approved) VALUES "
                "('book', 'book.pdf', 'book.pdf', 'general', 'general', true)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO document_versions "
                "(version_id, document_id, content_hash, version_number) "
                "VALUES ('v-1', 'book', :hash, 1)"
            ),
            {"hash": "a" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO chunks (version_id, page, chunk_index, text) VALUES "
                "('v-1', 1, 1, 'first'), ('v-1', 1, 2, 'second'), "
                "('v-1', 2, 1, 'third')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO embedding_models "
                "(id, model_name, model_revision, dimensions, configuration) "
                "VALUES (7, 'test-model', 'r1', 384, '{}')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO chunk_embeddings (chunk_id, model_id, embedding) "
                "SELECT id, 7, CAST(:vector AS vector) FROM chunks"
            ),
            {"vector": "[" + ",".join(["0.5"] * 384) + "]"},
        )


def insert_chunk(connection, page, chunk_index, version_id="v-1") -> None:
    connection.execute(
        text(
            "INSERT INTO chunks (version_id, page, chunk_index, text) "
            "VALUES (:version_id, :page, :chunk_index, 'text')"
        ),
        {"version_id": version_id, "page": page, "chunk_index": chunk_index},
    )


def page_is_nullable(engine) -> bool:
    columns = {column["name"]: column for column in inspect(engine).get_columns("chunks")}
    return columns["page"]["nullable"]


def position_constraint_treats_nulls_as_equal(engine) -> bool:
    with engine.connect() as connection:
        return connection.scalar(
            text(
                "SELECT i.indnullsnotdistinct FROM pg_constraint c "
                "JOIN pg_index i ON i.indexrelid = c.conindid "
                "WHERE c.conname = 'uq_version_page_chunk'"
            )
        )


def test_upgrade_allows_chunks_without_a_page_and_changes_no_rows(engine):
    migrate(engine, "upgrade", PREVIOUS_REVISION)
    insert_document_with_chunks(engine)
    before = snapshot(engine)

    assert page_is_nullable(engine) is False

    with pytest.raises(IntegrityError, match="page"):
        with engine.begin() as connection:
            insert_chunk(connection, page=None, chunk_index=1)

    migrate(engine, "upgrade", PAGE_REVISION)

    assert page_is_nullable(engine) is True
    assert position_constraint_treats_nulls_as_equal(engine) is True
    assert snapshot(engine) == before

    with engine.begin() as connection:
        insert_chunk(connection, page=None, chunk_index=1)
        insert_chunk(connection, page=None, chunk_index=2)


def test_chunk_position_stays_unique_with_and_without_a_page(engine):
    migrate(engine, "upgrade", "head")
    insert_document_with_chunks(engine)

    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO document_versions "
                "(version_id, document_id, content_hash, version_number) "
                "VALUES ('v-2', 'book', :hash, 2)"
            ),
            {"hash": "b" * 64},
        )
        insert_chunk(connection, page=None, chunk_index=1)
        # The same position in another version is a different chunk.
        insert_chunk(connection, page=None, chunk_index=1, version_id="v-2")

    for page, chunk_index in [(None, 1), (1, 1)]:
        with pytest.raises(IntegrityError, match="uq_version_page_chunk"):
            with engine.begin() as connection:
                insert_chunk(connection, page=page, chunk_index=chunk_index)


def test_downgrade_restores_required_page_and_changes_no_rows(engine):
    migrate(engine, "upgrade", PAGE_REVISION)
    insert_document_with_chunks(engine)
    before = snapshot(engine)

    migrate(engine, "downgrade", PREVIOUS_REVISION)

    assert page_is_nullable(engine) is False
    assert position_constraint_treats_nulls_as_equal(engine) is False
    assert snapshot(engine) == before

    with pytest.raises(IntegrityError, match="uq_version_page_chunk"):
        with engine.begin() as connection:
            insert_chunk(connection, page=1, chunk_index=1)


def test_downgrade_is_refused_while_a_chunk_has_no_page(engine):
    migrate(engine, "upgrade", PAGE_REVISION)
    insert_document_with_chunks(engine)

    with engine.begin() as connection:
        insert_chunk(connection, page=None, chunk_index=1)

    before = snapshot(engine)

    with pytest.raises(RuntimeError, match="1 chunks have no page"):
        migrate(engine, "downgrade", PREVIOUS_REVISION)

    # Nothing was changed by the refused downgrade.
    assert page_is_nullable(engine) is True
    assert snapshot(engine) == before

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            PAGE_REVISION
        )


def test_models_build_the_same_position_constraint_as_the_migration(engine):
    from aipm_rag.db_models import Base

    Base.metadata.create_all(engine)

    assert page_is_nullable(engine) is True
    assert position_constraint_treats_nulls_as_equal(engine) is True
