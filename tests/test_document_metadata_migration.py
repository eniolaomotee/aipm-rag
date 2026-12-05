"""Tests for the document metadata migration and its constraints.

These run the real Alembic migrations against aipm_rag_test, so they check the
schema a deployed database actually gets rather than one built from the models.
"""

from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aipm_rag.database import create_database_engine
from aipm_rag.db_models import Base, SourceDocumentDB

PREVIOUS_REVISION = "d164e5daa1ae"
METADATA_REVISION = "7b3e9c41a2f6"

METADATA_COLUMNS = {
    "title",
    "source_type",
    "collection",
    "approved",
    "project_id",
    "user_id",
}

CHECK_CONSTRAINT_NAMES = {
    "ck_source_documents_title_not_blank",
    "ck_source_documents_source_type",
    "ck_source_documents_collection",
    "ck_source_documents_owner_pair",
    "ck_source_documents_owner_not_blank",
    "ck_source_documents_project_file_owned",
    "ck_source_documents_collection_scope",
}

INDEX_NAMES = {
    "uq_source_documents_project_title",
    "ix_source_documents_shared_filter",
}

# Tables the migration must leave exactly as they were.
UNTOUCHED_TABLES = {
    "document_versions": "version_id",
    "chunks": "id",
    "embedding_models": "id",
    "chunk_embeddings": "id",
}


def drop_everything(engine) -> None:
    Base.metadata.drop_all(engine)

    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))


def migrate(engine, direction: str, revision: str) -> None:
    """Run Alembic against the given engine, never the configured DB_NAME."""

    config = Config()
    config.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / "alembic"),
    )

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        getattr(command, direction)(config, revision)


@pytest.fixture
def engine():
    engine = create_database_engine(database_name="aipm_rag_test")

    if engine.url.database != "aipm_rag_test":
        engine.dispose()
        pytest.fail("Migration tests may only run against aipm_rag_test")

    drop_everything(engine)

    try:
        yield engine
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.fixture
def migrated(engine):
    """The test database migrated to head, with no rows."""

    migrate(engine, "upgrade", "head")

    return engine


def column_names(engine) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns("source_documents")}


def check_constraints(engine) -> dict[str, str]:
    return {
        constraint["name"]: constraint["sqltext"]
        for constraint in inspect(engine).get_check_constraints("source_documents")
    }


def index_definitions(engine) -> dict[str, str]:
    with engine.connect() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = 'source_documents'"
                )
            ).all()
        )


def snapshot_untouched_tables(engine) -> dict[str, list[tuple]]:
    """Every row of every table the migration should not change."""

    with engine.connect() as connection:
        return {
            table: [
                tuple(row)
                for row in connection.execute(
                    text(f"SELECT t.*, t::text FROM {table} t ORDER BY {key}")
                )
            ]
            for table, key in UNTOUCHED_TABLES.items()
        }


def snapshot_document_identity(engine) -> list[tuple]:
    with engine.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT document_id, source, created_at "
                    "FROM source_documents ORDER BY document_id"
                )
            )
        ]


# document_id -> (stored source, expected backfilled title)
LEGACY_DOCUMENTS = {
    "posix-absolute": (
        "/Users/someone/Private Folder/Risk Register.pdf",
        "Risk Register.pdf",
    ),
    "posix-relative": ("data/samples/Project Charter.pdf", "Project Charter.pdf"),
    "windows": (r"C:\Users\someone\Documents\Plan.pdf", "Plan.pdf"),
    "mixed-separators": (r"C:\share/team\drafts/Report v2.pdf", "Report v2.pdf"),
    "no-directory": ("plain.pdf", "plain.pdf"),
    "dotted-name": ("/srv/docs/archive.2025.tar.pdf", "archive.2025.tar.pdf"),
    "trailing-slash": ("data/samples/", "trailing-slash"),
    "trailing-backslash": ("C:\\docs\\", "trailing-backslash"),
    "blank-file-name": ("data/samples/   ", "blank-file-name"),
    "empty-source": ("", "empty-source"),
    "padded-file-name": ("/tmp/  Notes.pdf ", "Notes.pdf"),
    "tab-file-name": ("/tmp/\t", "tab-file-name"),
    "newline-file-name": ("/tmp/\n", "newline-file-name"),
    "mixed-whitespace-file-name": ("/tmp/ \t\r\n ", "mixed-whitespace-file-name"),
    "whitespace-padded-file-name": ("/tmp/\t Notes v2.pdf\n", "Notes v2.pdf"),
    "\tpadded-document-id\n": ("/tmp/\t", "padded-document-id"),
    " \t\n": ("/tmp/\n", "untitled"),
    "long-file-name": ("/tmp/" + "n" * 300 + ".pdf", "n" * 255),
}


def insert_legacy_rows(engine) -> None:
    """Insert rows as they exist before the metadata migration."""

    with engine.begin() as connection:
        for document_id, (source, _) in LEGACY_DOCUMENTS.items():
            connection.execute(
                text(
                    "INSERT INTO source_documents (document_id, source) "
                    "VALUES (:document_id, :source)"
                ),
                {"document_id": document_id, "source": source},
            )

        connection.execute(
            text(
                "INSERT INTO document_versions "
                "(version_id, document_id, content_hash, version_number) VALUES "
                "('v-1', 'posix-absolute', :hash_1, 1), "
                "('v-2', 'posix-absolute', :hash_2, 2), "
                "('v-3', 'windows', :hash_1, 1)"
            ),
            {"hash_1": "a" * 64, "hash_2": "b" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO chunks (id, version_id, page, chunk_index, text) VALUES "
                "(101, 'v-1', 1, 1, 'first chunk'), "
                "(102, 'v-2', 1, 1, 'second chunk'), "
                "(103, 'v-2', 2, 1, 'third chunk'), "
                "(104, 'v-3', 1, 1, 'fourth chunk')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO embedding_models "
                "(id, model_name, model_revision, dimensions, configuration) "
                "VALUES (7, 'test-model', 'r1', 384, '{}')"
            )
        )

        for chunk_id in (101, 102, 103, 104):
            vector = "[" + ",".join([str(chunk_id / 1000)] * 384) + "]"
            connection.execute(
                text(
                    "INSERT INTO chunk_embeddings (chunk_id, model_id, embedding) "
                    "VALUES (:chunk_id, 7, CAST(:vector AS vector))"
                ),
                {"chunk_id": chunk_id, "vector": vector},
            )


# --- Migration ---------------------------------------------------------------


def test_upgrade_backfills_existing_documents_and_leaves_other_tables_alone(engine):
    migrate(engine, "upgrade", PREVIOUS_REVISION)
    assert not METADATA_COLUMNS & column_names(engine)

    insert_legacy_rows(engine)
    other_tables_before = snapshot_untouched_tables(engine)
    identity_before = snapshot_document_identity(engine)

    assert len(other_tables_before["chunks"]) == 4
    assert len(other_tables_before["chunk_embeddings"]) == 4

    migrate(engine, "upgrade", METADATA_REVISION)

    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT document_id, title, source_type, collection, approved, "
                "project_id, user_id FROM source_documents"
            )
        ).all()

    assert {row.document_id: row.title for row in rows} == {
        document_id: title for document_id, (_, title) in LEGACY_DOCUMENTS.items()
    }

    for row in rows:
        assert "/" not in row.title and "\\" not in row.title
        assert row.title == row.title.strip() != ""
        assert len(row.title) <= 255
        assert row.source_type == "general"
        assert row.collection == "general"
        assert row.approved is True
        assert row.project_id is None
        assert row.user_id is None

    assert snapshot_untouched_tables(engine) == other_tables_before
    assert snapshot_document_identity(engine) == identity_before


def test_downgrade_removes_metadata_and_leaves_rows_intact(engine):
    migrate(engine, "upgrade", PREVIOUS_REVISION)
    insert_legacy_rows(engine)
    other_tables_before = snapshot_untouched_tables(engine)
    identity_before = snapshot_document_identity(engine)

    migrate(engine, "upgrade", METADATA_REVISION)
    migrate(engine, "downgrade", PREVIOUS_REVISION)

    assert column_names(engine) == {"document_id", "source", "created_at"}
    assert not CHECK_CONSTRAINT_NAMES & set(check_constraints(engine))
    assert not INDEX_NAMES & set(index_definitions(engine))

    assert snapshot_untouched_tables(engine) == other_tables_before
    assert snapshot_document_identity(engine) == identity_before

    # The migration can be applied again after a downgrade.
    migrate(engine, "upgrade", METADATA_REVISION)
    assert METADATA_COLUMNS <= column_names(engine)
    assert snapshot_untouched_tables(engine) == other_tables_before


def test_upgrade_from_empty_database_reaches_head(engine):
    migrate(engine, "upgrade", "head")

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            METADATA_REVISION
        )
        assert connection.scalar(text("SELECT count(*) FROM source_documents")) == 0

    assert METADATA_COLUMNS <= column_names(engine)


def test_required_columns_have_no_server_default(migrated):
    columns = {
        column["name"]: column
        for column in inspect(migrated).get_columns("source_documents")
    }

    for name in ("title", "source_type", "approved"):
        assert columns[name]["nullable"] is False
        assert columns[name]["default"] is None

    for name in ("collection", "project_id", "user_id"):
        assert columns[name]["nullable"] is True
        assert columns[name]["default"] is None


def test_migrated_schema_matches_the_models(engine):
    migrate(engine, "upgrade", "head")

    with engine.connect() as connection:
        differences = compare_metadata(
            MigrationContext.configure(connection), Base.metadata
        )

    assert differences == []

    # Alembic's comparison ignores CHECK constraints and index predicates, so
    # compare those against a schema built directly from the models.
    migrated_checks = check_constraints(engine)
    migrated_indexes = index_definitions(engine)

    drop_everything(engine)
    Base.metadata.create_all(engine)

    assert set(migrated_checks) == CHECK_CONSTRAINT_NAMES
    assert INDEX_NAMES <= set(migrated_indexes)
    assert check_constraints(engine) == migrated_checks
    assert index_definitions(engine) == migrated_indexes


# --- Constraints ---------------------------------------------------------------

SHARED = {
    "title": "Risk Register.docx",
    "source_type": "general",
    "collection": "general",
    "approved": True,
    "project_id": None,
    "user_id": None,
}

PROJECT_FILE = {
    "title": "notes.docx",
    "source_type": "project_file",
    "collection": None,
    "approved": True,
    "project_id": "p9",
    "user_id": "u1",
}


def insert_document(connection, document_id: str, **values) -> None:
    connection.execute(
        text(
            "INSERT INTO source_documents (document_id, source, title, source_type, "
            "collection, approved, project_id, user_id) VALUES (:document_id, "
            ":source, :title, :source_type, :collection, :approved, :project_id, "
            ":user_id)"
        ),
        {"document_id": document_id, "source": "upload", **values},
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_type": "school", "collection": "school"},
        {"source_type": "general", "collection": "general"},
        {"source_type": "template", "collection": "school"},
        {"source_type": "template", "collection": "general"},
        {"source_type": "approved_faq", "collection": "school"},
        {"source_type": "general", "collection": "general", "approved": False},
        # Whitespace around or inside a real title is not a blank title.
        {"title": "\tRisk\nRegister "},
    ],
)
def test_valid_shared_documents_are_accepted(migrated, overrides):
    with migrated.begin() as connection:
        insert_document(connection, "shared", **{**SHARED, **overrides})


@pytest.mark.parametrize("approved", [True, False])
def test_valid_project_file_is_accepted(migrated, approved):
    with migrated.begin() as connection:
        insert_document(
            connection, "project", **{**PROJECT_FILE, "approved": approved}
        )


@pytest.mark.parametrize(
    "base, overrides, violated",
    [
        # Title
        (SHARED, {"title": ""}, "ck_source_documents_title_not_blank"),
        (SHARED, {"title": "   "}, "ck_source_documents_title_not_blank"),
        (SHARED, {"title": "\t"}, "ck_source_documents_title_not_blank"),
        (SHARED, {"title": "\n"}, "ck_source_documents_title_not_blank"),
        (SHARED, {"title": " \t\r\n "}, "ck_source_documents_title_not_blank"),
        (PROJECT_FILE, {"title": "\t"}, "ck_source_documents_title_not_blank"),
        (PROJECT_FILE, {"title": "\n"}, "ck_source_documents_title_not_blank"),
        (SHARED, {"title": None}, "title"),
        # Source type and collection vocabularies
        (SHARED, {"source_type": "glossary"}, "ck_source_documents_source_type"),
        (SHARED, {"source_type": "General"}, "ck_source_documents_source_type"),
        (SHARED, {"source_type": None}, "source_type"),
        (SHARED, {"collection": "pm_general"}, "ck_source_documents_collection"),
        (SHARED, {"collection": ""}, "ck_source_documents_collection"),
        # Approval must be stated
        (SHARED, {"approved": None}, "approved"),
        (PROJECT_FILE, {"approved": None}, "approved"),
        # Ownership is both IDs or neither
        (PROJECT_FILE, {"user_id": None}, "ck_source_documents_owner_pair"),
        (SHARED, {"user_id": "u1"}, "ck_source_documents_owner_pair"),
        (PROJECT_FILE, {"project_id": ""}, "ck_source_documents_owner_not_blank"),
        (PROJECT_FILE, {"user_id": ""}, "ck_source_documents_owner_not_blank"),
        # Project files are owned; nothing else is
        (
            SHARED,
            {"source_type": "project_file"},
            "ck_source_documents_project_file_owned",
        ),
        (
            PROJECT_FILE,
            {"source_type": "general"},
            "ck_source_documents_project_file_owned",
        ),
        (
            PROJECT_FILE,
            {"source_type": "template"},
            "ck_source_documents_project_file_owned",
        ),
        # Shared documents have a collection; project files do not
        (SHARED, {"collection": None}, "ck_source_documents_collection_scope"),
        (
            PROJECT_FILE,
            {"collection": "general"},
            "ck_source_documents_collection_scope",
        ),
        (
            PROJECT_FILE,
            {"collection": "school"},
            "ck_source_documents_collection_scope",
        ),
    ],
)
def test_invalid_documents_are_rejected(migrated, base, overrides, violated):
    with pytest.raises(IntegrityError, match=violated):
        with migrated.begin() as connection:
            insert_document(connection, "invalid", **{**base, **overrides})

    with migrated.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM source_documents")) == 0


def test_project_title_is_unique_within_one_users_project(migrated):
    with migrated.begin() as connection:
        insert_document(connection, "first", **PROJECT_FILE)

    with pytest.raises(IntegrityError, match="uq_source_documents_project_title"):
        with migrated.begin() as connection:
            insert_document(connection, "duplicate", **PROJECT_FILE)

    with migrated.begin() as connection:
        # Same title elsewhere is fine: another project, another user, and
        # shared documents, which the index does not cover.
        insert_document(connection, "other-project", **{**PROJECT_FILE, "project_id": "p10"})
        insert_document(connection, "other-user", **{**PROJECT_FILE, "user_id": "u2"})
        insert_document(connection, "other-title", **{**PROJECT_FILE, "title": "plan.docx"})
        insert_document(connection, "shared-1", **{**SHARED, "title": PROJECT_FILE["title"]})
        insert_document(connection, "shared-2", **{**SHARED, "title": PROJECT_FILE["title"]})

    with migrated.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM source_documents")) == 6


def test_model_does_not_supply_a_default_for_approved(migrated):
    with Session(migrated) as session:
        session.add(
            SourceDocumentDB(
                document_id="no-approval",
                source="upload",
                title="Plan.docx",
                source_type="general",
                collection="general",
            )
        )

        with pytest.raises(IntegrityError, match="approved"):
            session.flush()
