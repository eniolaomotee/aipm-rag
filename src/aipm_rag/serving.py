"""Read-only retrieval over the PM knowledge corpus, for answering questions.

This is the serving side. It is separate from the evaluation scripts: they
measure the frozen retrievers on everything that is indexed, while this module
decides what an assistant is allowed to search.

Three safeguards, all enforced here:

- The database is `aipm_rag_knowledge`. `DB_NAME` is not used, and the
  benchmark database `aipm_rag` is refused by name.
- Every transaction is read-only at the server, so PostgreSQL itself rejects
  a write.
- Only documents marked approved can become retrieval candidates.

Host and port come from the environment (`.env`), as for the rest of the
project. The user and password are the project's own (`DB_USER`,
`DB_PASSWORD`) unless a dedicated serving role is configured with
`SERVING_DB_USER` and `SERVING_DB_PASSWORD`; see docs/serving-role.md. A
dedicated role's privileges are verified before anything is served, and
`AIPM_ENV=production` makes a dedicated role compulsory. None of these values
is written here, and none of them appears in an error raised here.
"""

import logging
import os
from dataclasses import dataclass, field

from sqlalchemy import URL, create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.db_models import EmbeddingModelDB
from aipm_rag.retrieval.chunks import candidate_filter
from aipm_rag.retrieval.pipeline import (
    FROZEN_BASELINE,
    RetrievalPipeline,
    build_retrieval_pipeline,
)

KNOWLEDGE_DATABASE = "aipm_rag_knowledge"
# Holds the frozen V2 benchmark. Serving never connects to it.
BENCHMARK_DATABASE = "aipm_rag"


# Where the corpus tables live, and the only tables serving reads.
SERVING_SCHEMA = "public"
SERVING_TABLES = (
    "source_documents",
    "document_versions",
    "chunks",
    "chunk_embeddings",
    "embedding_models",
)

logger = logging.getLogger(__name__)

SERVING_USER_SETTING = "SERVING_DB_USER"
SERVING_PASSWORD_SETTING = "SERVING_DB_PASSWORD"

# Says whether this is a production deployment. It is stated, never guessed
# from which credentials happen to be present.
ENVIRONMENT_SETTING = "AIPM_ENV"
DEVELOPMENT = "development"
PRODUCTION = "production"


class ServingConfigurationError(RuntimeError):
    """The assistant cannot be started safely as configured."""


def serving_environment() -> str:
    """`development` (the default) or `production`, from AIPM_ENV.

    Any other value is refused: a misspelt "production" must not quietly
    become development, which is the more permissive of the two.
    """

    value = os.environ.get(ENVIRONMENT_SETTING, "").strip().lower()

    if not value:
        return DEVELOPMENT

    if value not in (DEVELOPMENT, PRODUCTION):
        raise ServingConfigurationError(
            f"{ENVIRONMENT_SETTING} must be '{DEVELOPMENT}' or '{PRODUCTION}'."
        )

    return value


def serving_credentials() -> tuple[str, str] | None:
    """The dedicated serving role's user and password, or None to use the
    project's own.

    Both or neither. One without the other is refused: falling back to the
    project's credentials would quietly serve with a more powerful role than
    was intended. An empty value counts as not supplied.
    """

    user = os.environ.get(SERVING_USER_SETTING, "")
    password = os.environ.get(SERVING_PASSWORD_SETTING, "")

    if not user.strip() and not password:
        return None

    if not user.strip() or not password:
        missing = SERVING_PASSWORD_SETTING if user.strip() else SERVING_USER_SETTING
        present = SERVING_USER_SETTING if user.strip() else SERVING_PASSWORD_SETTING
        raise ServingConfigurationError(
            f"{present} is set but {missing} is not. Set both to serve with a "
            "dedicated role. In development only, setting neither uses the "
            "project's database user."
        )

    return user, password


def _serving_url(database: str) -> URL:
    """Where serving connects. Raises ServingConfigurationError, naming
    settings and never their values."""

    credentials = serving_credentials()

    if credentials is None:
        # Unchanged: exactly the URL the rest of the project would use.
        try:
            configured = create_database_engine(database_name=database)
        except RuntimeError as error:
            raise ServingConfigurationError(str(error)) from error

        configured.dispose()
        return configured.url

    # With a dedicated role, the project's own user and password are not
    # needed, so a serving host does not have to hold them.
    missing = [name for name in ("DB_HOST", "DB_PORT") if not os.getenv(name)]

    if missing:
        raise ServingConfigurationError(
            f"Missing database settings: {', '.join(missing)}"
        )

    try:
        port = int(os.environ["DB_PORT"])
    except ValueError:
        raise ServingConfigurationError("DB_PORT must be a number.") from None

    user, password = credentials

    return URL.create(
        drivername="postgresql+psycopg",
        username=user,
        password=password,
        host=os.environ["DB_HOST"],
        port=port,
        database=database,
    )


def open_read_only_engine(database: str = KNOWLEDGE_DATABASE) -> Engine:
    """Connect to `database` so that no statement on the connection can write.

    Refuses the benchmark database before connecting, and refuses the
    connection if the server reports another database or a writable
    transaction.
    """

    if database == BENCHMARK_DATABASE:
        raise ServingConfigurationError(
            f"Refusing to serve from '{database}': it holds the frozen benchmark."
        )

    # All decided before connecting, so a half-configured deployment stops
    # here and never falls back to the project's own user.
    environment = serving_environment()
    dedicated_role = serving_credentials() is not None

    if environment == PRODUCTION and not dedicated_role:
        raise ServingConfigurationError(
            f"{ENVIRONMENT_SETTING} is '{PRODUCTION}', which requires a dedicated "
            f"serving role: set {SERVING_USER_SETTING} and "
            f"{SERVING_PASSWORD_SETTING}. See docs/serving-role.md."
        )

    engine = create_engine(
        _serving_url(database),
        pool_pre_ping=True,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )

    try:
        SessionLocal = create_session_factory(engine)
        check_serving_connection(SessionLocal, database)

        if dedicated_role:
            # Naming a role in SERVING_DB_USER does not make it a safe one.
            verify_serving_role(SessionLocal)
        else:
            logger.warning(
                "Development mode: serving with the project's own database "
                "user. Its privileges have not been verified. Production "
                "requires a dedicated role; see docs/serving-role.md."
            )
    except Exception:
        engine.dispose()
        raise

    return engine


def check_serving_connection(SessionLocal: sessionmaker, database: str) -> None:
    """Fail unless sessions reach `database` and can only read."""

    if database == BENCHMARK_DATABASE:
        raise ServingConfigurationError(
            f"Refusing to serve from '{database}': it holds the frozen benchmark."
        )

    try:
        with SessionLocal() as session:
            connected_to, read_only = session.execute(
                text(
                    "SELECT current_database(), "
                    "current_setting('transaction_read_only')"
                )
            ).one()
    except SQLAlchemyError as error:
        # The driver's message can name the host and the user, so it is
        # neither quoted nor chained: only its type is reported.
        raise ServingConfigurationError(
            f"Cannot connect to database '{database}' ({type(error).__name__})."
        ) from None

    if connected_to != database:
        raise ServingConfigurationError(
            f"Connected to '{connected_to}', not '{database}'."
        )

    if read_only != "on":
        raise ServingConfigurationError(
            f"The connection to '{database}' is not read-only."
        )


# --- The role's privileges ---------------------------------------------------
#
# Everything below asks PostgreSQL what the connected role can effectively do:
# has_*_privilege() counts grants to the role, grants to PUBLIC, grants
# inherited through membership, ownership and superuser status alike. Nothing
# depends on what the role is called.

TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
SEQUENCE_PRIVILEGES = ("USAGE", "SELECT", "UPDATE")

_ROLE_ATTRIBUTES = text("""
    SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
    FROM pg_roles
    WHERE rolname = current_user;
""")

# Every other role this one belongs to, directly or not, whether or not it
# inherits: a NOINHERIT member can still SET ROLE.
_MEMBERSHIPS = text("""
    SELECT count(*)
    FROM pg_roles
    WHERE rolname <> current_user
        AND pg_has_role(current_user, oid, 'MEMBER');
""")

_DATABASE = text("""
    SELECT
        (SELECT r.rolname = current_user
         FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
         WHERE d.datname = current_database()),
        has_database_privilege(current_database(), 'CONNECT'),
        has_database_privilege(current_database(), 'CREATE'),
        has_database_privilege(current_database(), 'TEMPORARY'),
        (SELECT has_database_privilege(d.oid, 'CONNECT')
         FROM pg_database d WHERE d.datname = :benchmark);
""")

_SCHEMA = text("""
    SELECT
        r.rolname = current_user,
        has_schema_privilege(n.oid, 'USAGE'),
        has_schema_privilege(n.oid, 'CREATE')
    FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner
    WHERE n.nspname = :schema;
""")

# has_any_column_privilege also sees a grant on a single column.
_RELATIONS = text("""
    SELECT
        c.relname,
        r.rolname = current_user,
        has_table_privilege(c.oid, 'SELECT'),
        has_any_column_privilege(c.oid, 'SELECT'),
        has_any_column_privilege(c.oid, 'INSERT'),
        has_any_column_privilege(c.oid, 'UPDATE'),
        has_table_privilege(c.oid, 'DELETE'),
        has_table_privilege(c.oid, 'TRUNCATE'),
        has_any_column_privilege(c.oid, 'REFERENCES'),
        has_table_privilege(c.oid, 'TRIGGER')
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_roles r ON r.oid = c.relowner
    WHERE n.nspname = :schema AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
    ORDER BY c.relname;
""")

_SEQUENCES = text("""
    SELECT
        c.relname,
        r.rolname = current_user,
        has_sequence_privilege(c.oid, 'USAGE'),
        has_sequence_privilege(c.oid, 'SELECT'),
        has_sequence_privilege(c.oid, 'UPDATE')
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_roles r ON r.oid = c.relowner
    WHERE n.nspname = :schema AND c.relkind = 'S'
    ORDER BY c.relname;
""")


@dataclass(frozen=True)
class RelationAccess:
    """What the connected role can do with one table, view or sequence."""

    owned: bool = False
    # Privilege names, from TABLE_PRIVILEGES or SEQUENCE_PRIVILEGES.
    privileges: frozenset[str] = frozenset()
    # Can read at least one column, though perhaps not the whole table.
    reads_some_column: bool = False


@dataclass(frozen=True)
class RoleAccess:
    """What PostgreSQL says the connected role is and can do. No names of
    roles, hosts or users are kept."""

    superuser: bool = False
    create_database: bool = False
    create_role: bool = False
    replication: bool = False
    bypass_row_security: bool = False
    # How many other roles it is a member of, directly or indirectly.
    memberships: int = 0

    owns_database: bool = False
    database_connect: bool = False
    database_create: bool = False
    database_temporary: bool = False
    # None when the benchmark database does not exist on this server.
    benchmark_connect: bool | None = None

    schema_exists: bool = True
    owns_schema: bool = False
    schema_usage: bool = False
    schema_create: bool = False

    # Every table and view in the schema, and every sequence, by name.
    relations: dict[str, RelationAccess] = field(default_factory=dict)
    sequences: dict[str, RelationAccess] = field(default_factory=dict)


def read_role_access(SessionLocal: sessionmaker) -> RoleAccess:
    """Ask the server about the role behind `SessionLocal`. Only reads."""

    with SessionLocal() as session:
        attributes = session.execute(_ROLE_ATTRIBUTES).one()
        memberships = session.execute(_MEMBERSHIPS).scalar_one()
        database = session.execute(_DATABASE, {"benchmark": BENCHMARK_DATABASE}).one()
        schema = session.execute(_SCHEMA, {"schema": SERVING_SCHEMA}).one_or_none()
        relations = session.execute(_RELATIONS, {"schema": SERVING_SCHEMA}).all()
        sequences = session.execute(_SEQUENCES, {"schema": SERVING_SCHEMA}).all()

    def access(row, names, reads_some_column=False) -> RelationAccess:
        return RelationAccess(
            owned=bool(row[1]),
            privileges=frozenset(name for name, held in zip(names, row[2:]) if held),
            reads_some_column=reads_some_column,
        )

    return RoleAccess(
        superuser=attributes[0],
        create_database=attributes[1],
        create_role=attributes[2],
        replication=attributes[3],
        bypass_row_security=attributes[4],
        memberships=memberships,
        owns_database=bool(database[0]),
        database_connect=database[1],
        database_create=database[2],
        database_temporary=database[3],
        benchmark_connect=database[4],
        schema_exists=schema is not None,
        owns_schema=bool(schema[0]) if schema else False,
        schema_usage=bool(schema[1]) if schema else False,
        schema_create=bool(schema[2]) if schema else False,
        relations={
            row[0]: access(
                # Column 3 is the any-column SELECT check; it is not a privilege name.
                (row[0], row[1], row[2], *row[4:]),
                TABLE_PRIVILEGES,
                reads_some_column=bool(row[3]),
            )
            for row in relations
        },
        sequences={row[0]: access(row, SEQUENCE_PRIVILEGES) for row in sequences},
    )


def serving_role_problems(access: RoleAccess) -> list[str]:
    """Why this role must not be used for serving. Empty when it may be."""

    problems = []

    for held, description in (
        (access.superuser, "it is a superuser"),
        (access.create_database, "it can create databases (CREATEDB)"),
        (access.create_role, "it can create roles (CREATEROLE)"),
        (access.replication, "it can replicate (REPLICATION)"),
        (access.bypass_row_security, "it can bypass row-level security (BYPASSRLS)"),
        (
            access.memberships,
            f"it is a member of {access.memberships} other role(s), "
            "whose privileges it can use",
        ),
        (access.owns_database, "it owns the database"),
        (access.database_create, "it can create schemas in the database"),
        (not access.schema_exists, f"the schema '{SERVING_SCHEMA}' does not exist"),
        (access.owns_schema, f"it owns the schema '{SERVING_SCHEMA}'"),
        (access.schema_create, f"it can create objects in the schema '{SERVING_SCHEMA}'"),
    ):
        if held:
            problems.append(description)

    if not access.database_connect:
        problems.append("it lacks CONNECT on the database")

    if access.schema_exists and not access.schema_usage:
        problems.append(f"it lacks USAGE on the schema '{SERVING_SCHEMA}'")

    for table in SERVING_TABLES:
        relation = access.relations.get(table)

        if relation is None:
            problems.append(f"the table '{table}' does not exist")
        elif "SELECT" not in relation.privileges:
            problems.append(f"it lacks SELECT on '{table}'")

    for name, relation in access.relations.items():
        if relation.owned:
            problems.append(f"it owns '{name}'")

        unneeded = [
            privilege
            for privilege in TABLE_PRIVILEGES
            if privilege != "SELECT" and privilege in relation.privileges
        ]

        if unneeded:
            problems.append(f"it has {', '.join(unneeded)} on '{name}'")

        if name not in SERVING_TABLES and (
            "SELECT" in relation.privileges or relation.reads_some_column
        ):
            problems.append(f"it can read '{name}', which serving does not use")

    for name, sequence in access.sequences.items():
        if sequence.owned:
            problems.append(f"it owns the sequence '{name}'")

        if sequence.privileges:
            held = [p for p in SEQUENCE_PRIVILEGES if p in sequence.privileges]
            problems.append(f"it has {', '.join(held)} on the sequence '{name}'")

    return problems


def serving_role_advisories(access: RoleAccess) -> list[str]:
    """Access that a fresh PostgreSQL role has through PUBLIC. Reported, not
    refused: removing it changes what every role on the server can do, which
    is an administrator's decision. See docs/serving-role.md, step 3."""

    advisories = []

    if access.database_temporary:
        advisories.append("it can create temporary tables in the database")

    if access.benchmark_connect:
        advisories.append(
            f"it holds CONNECT on the benchmark database '{BENCHMARK_DATABASE}'"
        )

    return advisories


def verify_serving_role(SessionLocal: sessionmaker) -> None:
    """Refuse to serve unless the connected role can read the five serving
    tables and do nothing else to the database.

    The message says what is wrong. It never names the role, the host or
    anything else about the connection.
    """

    try:
        access = read_role_access(SessionLocal)
    except SQLAlchemyError as error:
        # Unable to check is not the same as checked: fail closed.
        raise ServingConfigurationError(
            "The serving role's privileges could not be checked "
            f"({type(error).__name__}). Refusing to serve."
        ) from None

    problems = serving_role_problems(access)

    if problems:
        raise ServingConfigurationError(
            "The serving database role is not restricted to reading the "
            "serving tables: " + "; ".join(problems) + ". Refusing to serve. "
            "See docs/serving-role.md."
        )

    for advisory in serving_role_advisories(access):
        logger.warning("Serving role: %s. See docs/serving-role.md, step 3.", advisory)


_SEARCHABLE_WITHOUT_EMBEDDING = text(f"""
    SELECT count(*)
    FROM chunks c
    JOIN document_versions dv ON dv.version_id = c.version_id
    WHERE {candidate_filter(approved_only=True)}
        AND NOT EXISTS (
            SELECT 1
            FROM chunk_embeddings ce
            WHERE ce.chunk_id = c.id AND ce.model_id = :model_id
        );
""")


def _check_corpus_is_embedded(SessionLocal: sessionmaker) -> None:
    """The pipeline would otherwise try to register the model, which is a write."""

    try:
        with SessionLocal() as session:
            model_id = session.scalar(
                select(EmbeddingModelDB.id).where(
                    EmbeddingModelDB.model_name == FROZEN_BASELINE.embedding_model_name,
                    EmbeddingModelDB.model_revision
                    == FROZEN_BASELINE.embedding_model_revision,
                )
            )

            missing = (
                None
                if model_id is None
                else session.scalar(_SEARCHABLE_WITHOUT_EMBEDDING, {"model_id": model_id})
            )
    except SQLAlchemyError as error:
        raise ServingConfigurationError(
            "The database could not be read. Has it been migrated?"
        ) from error

    if model_id is None:
        raise ServingConfigurationError(
            "The database has no embeddings for "
            f"'{FROZEN_BASELINE.embedding_model_name}'. Ingest the corpus first."
        )

    if missing:
        raise ServingConfigurationError(
            f"{missing} searchable chunk(s) have no embedding. "
            "Ingest the corpus again before serving."
        )


def build_serving_pipeline(
    SessionLocal: sessionmaker,
    database: str,
    *,
    embedding_model=None,
    cross_encoder=None,
) -> RetrievalPipeline:
    """The frozen retrieval pipeline, restricted to approved documents.

    `SessionLocal` must already be read-only and bound to `database`; this is
    checked, not assumed.
    """

    check_serving_connection(SessionLocal, database)
    _check_corpus_is_embedded(SessionLocal)

    return build_retrieval_pipeline(
        SessionLocal,
        embedding_model=embedding_model,
        cross_encoder=cross_encoder,
        approved_only=True,
    )


def build_knowledge_pipeline(
    *, embedding_model=None, cross_encoder=None
) -> RetrievalPipeline:
    """Retrieval over the approved documents of `aipm_rag_knowledge`, read-only.

    There is deliberately no database argument. Pass already-loaded models to
    reuse them; otherwise the configured models are loaded.
    """

    engine = open_read_only_engine(KNOWLEDGE_DATABASE)

    try:
        return build_serving_pipeline(
            create_session_factory(engine),
            KNOWLEDGE_DATABASE,
            embedding_model=embedding_model,
            cross_encoder=cross_encoder,
        )
    except Exception:
        engine.dispose()
        raise


_SEARCHABLE_CORPUS = text(f"""
    SELECT count(DISTINCT dv.document_id), count(*)
    FROM chunks c
    JOIN document_versions dv ON dv.version_id = c.version_id
    WHERE {candidate_filter(approved_only=True)};
""")


def searchable_corpus(SessionLocal: sessionmaker) -> tuple[int, int]:
    """How many documents and chunks serving can search right now: the latest
    version of every approved document. One read, for a readiness check.

    Raises SQLAlchemyError when the database cannot be read.
    """

    with SessionLocal() as session:
        documents, chunks = session.execute(_SEARCHABLE_CORPUS).one()

    return documents, chunks
