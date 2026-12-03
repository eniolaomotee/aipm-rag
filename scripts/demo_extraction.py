from aipm_rag.ingestion import extract_pdf

documents = extract_pdf("/Users/Apple/Downloads/Hands-On Large Language Models_ Language Understanding.pdf")
empty_pages = [ doc for doc in documents if not doc.text.strip()]


print(f"Extracted {len(documents)} pages from the PDF.")
print(f"Pages with no extracted text: {len(empty_pages)}")

print(
    "Pages with no extracted text: ",
    [doc.page for doc in empty_pages]
)

for doc in documents:
    print(
        f"Source: {doc.source}, ",
        f"Page: {doc.page}",
        f"Characters: {len(doc.text)}",
    )