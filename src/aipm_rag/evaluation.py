from collections.abc import Callable


def evaluate_query(
    retrieved_ids: list[int], 
    relevant_ids: list[int],
    k: int = 5
    
    ) -> dict[str, float]:
    """
    Evaluate query performance using precision, recall, and F1 score.

    Args:
        retrieved_ids (list[int]): List of retrieved document IDs.
        relevant_ids (list[int]): List of relevant document IDs.

    Returns:
        dict[str, float]: A dictionary containing precision, recall, and F1 score.
    """
    
    if k <= 0:
        raise ValueError("k must be a positive integer")
    retrieved_set = set(retrieved_ids[:k])
    relevant_set = set(relevant_ids)
    
    
    relevant_retrieved = retrieved_set.intersection(relevant_set)
    
    precision = len(relevant_retrieved) / len(retrieved_set) if retrieved_set else 0
 
    recall = len(relevant_retrieved) / len(relevant_set) if relevant_set else 0
    
    f1_score = (2 * precision * recall) / (precision + recall) if precision + recall > 0 else 0  
    
    rr = reciprocal_rank(retrieved_ids, relevant_ids, k)
    
    return {
        f"precision@{k}": precision,
        f"recall@{k}": recall,
        f"f1_score@{k}": f1_score,
        f"reciprocal_rank@{k}": rr,
    } 
    
    
    
def reciprocal_rank(
    retrieved_ids: list[int], 
    relevant_ids: list[int],
    k: int = 5
    ) -> float:
    """
    Calculate the reciprocal rank of the first relevant document in the retrieved list.

    Args:
        retrieved_ids (list[int]): List of retrieved document IDs.
        relevant_ids (list[int]): List of relevant document IDs.

    Returns:
        float: The reciprocal rank of the first relevant document, or 0 if none are found.
    """
    relevant_set = set(relevant_ids)
    
    for rank, doc_id in enumerate(retrieved_ids[:k], start=1):
        if doc_id in relevant_set:
            return 1.0 / rank
    
    return 0.0

def evaluate_dataset(
    evaluation_data: list[dict],
    retrieve_fn: Callable[[str, int], list[int]],
    k: int = 5,
    ) -> dict:
    """ Evaluate retrieval performance across multiple queries
    
    Args:
        evaluation_data: Questions and their relevant chunk IDS.
        retrieve_fn: Function that accepts a question and k, returning ranked chunk IDs.
        k: Number of retrieved results to evaluate
        
    Returns:
        Per-query metrics and aggregate dataset metrics
    """
    
    if k <= 0:
        raise ValueError("k must be a positive integer")
    
    if not evaluation_data:
        raise ValueError("Evaluation dataset cannot be empty")
    
    query_results = []
    
    for item in evaluation_data:
        question = item["question"]
        relevant_ids = item["relevant_chunk_ids"]
        
        retrieved_ids = retrieve_fn(question, k)
        
        metrics = evaluate_query(
            retrieved_ids=retrieved_ids,
            relevant_ids=relevant_ids,
            k=k,
        )
        
        query_results.append({
            "question": question,
            **metrics,
        })
        
    metric_names = [
        f"precision@{k}",
        f"recall@{k}",
        f"f1_score@{k}",
        f"reciprocal_rank@{k}",
    ]
    
    summary = {
        metric: sum(result[metric] for result in query_results) / len(query_results)
        for metric in metric_names
    }
    
    summary[f"mrr@{k}"] = summary.pop(f"reciprocal_rank@{k}")
    
    return {
        "per_query": query_results,
        "summary": summary,
    }