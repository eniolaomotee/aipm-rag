"""Tests for the migration that lets a document repeat content across versions."""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from conftest import migrate

PREVIOUS_REVISION = "c5a1f08d3b72"
REPEATED_CONTENT_REVISION = "e2d94b6a17c3"

TABLES = {
    "source_documents": "document_id",
    "document_versions": "version_id",
    "chunks": "id",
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


def insert_version(connection, version_id, document_id, content_hash, number) -> None:
    connection.execute(
        text(
            "INSERT INTO document_versions "
            "(version_id, document_id, content_hash, version_number) "
            "VALUES (:version_id, :document_id, :content_hash, :number)"
        ),
        {
            "version_id": version_id,
            "document_id": document_id,
            "content_hash": content_hash,
            "number": number,
        },
    )


def insert_documents(engine) -> None:
    with engine.begin() as connection:
        for document_id in ("book", "plan"):
            connection.execute(
                text(
                    "INSERT INTO source_documents (document_id, source, title, "
                    "source_type, collection, approved) VALUES "
                    "(:id, 'file.pdf', 'file.pdf', 'general', 'general', true)"
                ),
                {"id": document_id},
            )

        insert_version(connection, "v-1", "book", "a" * 64, 1)
        insert_version(connection, "v-2", "book", "b" * 64, 2)
        # The same content under another document was always allowed.
        insert_version(connection, "v-3", "plan", "a" * 64, 1)
        connection.execute(
            text(
                "INSERT INTO chunks (version_id, page, chunk_index, text) VALUES "
                "('v-1', 1, 1, 'first'), ('v-2', 1, 1, 'second')"
            )
        )


def unique_constraints(engine) -> set[str]:
    return {
        constraint["name"]
        for constraint in inspect(engine).get_unique_constraints("document_versions")
    }


def test_upgrade_allows_repeated_content_and_changes_no_rows(engine):
    migrate(engine, "upgrade", PREVIOUS_REVISION)
    insert_documents(engine)
    before = snapshot(engine)

    with pytest.raises(IntegrityError, match="uq_document_content_hash"):
        with engine.begin() as connection:
            insert_version(connection, "v-4", "book", "a" * 64, 3)

    migrate(engine, "upgrade", REPEATED_CONTENT_REVISION)

    assert unique_constraints(engine) == {"uq_document_version_number"}
    assert snapshot(engine) == before

    with engine.begin() as connection:
        insert_version(connection, "v-4", "book", "a" * 64, 3)

    # Version numbers within a document are still unique.
    with pytest.raises(IntegrityError, match="uq_document_version_number"):
        with engine.begin() as connection:
            insert_version(connection, "v-5", "book", "c" * 64, 3)


def test_downgrade_restores_the_rule_and_changes_no_rows(engine):
    migrate(engine, "upgrade", REPEATED_CONTENT_REVISION)
    insert_documents(engine)
    before = snapshot(engine)

    migrate(engine, "downgrade", PREVIOUS_REVISION)

    assert unique_constraints(engine) == {
        "uq_document_version_number",
        "uq_document_content_hash",
    }
    assert snapshot(engine) == before


def test_downgrade_is_refused_while_a_document_repeats_content(engine):
    migrate(engine, "upgrade", REPEATED_CONTENT_REVISION)
    insert_documents(engine)

    with engine.begin() as connection:
        insert_version(connection, "v-4", "book", "a" * 64, 3)

    before = snapshot(engine)

    with pytest.raises(RuntimeError, match="1 documents have more than one version"):
        migrate(engine, "downgrade", PREVIOUS_REVISION)

    assert unique_constraints(engine) == {"uq_document_version_number"}
    assert snapshot(engine) == before

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            REPEATED_CONTENT_REVISION
        )
