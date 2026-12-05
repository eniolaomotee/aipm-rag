import numpy as np
from sentence_transformers import SentenceTransformer

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_DIMENSIONS = 384
MODEL_REVISION = "main"
# Stored with the model registration; must match how embeddings are generated.
EMBEDDING_CONFIGURATION = {"normalize_embeddings": False}


def load_embedding_model() -> SentenceTransformer:
    "Load and return the configured sentence embedding model"
    
    model = SentenceTransformer(MODEL_NAME)
    
    return model

def validate_texts(texts: list[str]) -> None:
    "validate a batch of texts before embedding"
    
    if not isinstance(texts, list):
        raise TypeError("texts must be a list")
    
    if not texts:
        raise ValueError("texts cannot be empty")
    
    for index, text in enumerate(texts):
        if not isinstance(text, str):
            raise TypeError(
                f"text at index {index} must be a string"
            )
        if not text.strip():
            raise ValueError(
                f"text at index {index} cannot be empty"
            )
            
def generate_embeddings(
    model: SentenceTransformer, 
    texts: list[str],
    batch_size: int = 32,
    ) -> np.ndarray:
    "generate and validate embeddings for a batch of text"
    
    validate_texts(texts)
    
    if not isinstance(batch_size, int) or isinstance(batch_size, bool):
        raise TypeError("batch size must be an integer")
    
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero")
    
    embeddings = model.encode(
        texts,
        batch_size=batch_size,
        convert_to_numpy=True
    )
    
    validate_embeddings(
        embeddings, 
        expected_count=len(texts),
    )

    return embeddings

def validate_embeddings(embeddings: np.ndarray, expected_count:int, ) -> None:
    "Validate generated embedding vectors"
    
    if not isinstance(embeddings, np.ndarray):
        raise TypeError("embeddings must be a NumPy array")
    
    if embeddings.ndim != 2:
        raise ValueError("embeddings must be a 2D array")
    
    if embeddings.shape[0] != expected_count:
        raise ValueError("unexpected number of embeddings")
    
    if embeddings.shape[1] != EMBEDDING_DIMENSIONS:
        raise ValueError("unexpected embedding dimensions")
    
    if not np.isfinite(embeddings).all():
        raise ValueError("embeddings contain non-finite values")