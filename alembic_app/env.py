"""Migrations of the application database only.

    uv run alembic -c alembic_app.ini upgrade head

They run as the project's own database user, which owns the application
database, against the database named by APP_DB_NAME (default
`aipm_rag_app`). The knowledge and benchmark databases are refused by name,
so these migrations cannot be pointed at the corpus. The role the API
connects with cannot run them; see docs/app-database.md.
"""

from logging.config import fileConfig

from alembic import context

from aipm_rag.app_database import app_database_name
from aipm_rag.app_models import AppBase
from aipm_rag.database import create_database_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = AppBase.metadata


def run_migrations_offline() -> None:
    """Generate SQL without connecting."""

    engine = create_database_engine(database_name=app_database_name())

    try:
        context.configure(
            url=engine.url,
            target_metadata=target_metadata,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
        )

        with context.begin_transaction():
            context.run_migrations()
    finally:
        engine.dispose()


def run_migrations_online() -> None:
    """Run against the application database, or against a connection a
    caller hands over in `config.attributes["connection"]` (the tests)."""

    connection = config.attributes.get("connection")

    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()

        return

    engine = create_database_engine(database_name=app_database_name())

    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)

            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
