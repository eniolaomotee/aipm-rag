from collections.abc import Callable, Sequence


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[int]],
    rrf_k: int = 60,
    limit: int = 5,
    weights: Sequence[float] | None = None,
) -> list[int]:
    """Combine ranked chunk IDs using weighted Reciprocal Rank Fusion."""

    if rrf_k <= 0:
        raise ValueError("rrf_k must be greater than zero")

    if limit <= 0:
        raise ValueError("limit must be greater than zero")

    if weights is None:
        weights = [1.0] * len(rankings)

    if len(weights) != len(rankings):
        raise ValueError("There must be one weight per ranking")

    if any(weight < 0 for weight in weights):
        raise ValueError("Weights cannot be negative")

    scores: dict[int, float] = {}
    first_seen: dict[int, int] = {}

    for ranking, weight in zip(rankings, weights):
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = (
                scores.get(chunk_id, 0.0)
                + weight / (rrf_k + rank)
            )

            if chunk_id not in first_seen:
                first_seen[chunk_id] = len(first_seen)

    ranked_chunks = sorted(
        scores,
        key=lambda chunk_id: (
            -scores[chunk_id],
            first_seen[chunk_id],
        ),
    )

    return ranked_chunks[:limit]



def make_hybrid_retriever(
    vector_retriever: Callable[[str, int], list[int]],
    bm25_retriever: Callable[[str, int], list[int]],
    candidate_k: int = 20,
    rrf_k: int = 60,
    vector_weight: float = 1.0,
    bm25_weight: float = 1.0,
) -> Callable[[str, int], list[int]]:

    if candidate_k <= 0:
        raise ValueError("candidate_k must be greater than zero")

    if rrf_k <= 0:
        raise ValueError("rrf_k must be greater than zero")

    if vector_weight < 0 or bm25_weight < 0:
        raise ValueError("Weights cannot be negative")

    if vector_weight == 0 and bm25_weight == 0:
        raise ValueError("At least one weight must be greater than zero")

    def retrieve_chunks(question: str, k: int) -> list[int]:
        if k <= 0:
            raise ValueError("k must be greater than zero")

        vector_results = vector_retriever(question, candidate_k)
        bm25_results = bm25_retriever(question, candidate_k)

        return reciprocal_rank_fusion(
            rankings=[vector_results, bm25_results],
            weights=[vector_weight, bm25_weight],
            rrf_k=rrf_k,
            limit=k,
        )

    return retrieve_chunks
