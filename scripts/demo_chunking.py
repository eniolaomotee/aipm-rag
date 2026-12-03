from aipm_rag.ingestion import chunk_document
from aipm_rag.models import Document

documents = [
    Document(
    source="sample.pdf",
    page=2,
    text="A B C D E F G H I J",
),
    Document(
        source="sample.pdf",
        page=3,
        text="K L M N O P Q R S T",
    )

]
for document in documents:
    chunks = chunk_document(document=document, chunk_size=4, overlap=1)
    for i, chunk in enumerate(chunks, start=1):
        print(f"Chunk {i}")
        print(f"ID: {chunk.chunk_id}")
        print(f"text: {chunk.text}")
        print()
    
    
