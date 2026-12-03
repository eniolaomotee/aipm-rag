from aipm_rag.models import Document

doc1 = Document(source="Book A", page=10, text="Risk identification")
doc2 = Document(source="Book B", page=20, text="Risk assessment")
doc3 = Document(source="Book C", page=30, text="Risk response planning")

documents = [doc1, doc2, doc3]
for doc in documents:
    print(f"Source: {doc.source}, Page: {doc.page}, Text: {doc.text}")
    


