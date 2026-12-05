from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

from sqlalchemy.engine import Engine
from aipm_rag.database import create_database_engine
from aipm_rag.db_models import Base

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """ generate SQL without connectiong to the db
    """
    engine = create_database_engine()
    try:
        context.configure(
            url=engine.url,
            target_metadata=target_metadata,
            literal_binds=True,
            dialect_opts={"paramstyle":"named"}
        )

        with context.begin_transaction():
            context.run_migrations()
    finally:
        engine.dispose()
    

def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    A caller may hand over an open connection through
    `config.attributes["connection"]`; the migration tests use this to target
    the test database explicitly. Otherwise the database named by DB_NAME is
    used.
    """
    connection = config.attributes.get("connection")

    if connection is not None:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )

        with context.begin_transaction():
            context.run_migrations()

        return

    engine: Engine = create_database_engine()
    
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
            )
            
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
    

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
