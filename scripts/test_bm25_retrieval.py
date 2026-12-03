from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.retrieval.bm25 import make_bm25_retriever


def main():
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        bm25_retriever = make_bm25_retriever(SessionLocal)

        results = bm25_retriever(
            "What is greedy decoding?",
            5,
        )

        print("BM25 retrieved chunk IDs:", results)

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()