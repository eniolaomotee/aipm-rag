""" focuses on evaluation"""
from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.evaluation import evaluate_dataset
from aipm_rag.evaluation_data import load_evaluation_data
from aipm_rag.retrieval.vector import make_pgvector_retriever

MODEL_ID = 1

def main() -> None:
    
    # 1. Load the embedding model
    embedding_model = load_embedding_model()

    # 2. Create database engine
    engine = create_database_engine()
    
    # 3. Create session factory
    SessionLocal = create_session_factory(engine)


    
    try:
        # 4. Create a retriever
        retriever = make_pgvector_retriever(
            model=embedding_model,
            SessionLocal=SessionLocal,
            model_id=MODEL_ID,
        )

        # 5. evalaute dataset
        results = evaluate_dataset(
        evaluation_data=load_evaluation_data(),
        retrieve_fn=retriever,
        k=5 
        )
        
        # 6. display results
        print("RESULTS PER QUERY")
        for result in results["per_query"]:
            print(result)
        
        print("\nSUMMARY")
        for metric, value in results["summary"].items():
            print(f"{metric}:{value:.4f}")            

    finally:
        engine.dispose()
        
if __name__ == "__main__":
    main()