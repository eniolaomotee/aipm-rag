"""Opt-in check of the dedicated serving role. Skipped unless asked for.

    AIPM_SERVING_ROLE_TEST=1 uv run pytest tests/test_serving_role.py -v

It needs the role from docs/serving-role.md to exist already, with
SERVING_DB_USER and SERVING_DB_PASSWORD set to it. Nothing here creates a
role or changes a grant.

Two privileges are accepted when, and only when, they reach the role through
PUBLIC, which every role on the server shares: TEMPORARY on the knowledge
database and CONNECT on the benchmark database. Taking them away would change
what every other role on a shared server can do. The same privilege granted
to the role itself, or reached through membership of another role, still
fails. See docs/serving-role.md, step 3.

Every check only reads. Whether the role could write is asked of PostgreSQL's
own privilege functions; no write is attempted, so a role that turned out to
be too powerful could not damage the corpus through this test.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from aipm_rag.database import create_session_factory
from aipm_rag.serving import (
    BENCHMARK_DATABASE,
    KNOWLEDGE_DATABASE,
    open_read_only_engine,
    read_role_access,
    serving_credentials,
    serving_role_advisories,
    serving_role_problems,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("AIPM_SERVING_ROLE_TEST") != "1",
    reason="dedicated-role test; set AIPM_SERVING_ROLE_TEST=1 to run it",
)

SERVING_TABLES = [
    "source_documents",
    "document_versions",
    "chunks",
    "chunk_embeddings",
    "embedding_models",
]
WRITE_PRIVILEGES = ["INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]


@pytest.fixture(scope="module")
def engine():
    if serving_credentials() is None:
        pytest.fail("Set SERVING_DB_USER and SERVING_DB_PASSWORD to the serving role.")

    engine = open_read_only_engine(KNOWLEDGE_DATABASE)

    try:
        yield engine
    finally:
        engine.dispose()


def scalar(engine, sql: str, **parameters):
    with engine.connect() as connection:
        return connection.execute(text(sql), parameters).scalar_one()


def test_the_connection_is_the_serving_role_on_the_knowledge_database(engine):
    with engine.connect() as connection:
        user, database = connection.execute(
            text("SELECT session_user, current_database()")
        ).one()

    assert user == os.environ["SERVING_DB_USER"]
    assert database == KNOWLEDGE_DATABASE


def test_the_startup_check_accepts_the_role(engine):
    # open_read_only_engine has already run it; this shows the detail.
    access = read_role_access(create_session_factory(engine))

    assert serving_role_problems(access) == []


def grant_sources(engine, database: str, privilege: str) -> tuple[bool, bool]:
    """Who holds `privilege` on `database` in its access list: (PUBLIC, the
    role itself). A database with no list yet has PostgreSQL's defaults."""

    with engine.connect() as connection:
        from_public, direct = connection.execute(
            text(
                """
                SELECT
                    coalesce(bool_or(a.grantee = 0), false),
                    coalesce(bool_or(a.grantee = me.oid), false)
                FROM pg_database d
                CROSS JOIN (SELECT oid FROM pg_roles WHERE rolname = current_user) me
                CROSS JOIN LATERAL
                    aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a
                WHERE d.datname = :database AND a.privilege_type = :privilege
                """
            ),
            {"database": database, "privilege": privilege},
        ).one()

    return from_public, direct


def memberships(engine) -> int:
    """Other roles this one belongs to, directly or not."""

    return scalar(
        engine,
        "SELECT count(*) FROM pg_roles "
        "WHERE rolname <> current_user AND pg_has_role(current_user, oid, 'MEMBER')",
    )


ACCEPTED_FROM_PUBLIC = {
    "it can create temporary tables in the database",
    f"it holds CONNECT on the benchmark database '{BENCHMARK_DATABASE}'",
}


def test_only_the_accepted_public_privileges_remain(engine):
    # Startup warns about these and nothing else. Anything further would be
    # a new kind of leftover access and must be looked at.
    access = read_role_access(create_session_factory(engine))
    advisories = set(serving_role_advisories(access))

    assert advisories <= ACCEPTED_FROM_PUBLIC

    # Each one that is present comes from PUBLIC, not from the role.
    assert memberships(engine) == 0

    if access.database_temporary:
        assert grant_sources(engine, KNOWLEDGE_DATABASE, "TEMPORARY") == (True, False)

    if access.benchmark_connect:
        assert grant_sources(engine, BENCHMARK_DATABASE, "CONNECT") == (True, False)


@pytest.mark.parametrize("table", SERVING_TABLES)
def test_the_role_can_read_each_serving_table(engine, table):
    assert scalar(engine, f"SELECT count(*) FROM (SELECT 1 FROM {table} LIMIT 1) t") in (0, 1)


@pytest.mark.parametrize("table", SERVING_TABLES + ["alembic_version"])
@pytest.mark.parametrize("privilege", WRITE_PRIVILEGES)
def test_the_role_cannot_change_any_table(engine, table, privilege):
    assert not scalar(
        engine,
        "SELECT has_table_privilege(current_user, :table, :privilege)",
        table=f"public.{table}",
        privilege=privilege,
    )


def test_the_role_reads_only_the_five_tables(engine):
    readable = scalar(
        engine,
        """
        SELECT coalesce(string_agg(c.relname, ',' ORDER BY c.relname), '')
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
            AND c.relkind IN ('r', 'p', 'v', 'm')
            AND has_table_privilege(current_user, c.oid, 'SELECT')
        """,
    )

    assert readable.split(",") == sorted(SERVING_TABLES)


def test_the_role_has_no_sequence_privileges(engine):
    usable = scalar(
        engine,
        """
        SELECT count(*)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
            AND c.relkind = 'S'
            AND (
                has_sequence_privilege(current_user, c.oid, 'USAGE')
                OR has_sequence_privilege(current_user, c.oid, 'SELECT')
                OR has_sequence_privilege(current_user, c.oid, 'UPDATE')
            )
        """,
    )

    assert usable == 0


def test_the_role_cannot_create_anything(engine):
    with engine.connect() as connection:
        in_schema, in_database, temporary = connection.execute(
            text(
                "SELECT has_schema_privilege(current_user, 'public', 'CREATE'), "
                "has_database_privilege(current_user, current_database(), 'CREATE'), "
                "has_database_privilege(current_user, current_database(), 'TEMPORARY')"
            )
        ).one()

    assert not in_schema
    assert not in_database

    # Temporary tables are the documented exception: allowed only as the
    # share of PUBLIC that every role has, never as a grant to this role.
    from_public, direct = grant_sources(engine, KNOWLEDGE_DATABASE, "TEMPORARY")

    assert not direct
    assert memberships(engine) == 0
    assert temporary == from_public


def test_the_role_has_no_special_attributes_and_owns_nothing(engine):
    with engine.connect() as connection:
        attributes = connection.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            )
        ).one()
        owned = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
                "        WHERE r.rolname = current_user) "
                "     + (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba "
                "        WHERE r.rolname = current_user) "
                "     + (SELECT count(*) FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner "
                "        WHERE r.rolname = current_user)"
            )
        ).scalar_one()
        memberships = connection.execute(
            text(
                "SELECT count(*) FROM pg_auth_members am "
                "JOIN pg_roles r ON r.oid = am.member WHERE r.rolname = current_user"
            )
        ).scalar_one()

    assert not any(attributes)
    assert owned == 0
    assert memberships == 0


def test_the_role_is_read_only_by_default(engine):
    settings = scalar(
        engine,
        "SELECT coalesce(array_to_string(rolconfig, ','), '') "
        "FROM pg_roles WHERE rolname = current_user",
    )

    assert "default_transaction_read_only=on" in settings


def test_the_role_has_no_privileges_on_future_tables(engine):
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM pg_default_acl "
            "WHERE array_to_string(defaclacl, ',') LIKE '%' || current_user || '=%'",
        )
        == 0
    )


def test_the_role_reaches_the_benchmark_database_only_as_public_does(engine):
    can_connect = scalar(
        engine,
        "SELECT has_database_privilege(current_user, :database, 'CONNECT')",
        database=BENCHMARK_DATABASE,
    )
    from_public, direct = grant_sources(engine, BENCHMARK_DATABASE, "CONNECT")

    # Never granted to the role, and not reachable through another role.
    assert not direct
    assert memberships(engine) == 0
    # So any CONNECT it has is exactly PUBLIC's.
    assert can_connect == from_public


def test_the_role_can_use_nothing_in_the_benchmark_database(engine):
    """Being able to connect is not being able to read. Only PostgreSQL's
    privilege functions are queried, on a read-only connection."""

    benchmark = create_engine(
        engine.url.set(database=BENCHMARK_DATABASE),
        connect_args={"options": "-c default_transaction_read_only=on"},
    )

    try:
        try:
            connection = benchmark.connect()
        except OperationalError:
            # Turned away by the server: PUBLIC's CONNECT was revoked, or
            # pg_hba.conf rejects the role. Nothing more to check.
            return

        with connection:
            usable = connection.execute(
                text(
                    """
                    SELECT coalesce(string_agg(c.relname, ',' ORDER BY c.relname), '')
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public'
                        AND (
                            (c.relkind IN ('r', 'p', 'v', 'm', 'f') AND (
                                has_any_column_privilege(c.oid, 'SELECT')
                                OR has_any_column_privilege(c.oid, 'INSERT')
                                OR has_any_column_privilege(c.oid, 'UPDATE')
                                OR has_any_column_privilege(c.oid, 'REFERENCES')
                                OR has_table_privilege(c.oid, 'DELETE')
                                OR has_table_privilege(c.oid, 'TRUNCATE')
                                OR has_table_privilege(c.oid, 'TRIGGER')
                            ))
                            OR (c.relkind = 'S' AND (
                                has_sequence_privilege(c.oid, 'USAGE')
                                OR has_sequence_privilege(c.oid, 'SELECT')
                                OR has_sequence_privilege(c.oid, 'UPDATE')
                            ))
                        )
                    """
                )
            ).scalar_one()
            can_create = connection.execute(
                text(
                    "SELECT has_schema_privilege('public', 'CREATE') "
                    "OR has_database_privilege(current_database(), 'CREATE')"
                )
            ).scalar_one()
            owned = connection.execute(
                text(
                    "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
                    "WHERE r.rolname = current_user"
                )
            ).scalar_one()

        assert usable == ""
        assert not can_create
        assert owned == 0
    finally:
        benchmark.dispose()
