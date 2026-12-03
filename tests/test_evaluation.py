from aipm_rag.evaluation import evaluate_query, reciprocal_rank
from aipm_rag.evaluation import evaluate_dataset
def test_evaluate_query():
    retrieved_ids = [27, 4, 1, 32, 6, 45, 50]
    relevant_ids = [27, 32, 50, 100]
    
    result = evaluate_query(retrieved_ids, relevant_ids, k=5)
    
    assert result["precision@5"] == 0.4
    assert result["recall@5"] == 0.5
    assert abs(result["f1_score@5"] - (4/9)) < 1e-9
    assert result["reciprocal_rank@5"] == 1.0
    
def test_reciprocal_rank_not_found():
    retrieved_ids = [4, 1, 6, 8, 9]
    relevant_ids = [27, 32]
    
    assert reciprocal_rank(retrieved_ids, relevant_ids, k=5) == 0.0
    
def test_invalid_k():
    try:
        evaluate_query([1,2], [1], k=0)
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError")
    
def test_evaluate_dataset():
    evaluation_data = [
        {
            "question": "What are large language models?",
            "relevant_chunk_ids":[27,32],
        },{
            "question": "What is the history of Language AI?",
            "relevant_chunk_ids": [32],
        }
    ]
    
    def fake_retriever(question: str, k:int) -> list[int]:
        results = {
            "What are large language models?": [27,4,1,32,6],
            "What is the history of Language AI?": [4,32,1,6,8],
        }
        
        return results[question][:k]

    result = evaluate_dataset(
        evaluation_data=evaluation_data,
        retrieve_fn=fake_retriever,
        k=5,
    )
    
    assert len(result["per_query"]) ==2
    
    assert result["per_query"][0]["precision@5"] == 0.4
    assert result["per_query"][0]["recall@5"] == 1.0
    
    assert abs(result["summary"]["precision@5"] - 0.3) < 1e-9
    assert result["summary"]["recall@5"] == 1.0
    
    
    assert result["summary"]["mrr@5"] == 0.75

def test_reciprocal_rank_respects_k():
    retrieved_ids = [4,8,12,27,32,45]
    relevant_ids = [45]
    
    assert reciprocal_rank(retrieved_ids, relevant_ids, k=5) == 0.0

def test_reciprocal_rank_within_k():
    retrieved_ids = [4,8,12,27,32,45]
    relevant_ids =[32,45]
    
    assert reciprocal_rank(retrieved_ids, relevant_ids, k=5) == 0.2