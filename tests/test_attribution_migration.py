"""Tests for the migration that adds attribution and usage conditions."""

from sqlalchemy import inspect, text

from conftest import migrate

PREVIOUS_REVISION = "e2d94b6a17c3"
ATTRIBUTION_REVISION = "f3a8c2d51e90"

NEW_COLUMNS = {"attribution", "usage_conditions"}

OTHER_TABLES = {
    "document_versions": "version_id",
    "chunks": "id",
    "embedding_models": "id",
    "chunk_embeddings": "id",
}

# The columns source_documents had before this migration.
EXISTING_DOCUMENT_COLUMNS = (
    "document_id, source, title, source_type, collection, approved, "
    "project_id, user_id, created_at"
)


def snapshot(engine) -> dict[str, list[tuple]]:
    with engine.connect() as connection:
        tables = {
            table: [
                tuple(row)
                for row in connection.execute(
                    text(f"SELECT t.*, t::text FROM {table} t ORDER BY {key}")
                )
            ]
            for table, key in OTHER_TABLES.items()
        }
        tables["source_documents"] = [
            tuple(row)
            for row in connection.execute(
                text(
                    f"SELECT {EXISTING_DOCUMENT_COLUMNS} FROM source_documents "
                    "ORDER BY document_id"
                )
            )
        ]

    return tables


def insert_existing_rows(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO source_documents (document_id, source, title, "
                "source_type, collection, approved, project_id, user_id) VALUES "
                "('book', 'book.pdf', 'book.pdf', 'general', 'general', true, NULL, NULL), "
                "('notes', 'upload', 'notes.docx', 'project_file', NULL, true, 'p9', 'u1')"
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
                "('v-1', 1, 1, 'first'), ('v-1', NULL, 2, 'second')"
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


def document_columns(engine) -> dict[str, dict]:
    return {
        column["name"]: column
        for column in inspect(engine).get_columns("source_documents")
    }


def test_upgrade_is_additive_and_leaves_existing_rows_with_null(engine):
    migrate(engine, "upgrade", PREVIOUS_REVISION)
    insert_existing_rows(engine)
    before = snapshot(engine)

    assert not NEW_COLUMNS & set(document_columns(engine))

    migrate(engine, "upgrade", ATTRIBUTION_REVISION)

    columns = document_columns(engine)

    for name in NEW_COLUMNS:
        assert columns[name]["nullable"] is True
        assert columns[name]["default"] is None
        assert str(columns[name]["type"]) == "TEXT"

    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT document_id, attribution, usage_conditions "
                "FROM source_documents ORDER BY document_id"
            )
        ).all() == [("book", None, None), ("notes", None, None)]

    # Every pre-existing column and every other table is exactly as it was.
    assert snapshot(engine) == before


def test_downgrade_removes_the_columns_and_changes_nothing_else(engine):
    migrate(engine, "upgrade", ATTRIBUTION_REVISION)
    insert_existing_rows(engine)

    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE source_documents SET attribution = '© Example Publisher', "
                "usage_conditions = 'Non-commercial use only.' "
                "WHERE document_id = 'book'"
            )
        )

    before = snapshot(engine)

    migrate(engine, "downgrade", PREVIOUS_REVISION)

    assert not NEW_COLUMNS & set(document_columns(engine))
    assert snapshot(engine) == before

    # The migration can be applied again; the values are gone, as documented.
    migrate(engine, "upgrade", ATTRIBUTION_REVISION)

    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT attribution, usage_conditions FROM source_documents")
        ).all() == [(None, None), (None, None)]
