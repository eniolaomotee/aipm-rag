"""Which database user serving connects as: the project's own, or a dedicated
role named by SERVING_DB_USER and SERVING_DB_PASSWORD.

No role is created here. Where a real connection is needed, the dedicated
settings are pointed at the project's own user on aipm_rag_test, which shows
the settings are used without needing any grant. The dedicated role itself is
checked by tests/test_serving_role.py, which is opt-in.
"""

import logging
import os
import re
import traceback

import pytest
from sqlalchemy import event, text

from aipm_rag import serving
from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.serving import (
    BENCHMARK_DATABASE,
    KNOWLEDGE_DATABASE,
    ServingConfigurationError,
    build_serving_pipeline,
    open_read_only_engine,
    serving_credentials,
)
from conftest import FakeCrossEncoder, FakeEmbeddingModel
from test_serving import ingest_approved_and_unapproved

TEST_DATABASE = "aipm_rag_test"

# Recognisable values that exist nowhere else, so a leak is easy to spot.
FAKE_USER = "serving_user_zq7"
FAKE_PASSWORD = "serving-secret-Xk42!"

READ_ONLY_OPTIONS = {"options": "-c default_transaction_read_only=on"}
SERVING_TABLES = {
    "source_documents",
    "document_versions",
    "chunks",
    "chunk_embeddings",
    "embedding_models",
}


@pytest.fixture(autouse=True)
def no_serving_credentials(monkeypatch):
    """Each test starts with neither setting, whatever the machine has."""

    monkeypatch.delenv("SERVING_DB_USER", raising=False)
    monkeypatch.delenv("SERVING_DB_PASSWORD", raising=False)


@pytest.fixture
def created_engines(monkeypatch):
    """Record what serving would connect with, without connecting."""

    calls = []

    class FakeEngine:
        def dispose(self):
            pass

    def fake_create_engine(url, **options):
        calls.append((url, options))
        return FakeEngine()

    monkeypatch.setattr(serving, "create_engine", fake_create_engine)
    monkeypatch.setattr(serving, "check_serving_connection", lambda SessionLocal, database: None)
    monkeypatch.setattr(serving, "create_session_factory", lambda engine: None)
    # The privilege check has its own tests, in test_serving_privileges.py.
    monkeypatch.setattr(serving, "verify_serving_role", lambda SessionLocal: None)

    return calls


def everything_reported(error: BaseException) -> str:
    """The message, the repr and the full traceback with any chained causes."""

    return "\n".join([str(error), repr(error), *traceback.format_exception(error)])


# --- Neither supplied: nothing changes ---------------------------------------


def test_without_serving_credentials_the_projects_own_are_used(created_engines):
    assert serving_credentials() is None

    open_read_only_engine(TEST_DATABASE)

    expected = create_database_engine(database_name=TEST_DATABASE)
    (url, options), = created_engines

    assert url == expected.url
    assert url.username == os.environ["DB_USER"]
    assert options == {"pool_pre_ping": True, "connect_args": READ_ONLY_OPTIONS}


def test_empty_values_count_as_not_supplied(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", "")
    monkeypatch.setenv("SERVING_DB_PASSWORD", "")

    assert serving_credentials() is None

    open_read_only_engine(TEST_DATABASE)

    assert created_engines[0][0].username == os.environ["DB_USER"]


# --- Both supplied ------------------------------------------------------------


def test_both_serving_credentials_are_used(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)

    open_read_only_engine(TEST_DATABASE)

    (url, options), = created_engines

    assert (url.username, url.password) == (FAKE_USER, FAKE_PASSWORD)
    assert url.host == os.environ["DB_HOST"]
    assert url.port == int(os.environ["DB_PORT"])
    assert url.database == TEST_DATABASE
    assert url.drivername == "postgresql+psycopg"


def test_the_connection_options_are_the_same_with_serving_credentials(
    monkeypatch, created_engines
):
    open_read_only_engine(TEST_DATABASE)

    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)
    open_read_only_engine(TEST_DATABASE)

    (own_url, own_options), (serving_url, serving_options) = created_engines

    assert serving_options == own_options
    assert own_options == {"pool_pre_ping": True, "connect_args": READ_ONLY_OPTIONS}
    # Only the user and password differ.
    assert serving_url.set(username=own_url.username, password=own_url.password) == own_url


def test_a_serving_host_does_not_need_the_projects_own_credentials(
    monkeypatch, created_engines
):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)
    monkeypatch.delenv("DB_USER")
    monkeypatch.delenv("DB_PASSWORD")
    monkeypatch.delenv("DB_NAME")

    open_read_only_engine(TEST_DATABASE)

    assert created_engines[0][0].username == FAKE_USER


def test_the_host_and_port_are_still_required(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)
    monkeypatch.delenv("DB_HOST")

    with pytest.raises(ServingConfigurationError, match="DB_HOST") as raised:
        open_read_only_engine(TEST_DATABASE)

    assert created_engines == []
    assert FAKE_USER not in everything_reported(raised.value)
    assert FAKE_PASSWORD not in everything_reported(raised.value)


def test_serving_credentials_really_are_the_ones_connected_with(monkeypatch, SessionLocal):
    # The project's own user, supplied through the serving settings, with the
    # ordinary settings removed: the connection can only have come from them.
    monkeypatch.setenv("SERVING_DB_USER", os.environ["DB_USER"])
    monkeypatch.setenv("SERVING_DB_PASSWORD", os.environ["DB_PASSWORD"])
    expected_user = os.environ["DB_USER"]
    monkeypatch.delenv("DB_USER")
    monkeypatch.delenv("DB_PASSWORD")
    seen = []

    def record(SessionLocal):
        # Stands in for the privilege check, which this role would fail; that
        # is covered in tests/test_serving_privileges.py.
        with SessionLocal() as session:
            seen.append(
                tuple(
                    session.execute(
                        text(
                            "SELECT session_user, current_database(), "
                            "current_setting('transaction_read_only')"
                        )
                    ).one()
                )
            )

    monkeypatch.setattr(serving, "verify_serving_role", record)

    open_read_only_engine(TEST_DATABASE).dispose()

    assert seen == [(expected_user, TEST_DATABASE, "on")]


# --- Only one supplied --------------------------------------------------------


def test_a_username_without_a_password_is_refused(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)

    with pytest.raises(ServingConfigurationError) as raised:
        open_read_only_engine(TEST_DATABASE)

    assert "SERVING_DB_PASSWORD is not" in str(raised.value)
    assert FAKE_USER not in everything_reported(raised.value)
    # No fallback to the project's own user.
    assert created_engines == []


def test_a_password_without_a_username_is_refused(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)

    with pytest.raises(ServingConfigurationError) as raised:
        open_read_only_engine(TEST_DATABASE)

    assert "SERVING_DB_USER is not" in str(raised.value)
    assert FAKE_PASSWORD not in everything_reported(raised.value)
    assert created_engines == []


@pytest.mark.parametrize(
    "user, password",
    [(FAKE_USER, ""), ("", FAKE_PASSWORD), ("   ", FAKE_PASSWORD)],
)
def test_an_empty_half_is_refused_too(monkeypatch, created_engines, user, password):
    monkeypatch.setenv("SERVING_DB_USER", user)
    monkeypatch.setenv("SERVING_DB_PASSWORD", password)

    with pytest.raises(ServingConfigurationError, match="Set both"):
        open_read_only_engine(TEST_DATABASE)

    assert created_engines == []


def test_partial_credentials_stop_the_knowledge_pipeline(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)

    with pytest.raises(ServingConfigurationError, match="SERVING_DB_PASSWORD"):
        serving.build_knowledge_pipeline()

    assert created_engines == []


def test_the_command_line_reports_partial_credentials_as_configuration(monkeypatch, capsys):
    from scripts import ask

    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)

    assert ask.main(["What is a risk register?"]) == ask.EXIT_CONFIGURATION

    printed = capsys.readouterr()
    assert "Configuration error" in printed.err
    assert FAKE_PASSWORD not in printed.err + printed.out


# --- Credentials stay out of errors and logs ----------------------------------


def test_a_refused_login_does_not_reveal_the_credentials(monkeypatch, caplog):
    # No such role exists, so the server refuses the connection for real.
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ServingConfigurationError, match="Cannot connect") as raised:
            open_read_only_engine(TEST_DATABASE)

    reported = everything_reported(raised.value)

    assert FAKE_USER not in reported
    assert FAKE_PASSWORD not in reported
    assert raised.value.__cause__ is None
    assert FAKE_USER not in caplog.text
    assert FAKE_PASSWORD not in caplog.text


def test_the_projects_own_credentials_stay_out_of_a_connection_error(monkeypatch, caplog):
    monkeypatch.setenv("DB_PORT", "9")

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ServingConfigurationError, match="Cannot connect") as raised:
            open_read_only_engine(TEST_DATABASE)

    reported = everything_reported(raised.value) + caplog.text

    assert os.environ["DB_PASSWORD"] not in reported
    assert os.environ["DB_HOST"] not in reported


def test_the_password_is_masked_wherever_the_engine_is_printed(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)

    open_read_only_engine(TEST_DATABASE)

    url = created_engines[0][0]
    assert FAKE_PASSWORD not in str(url)
    assert FAKE_PASSWORD not in repr(url)


# --- Still the knowledge database, still read-only ----------------------------


def test_the_benchmark_is_refused_with_serving_credentials_too(monkeypatch, created_engines):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)

    with pytest.raises(ServingConfigurationError, match="frozen benchmark"):
        open_read_only_engine(BENCHMARK_DATABASE)

    assert created_engines == []


def test_serving_credentials_cannot_choose_the_database(monkeypatch):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)
    monkeypatch.setenv("DB_NAME", BENCHMARK_DATABASE)
    opened = []

    def fake_open(database):
        opened.append(database)
        raise ServingConfigurationError("stop here")

    monkeypatch.setattr(serving, "open_read_only_engine", fake_open)

    with pytest.raises(ServingConfigurationError, match="stop here"):
        serving.build_knowledge_pipeline()

    assert opened == [KNOWLEDGE_DATABASE]


def test_the_connection_is_checked_with_serving_credentials_too(monkeypatch):
    monkeypatch.setenv("SERVING_DB_USER", FAKE_USER)
    monkeypatch.setenv("SERVING_DB_PASSWORD", FAKE_PASSWORD)
    checked = []

    class FakeEngine:
        def dispose(self):
            pass

    monkeypatch.setattr(serving, "create_engine", lambda url, **options: FakeEngine())
    monkeypatch.setattr(serving, "create_session_factory", lambda engine: "sessions")
    monkeypatch.setattr(
        serving,
        "check_serving_connection",
        lambda SessionLocal, database: checked.append((SessionLocal, database)),
    )
    monkeypatch.setattr(
        serving, "verify_serving_role", lambda SessionLocal: checked.append("privileges")
    )

    open_read_only_engine(TEST_DATABASE)

    # The database and read-only check first, then the role's privileges.
    assert checked == [("sessions", TEST_DATABASE), "privileges"]


# --- What serving actually asks the database for ------------------------------


def test_serving_only_selects_from_the_five_tables(SessionLocal, tmp_path):
    """The grants in docs/serving-role.md are exactly what this needs."""

    ingest_approved_and_unapproved(SessionLocal, tmp_path)

    engine = open_read_only_engine(TEST_DATABASE)
    statements = []
    event.listen(
        engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, *rest: statements.append(statement),
    )

    try:
        read_only = create_session_factory(engine)
        pipeline = build_serving_pipeline(
            read_only,
            TEST_DATABASE,
            embedding_model=FakeEmbeddingModel(),
            cross_encoder=FakeCrossEncoder(),
        )
        assert pipeline.retrieve("cats purr felines")
    finally:
        engine.dispose()

    assert statements

    tables = set()

    for statement in statements:
        assert re.match(r"\s*(SELECT|WITH)\b", statement, re.IGNORECASE), statement
        assert not re.search(
            r"\b(INSERT|UPDATE|DELETE|TRUNCATE|CREATE|ALTER|DROP|GRANT|NEXTVAL|SETVAL)\b",
            statement,
            re.IGNORECASE,
        ), statement
        tables.update(
            name.lower()
            for name in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][A-Za-z0-9_.]*)", statement)
        )

    assert tables == SERVING_TABLES
