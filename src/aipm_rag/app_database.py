"""The application database: where users, conversations, messages and
feedback are stored.

It is a different database from the knowledge corpus, reached with different
credentials, and the two never share a connection:

- The database is `aipm_rag_app`, or the one named by `APP_DB_NAME`. The
  knowledge database, the benchmark database, their test database and
  whatever `DB_NAME` names are refused by name, so a wrong setting cannot
  point the writable side of the API at the corpus.
- The API connects as the role in `APP_DB_USER` and `APP_DB_PASSWORD`. Its
  privileges are verified before anything is stored: it may read and write
  rows of the four application tables, and nothing else. In particular it
  must hold no privilege on any table of the knowledge database.
- In development, with neither setting, the project's own user is used and a
  warning is logged. `AIPM_ENV=production` makes the dedicated role
  compulsory.

Nothing in `aipm_rag.serving` changes: retrieval still reads the knowledge
database through its own read-only engine. See docs/app-database.md.

No host, user or password is written here, and none appears in an error
raised here.
"""

import logging
import os

from sqlalchemy import URL, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import APP_SCHEMA_REVISION, APP_TABLES
from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.serving import (
    BENCHMARK_DATABASE,
    ENVIRONMENT_SETTING,
    KNOWLEDGE_DATABASE,
    PRODUCTION,
    RoleAccess,
    read_role_access,
    serving_environment,
)

logger = logging.getLogger(__name__)

APP_DATABASE_SETTING = "APP_DB_NAME"
APP_USER_SETTING = "APP_DB_USER"
APP_PASSWORD_SETTING = "APP_DB_PASSWORD"

DEFAULT_APP_DATABASE = "aipm_rag_app"
# The tests' knowledge-shaped database. Its tables are dropped and rebuilt
# by the test suite, so nothing may be stored there either.
KNOWLEDGE_TEST_DATABASE = "aipm_rag_test"

# The one table besides the application's own that the role may read: the
# server checks that the database has been migrated.
VERSION_TABLE = "alembic_version"

ROW_PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})

STORAGE_UNREACHABLE = "the application database cannot be reached"
STORAGE_NOT_MIGRATED = "the application database has not been migrated"


class AppDatabaseConfigurationError(RuntimeError):
    """The application database cannot be used safely as configured."""


def app_database_name() -> str:
    """The application database's name. Refuses the databases that hold, or
    are shaped like, the knowledge corpus."""

    name = os.environ.get(APP_DATABASE_SETTING, "").strip() or DEFAULT_APP_DATABASE
    _refuse_corpus_database(name)

    return name


def _refuse_corpus_database(name: str) -> None:
    refused = {KNOWLEDGE_DATABASE, BENCHMARK_DATABASE, KNOWLEDGE_TEST_DATABASE}
    configured = os.environ.get("DB_NAME", "").strip()

    if configured:
        refused.add(configured)

    if name in refused:
        raise AppDatabaseConfigurationError(
            f"Refusing to use '{name}' as the application database: it is, or "
            "may be, a database of documents. The application database must "
            f"be a separate one; set {APP_DATABASE_SETTING}."
        )


def app_credentials() -> tuple[str, str] | None:
    """The application role's user and password, or None to use the
    project's own. Both or neither; an empty value counts as not supplied."""

    user = os.environ.get(APP_USER_SETTING, "")
    password = os.environ.get(APP_PASSWORD_SETTING, "")

    if not user.strip() and not password:
        return None

    if not user.strip() or not password:
        missing = APP_PASSWORD_SETTING if user.strip() else APP_USER_SETTING
        present = APP_USER_SETTING if user.strip() else APP_PASSWORD_SETTING
        raise AppDatabaseConfigurationError(
            f"{present} is set but {missing} is not. Set both to use a "
            "dedicated application role. In development only, setting "
            "neither uses the project's database user."
        )

    return user, password


def _url(database: str, credentials: tuple[str, str] | None) -> URL:
    if credentials is None:
        try:
            configured = create_database_engine(database_name=database)
        except RuntimeError as error:
            # Names the missing settings, never their values.
            raise AppDatabaseConfigurationError(str(error)) from error

        configured.dispose()
        return configured.url

    missing = [name for name in ("DB_HOST", "DB_PORT") if not os.getenv(name)]

    if missing:
        raise AppDatabaseConfigurationError(f"Missing database settings: {', '.join(missing)}")

    try:
        port = int(os.environ["DB_PORT"])
    except ValueError:
        raise AppDatabaseConfigurationError("DB_PORT must be a number.") from None

    user, password = credentials

    return URL.create(
        drivername="postgresql+psycopg",
        username=user,
        password=password,
        host=os.environ["DB_HOST"],
        port=port,
        database=database,
    )


def open_app_engine(database: str | None = None) -> Engine:
    """Connect to the application database. Raises
    AppDatabaseConfigurationError if it cannot be used safely.

    With a dedicated role, its privileges are verified here, in this
    database and in the knowledge database, before the engine is returned.
    """

    if database is None:
        database = app_database_name()
    else:
        _refuse_corpus_database(database)

    environment = serving_environment_or_error()
    credentials = app_credentials()

    if environment == PRODUCTION and credentials is None:
        raise AppDatabaseConfigurationError(
            f"{ENVIRONMENT_SETTING} is '{PRODUCTION}', which requires a dedicated "
            f"application role: set {APP_USER_SETTING} and {APP_PASSWORD_SETTING}. "
            "See docs/app-database.md."
        )

    engine = create_engine(_url(database, credentials), pool_pre_ping=True)

    try:
        SessionLocal = create_session_factory(engine)
        _check_connection(SessionLocal, database)

        if credentials is not None:
            verify_app_role(SessionLocal, _knowledge_access(credentials))
        else:
            logger.warning(
                "Development mode: storing with the project's own database "
                "user. Its privileges are not verified; set %s and %s to use "
                "a dedicated role.",
                APP_USER_SETTING,
                APP_PASSWORD_SETTING,
            )
    except BaseException:
        engine.dispose()
        raise

    return engine


def serving_environment_or_error() -> str:
    try:
        return serving_environment()
    except RuntimeError as error:
        raise AppDatabaseConfigurationError(str(error)) from None


def _check_connection(SessionLocal: sessionmaker, database: str) -> None:
    try:
        with SessionLocal() as session:
            connected_to = session.execute(text("SELECT current_database()")).scalar_one()
    except SQLAlchemyError as error:
        # The driver's message can name the host and the user.
        raise AppDatabaseConfigurationError(
            f"Cannot connect to the application database '{database}' "
            f"({type(error).__name__}). See docs/app-database.md."
        ) from None

    if connected_to != database:
        raise AppDatabaseConfigurationError(f"Connected to '{connected_to}', not '{database}'.")


def _knowledge_access(credentials: tuple[str, str]) -> RoleAccess | None:
    """What the application role could do in the knowledge database, or None
    when it cannot even connect to it, which is the best answer."""

    engine = create_engine(
        _url(KNOWLEDGE_DATABASE, credentials),
        connect_args={"options": "-c default_transaction_read_only=on"},
    )

    try:
        return read_role_access(create_session_factory(engine))
    except SQLAlchemyError:
        return None
    finally:
        engine.dispose()


def verify_app_role(SessionLocal: sessionmaker, knowledge_access: RoleAccess | None) -> None:
    """Refuse a dedicated role that can do more, or less, than store rows."""

    try:
        access = read_role_access(SessionLocal)
    except SQLAlchemyError as error:
        raise AppDatabaseConfigurationError(
            f"The application role's privileges could not be read ({type(error).__name__})."
        ) from None

    problems = app_role_problems(access, knowledge_access)

    if problems:
        raise AppDatabaseConfigurationError(
            "The application role is not safe to use: "
            + "; ".join(problems)
            + ". See docs/app-database.md."
        )


def app_role_problems(access: RoleAccess, knowledge_access: RoleAccess | None) -> list[str]:
    """Why this role must not be used by the API. Empty when it may be.

    `access` describes the role in the application database, and
    `knowledge_access` in the knowledge database (None: it cannot connect).
    """

    problems = []

    for held, what in (
        (access.superuser, "it is a superuser"),
        (access.create_database, "it can create databases"),
        (access.create_role, "it can create roles"),
        (access.replication, "it can replicate"),
        (access.bypass_row_security, "it bypasses row security"),
        (access.memberships > 0, "it is a member of another role"),
        (access.owns_database, "it owns the application database"),
        (access.database_create, "it can create schemas in the application database"),
        (access.owns_schema, "it owns the schema"),
        (access.schema_create, "it can create tables"),
    ):
        if held:
            problems.append(what)

    if not access.schema_exists or not access.schema_usage:
        problems.append("it cannot use the schema")

    for table in APP_TABLES:
        relation = access.relations.get(table)

        if relation is None:
            problems.append(f"the table '{table}' does not exist; run the migrations")
            continue

        if relation.owned:
            problems.append(f"it owns the table '{table}'")

        missing = sorted(ROW_PRIVILEGES - relation.privileges)
        extra = sorted(relation.privileges - ROW_PRIVILEGES)

        if missing:
            problems.append(f"it lacks {', '.join(missing)} on '{table}'")

        if extra:
            problems.append(f"it has {', '.join(extra)} on '{table}'")

    for name, relation in sorted(access.relations.items()):
        if name in APP_TABLES:
            continue

        allowed = frozenset({"SELECT"}) if name == VERSION_TABLE else frozenset()
        extra = sorted(relation.privileges - allowed)

        if relation.owned:
            problems.append(f"it owns '{name}'")

        if extra:
            problems.append(f"it has {', '.join(extra)} on '{name}'")

    version = access.relations.get(VERSION_TABLE)

    if version is not None and "SELECT" not in version.privileges:
        problems.append(f"it cannot read '{VERSION_TABLE}'")

    for name, sequence in sorted(access.sequences.items()):
        if sequence.owned or sequence.privileges:
            problems.append(f"it can use the sequence '{name}'")

    if knowledge_access is not None:
        problems.extend(_knowledge_problems(knowledge_access))

    return problems


def _knowledge_problems(access: RoleAccess) -> list[str]:
    """Anything at all the role can do to the corpus is a problem."""

    problems = []

    if access.owns_database or access.database_create:
        problems.append("it can change the knowledge database")

    if access.owns_schema or access.schema_create:
        problems.append("it can create tables in the knowledge database")

    for name, relation in sorted(access.relations.items()):
        if relation.owned or relation.privileges or relation.reads_some_column:
            problems.append(f"it has privileges on '{name}' in the knowledge database")

    for name, sequence in sorted(access.sequences.items()):
        if sequence.owned or sequence.privileges:
            problems.append(f"it can use the sequence '{name}' in the knowledge database")

    return problems


def storage_problem(SessionLocal: sessionmaker) -> str | None:
    """Why nothing can be stored right now, or None. For `GET /ready`.

    One of two fixed reasons; the driver's message goes nowhere.
    """

    try:
        with SessionLocal() as session:
            exists = session.execute(
                text("SELECT to_regclass(:name) IS NOT NULL"), {"name": VERSION_TABLE}
            ).scalar_one()

            if not exists:
                return STORAGE_NOT_MIGRATED

            revisions = session.execute(text(f"SELECT version_num FROM {VERSION_TABLE}")).scalars().all()
    except SQLAlchemyError as error:
        logger.warning("storage check failed (%s)", type(error).__name__)
        return STORAGE_UNREACHABLE

    if revisions != [APP_SCHEMA_REVISION]:
        return STORAGE_NOT_MIGRATED

    return None
