import pymupdf

from aipm_rag.ingestion import process_pdf

def create_test_pdf(path, text):
    """ Create a pdf file for testing"""
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72,72), text)
        pdf.save(path)
        
def test_process_pdf_creates_version_and_chunks(tmp_path):
    pdf_path = tmp_path / "guide.pdf"
    create_test_pdf(pdf_path, "Project Management fundamentals")
    
    
    existing_versions = []
    
    version, created, documents, chunks = process_pdf(
        pdf_path=str(pdf_path),
        document_id="doc-001",
        existing_versions=existing_versions,
    )
    
    assert created is True
    assert version.version_number == 1
    assert len(documents) ==1 
    assert len(chunks) > 0
    assert existing_versions == [version]
    
def test_process_pdf_skips_unchanged_file(tmp_path):
    pdf_path = tmp_path / "guide.pdf"
    create_test_pdf(pdf_path, "Project Management fundamentals")

    existing_versions = []
    
    first_version, first_created, _, _ = process_pdf(
        pdf_path=str(pdf_path),
        document_id="doc-001",
        existing_versions=existing_versions,
    )
    
    second_version, second_created, documents, chunks = process_pdf(
        pdf_path=str(pdf_path),
        document_id="doc-001",
        existing_versions=existing_versions,
    )
    
    assert first_created is True
    assert second_created is False
    assert second_version is first_version
    assert documents == []
    assert chunks == []
    assert len(existing_versions) == 1
    
def test_process_pdf_creates_new_version_when_file_changes(tmp_path):
    pdf_path = tmp_path / "guide.pdf"
    create_test_pdf(pdf_path, "Original Project Management fundamentals")
    
    existing_versions = []
    
    first_version, _, _, _ = process_pdf(
        pdf_path= str(pdf_path),
        document_id="doc-001",
        existing_versions=existing_versions,
    )
    
    # Replace the PDF with different content.
    create_test_pdf(pdf_path, "Updated project management guidance")
    
    second_version, created, documents, chunks = process_pdf(
        pdf_path=str(pdf_path),
        document_id="doc-001",
        existing_versions=existing_versions,
    )
    
    assert created is True
    assert second_version.version_id != first_version.version_id
    assert second_version.version_number == 2
    assert second_version.content_hash != first_version.content_hash
    assert len(documents) == 1
    assert len(chunks) > 0
    assert len(existing_versions) == 2