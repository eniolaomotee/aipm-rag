"""Shared helpers for tests that run the real Alembic migrations."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from aipm_rag.database import create_database_engine
from aipm_rag.db_models import Base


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
    """An empty aipm_rag_test database, with no tables at all."""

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
