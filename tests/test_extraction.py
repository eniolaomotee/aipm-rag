from unittest.mock import patch

import aipm_rag.ingestion as ingestion
import pymupdf
import pytest

def test_extract_pdf_validates_extracted_documents(tmp_path):
    pdf_path = tmp_path / "sample.pdf"
    
    with ingestion.pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72,72), "Hello PDF")
        pdf.save(str(pdf_path))
        
    with patch(
        "aipm_rag.ingestion.validate_documents",
        wraps=ingestion.validate_documents,
    ) as mock_validate:
        documents = ingestion.extract_pdf(str(pdf_path))
    
    mock_validate.assert_called_once_with(
        documents=documents,
        source=str(pdf_path),
        expected_page_count=1,
    )
    
    assert len(documents) == 1
    assert documents[0].page == 1
    assert "Hello PDF" in documents[0].text
    

def test_extract_pdf_preserves_page_numbers_and_empty_pages(tmp_path):
    pdf_path = tmp_path / "multi-page.pdf"
    
    with ingestion.pymupdf.open() as pdf:
        first_page = pdf.new_page()
        first_page.insert_text((72,72), "First page")
        
        pdf.new_page()
        
        third_page = pdf.new_page()
        third_page.insert_text((72,72), "Third page")
        
        pdf.save(str(pdf_path))
        
    documents = ingestion.extract_pdf(str(pdf_path))
    
    assert len(documents) == 3
    assert documents[0].page == 1
    assert "First page" in documents[0].text
    
    assert documents[1].page == 2
    assert documents[1].text.strip() == ""

    assert documents[2].page == 3
    assert "Third page" in documents[2].text
 
        
    

def test_extract_pdf_preserves_blank_pages(tmp_path):
    pdf_path = tmp_path / "blank_middle_page.pdf"

    with pymupdf.open() as pdf:
        first_page = pdf.new_page()
        first_page.insert_text((72, 72), "First page content.")

        pdf.new_page()  # Deliberately blank.

        third_page = pdf.new_page()
        third_page.insert_text((72, 72), "Third page content.")

        pdf.save(pdf_path)

    documents = ingestion.extract_pdf(str(pdf_path))

    assert len(documents) == 3
    assert [document.page for document in documents] == [1, 2, 3]

    assert documents[0].text.strip() == "First page content."
    assert documents[1].text.strip() == ""
    assert documents[2].text.strip() == "Third page content."


def test_chunking_blank_page_returns_no_chunks(tmp_path):
    pdf_path = tmp_path / "blank_page.pdf"

    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(pdf_path)

    documents = ingestion.extract_pdf(str(pdf_path))

    blank_page = documents[0]

    chunks = ingestion.chunk_documents(blank_page)

    assert blank_page.page == 1
    assert chunks == []


def test_extract_pdf_rejects_entirely_empty_document(tmp_path):
    pdf_path = tmp_path / "empty_document.pdf"

    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(pdf_path)

    with pytest.raises(ValueError, match="no extractable text"):
        ingestion.extract_pdf(str(pdf_path))



def test_chunking_blank_page_returns_no_chunks(tmp_path):
    pdf_path = tmp_path / "blank_middle_page.pdf"

    with pymupdf.open() as pdf:
        first_page = pdf.new_page()
        first_page.insert_text((72, 72), "First page content.")

        pdf.new_page()

        third_page = pdf.new_page()
        third_page.insert_text((72, 72), "Third page content.")

        pdf.save(pdf_path)

    documents = ingestion.extract_pdf(str(pdf_path))

    blank_page = documents[1]
    chunks = ingestion.chunk_documents(blank_page)

    assert blank_page.page == 2
    assert chunks == []
