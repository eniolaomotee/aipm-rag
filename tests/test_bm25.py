

from aipm_rag.retrieval.bm25 import calculate_bm25_score, rank_documents, tokenize


def test_tokenize_lowercases_and_splits_text():
    assert tokenize("Greedy Decoding!") == ["greedy", "decoding"]


def test_rare_terms_receive_higher_idf():
    rare_score = calculate_bm25_score(
        query_tokens={"greedy"},
        document_tokens=["greedy", "decoding"],
        document_frequencies={"greedy": 1},
        document_count=10,
        average_document_length=2,
    )

    common_score = calculate_bm25_score(
        query_tokens={"the"},
        document_tokens=["the", "decoding"],
        document_frequencies={"the": 9},
        document_count=10,
        average_document_length=2,
    )

    assert rare_score > common_score


def test_repeated_term_in_document_increases_score():
    single_score = calculate_bm25_score(
        {"greedy"},
        ["greedy", "decoding"],
        {"greedy": 1},
        10,
        2,
    )

    repeated_score = calculate_bm25_score(
        {"greedy"},
        ["greedy", "greedy", "decoding"],
        {"greedy": 1},
        10,
        3,
    )

    assert repeated_score > single_score


def test_empty_query_has_zero_score():
    score = calculate_bm25_score(
        set(),
        ["greedy", "decoding"],
        {"greedy": 1},
        10,
        2,
    )

    assert score == 0.0


def test_non_matching_document_has_zero_score():
    score = calculate_bm25_score(
        {"greedy"},
        ["language", "models"],
        {"greedy": 1},
        10,
        2,
    )

    assert score == 0.0


def test_rank_documents_returns_matching_chunks_first():
    chunk_ids = [10, 20, 30]

    documents = [
        ["greedy", "decoding"],
        ["language", "models"],
        ["greedy", "token", "greedy"],
    ]

    document_frequencies = {
        "greedy": 2,
        "decoding": 1,
        "language": 1,
        "models": 1,
        "token": 1,
    }

    results = rank_documents(
        query="What is greedy decoding?",
        chunk_ids=chunk_ids,
        tokenized_documents=documents,
        document_frequencies=document_frequencies,
        average_document_length=7 / 3,
        k=3,
    )

    assert results[0] == 10
    assert 10 in results
    assert 20 not in results


def test_rank_documents_respects_k():
    results = rank_documents(
        query="greedy",
        chunk_ids=[10, 20, 30],
        tokenized_documents=[
            ["greedy", "decoding"],
            ["language", "models"],
            ["greedy", "token"],
        ],
        document_frequencies={"greedy": 2},
        average_document_length=2,
        k=1,
    )

    assert len(results) == 1


def test_rank_documents_returns_empty_for_unmatched_query():
    results = rank_documents(
        query="transformer",
        chunk_ids=[10, 20],
        tokenized_documents=[
            ["greedy", "decoding"],
            ["language", "models"],
        ],
        document_frequencies={"greedy": 1},
        average_document_length=2,
    )

    assert results == []