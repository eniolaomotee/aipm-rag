"""Shared test helpers: fake models, generated files, and database fixtures."""

import os
import re
import zlib
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import AppBase
from aipm_rag.database import create_database_engine
from aipm_rag.db_models import Base


def drop_everything(engine) -> None:
    Base.metadata.drop_all(engine)

    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))


def migrate(engine, direction: str, revision: str, scripts: str = "alembic") -> None:
    """Run Alembic against the given engine, never the configured DB_NAME.

    `scripts` is the migration folder: "alembic" for the knowledge schema,
    "alembic_app" for the application database.
    """

    config = Config()
    config.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / scripts),
    )

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        getattr(command, direction)(config, revision)


@pytest.fixture(autouse=True)
def development_environment(monkeypatch, request):
    """Tests run in the default environment, as the project's own database
    user, whatever this machine's `.env` sets.

    A machine set up for serving has AIPM_ENV=production and the dedicated
    role's credentials. That role cannot, and must not, reach aipm_rag_test.
    Only the opt-in test of the real role keeps the credentials.
    """

    monkeypatch.delenv("AIPM_ENV", raising=False)

    if request.module.__name__ != "test_serving_role":
        monkeypatch.delenv("SERVING_DB_USER", raising=False)
        monkeypatch.delenv("SERVING_DB_PASSWORD", raising=False)

    # Sign-in is off unless a test is about sign-in, so that the tests of
    # everything else need no token. Whatever this machine's `.env` holds
    # about sign-in is ignored.
    for name in list(os.environ):
        if name.startswith("AIPM_AUTH_"):
            monkeypatch.delenv(name, raising=False)

    if request.module.__name__ != "test_auth":
        monkeypatch.setenv("AIPM_AUTH_MODE", "disabled")

    # No test sends email. Whatever this machine's `.env` says about a mail
    # server is ignored; an app that enforces sign-in and is given no sender
    # gets the development one, which writes the link to the log.
    for name in list(os.environ):
        if name.startswith(("AIPM_SMTP_", "AIPM_EMAIL_", "AIPM_BREVO_")):
            monkeypatch.delenv(name, raising=False)

    monkeypatch.setenv("AIPM_EMAIL_MODE", "log")

    # Answers are not kept and given again unless a test is about that:
    # most tests ask one question many times and mean each to be answered.
    if request.module.__name__ != "test_answer_cache":
        monkeypatch.setenv("AIPM_API_CACHE_TTL_S", "0")
    else:
        monkeypatch.delenv("AIPM_API_CACHE_TTL_S", raising=False)

    # The model is Ollama, or whatever client a test passes in, unless a test
    # sets a provider itself. Whatever this machine's `.env` says about a
    # hosted provider is ignored: no test calls one.
    for name in list(os.environ):
        if name.startswith("AIPM_MODEL_"):
            monkeypatch.delenv(name, raising=False)

    # General answers are off unless a test switches them on.
    monkeypatch.delenv("AIPM_GENERAL_ANSWERS", raising=False)

    # The application database is always the test one, as the project's user.
    if request.module.__name__ != "test_app_role":
        monkeypatch.delenv("APP_DB_NAME", raising=False)
        monkeypatch.delenv("APP_DB_USER", raising=False)
        monkeypatch.delenv("APP_DB_PASSWORD", raising=False)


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


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


class FakeEmbeddingModel:
    """Deterministic bag-of-words vectors: shared words give closer vectors."""

    def get_sentence_embedding_dimension(self) -> int:
        return 384

    def encode(self, texts, **kwargs):
        vectors = np.zeros((len(texts), 384), dtype=np.float32)

        for row, text in enumerate(texts):
            for word in words(text):
                vectors[row, zlib.crc32(word.encode()) % 384] += 1.0

            if not vectors[row].any():
                vectors[row, 0] = 1.0

        return vectors


class FakeCrossEncoder:
    """Scores a passage by how many question words it contains."""

    def predict(self, pairs):
        return [
            len(set(words(question)) & set(words(passage)))
            for question, passage in pairs
        ]


def write_pdf(path, text: str) -> None:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), text)
        pdf.save(path)


@pytest.fixture
def sample_pdf(tmp_path) -> str:
    """A small PDF written for the test, so that no test depends on a file
    that is not in the repository."""

    path = tmp_path / "example.pdf"
    write_pdf(path, "A project charter names the sponsor, the goal and the limits of a project.")

    return str(path)


@pytest.fixture
def SessionLocal():
    engine = create_database_engine(database_name="aipm_rag_test")

    if engine.url.database != "aipm_rag_test":
        engine.dispose()
        pytest.fail("Retrieval tests may only run against aipm_rag_test")

    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    try:
        yield sessionmaker(bind=engine)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


# --- The application database -------------------------------------------------

APP_TEST_DATABASE = "aipm_rag_app_test"


def drop_app_tables(engine) -> None:
    AppBase.metadata.drop_all(engine)

    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
def app_engine():
    """An empty aipm_rag_app_test database, with no tables at all.

    Create it once with: createdb aipm_rag_app_test
    """

    engine = create_database_engine(database_name=APP_TEST_DATABASE)

    if engine.url.database != APP_TEST_DATABASE:
        engine.dispose()
        pytest.fail("Application database tests may only run against aipm_rag_app_test")

    drop_app_tables(engine)

    try:
        yield engine
    finally:
        drop_app_tables(engine)
        engine.dispose()


@pytest.fixture
def app_sessions(app_engine):
    """Sessions on aipm_rag_app_test, migrated to the current schema."""

    migrate(app_engine, "upgrade", "head", scripts="alembic_app")

    return sessionmaker(bind=app_engine)
