from aipm_rag.ingestion import chunk_document, extract_pdf

pdf_path = "/Users/Apple/Downloads/Hands-On Large Language Models_ Language Understanding.pdf"

documents = extract_pdf(pdf_path=pdf_path)

all_chunks = []

for document in documents:
    chunk = chunk_document(document=document)
    all_chunks.extend(chunk)
    
print(f"pages extracted: {len(documents)}")
print(f"Total chunks created: {len(all_chunks)}")

print("\nFirst 3 chunks")

for i, chunk in enumerate(all_chunks[:3], start=1):
    print(f"\n chunk {i}")
    print(f"Source: {chunk.source}")
    print(f"Page: {chunk.page}")
    print(f"Characters: {len(chunk.text)}")
    print(f"Text Preview: {chunk.text[:200]}")


empty_pages  = [ doc for doc in documents if not doc.text.strip()]
short_chunks = [chunk for chunk in all_chunks if len(chunk.text.split()) < 50]

print(f"\n Pages with no extracted text: {len(empty_pages)}")
print(f"Chunks with fewer than 50 words: {len(short_chunks)}")


print("\n First 10 short chunks")
for chunk in short_chunks[:10]:
    print(
        f"Page {chunk.page}: "
        f"{len(chunk.text.split())} words -"
        f"{chunk.text[:100]!r}"
        
        )
    