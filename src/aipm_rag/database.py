import os

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()


def create_database_engine(database_name: str | None = None) -> Engine:
    """ Create a SQLAlchemy engine using local setting"""
    required_settings = [
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
    ]
    
    missing_settings = [name for name in required_settings if not os.getenv(name)]
    
    if missing_settings:
        raise RuntimeError(
            f"Missing database settings: {', '.join(missing_settings)}"
        )
        
    database_url = URL.create(
        drivername="postgresql+psycopg",
        username=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        port=int(os.environ["DB_PORT"]),
        database=database_name or os.environ["DB_NAME"],
    )
    
    return create_engine(database_url, pool_pre_ping=True)

def check_database_connection(engine:Engine) -> bool:
    "check that the db accepts a query"
    with engine.connect() as connection:
        result = connection.execute(text("SELECT 1"))
        return result.scalar_one() == 1
    
def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    "Create a factory for database sessions."
    return sessionmaker(bind=engine)