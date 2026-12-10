"""Opt-in check of the dedicated application role. Skipped unless asked for.

    AIPM_APP_ROLE_TEST=1 uv run pytest tests/test_app_role.py -v

It needs the role and the database from docs/app-database.md to exist
already and be migrated, with APP_DB_USER and APP_DB_PASSWORD set to the
role. Nothing here creates a role, changes a grant or stores a row.
"""

import os

import pytest
from sqlalchemy import text

from aipm_rag.app_database import (
    _knowledge_access,
    app_credentials,
    app_database_name,
    app_role_problems,
    open_app_engine,
    storage_problem,
)
from aipm_rag.database import create_session_factory
from aipm_rag.serving import read_role_access

pytestmark = pytest.mark.skipif(
    os.environ.get("AIPM_APP_ROLE_TEST") != "1",
    reason="dedicated-role test; set AIPM_APP_ROLE_TEST=1 to run it",
)


@pytest.fixture(scope="module")
def sessions():
    if app_credentials() is None:
        pytest.fail("Set APP_DB_USER and APP_DB_PASSWORD to the application role.")

    # Verifies the role, in both databases, before returning.
    engine = open_app_engine()

    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


def test_the_role_connects_to_the_application_database_as_itself(sessions):
    user, _ = app_credentials()

    with sessions() as session:
        database, current_user = session.execute(
            text("SELECT current_database(), current_user")
        ).one()

    assert database == app_database_name()
    assert current_user == user


def test_the_role_can_store_rows_and_nothing_else(sessions):
    assert app_role_problems(read_role_access(sessions), _knowledge_access(app_credentials())) == []


def test_the_database_is_migrated(sessions):
    assert storage_problem(sessions) is None
