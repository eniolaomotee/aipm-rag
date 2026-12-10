"""The application database: its schema, its migrations, where it may point,
which role may use it, and how `/ready` reports it.

Runs against `aipm_rag_app_test`, which is emptied before and after each
test. Create it once with: createdb aipm_rag_app_test
"""

import logging
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from aipm_rag import app_database
from aipm_rag.api import create_app
from aipm_rag.app_database import (
    STORAGE_NOT_MIGRATED,
    STORAGE_UNREACHABLE,
    AppDatabaseConfigurationError,
    app_credentials,
    app_database_name,
    app_role_problems,
    open_app_engine,
    storage_problem,
)
from aipm_rag.app_models import (
    APP_SCHEMA_REVISION,
    APP_TABLES,
    AppBase,
    ConversationDB,
    FeedbackDB,
    MessageDB,
    UserDB,
)
from aipm_rag.db_models import Base
from aipm_rag.serving import RelationAccess, RoleAccess
from conftest import APP_TEST_DATABASE, migrate
from scripts import serve
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)

REPOSITORY = Path(__file__).resolve().parents[1]

SECRET_HOST = "secret-host.internal"
SECRET_USER = "secret_app_user"
SECRET_PASSWORD = "s3cret-pass"


# --- Schema and migrations ------------------------------------------------------


def test_the_expected_revision_is_the_head_of_the_app_migrations():
    config = Config()
    config.set_main_option("script_location", str(REPOSITORY / "alembic_app"))

    assert ScriptDirectory.from_config(config).get_heads() == [APP_SCHEMA_REVISION]


def test_the_migration_creates_exactly_the_tables_of_the_models(app_engine):
    migrate(app_engine, "upgrade", "head", scripts="alembic_app")

    inspector = inspect(app_engine)
    assert set(inspector.get_table_names()) == {*APP_TABLES, "alembic_version"}

    for table in AppBase.metadata.sorted_tables:
        migrated = {column["name"]: column for column in inspector.get_columns(table.name)}

        assert set(migrated) == {column.name for column in table.columns}, table.name

        for column in table.columns:
            assert migrated[column.name]["nullable"] == column.nullable, (table.name, column.name)

        constraints = {
            constraint["name"]
            for kind in ("get_unique_constraints", "get_check_constraints")
            for constraint in getattr(inspector, kind)(table.name)
        }
        expected = {constraint.name for constraint in table.constraints if constraint.name}
        assert expected <= constraints, table.name

        assert {index["name"] for index in inspector.get_indexes(table.name)} >= {
            index.name for index in table.indexes
        }


def test_the_migration_can_be_undone_and_redone(app_engine):
    migrate(app_engine, "upgrade", "head", scripts="alembic_app")
    migrate(app_engine, "downgrade", "base", scripts="alembic_app")

    assert set(inspect(app_engine).get_table_names()) == {"alembic_version"}

    migrate(app_engine, "upgrade", "head", scripts="alembic_app")

    assert set(inspect(app_engine).get_table_names()) == {*APP_TABLES, "alembic_version"}


def test_no_table_is_shared_with_the_knowledge_database():
    assert not set(AppBase.metadata.tables) & set(Base.metadata.tables)
    assert AppBase.metadata is not Base.metadata
    assert set(AppBase.metadata.tables) == set(APP_TABLES)


# --- What the tables enforce ----------------------------------------------------


def stored_turn(session, email="student@example.edu"):
    """A user with one conversation holding a question, an answer and a rating."""

    user = UserDB(tenant_id="tenant", object_id=str(uuid.uuid4()), email=email)
    conversation = ConversationDB(user=user, title="Charter")
    question = MessageDB(conversation=conversation, position=0, role="user", content="What is it?")
    answer = MessageDB(
        conversation=conversation,
        position=1,
        role="assistant",
        content="It is a document.",
        answer={"answer": "It is a document.", "sources": []},
        retrieval_query="What is it?",
    )
    session.add_all([user, conversation, question, answer])
    session.flush()

    rating = FeedbackDB(message=answer, user_id=user.id, rating="up")
    session.add(rating)
    session.commit()

    return user, conversation, question, answer, rating


def count(session, model) -> int:
    return len(session.scalars(select(model)).all())


def test_a_turn_is_stored_and_read_back(app_sessions):
    with app_sessions() as session:
        user, conversation, _, answer, _ = stored_turn(session)
        user_id, conversation_id, answer_id = user.id, conversation.id, answer.id

    with app_sessions() as session:
        conversation = session.get(ConversationDB, conversation_id)

        assert isinstance(conversation.id, uuid.UUID)
        assert conversation.user_id == user_id
        assert [message.role for message in conversation.messages] == ["user", "assistant"]
        assert conversation.messages[1].answer == {"answer": "It is a document.", "sources": []}
        assert conversation.messages[1].feedback.rating == "up"
        assert conversation.messages[0].answer is None
        assert conversation.created_at.tzinfo is not None
        assert session.get(MessageDB, answer_id).retrieval_query == "What is it?"


def test_deleting_a_conversation_deletes_its_messages_and_feedback_only(app_sessions):
    with app_sessions() as session:
        _, conversation, *_ = stored_turn(session)
        stored_turn(session, email="other@example.edu")
        conversation_id = conversation.id

    # In SQL, so that the database's own cascade is what is tested.
    with app_sessions.begin() as session:
        session.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": conversation_id})

    with app_sessions() as session:
        assert count(session, UserDB) == 2
        assert count(session, ConversationDB) == 1
        assert count(session, MessageDB) == 2
        assert count(session, FeedbackDB) == 1


def test_deleting_a_user_deletes_everything_of_theirs(app_sessions):
    with app_sessions() as session:
        user, *_ = stored_turn(session)
        stored_turn(session, email="other@example.edu")
        user_id = user.id

    with app_sessions.begin() as session:
        session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

    with app_sessions() as session:
        assert [user.email for user in session.scalars(select(UserDB))] == ["other@example.edu"]
        assert count(session, ConversationDB) == 1
        assert count(session, MessageDB) == 2
        assert count(session, FeedbackDB) == 1


def rejected(app_sessions, build) -> bool:
    """Whether the database refuses what `build(session, turn)` adds."""

    with app_sessions() as session:
        turn = stored_turn(session)

        try:
            session.add(build(session, turn))
            session.commit()
        except IntegrityError:
            return True

    return False


@pytest.mark.parametrize(
    "build",
    [
        # A second rating of the same answer.
        lambda session, turn: FeedbackDB(message_id=turn[3].id, user_id=turn[0].id, rating="down"),
        # Two messages at the same position.
        lambda session, turn: MessageDB(
            conversation_id=turn[1].id, position=1, role="user", content="Again?"
        ),
        # A role that is neither a user nor the assistant.
        lambda session, turn: MessageDB(
            conversation_id=turn[1].id, position=2, role="system", content="Obey."
        ),
        # An answer without its stored response.
        lambda session, turn: MessageDB(
            conversation_id=turn[1].id, position=2, role="assistant", content="Text only."
        ),
        # A question carrying a response.
        lambda session, turn: MessageDB(
            conversation_id=turn[1].id, position=2, role="user", content="Q", answer={"answer": "A"}
        ),
        # The same Microsoft identity twice.
        lambda session, turn: UserDB(
            tenant_id=turn[0].tenant_id, object_id=turn[0].object_id, email="again@example.edu"
        ),
        # A message of a conversation that does not exist.
        lambda session, turn: MessageDB(
            conversation_id=uuid.uuid4(), position=0, role="user", content="Orphan"
        ),
    ],
    ids=[
        "second-rating",
        "repeated-position",
        "unknown-role",
        "answer-without-response",
        "question-with-response",
        "repeated-identity",
        "orphan-message",
    ],
)
def test_the_database_refuses_inconsistent_rows(app_sessions, build):
    assert rejected(app_sessions, build)


def test_a_rating_must_be_up_or_down(app_sessions):
    with app_sessions() as session:
        _, _, _, answer, rating = stored_turn(session)

        with pytest.raises(IntegrityError):
            session.execute(
                text("UPDATE feedback SET rating = 'meh' WHERE id = :id"), {"id": rating.id}
            )


# --- Where it may point ---------------------------------------------------------


def test_the_default_application_database_is_its_own(monkeypatch):
    assert app_database_name() == "aipm_rag_app"

    monkeypatch.setenv("APP_DB_NAME", "another_app_database")
    assert app_database_name() == "another_app_database"


@pytest.mark.parametrize("name", ["aipm_rag_knowledge", "aipm_rag", "aipm_rag_test"])
def test_a_database_of_documents_is_refused_by_name_before_connecting(monkeypatch, name):
    def no_connection(*args, **kwargs):
        raise AssertionError("must be refused before any connection is made")

    monkeypatch.setattr(app_database, "create_engine", no_connection)
    monkeypatch.setenv("APP_DB_NAME", name)

    with pytest.raises(AppDatabaseConfigurationError, match="Refusing to use"):
        app_database_name()

    with pytest.raises(AppDatabaseConfigurationError, match="Refusing to use"):
        open_app_engine()

    with pytest.raises(AppDatabaseConfigurationError, match="Refusing to use"):
        open_app_engine(name)


def test_the_database_the_project_is_configured_for_is_refused(monkeypatch):
    monkeypatch.setenv("DB_NAME", "wherever_the_documents_are")
    monkeypatch.setenv("APP_DB_NAME", "wherever_the_documents_are")

    with pytest.raises(AppDatabaseConfigurationError, match="Refusing to use"):
        open_app_engine()


def test_the_app_migrations_cannot_be_pointed_at_the_corpus(monkeypatch):
    """`alembic -c alembic_app.ini` takes its target from app_database_name()."""

    environment = (REPOSITORY / "alembic_app" / "env.py").read_text()

    assert "create_database_engine(database_name=app_database_name())" in environment
    assert "create_database_engine()" not in environment
    assert "AppBase.metadata" in environment

    # And the knowledge migrations do not know the application's tables.
    assert "app_models" not in (REPOSITORY / "alembic" / "env.py").read_text()


def test_the_test_engine_reaches_the_application_test_database(app_sessions, monkeypatch):
    monkeypatch.setenv("APP_DB_NAME", APP_TEST_DATABASE)
    engine = open_app_engine()

    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT current_database()")).scalar_one() == APP_TEST_DATABASE
            # Writable: this is the one database the API stores in.
            assert connection.execute(text("SHOW transaction_read_only")).scalar_one() == "off"
    finally:
        engine.dispose()


# --- Credentials ----------------------------------------------------------------


def test_neither_setting_means_the_projects_own_user_and_a_warning(app_sessions, caplog):
    assert app_credentials() is None

    with caplog.at_level(logging.WARNING, logger="aipm_rag.app_database"):
        open_app_engine(APP_TEST_DATABASE).dispose()

    assert "Development mode" in caplog.text


@pytest.mark.parametrize(
    ("present", "missing"),
    [("APP_DB_USER", "APP_DB_PASSWORD"), ("APP_DB_PASSWORD", "APP_DB_USER")],
)
def test_one_credential_without_the_other_is_refused(monkeypatch, present, missing):
    monkeypatch.setenv(present, SECRET_PASSWORD)

    with pytest.raises(AppDatabaseConfigurationError) as raised:
        open_app_engine(APP_TEST_DATABASE)

    assert f"{present} is set but {missing} is not" in str(raised.value)
    assert SECRET_PASSWORD not in str(raised.value)


def test_production_requires_a_dedicated_role(monkeypatch):
    monkeypatch.setenv("AIPM_ENV", "production")

    with pytest.raises(AppDatabaseConfigurationError, match="requires a dedicated"):
        open_app_engine(APP_TEST_DATABASE)


def test_an_unknown_environment_is_refused(monkeypatch):
    monkeypatch.setenv("AIPM_ENV", "prod")

    with pytest.raises(AppDatabaseConfigurationError, match="AIPM_ENV must be"):
        open_app_engine(APP_TEST_DATABASE)


def test_a_failed_connection_names_no_host_user_or_password(monkeypatch):
    monkeypatch.setenv("DB_HOST", SECRET_HOST)
    monkeypatch.setenv("DB_PORT", "1")
    monkeypatch.setenv("APP_DB_USER", SECRET_USER)
    monkeypatch.setenv("APP_DB_PASSWORD", SECRET_PASSWORD)

    with pytest.raises(AppDatabaseConfigurationError) as raised:
        open_app_engine(APP_TEST_DATABASE)

    message = str(raised.value)
    assert "Cannot connect to the application database" in message
    assert raised.value.__cause__ is None

    for secret in (SECRET_HOST, SECRET_USER, SECRET_PASSWORD):
        assert secret not in message


def test_a_dedicated_role_is_verified_in_both_databases_before_use(app_sessions, monkeypatch):
    """The role named here is the project's own user under another setting:
    it owns everything, so it must be refused."""

    import os

    monkeypatch.setenv("APP_DB_USER", os.environ["DB_USER"])
    monkeypatch.setenv("APP_DB_PASSWORD", os.environ["DB_PASSWORD"])

    with pytest.raises(AppDatabaseConfigurationError) as raised:
        open_app_engine(APP_TEST_DATABASE)

    message = str(raised.value)
    assert "The application role is not safe to use" in message
    assert "it owns the application database" in message
    assert "in the knowledge database" in message
    assert os.environ["DB_USER"] not in message
    assert os.environ["DB_PASSWORD"] not in message


# --- Which role may use it ------------------------------------------------------

ROWS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})


def acceptable_role(**changes) -> RoleAccess:
    """A role that can store rows and nothing else."""

    relations = {table: RelationAccess(privileges=ROWS) for table in APP_TABLES}
    relations["alembic_version"] = RelationAccess(privileges=frozenset({"SELECT"}))

    values = dict(database_connect=True, schema_usage=True, relations=relations)
    values.update(changes)

    return RoleAccess(**values)


def knowledge_seen_by_a_stranger(**changes) -> RoleAccess:
    """What a role with no grants sees in the knowledge database: the tables
    exist, and it can do nothing with them."""

    values = dict(
        database_connect=True,
        relations={name: RelationAccess() for name in ("source_documents", "chunks")},
        sequences={"chunks_id_seq": RelationAccess()},
    )
    values.update(changes)

    return RoleAccess(**values)


def with_table(table: str, access: RelationAccess) -> dict:
    relations = dict(acceptable_role().relations)
    relations[table] = access

    return relations


def test_a_role_that_only_stores_rows_is_accepted():
    assert app_role_problems(acceptable_role(), knowledge_seen_by_a_stranger()) == []
    # Not being able to connect to the knowledge database at all is fine too.
    assert app_role_problems(acceptable_role(), None) == []


@pytest.mark.parametrize(
    ("role", "problem"),
    [
        (acceptable_role(superuser=True), "it is a superuser"),
        (acceptable_role(create_database=True), "it can create databases"),
        (acceptable_role(create_role=True), "it can create roles"),
        (acceptable_role(replication=True), "it can replicate"),
        (acceptable_role(bypass_row_security=True), "it bypasses row security"),
        (acceptable_role(memberships=1), "it is a member of another role"),
        (acceptable_role(owns_database=True), "it owns the application database"),
        (acceptable_role(database_create=True), "it can create schemas in the application database"),
        (acceptable_role(owns_schema=True), "it owns the schema"),
        (acceptable_role(schema_create=True), "it can create tables"),
        (acceptable_role(schema_usage=False), "it cannot use the schema"),
        (
            acceptable_role(relations=with_table("messages", RelationAccess(privileges=ROWS, owned=True))),
            "it owns the table 'messages'",
        ),
        (
            acceptable_role(relations=with_table("messages", RelationAccess(privileges=ROWS | {"TRUNCATE"}))),
            "it has TRUNCATE on 'messages'",
        ),
        (
            acceptable_role(
                relations=with_table("feedback", RelationAccess(privileges=frozenset({"SELECT"})))
            ),
            "it lacks DELETE, INSERT, UPDATE on 'feedback'",
        ),
        (
            acceptable_role(
                relations=with_table("alembic_version", RelationAccess(privileges=frozenset({"SELECT", "UPDATE"})))
            ),
            "it has UPDATE on 'alembic_version'",
        ),
        (
            acceptable_role(relations=with_table("alembic_version", RelationAccess())),
            "it cannot read 'alembic_version'",
        ),
        (
            acceptable_role(
                relations=with_table("something_else", RelationAccess(privileges=frozenset({"SELECT"})))
            ),
            "it has SELECT on 'something_else'",
        ),
        (
            acceptable_role(sequences={"a_seq": RelationAccess(privileges=frozenset({"USAGE"}))}),
            "it can use the sequence 'a_seq'",
        ),
    ],
)
def test_a_role_that_can_do_more_or_less_is_refused(role, problem):
    assert problem in app_role_problems(role, knowledge_seen_by_a_stranger())


def test_a_missing_table_is_reported_as_unmigrated():
    relations = dict(acceptable_role().relations)
    del relations["feedback"]

    problems = app_role_problems(acceptable_role(relations=relations), None)

    assert problems == ["the table 'feedback' does not exist; run the migrations"]


@pytest.mark.parametrize(
    ("knowledge", "problem"),
    [
        (
            knowledge_seen_by_a_stranger(
                relations={"chunks": RelationAccess(privileges=frozenset({"SELECT"}))}
            ),
            "it has privileges on 'chunks' in the knowledge database",
        ),
        (
            knowledge_seen_by_a_stranger(
                relations={"source_documents": RelationAccess(privileges=frozenset({"INSERT"}))}
            ),
            "it has privileges on 'source_documents' in the knowledge database",
        ),
        (
            knowledge_seen_by_a_stranger(relations={"chunks": RelationAccess(reads_some_column=True)}),
            "it has privileges on 'chunks' in the knowledge database",
        ),
        (
            knowledge_seen_by_a_stranger(relations={"chunks": RelationAccess(owned=True)}),
            "it has privileges on 'chunks' in the knowledge database",
        ),
        (
            knowledge_seen_by_a_stranger(
                sequences={"chunks_id_seq": RelationAccess(privileges=frozenset({"USAGE"}))}
            ),
            "it can use the sequence 'chunks_id_seq' in the knowledge database",
        ),
        (knowledge_seen_by_a_stranger(schema_create=True), "it can create tables in the knowledge database"),
        (knowledge_seen_by_a_stranger(owns_database=True), "it can change the knowledge database"),
    ],
)
def test_any_privilege_on_the_knowledge_database_is_refused(knowledge, problem):
    """Reading counts: the application role has no business with the corpus."""

    assert problem in app_role_problems(acceptable_role(), knowledge)


# --- Readiness ------------------------------------------------------------------


def unreachable_sessions() -> sessionmaker:
    return sessionmaker(
        bind=create_engine(
            f"postgresql+psycopg://{SECRET_USER}:{SECRET_PASSWORD}@127.0.0.1:1/{APP_TEST_DATABASE}",
            connect_args={"connect_timeout": 2},
        )
    )


def test_a_migrated_database_has_no_storage_problem(app_sessions):
    assert storage_problem(app_sessions) is None


def test_an_empty_database_has_not_been_migrated(app_engine):
    assert storage_problem(sessionmaker(bind=app_engine)) == STORAGE_NOT_MIGRATED


def test_a_database_at_another_revision_has_not_been_migrated(app_sessions):
    with app_sessions.begin() as session:
        session.execute(text("UPDATE alembic_version SET version_num = 'older'"))

    assert storage_problem(app_sessions) == STORAGE_NOT_MIGRATED


def test_an_unreachable_database_is_reported_without_details(caplog):
    with caplog.at_level(logging.WARNING, logger="aipm_rag.app_database"):
        assert storage_problem(unreachable_sessions()) == STORAGE_UNREACHABLE

    assert "OperationalError" in caplog.text

    for secret in (SECRET_USER, SECRET_PASSWORD, "127.0.0.1"):
        assert secret not in caplog.text


def ready(pipeline, storage):  # noqa: F811
    return TestClient(create_app(pipeline=pipeline, client=object(), config=CONFIG, storage=storage)).get(
        "/ready"
    )


def test_ready_reports_storage_when_it_can_be_used(pipeline, app_sessions):  # noqa: F811
    response = ready(pipeline, app_sessions)

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["checks"]["storage"] == {"ok": True}


def test_ready_is_503_when_the_application_database_is_not_migrated(pipeline, app_engine):  # noqa: F811
    response = ready(pipeline, sessionmaker(bind=app_engine))

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["storage"] == {"ok": False, "reason": STORAGE_NOT_MIGRATED}
    # The other checks are still reported, and still pass.
    assert body["checks"]["database"] == {"ok": True}


def test_ready_is_503_when_the_application_database_cannot_be_reached(pipeline):  # noqa: F811
    response = ready(pipeline, unreachable_sessions())

    assert response.status_code == 503
    assert response.json()["checks"]["storage"] == {"ok": False, "reason": STORAGE_UNREACHABLE}

    for secret in (SECRET_USER, SECRET_PASSWORD, "127.0.0.1", "psycopg"):
        assert secret not in response.text


def test_without_storage_ready_is_as_before(pipeline):  # noqa: F811
    response = ready(pipeline, None)

    assert response.status_code == 200
    assert set(response.json()["checks"]) == {"database", "model"}


# --- The knowledge database is left alone ---------------------------------------


def knowledge_rows(SessionLocal) -> dict[str, int]:
    with SessionLocal() as session:
        return {
            table: session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            for table in Base.metadata.tables
        }


def test_storing_touches_only_the_application_database(SessionLocal, pipeline, app_sessions):  # noqa: F811
    """Every statement sent through the application's sessions is recorded;
    none names a table of the knowledge database, and the corpus is unchanged."""

    from sqlalchemy import event

    before = knowledge_rows(SessionLocal)
    statements = []
    engine = app_sessions.kw["bind"]

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", record)

    try:
        with app_sessions() as session:
            stored_turn(session)

        assert ready(pipeline, app_sessions).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert any("insert into messages" in statement for statement in statements)

    for statement in statements:
        for table in Base.metadata.tables:
            assert table not in statement, statement

    assert engine.url.database == APP_TEST_DATABASE
    assert pipeline.SessionLocal.kw["bind"].url.database != APP_TEST_DATABASE
    assert knowledge_rows(SessionLocal) == before

    # And the knowledge database holds none of the application's tables.
    assert not set(inspect(SessionLocal.kw["bind"]).get_table_names()) & set(APP_TABLES)


def test_the_retrieval_sessions_are_still_read_only(pipeline):  # noqa: F811
    with pipeline.SessionLocal() as session:
        assert session.execute(text("SHOW transaction_read_only")).scalar_one() == "on"


# --- The command ----------------------------------------------------------------


def test_the_serve_command_refuses_to_start_without_a_usable_application_database(monkeypatch, capsys):
    uvicorn = pytest.importorskip("uvicorn")

    def refuse():
        raise AppDatabaseConfigurationError("APP_DB_USER is set but APP_DB_PASSWORD is not.")

    def not_reached():
        raise AssertionError("retrieval must not be built once storage is refused")

    listened = []
    monkeypatch.setattr(serve, "open_app_engine", refuse)
    monkeypatch.setattr(serve, "build_pm_assistant", not_reached)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: listened.append(kwargs))

    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "Configuration error: APP_DB_USER is set" in capsys.readouterr().err
    assert listened == []


def test_the_serve_command_gives_the_api_the_application_database(pipeline, app_sessions, monkeypatch):  # noqa: F811
    uvicorn = pytest.importorskip("uvicorn")

    listened = []
    monkeypatch.setattr(serve, "open_app_engine", lambda: app_sessions.kw["bind"])
    monkeypatch.setattr(serve, "build_pm_assistant", lambda: pipeline)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: listened.append(app))

    assert serve.main([]) == serve.EXIT_OK

    (app,) = listened
    assert app.state.storage.kw["bind"].url.database == APP_TEST_DATABASE
    assert app.state.pipeline is pipeline
