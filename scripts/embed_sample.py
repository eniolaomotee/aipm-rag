from aipm_rag.database import ( create_database_engine, create_session_factory,)
from aipm_rag.embeddings import ( MODEL_NAME, load_embedding_model,)
from aipm_rag.persistence import embed_document_version


def main() -> None:
    version_id = "0accb85c-300c-4919-b677-0901ebef120c"
    
    # Load the model before opening the dataabse transaction.
    model = load_embedding_model()
    
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)
    
    try:
        with SessionLocal.begin() as session:
            saved_embeddings = embed_document_version(
                session=session,
                version_id=version_id,
                model=model,
                model_name=MODEL_NAME,
                model_revision="main",
                batch_size=32,
            )
            
        print(f"Embeddings persisted: {len(saved_embeddings)}")
        print(f"Embedding model: {MODEL_NAME}")
        print(f"Embedding dimensions: {model.get_sentence_embedding_dimension()}")
        
    finally:
        engine.dispose()
        
# retrieved_ids = [27, 4, 1, 32, 6]
# relevant_ids = [27, 32]
# unique_retrieved_id = set(retrieved_ids) 
# unique_relevant_id = set(relevant_ids)
# precision = len(unique_retrieved_id.intersection(unique_relevant_id)) / len(unique_retrieved_id) if unique_retrieved_id else 0
# recall = len(unique_retrieved_id.intersection(unique_relevant_id)) / len(unique_relevant_id) if unique_relevant_id else 0
# f1_score = (2 * precision * recall) / (precision + recall) if precision + recall > 0 else 0

if __name__ == "__main__":
    main()
    
    