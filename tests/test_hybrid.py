import pytest

from aipm_rag.retrieval.hybrid import make_hybrid_retriever, reciprocal_rank_fusion


def test_rrf_combines_rankings():
    vector_results = [10, 20, 30]
    bm25_results = [20, 30, 10]

    results = reciprocal_rank_fusion(
        rankings=[vector_results, bm25_results],
        limit=3,
    )

    assert results == [20, 10, 30]


def test_rrf_respects_limit():
    results = reciprocal_rank_fusion(
        rankings=[[10, 20, 30], [20, 30, 40]],
        limit=2,
    )

    assert len(results) == 2


def test_rrf_handles_empty_rankings():
    results = reciprocal_rank_fusion(
        rankings=[[], []],
        limit=5,
    )

    assert results == []


def test_rrf_rejects_invalid_rrf_constant():
    with pytest.raises(ValueError):
        reciprocal_rank_fusion(
            rankings=[[10, 20]],
            rrf_k=0,
        )


def test_rrf_rejects_invalid_limit():
    with pytest.raises(ValueError):
        reciprocal_rank_fusion(
            rankings=[[10, 20]],
            limit=0,
        )

def test_hybrid_retriever_combines_vector_and_bm25():
    def vector_retriever(question, k):
        return [10, 20, 30]

    def bm25_retriever(question, k):
        return [20, 30, 10]

    hybrid_retriever = make_hybrid_retriever(
        vector_retriever=vector_retriever,
        bm25_retriever=bm25_retriever,
    )

    results = hybrid_retriever("test question", 3)

    assert results == [20, 10, 30]


def test_hybrid_retriever_passes_candidate_k():
    calls = []

    def vector_retriever(question, k):
        calls.append(("vector", k))
        return [10, 20]

    def bm25_retriever(question, k):
        calls.append(("bm25", k))
        return [20, 30]

    hybrid_retriever = make_hybrid_retriever(
        vector_retriever=vector_retriever,
        bm25_retriever=bm25_retriever,
        candidate_k=20,
    )

    hybrid_retriever("test question", 5)

    assert calls == [
        ("vector", 20),
        ("bm25", 20),
    ]


def test_hybrid_retriever_rejects_invalid_k():
    hybrid_retriever = make_hybrid_retriever(
        vector_retriever=lambda question, k: [],
        bm25_retriever=lambda question, k: [],
    )

    with pytest.raises(ValueError):
        hybrid_retriever("test question", 0)