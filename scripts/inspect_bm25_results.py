from sqlalchemy import text

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)


def main():
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    chunk_ids = [125, 124, 485, 8, 123]

    statement = text("""
        SELECT id, text
        FROM chunks
        WHERE id = ANY(:chunk_ids)
    """)

    try:
        with SessionLocal() as session:
            rows = session.execute(
                statement,
                {"chunk_ids": chunk_ids},
            ).all()

        chunks = {row.id: row.text for row in rows}

        for rank, chunk_id in enumerate(chunk_ids, start=1):
            print(f"\n{'=' * 60}")
            print(f"Rank: {rank} | Chunk ID: {chunk_id}")
            print(f"{'=' * 60}")
            print(chunks.get(chunk_id, "Chunk not found"))

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()