import numpy as np
import pytest
from aipm_rag.embeddings import validate_texts, validate_embeddings, generate_embeddings
from unittest.mock import Mock


def test_validate_texts_accepts_valid_list():
    texts = ["Hello", "World"]
    
    result = validate_texts(texts)
    
    assert result is None
    
def test_validate_texts_rejects_empty_list():
    with pytest.raises(ValueError):
        validate_texts([])
        
def test_validate_texts_rejects_empty_string():
    with pytest.raises(ValueError):
        validate_texts([""])
        
def test_validate_texts_rejects_whitespace():
    with pytest.raises(ValueError):
        validate_texts(["  "])
        
def test_validate_texts_rejects_non_string():
    with pytest.raises(TypeError):
        validate_texts(["Hello",123])
        
def test_validate_texts_rejects_single_string():
    with pytest.raises(TypeError):
        validate_texts("Hello")
        
def test_validate_embeddings_accepts_valid_array():
    embeddings = np.zeros((2, 384), dtype=np.float32)
    
    result = validate_embeddings(embeddings, 2)
    
    assert result is None
    
def test_validate_embeddings_rejects_non_numpy_array():
    with pytest.raises(TypeError):
        validate_embeddings([[0.1,0.2]], 1)

def test_validate_embeddings_rejects_wrong_dimension():
    embeddings = np.zeros((384,), dtype=np.float32)
    
    with pytest.raises(ValueError):
        validate_embeddings(embeddings, 1)
        
def test_validate_embeddings_rejects_wront_row_count():
    embeddings = np.zeros((2, 384), dtype=np.float32)
    
    with pytest.raises(ValueError):
        validate_embeddings(embeddings, 3)

def test_validate_embeddings_rejects_wrong_embedding_size():
    embeddings = np.zeros((2, 768), dtype=np.float32)
    
    with pytest.raises(ValueError):
        validate_embeddings(embeddings, 2)
        
def test_validate_embeddings_rejects_nan():
    embeddings = np.zeros((2, 384), dtype=np.float32)
    embeddings[0, 0] = np.nan
    
    with pytest.raises(ValueError):
        validate_embeddings(embeddings, 2)
        
def test_validate_embeddings_rejects_infinity():
    embeddings = np.zeros((2, 384), dtype=np.float32)
    embeddings[0, 0] = np.inf
    
    with pytest.raises(ValueError):
        validate_embeddings(embeddings, 2)

def test_generate_embeddings_returns_valid_embeddings():
    model = Mock()
    
    model.encode.return_value = np.zeros(
        (2, 384),
        dtype=np.float32,
    )
    
    batch_size = 32
    
    texts = ["Hello", "World"]
    
    embeddings = generate_embeddings(model, texts,batch_size=batch_size)
    
    assert embeddings.shape == (2, 384)
    assert embeddings.dtype == np.float32
    
    model.encode.assert_called_once_with(
        texts,
        batch_size=batch_size,
        convert_to_numpy=True,
    )
    
def test_generate_embeddings_rejects_invalid_model_output():
    model = Mock()
    
    model.encode.return_value = np.zeros(
        (2, 768),
        dtype=np.float32,
    )
    
    texts = ["Hello", "World"]
    
    with pytest.raises(ValueError):
        generate_embeddings(model,texts)