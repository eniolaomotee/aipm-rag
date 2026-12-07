"""The startup check on the serving role's privileges.

The rules are tested on descriptions of roles, since no role may be created
here. The queries behind those descriptions are tested against the one real
role available, the project's own on aipm_rag_test, which owns everything and
so must be refused. The dedicated role itself is checked by
tests/test_serving_role.py, which is opt-in.
"""

import logging
import os
from dataclasses import replace

import pytest
from sqlalchemy.exc import OperationalError

from aipm_rag import serving
from aipm_rag.database import create_session_factory
from aipm_rag.serving import (
    BENCHMARK_DATABASE,
    SERVING_TABLES,
    RelationAccess,
    RoleAccess,
    ServingConfigurationError,
    open_read_only_engine,
    read_role_access,
    serving_role_advisories,
    serving_role_problems,
    verify_serving_role,
)

TEST_DATABASE = "aipm_rag_test"
WRITES = ["INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]

READ = RelationAccess(privileges=frozenset({"SELECT"}), reads_some_column=True)
NOTHING = RelationAccess()

# What docs/serving-role.md steps 1 to 3 produce.
RESTRICTED = RoleAccess(
    database_connect=True,
    schema_usage=True,
    benchmark_connect=False,
    relations={**{table: READ for table in SERVING_TABLES}, "alembic_version": NOTHING},
    sequences={
        "chunks_id_seq": NOTHING,
        "chunk_embeddings_id_seq": NOTHING,
        "embedding_models_id_seq": NOTHING,
    },
)


def with_table(access: RoleAccess, table: str, relation: RelationAccess) -> RoleAccess:
    return replace(access, relations={**access.relations, table: relation})


def with_sequence(access: RoleAccess, name: str, sequence: RelationAccess) -> RoleAccess:
    return replace(access, sequences={**access.sequences, name: sequence})


@pytest.fixture(autouse=True)
def no_serving_credentials(monkeypatch):
    monkeypatch.delenv("SERVING_DB_USER", raising=False)
    monkeypatch.delenv("SERVING_DB_PASSWORD", raising=False)


def use_access(monkeypatch, access: RoleAccess) -> None:
    monkeypatch.setattr(serving, "read_role_access", lambda SessionLocal: access)


# --- The rules ----------------------------------------------------------------


def test_a_correctly_restricted_role_is_accepted(monkeypatch):
    assert serving_role_problems(RESTRICTED) == []
    assert serving_role_advisories(RESTRICTED) == []

    use_access(monkeypatch, RESTRICTED)
    verify_serving_role(None)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({"superuser": True}, "superuser"),
        ({"create_database": True}, "CREATEDB"),
        ({"create_role": True}, "CREATEROLE"),
        ({"replication": True}, "REPLICATION"),
        ({"bypass_row_security": True}, "BYPASSRLS"),
        ({"memberships": 1}, "member of 1 other role"),
        ({"owns_database": True}, "owns the database"),
        ({"database_create": True}, "create schemas"),
        ({"database_connect": False}, "lacks CONNECT"),
        ({"owns_schema": True}, "owns the schema"),
        ({"schema_create": True}, "create objects in the schema"),
        ({"schema_usage": False}, "lacks USAGE"),
        ({"schema_exists": False, "schema_usage": False}, "does not exist"),
    ],
)
def test_one_excess_or_missing_privilege_is_enough_to_refuse(monkeypatch, change, expected):
    access = replace(RESTRICTED, **change)

    problems = serving_role_problems(access)
    assert len(problems) == 1
    assert expected in problems[0]

    use_access(monkeypatch, access)
    with pytest.raises(ServingConfigurationError, match="Refusing to serve"):
        verify_serving_role(None)


@pytest.mark.parametrize("table", SERVING_TABLES)
@pytest.mark.parametrize("privilege", WRITES)
def test_any_write_privilege_on_a_serving_table_is_refused(table, privilege):
    access = with_table(
        RESTRICTED, table, replace(READ, privileges=frozenset({"SELECT", privilege}))
    )

    assert serving_role_problems(access) == [f"it has {privilege} on '{table}'"]


@pytest.mark.parametrize("table", SERVING_TABLES)
def test_owning_a_serving_table_is_refused(table):
    # An owner can grant itself anything, whatever it holds now.
    access = with_table(RESTRICTED, table, replace(READ, owned=True))

    assert serving_role_problems(access) == [f"it owns '{table}'"]


@pytest.mark.parametrize("table", SERVING_TABLES)
def test_missing_select_on_one_serving_table_is_refused(table):
    access = with_table(RESTRICTED, table, NOTHING)

    assert serving_role_problems(access) == [f"it lacks SELECT on '{table}'"]


def test_a_missing_serving_table_is_refused():
    relations = {name: r for name, r in RESTRICTED.relations.items() if name != "chunks"}

    assert serving_role_problems(replace(RESTRICTED, relations=relations)) == [
        "the table 'chunks' does not exist"
    ]


def test_select_on_some_columns_only_is_not_enough():
    access = with_table(RESTRICTED, "chunks", RelationAccess(reads_some_column=True))

    assert serving_role_problems(access) == ["it lacks SELECT on 'chunks'"]


def test_writing_or_reading_a_table_serving_does_not_use_is_refused():
    writes = with_table(
        RESTRICTED, "alembic_version", RelationAccess(privileges=frozenset({"UPDATE"}))
    )
    reads = with_table(RESTRICTED, "alembic_version", READ)
    one_column = with_table(RESTRICTED, "alembic_version", RelationAccess(reads_some_column=True))

    assert serving_role_problems(writes) == ["it has UPDATE on 'alembic_version'"]
    assert "can read 'alembic_version'" in serving_role_problems(reads)[0]
    assert "can read 'alembic_version'" in serving_role_problems(one_column)[0]


@pytest.mark.parametrize("privilege", ["USAGE", "SELECT", "UPDATE"])
def test_any_sequence_privilege_is_refused(privilege):
    access = with_sequence(
        RESTRICTED, "chunks_id_seq", RelationAccess(privileges=frozenset({privilege}))
    )

    assert serving_role_problems(access) == [
        f"it has {privilege} on the sequence 'chunks_id_seq'"
    ]


def test_owning_a_sequence_is_refused():
    access = with_sequence(RESTRICTED, "chunks_id_seq", RelationAccess(owned=True))

    assert serving_role_problems(access) == ["it owns the sequence 'chunks_id_seq'"]


def test_every_problem_is_reported_at_once(monkeypatch):
    access = replace(
        with_table(RESTRICTED, "chunks", NOTHING), superuser=True, schema_create=True
    )
    use_access(monkeypatch, access)

    with pytest.raises(ServingConfigurationError) as raised:
        verify_serving_role(None)

    message = str(raised.value)
    assert "superuser" in message
    assert "create objects" in message
    assert "lacks SELECT on 'chunks'" in message
    assert "docs/serving-role.md" in message


# --- What PUBLIC grants: reported, not refused --------------------------------


def test_access_inherited_from_public_is_reported_but_not_refused(monkeypatch, caplog):
    # A role created by steps 1 and 2 alone, on a server with default settings.
    access = replace(RESTRICTED, database_temporary=True, benchmark_connect=True)
    use_access(monkeypatch, access)

    assert serving_role_problems(access) == []

    with caplog.at_level(logging.WARNING, logger="aipm_rag.serving"):
        verify_serving_role(None)

    assert "temporary tables" in caplog.text
    assert BENCHMARK_DATABASE in caplog.text
    assert "step 3" in caplog.text


def test_a_server_without_the_benchmark_database_raises_no_advisory():
    assert serving_role_advisories(replace(RESTRICTED, benchmark_connect=None)) == []


# --- Failing closed -----------------------------------------------------------


def test_a_check_that_cannot_run_refuses_to_serve(monkeypatch):
    def broken(SessionLocal):
        raise OperationalError("SELECT secret_host", {}, Exception("user=someone"))

    monkeypatch.setattr(serving, "read_role_access", broken)

    with pytest.raises(ServingConfigurationError, match="could not be checked") as raised:
        verify_serving_role(None)

    assert "someone" not in str(raised.value)
    assert "secret_host" not in str(raised.value)
    assert raised.value.__cause__ is None


class FakeEngine:
    disposed = False

    def dispose(self):
        self.disposed = True


@pytest.fixture
def fake_connection(monkeypatch):
    """open_read_only_engine with no real connection; returns the engine."""

    engine = FakeEngine()
    monkeypatch.setattr(serving, "create_engine", lambda url, **options: engine)
    monkeypatch.setattr(serving, "create_session_factory", lambda engine: "sessions")
    monkeypatch.setattr(serving, "check_serving_connection", lambda SessionLocal, database: None)
    return engine


def test_an_unrestricted_dedicated_role_gets_no_engine(monkeypatch, fake_connection):
    monkeypatch.setenv("SERVING_DB_USER", "serving_user_zq7")
    monkeypatch.setenv("SERVING_DB_PASSWORD", "serving-secret-Xk42!")
    use_access(monkeypatch, replace(RESTRICTED, create_database=True))

    with pytest.raises(ServingConfigurationError, match="CREATEDB") as raised:
        open_read_only_engine(TEST_DATABASE)

    assert fake_connection.disposed
    assert "serving_user_zq7" not in str(raised.value)
    assert "serving-secret-Xk42!" not in str(raised.value)


def test_a_restricted_dedicated_role_gets_an_engine(monkeypatch, fake_connection):
    monkeypatch.setenv("SERVING_DB_USER", "serving_user_zq7")
    monkeypatch.setenv("SERVING_DB_PASSWORD", "serving-secret-Xk42!")
    use_access(monkeypatch, RESTRICTED)

    assert open_read_only_engine(TEST_DATABASE) is fake_connection
    assert not fake_connection.disposed


def test_the_knowledge_pipeline_is_not_built_for_an_unrestricted_role(
    monkeypatch, fake_connection
):
    monkeypatch.setenv("SERVING_DB_USER", "serving_user_zq7")
    monkeypatch.setenv("SERVING_DB_PASSWORD", "serving-secret-Xk42!")
    use_access(monkeypatch, replace(RESTRICTED, superuser=True))
    built = []
    monkeypatch.setattr(serving, "build_serving_pipeline", lambda *a, **k: built.append(a))

    with pytest.raises(ServingConfigurationError, match="superuser"):
        serving.build_knowledge_pipeline()

    assert built == []


def test_the_command_line_refuses_an_unrestricted_role(monkeypatch, fake_connection, capsys):
    from scripts import ask

    monkeypatch.setenv("SERVING_DB_USER", "serving_user_zq7")
    monkeypatch.setenv("SERVING_DB_PASSWORD", "serving-secret-Xk42!")
    use_access(monkeypatch, with_table(RESTRICTED, "chunks", replace(READ, owned=True)))

    assert ask.main(["What is a risk register?"]) == ask.EXIT_CONFIGURATION

    printed = capsys.readouterr()
    assert "Configuration error" in printed.err
    assert "it owns 'chunks'" in printed.err
    assert "serving_user_zq7" not in printed.err + printed.out


def test_without_a_dedicated_role_the_check_is_skipped_and_said_so(
    monkeypatch, fake_connection, caplog
):
    def must_not_run(SessionLocal):
        raise AssertionError("the project's own user is not checked")

    monkeypatch.setattr(serving, "verify_serving_role", must_not_run)

    with caplog.at_level(logging.WARNING, logger="aipm_rag.serving"):
        assert open_read_only_engine(TEST_DATABASE) is fake_connection

    assert "privileges have not been verified" in caplog.text
    assert os.environ["DB_USER"] not in caplog.text


# --- The queries, against a real role -----------------------------------------


def test_the_queries_describe_the_projects_own_role_truthfully(SessionLocal):
    # It owns aipm_rag_test and everything in it, and nothing else is known
    # about it here.
    access = read_role_access(SessionLocal)

    assert access.owns_database
    assert access.database_connect and access.database_create
    assert access.schema_exists and access.schema_usage and access.schema_create
    # The owner of a database is a member of pg_database_owner in it.
    assert access.memberships >= 1
    assert set(SERVING_TABLES) <= set(access.relations)

    for table in SERVING_TABLES:
        assert access.relations[table].owned
        assert access.relations[table].privileges == frozenset(["SELECT", *WRITES])

    assert access.sequences
    assert all(sequence.owned for sequence in access.sequences.values())


def test_the_projects_own_role_would_be_refused_as_a_serving_role(monkeypatch, SessionLocal):
    # Supplied through the serving settings, it is checked like any other,
    # against the real server, and it owns too much.
    monkeypatch.setenv("SERVING_DB_USER", os.environ["DB_USER"])
    monkeypatch.setenv("SERVING_DB_PASSWORD", os.environ["DB_PASSWORD"])

    with pytest.raises(ServingConfigurationError) as raised:
        open_read_only_engine(TEST_DATABASE)

    message = str(raised.value)
    assert "it owns the database" in message
    assert "it owns 'chunks'" in message
    assert "INSERT" in message
    assert os.environ["DB_USER"] not in message
    assert os.environ["DB_PASSWORD"] not in message


def test_the_check_only_reads(SessionLocal):
    engine = open_read_only_engine(TEST_DATABASE)

    try:
        # On a read-only connection any write would raise.
        read_role_access(create_session_factory(engine))
    finally:
        engine.dispose()


# --- Development and production -----------------------------------------------

FAKE_USER = "serving_user_zq7"
FAKE_PASSWORD = "serving-secret-Xk42!"


def set_credentials(monkeypatch, user=FAKE_USER, password=FAKE_PASSWORD) -> None:
    monkeypatch.setenv("SERVING_DB_USER", user)
    monkeypatch.setenv("SERVING_DB_PASSWORD", password)


@pytest.fixture
def verified(monkeypatch):
    """Record each time the privilege check is run, on a restricted role."""

    calls = []
    real = serving.verify_serving_role
    use_access(monkeypatch, RESTRICTED)

    def recording(SessionLocal):
        calls.append(SessionLocal)
        return real(SessionLocal)

    monkeypatch.setattr(serving, "verify_serving_role", recording)
    return calls


def test_the_environment_defaults_to_development(monkeypatch):
    assert serving.serving_environment() == "development"

    monkeypatch.setenv("AIPM_ENV", "")
    assert serving.serving_environment() == "development"


@pytest.mark.parametrize(
    "value, expected",
    [
        ("development", "development"),
        ("production", "production"),
        ("Production", "production"),
        (" PRODUCTION ", "production"),
    ],
)
def test_the_environment_is_read_from_its_setting(monkeypatch, value, expected):
    monkeypatch.setenv("AIPM_ENV", value)

    assert serving.serving_environment() == expected


@pytest.mark.parametrize("value", ["prod", "live", "productoin", "staging", "1", "true"])
def test_an_unknown_environment_is_refused_not_treated_as_development(
    monkeypatch, fake_connection, value
):
    monkeypatch.setenv("AIPM_ENV", value)

    with pytest.raises(ServingConfigurationError, match="AIPM_ENV must be"):
        open_read_only_engine(TEST_DATABASE)


def test_development_without_credentials_really_connects_and_warns(SessionLocal, caplog):
    # A real connection as the project's own user, exactly as before.
    with caplog.at_level(logging.WARNING, logger="aipm_rag.serving"):
        engine = open_read_only_engine(TEST_DATABASE)

    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT count(*) FROM chunks").scalar_one() == 0
    finally:
        engine.dispose()

    assert "Development mode" in caplog.text
    assert "privileges have not been verified" in caplog.text


def test_explicit_development_behaves_like_the_default(monkeypatch, fake_connection, caplog):
    monkeypatch.setenv("AIPM_ENV", "development")

    with caplog.at_level(logging.WARNING, logger="aipm_rag.serving"):
        assert open_read_only_engine(TEST_DATABASE) is fake_connection

    assert "privileges have not been verified" in caplog.text


def test_production_without_credentials_refuses_to_start(monkeypatch):
    monkeypatch.setenv("AIPM_ENV", "production")
    connected = []
    monkeypatch.setattr(serving, "create_engine", lambda *a, **k: connected.append(a))

    with pytest.raises(ServingConfigurationError) as raised:
        open_read_only_engine(TEST_DATABASE)

    message = str(raised.value)
    assert "SERVING_DB_USER" in message and "SERVING_DB_PASSWORD" in message
    # The project's own user was never tried.
    assert connected == []
    assert os.environ["DB_USER"] not in message


@pytest.mark.parametrize(
    "user, password",
    [(FAKE_USER, None), (None, FAKE_PASSWORD), (FAKE_USER, ""), ("", FAKE_PASSWORD), ("", "")],
)
def test_production_with_a_missing_or_empty_credential_refuses_to_start(
    monkeypatch, user, password
):
    monkeypatch.setenv("AIPM_ENV", "production")
    connected = []
    monkeypatch.setattr(serving, "create_engine", lambda *a, **k: connected.append(a))

    if user is not None:
        monkeypatch.setenv("SERVING_DB_USER", user)
    if password is not None:
        monkeypatch.setenv("SERVING_DB_PASSWORD", password)

    with pytest.raises(ServingConfigurationError) as raised:
        open_read_only_engine(TEST_DATABASE)

    assert connected == []
    assert FAKE_USER not in str(raised.value)
    assert FAKE_PASSWORD not in str(raised.value)


def test_production_with_both_credentials_runs_the_privilege_check(
    monkeypatch, fake_connection, verified
):
    monkeypatch.setenv("AIPM_ENV", "production")
    set_credentials(monkeypatch)

    assert open_read_only_engine(TEST_DATABASE) is fake_connection
    assert verified == ["sessions"]
    assert not fake_connection.disposed


def test_production_with_a_restricted_role_starts_without_the_development_warning(
    monkeypatch, fake_connection, verified, caplog
):
    monkeypatch.setenv("AIPM_ENV", "production")
    set_credentials(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="aipm_rag.serving"):
        open_read_only_engine(TEST_DATABASE)

    assert caplog.text == ""


@pytest.mark.parametrize("environment", ["production", "development", None])
def test_an_unrestricted_role_is_refused_in_every_environment(
    monkeypatch, fake_connection, environment
):
    if environment:
        monkeypatch.setenv("AIPM_ENV", environment)

    set_credentials(monkeypatch)
    use_access(monkeypatch, replace(RESTRICTED, superuser=True))

    with pytest.raises(ServingConfigurationError, match="superuser"):
        open_read_only_engine(TEST_DATABASE)

    assert fake_connection.disposed


def test_development_with_credentials_also_runs_the_privilege_check(
    monkeypatch, fake_connection, verified
):
    set_credentials(monkeypatch)

    open_read_only_engine(TEST_DATABASE)

    assert verified == ["sessions"]


def test_a_failed_check_never_falls_back_to_the_projects_own_user(monkeypatch):
    monkeypatch.setenv("AIPM_ENV", "production")
    set_credentials(monkeypatch)
    use_access(monkeypatch, replace(RESTRICTED, create_role=True))
    users = []

    def fake_create_engine(url, **options):
        users.append(url.username)
        return FakeEngine()

    monkeypatch.setattr(serving, "create_engine", fake_create_engine)
    monkeypatch.setattr(serving, "create_session_factory", lambda engine: "sessions")
    monkeypatch.setattr(serving, "check_serving_connection", lambda SessionLocal, database: None)

    with pytest.raises(ServingConfigurationError, match="CREATEROLE"):
        open_read_only_engine(TEST_DATABASE)

    # One attempt, as the serving role. No second attempt as anyone else.
    assert users == [FAKE_USER]


def test_production_refuses_the_projects_own_role_on_the_real_server(monkeypatch, SessionLocal):
    monkeypatch.setenv("AIPM_ENV", "production")
    set_credentials(monkeypatch, os.environ["DB_USER"], os.environ["DB_PASSWORD"])

    with pytest.raises(ServingConfigurationError, match="it owns the database"):
        open_read_only_engine(TEST_DATABASE)


def test_the_command_line_refuses_production_without_credentials(monkeypatch, capsys):
    from scripts import ask

    monkeypatch.setenv("AIPM_ENV", "production")

    assert ask.main(["What is a risk register?"]) == ask.EXIT_CONFIGURATION
    assert "requires a dedicated serving role" in capsys.readouterr().err
