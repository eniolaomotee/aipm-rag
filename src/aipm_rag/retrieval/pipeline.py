"""Builds the frozen retrieval pipeline in one place.

Vector search and BM25 each propose candidates, equal-weight RRF fuses them,
and a cross-encoder reranks the fused candidates. The parameters below are the
benchmarked baseline (see docs/benchmark.md); change them only alongside a new
benchmark run.
"""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from aipm_rag.db_models import EmbeddingModelDB
from aipm_rag.embeddings import (
    EMBEDDING_CONFIGURATION,
    EMBEDDING_DIMENSIONS,
    MODEL_NAME,
    MODEL_REVISION,
    load_embedding_model,
)
from aipm_rag.persistence import register_embedding_model
from aipm_rag.retrieval.bm25 import BM25Retriever, make_bm25_retriever
from aipm_rag.retrieval.chunks import RetrievedChunk, fetch_chunks
from aipm_rag.retrieval.hybrid import make_hybrid_retriever
from aipm_rag.retrieval.reranker import make_reranking_retriever
from aipm_rag.retrieval.vector import make_pgvector_retriever

Retriever = Callable[[str, int], list[int]]


@dataclass(frozen=True)
class RetrievalConfig:
    embedding_model_name: str = MODEL_NAME
    embedding_model_revision: str = MODEL_REVISION
    reranker_model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    candidate_k: int = 20
    rrf_k: int = 60
    vector_weight: float = 1.0
    bm25_weight: float = 1.0
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    top_k: int = 5


FROZEN_BASELINE = RetrievalConfig()


@dataclass
class RetrievalPipeline:
    """The four benchmarked retrievers plus chunk lookup.

    `vector`, `bm25`, `hybrid` and `reranked` all take (question, k) and return
    ranked chunk IDs, so each stage can still be evaluated on its own.
    """

    config: RetrievalConfig
    SessionLocal: object
    vector: Retriever
    bm25: BM25Retriever
    hybrid: Retriever
    reranked: Retriever
    # True when only approved documents can be retrieved. Serving requires it.
    approved_only: bool = False

    def retrieve(self, question: str, k: int | None = None) -> list[RetrievedChunk]:
        """Return the top chunks for a question, with text and source metadata."""

        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty.")

        limit = self.config.top_k if k is None else k

        if limit <= 0:
            raise ValueError("k must be greater than zero.")

        # Picks up documents ingested since the index was built, including by
        # another process. One small count query per call.
        self.bm25.refresh_if_stale()

        chunk_ids = self.reranked(question, limit)

        if not self.approved_only:
            return fetch_chunks(self.SessionLocal, chunk_ids)

        # Serving: every chunk is checked against the database once more
        # before it is returned, whatever the retrievers proposed.
        chunks = fetch_chunks(self.SessionLocal, chunk_ids, approved_only=True)

        if len(chunks) == len(chunk_ids):
            return chunks

        # A proposed chunk is no longer servable, so an index is out of date in
        # a way the cheap staleness check missed. Rebuild it and search again;
        # the final check still applies to the second result.
        self.bm25.refresh()

        return fetch_chunks(
            self.SessionLocal,
            self.reranked(question, limit),
            approved_only=True,
        )

    def refresh(self) -> None:
        """Rebuild the BM25 index now, for example right after ingestion."""
        self.bm25.refresh()


def get_or_register_embedding_model_id(
    SessionLocal,
    model_name: str,
    model_revision: str,
) -> int:
    """Return the database ID of the embedding model, registering it if needed.

    Registering here lets the pipeline start against an empty database, before
    any document has been embedded.
    """

    def find(session) -> int | None:
        return session.scalar(
            select(EmbeddingModelDB.id).where(
                EmbeddingModelDB.model_name == model_name,
                EmbeddingModelDB.model_revision == model_revision,
            )
        )

    with SessionLocal() as session:
        model_id = find(session)

    if model_id is not None:
        return model_id

    try:
        with SessionLocal.begin() as session:
            return register_embedding_model(
                session=session,
                model_name=model_name,
                model_revision=model_revision,
                dimension=EMBEDDING_DIMENSIONS,
                configuration=EMBEDDING_CONFIGURATION,
            ).id
    except IntegrityError:
        # Another process registered it between our check and our insert.
        with SessionLocal() as session:
            model_id = find(session)

        if model_id is None:
            raise

        return model_id


def build_retrieval_pipeline(
    SessionLocal,
    embedding_model=None,
    cross_encoder=None,
    config: RetrievalConfig = FROZEN_BASELINE,
    approved_only: bool = False,
) -> RetrievalPipeline:
    """Build the retrieval pipeline.

    Pass `embedding_model` and `cross_encoder` to reuse already-loaded models
    (or fakes in tests); otherwise the configured models are loaded.

    `approved_only` is a serving safeguard, not a ranking parameter: when set,
    vector search and BM25 only consider documents marked approved. It is off
    by default, so the benchmark and the evaluations search exactly what they
    always have.
    """

    if embedding_model is None:
        embedding_model = load_embedding_model()

    if cross_encoder is None:
        from sentence_transformers import CrossEncoder

        cross_encoder = CrossEncoder(config.reranker_model_name)

    model_id = get_or_register_embedding_model_id(
        SessionLocal,
        model_name=config.embedding_model_name,
        model_revision=config.embedding_model_revision,
    )

    vector = make_pgvector_retriever(
        model=embedding_model,
        SessionLocal=SessionLocal,
        model_id=model_id,
        approved_only=approved_only,
    )

    bm25 = make_bm25_retriever(
        SessionLocal,
        k1=config.bm25_k1,
        b=config.bm25_b,
        approved_only=approved_only,
    )

    hybrid = make_hybrid_retriever(
        vector_retriever=vector,
        bm25_retriever=bm25,
        candidate_k=config.candidate_k,
        rrf_k=config.rrf_k,
        vector_weight=config.vector_weight,
        bm25_weight=config.bm25_weight,
    )

    reranked = make_reranking_retriever(
        hybrid_retriever=hybrid,
        SessionLocal=SessionLocal,
        model=cross_encoder,
        candidate_k=config.candidate_k,
    )

    return RetrievalPipeline(
        config=config,
        SessionLocal=SessionLocal,
        vector=vector,
        bm25=bm25,
        hybrid=hybrid,
        reranked=reranked,
        approved_only=approved_only,
    )
