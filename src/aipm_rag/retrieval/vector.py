"""
Focuses on retrieval 
"""
from collections.abc import Callable

from pgvector.sqlalchemy import Vector
from sqlalchemy import bindparam, text

from aipm_rag.embeddings import (
    generate_embeddings,
)
from aipm_rag.retrieval.chunks import candidate_filter


def make_pgvector_retriever(
    model, SessionLocal, model_id: int, approved_only: bool = False
) -> Callable[[str, int], list[int]]:
    # `approved_only` is a serving safeguard: unapproved documents are left out
    # of the candidates. Ranking is unchanged.
    statement = text(f"""
                SELECT
                    c.id AS chunk_id
                FROM chunk_embeddings ce
                JOIN chunks c
                    ON c.id = ce.chunk_id
                JOIN document_versions dv
                    ON dv.version_id = c.version_id
                WHERE ce.model_id = :model_id
                    AND {candidate_filter(approved_only)}
                ORDER BY ce.embedding <=> :query_embedding ASC
                LIMIT :k;
            """).bindparams(
                bindparam("query_embedding",
                          type_=Vector(384),
                )
            )
    def retrieve_chunks(question: str, k: int) -> list[int]:
        # A. Generate the query embedding
        query_embedding = generate_embeddings(
            model=model,
            texts=[question],
        )[0]
        # B. Open a short-lived database session
        with SessionLocal.begin() as session:
            results = session.execute(
                statement,
                {
                    "query_embedding": query_embedding.tolist(),
                    "model_id": model_id,
                    "k":k,
                    },
                ).all()  
        results_out = [result.chunk_id for result in results]
        # C. Execute the SQL statement
        return results_out
    
    return retrieve_chunks
    