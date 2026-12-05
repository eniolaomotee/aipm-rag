import pymupdf

from aipm_rag.identity import get_or_create_document_version
from aipm_rag.models import Chunk, Document, DocumentVersion


def extract_pdf(pdf_path: str) -> list[Document]:
    source = str(pdf_path)
    documents = []
    
    with pymupdf.open(pdf_path) as pdf:
        expected_page_count = len(pdf)
        
        for page_number, page in enumerate(pdf, start=1):
            text = page.get_text()
            
            documents.append(
                Document(
                    source=source,
                    page=page_number,
                    text=text,
                )
            )
        
               
    validate_documents(
        documents=documents, 
        source=source, 
        expected_page_count=expected_page_count)
    
    # reject the entire pdf only when no page contains extractable text.
    if not any(document.text.strip() for document in documents):
        raise ValueError("PDF contains no extractable text")
    return documents


def chunk_documents(document: Document, chunk_size: int = 300, overlap: int = 50) -> list[Chunk]:
    words = document.text.split()
    
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be non-negative and smaller than chunk size")
    
    
    step_size = chunk_size - overlap
    
    chunks = []
    for chunk_number, start in enumerate(range(0, len(words), step_size), start=1):
        chunk_words = words[start:start + chunk_size]
        chunk_text = " ".join(chunk_words)
        
        if not chunk_text:
            continue
        
        # A section without a page (a Word file) has no page part in its ID.
        if document.page is None:
            chunk_id = f"chunk-{chunk_number:03d}"
        else:
            chunk_id = f"page-{document.page:03d}-chunk-{chunk_number:03d}"
        chunk = Chunk(
            chunk_id=chunk_id,
            source=document.source,
            page=document.page,
            text=chunk_text
        )
        
        chunks.append(chunk)
        if start + chunk_size >= len(words):
            break
        
    return chunks
    

# Validate chunks and throw error when necessary
def validate_chunks(document: Document, chunks: list[Chunk], chunk_size: int, overlap: int = 0) -> None:
    """ Raise a value error if the chunk output is structually invalid"""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be non-negative and be smaller than chunk size")
            
    seen_ids = set()
    
    for chunk in chunks:
        if not chunk.text.strip():
            raise ValueError("chunk text must not be empty")
        
        if chunk.source != document.source:
            raise ValueError("chunk page does not match document")
        
        if chunk.page != document.page:
            raise ValueError("chunk page does not match document")
        
        if chunk.chunk_id in seen_ids:
            raise ValueError("chunk IDs must be unique")
        
        seen_ids.add(chunk.chunk_id)
        
        if len(chunk.text.split()) > chunk_size:
            raise ValueError("chunk exceeds configured chunk size")
        
       
    original_words = document.text.split()
    reconstructed_words = []
        
    for index, chunk in enumerate(chunks):
        chunk_words = chunk.text.split()
            
        if index == 0:
            reconstructed_words.extend(chunk_words)
        else:
            reconstructed_words.extend(chunk_words[overlap:])
        
    if reconstructed_words != original_words:
        raise ValueError("chunk output is incomplete or does not match expected chunking")
        
def validate_documents(
    documents: list[Document],
    source:str, 
    expected_page_count:int,
    ) -> None:
    if expected_page_count < 0 :
        raise ValueError("expected_page_count must never be negative")
    if len(documents) != expected_page_count:
        raise ValueError("document count does not match PDF page count")
    
    for expected_page, document in enumerate(documents, start=1):
        if document.source != source:
            raise ValueError("document source does not match expected source")
        
        if document.page != expected_page:
            raise ValueError("document page numbers must be sequential")
        
        if not isinstance(document.text, str):
            raise ValueError("document must be a string")
        
def process_pdf(
    pdf_path: str,
    document_id: str,
    existing_versions: list[DocumentVersion],
    chunk_size: int = 300,
    overlap: int = 50,
    ) -> tuple[DocumentVersion, bool, list[Document], list[Chunk]]:
    "Identify, version, extract and chunk a PDF"
    
    version,created = get_or_create_document_version(document_id=document_id,file_path=pdf_path,existing_versions=existing_versions)
    
    # If the same logical document and file content already exist
    if not created:
        return version, False, [], []
    
    documents = extract_pdf(pdf_path=pdf_path)
    
    all_chunks = []
    
    for document in documents:
        chunks = chunk_documents(
            document=document,
            chunk_size=chunk_size,
            overlap=overlap,
        )
        
        validate_chunks(
            document=document,
            chunks=chunks,
            chunk_size=chunk_size,
            overlap=overlap,
        )
        
        all_chunks.extend(chunks)
        
    # register the version only after processing succeds
    existing_versions.append(version)
    
    return version, True, documents, all_chunks