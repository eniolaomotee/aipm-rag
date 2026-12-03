import pytest

from aipm_rag.ingestion import chunk_documents, validate_chunks, validate_documents
from aipm_rag.models import Chunk, Document


def test_chunk_document_creates_expected_chunk():
    document = Document(
        source="sample.pdf",
        page=2,
        text="A B C D E F G H I J"
    )
    
    chunks = chunk_documents(document, chunk_size=4, overlap=1)
    
    assert len(chunks) == 3
    assert chunks[0].text == "A B C D"
    assert chunks[1].text == "D E F G"
    assert chunks[2].text == "G H I J"
    
    
def test_chunk_document_rejects_nonpositive_chunk_size():
    document = Document(
        source="sample.pdf",
        page=2,
        text="A B C D"
    )
    with pytest.raises(ValueError, match="chunk_size must be positive"):
        chunk_documents(document, chunk_size=0, overlap=0)
        
def test_chunk_document_rejects_invalid_overlap():
    document = Document(
        source="sample.pdf",
        page=2,
        text="A B C D"
    )
    with pytest.raises(ValueError):
        chunk_documents(document, chunk_size=4, overlap=4)
        
        
def test_chunk_document_handles_empty_text():
    document = Document(
        source="sample.pdf",
        page=1,
        text="  ",
    )
    chunks = chunk_documents(document)
    
    assert chunks == []
    

def test_chunk_document_handles_text_shorter_than_chunk_size():
    document = Document(
        source="sample.pdf",
        page=1,
        text="A B C",
    )
    
    chunks = chunk_documents(document, chunk_size=4, overlap=1)
    
    assert len(chunks) == 1
    assert chunks[0].text == "A B C"
    assert chunks[0].chunk_id == "page-001-chunk-001"
    

def test_chunk_document_preserves_overlap():
    document = Document(
        source="sample.pdf",
        page=1,
        text="A B C D E F G H",
    )
    
    chunks = chunk_documents(document, chunk_size=4, overlap=1)
    assert chunks[0].text == "A B C D"
    assert chunks[1].text == "D E F G"
    assert chunks[2].text == "G H"
    
def test_different_chunk_configs_produce_different_chunks():
    document = Document(
        source="guide.pdf",
        page=1,
        text="A B C D E F G H I J"
    )
    
    small_chunks = chunk_documents(document,chunk_size=4,overlap=1)
    large_chunks = chunk_documents(document, chunk_size=6, overlap=1)
    
    assert len(small_chunks) != len(large_chunks)
    assert small_chunks[0].text != large_chunks[0].text
    
    
def test_validate_chunks_rejects_wrong_page():
    document = Document(
        source="guide.pdf",
        page=6,
        text="A B C D"
    )
    chunks = [
        Chunk(
            chunk_id="page-007-chunk-001",
            source="guide.pdf",
            page=7,
            text="A B C D"
            )]
    
    with pytest.raises(ValueError, match="chunk page does not match document"):
        validate_chunks(document,chunks,chunk_size=4)
        

def test_validate_chunks_rejects_duplicate_ids():
    document = Document(
        source="guide.pdf",
        page=1,
        text=" A B C D"
    )
    
    chunks = [
        Chunk("page-001-chunk-001", "guide.pdf", 1, "A B"),
        Chunk("page-001-chunk-001", "guide.pdf", 1, "C D"),
    ]
    
    with pytest.raises(ValueError, match="chunk IDs must be unique"):
        validate_chunks(document, chunks, chunk_size=4)

def test_validate_chunks_reject_missing_chunk():
    document = Document(
        source="guide.pdf",
        page=1,
        text="A B C D E F G H",
    )
    
    chunks = [
        Chunk("page-001-chunk-001", "guide.pdf", 1, "A B C D"),
        Chunk("page-001-chunk-002", "guide.pdf", 1, "D E F G"),
    ]
    
    with pytest.raises(ValueError, match="incomplete"):
        validate_chunks(document,chunks, chunk_size=4, overlap=1) 
        
        
def test_validate_chunks_accepts_empty_document():
    document = Document(
        source="guide.pdf",
        page=2,
        text="  \n  ",
    )
    
    chunks = chunk_documents(document,chunk_size=4,overlap=1)
    validate_chunks(document,chunks,chunk_size=4, overlap=1)
    
    
def test_validate_documents_accepts_valid_pages():
    documents = [
        Document("guide.pdf", 1, "Introduction"),
        Document("guide.pdf", 2, ""),
        Document("guide.pdf", 3, "Conclusion"),
    ]
    
    validate_documents(documents, source="guide.pdf",expected_page_count=3)
    

def test_validate_documents_rejects_missing_page():
    documents = [
        Document("guide.pdf", 1,"Introduction"),
        Document("guide.pdf", 3, "Conclusion"),
    ]
    
    with pytest.raises(ValueError, match="document count does not match PDF page count"):
        validate_documents(documents,"guide.pdf",3)
        
def test_validate_documents_reject_wrong_page_number():
    documents = [
        Document("guide.pdf", 1, "Introduction"),
        Document("guide.pdf", 3, "Conclusion"),
    ]
    
    with pytest.raises(ValueError, match="sequential"):
        validate_documents(documents,"guide.pdf",2)
        
def test_validate_documents_rejects_wrong_source():
    documents = [Document("other.pdf", 1, "Introduction")]
    
    with pytest.raises(ValueError, match="source"):
        validate_documents(documents,"guide.pdf",1) 