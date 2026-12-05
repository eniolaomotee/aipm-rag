"""Tests for Word and Excel extraction. Files are generated, never real documents."""

from datetime import date, datetime

import docx
import openpyxl
import pymupdf
import pytest

from aipm_rag.extraction import (
    extract_document,
    extract_docx,
    extract_xlsx,
)
from aipm_rag.ingestion import chunk_documents, validate_chunks
from aipm_rag.models import Document


# --- DOCX ----------------------------------------------------------------------


def test_extract_docx_returns_one_section_without_a_page(tmp_path):
    path = tmp_path / "plan.docx"
    document = docx.Document()
    document.add_paragraph("First paragraph.")
    document.add_paragraph("Second paragraph.")
    document.save(path)

    documents = extract_docx(path)

    assert documents == [
        Document(
            source=str(path),
            page=None,
            text="First paragraph.\nSecond paragraph.",
        )
    ]


def test_extract_docx_marks_headings_and_caps_their_depth(tmp_path):
    path = tmp_path / "headings.docx"
    document = docx.Document()
    document.add_heading("Project Charter", level=0)  # the Title style
    document.add_heading("Scope", level=1)
    document.add_heading("In scope", level=2)
    document.add_heading("Very deep heading", level=6)
    document.add_paragraph("Body text.")
    document.save(path)

    assert extract_docx(path)[0].text.split("\n") == [
        "# Project Charter",
        "# Scope",
        "## In scope",
        "#### Very deep heading",
        "Body text.",
    ]


def test_extract_docx_keeps_paragraphs_and_tables_in_reading_order(tmp_path):
    path = tmp_path / "table.docx"
    document = docx.Document()
    document.add_paragraph("Before the table.")

    table = document.add_table(rows=2, cols=3)
    for row, values in zip(
        table.rows, [("Risk", "Owner", "Status"), ("Late delivery", "Ada", "Open")]
    ):
        for cell, value in zip(row.cells, values):
            cell.text = value

    document.add_paragraph("After the table.")
    document.save(path)

    assert extract_docx(path)[0].text.split("\n") == [
        "Before the table.",
        "Risk | Owner | Status",
        "Late delivery | Ada | Open",
        "After the table.",
    ]


def test_extract_docx_reports_merged_cells_once_and_skips_empty_cells(tmp_path):
    path = tmp_path / "merged.docx"
    document = docx.Document()

    table = document.add_table(rows=3, cols=3)
    table.cell(0, 0).merge(table.cell(0, 2)).text = "Merged heading"
    table.cell(1, 0).text = "Only first"
    table.cell(1, 2).text = "and third"
    # Row 2 is left completely empty.
    document.save(path)

    assert extract_docx(path)[0].text.split("\n") == [
        "Merged heading",
        "Only first | and third",
    ]


def write_table(path, rows) -> None:
    document = docx.Document()
    table = document.add_table(rows=len(rows), cols=len(rows[0]))

    for table_row, values in zip(table.rows, rows):
        for cell, value in zip(table_row.cells, values):
            cell.text = value

    document.save(path)


def test_extract_docx_keeps_adjacent_cells_with_identical_text(tmp_path):
    path = tmp_path / "status.docx"
    write_table(
        path,
        [
            ("Open", "Open", "Closed"),
            ("Yes", "Yes", "Yes"),
        ],
    )

    assert extract_docx(path)[0].text.split("\n") == [
        "Open | Open | Closed",
        "Yes | Yes | Yes",
    ]


def test_extract_docx_keeps_identical_values_separated_by_an_empty_cell(tmp_path):
    path = tmp_path / "gap.docx"
    write_table(path, [("Open", "", "Open"), ("", "Done", "Done")])

    assert extract_docx(path)[0].text.split("\n") == [
        "Open | Open",
        "Done | Done",
    ]


def test_extract_docx_reports_a_merged_cell_once_next_to_identical_text(tmp_path):
    path = tmp_path / "merged-and-equal.docx"
    document = docx.Document()

    table = document.add_table(rows=2, cols=4)
    # Columns 0-1 are one merged cell; column 2 is a separate cell that
    # happens to hold the same text.
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Open"
    table.cell(0, 2).text = "Open"
    table.cell(0, 3).text = "Closed"
    for cell, value in zip(table.rows[1].cells, ("a", "a", "b", "b")):
        cell.text = value
    document.save(path)

    assert extract_docx(path)[0].text.split("\n") == [
        "Open | Open | Closed",
        "a | a | b | b",
    ]


def test_extract_docx_reports_a_vertically_merged_cell_once(tmp_path):
    path = tmp_path / "vertical.docx"
    document = docx.Document()

    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).merge(table.cell(2, 0)).text = "Phase 1"
    for row, value in enumerate(("Plan", "Plan", "Review")):
        table.cell(row, 1).text = value
    document.save(path)

    assert extract_docx(path)[0].text.split("\n") == [
        "Phase 1 | Plan",
        "Plan",
        "Review",
    ]


def test_extract_docx_skips_blank_paragraphs(tmp_path):
    path = tmp_path / "blanks.docx"
    document = docx.Document()
    document.add_paragraph("")
    document.add_paragraph("   ")
    document.add_paragraph("  Real text.  ")
    document.add_paragraph("")
    document.save(path)

    assert extract_docx(path)[0].text == "Real text."


def test_extract_docx_rejects_a_file_with_no_text(tmp_path):
    path = tmp_path / "empty.docx"
    document = docx.Document()
    document.add_paragraph("   ")
    document.save(path)

    with pytest.raises(ValueError, match="DOCX contains no extractable text"):
        extract_docx(path)


# --- XLSX ----------------------------------------------------------------------


def test_extract_xlsx_returns_one_section_per_sheet_with_its_position(tmp_path):
    path = tmp_path / "register.xlsx"
    workbook = openpyxl.Workbook()

    risks = workbook.active
    risks.title = "Risks"
    risks.append(["Risk", "Owner"])
    risks.append(["Late delivery", "Ada"])

    issues = workbook.create_sheet("Issues")
    issues.append(["Issue", "Raised"])

    workbook.save(path)

    assert extract_xlsx(path) == [
        Document(
            source=str(path),
            page=1,
            text="## Risks\nRisk | Owner\nLate delivery | Ada",
        ),
        Document(source=str(path), page=2, text="## Issues\nIssue | Raised"),
    ]


def test_extract_xlsx_keeps_sheet_positions_when_a_sheet_is_empty(tmp_path):
    path = tmp_path / "gaps.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.title = "Cover"
    workbook.active.append(["Budget tracker"])
    workbook.create_sheet("Blank")
    workbook.create_sheet("Data").append(["Item", "Cost"])
    workbook.save(path)

    documents = extract_xlsx(path)

    assert [document.page for document in documents] == [1, 2, 3]
    assert documents[1].text == ""
    assert documents[2].text == "## Data\nItem | Cost"


def test_extract_xlsx_skips_empty_rows_and_cells(tmp_path):
    path = tmp_path / "sparse.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Sparse"
    sheet["B2"] = "left"
    sheet["D2"] = "right"
    sheet["A5"] = "  padded\nvalue  "
    workbook.save(path)

    assert extract_xlsx(path)[0].text == "## Sparse\nleft | right\npadded value"


def test_extract_xlsx_formats_numbers_dates_and_booleans(tmp_path):
    path = tmp_path / "types.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Types"
    sheet.append([3, 3.0, 2.5, True, False, 0])
    sheet.append([date(2026, 3, 1), datetime(2026, 3, 1), datetime(2026, 3, 1, 9, 30)])
    workbook.save(path)

    assert extract_xlsx(path)[0].text.split("\n") == [
        "## Types",
        "3 | 3 | 2.5 | TRUE | FALSE | 0",
        "2026-03-01 | 2026-03-01 | 2026-03-01 09:30:00",
    ]


def test_extract_xlsx_rejects_a_workbook_with_no_values(tmp_path):
    path = tmp_path / "empty.xlsx"
    workbook = openpyxl.Workbook()
    workbook.create_sheet("Also empty")
    workbook.save(path)

    with pytest.raises(ValueError, match="XLSX contains no extractable text"):
        extract_xlsx(path)


# --- Dispatch ------------------------------------------------------------------


def test_extract_document_chooses_the_extractor_by_extension(tmp_path):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "PDF text")
        pdf.save(tmp_path / "a.pdf")

    word = docx.Document()
    word.add_paragraph("Word text")
    word.save(tmp_path / "b.DOCX")

    workbook = openpyxl.Workbook()
    workbook.active.append(["Excel text"])
    workbook.save(tmp_path / "c.xlsx")

    pdf_sections = extract_document(tmp_path / "a.pdf")
    docx_sections = extract_document(tmp_path / "b.DOCX")
    xlsx_sections = extract_document(tmp_path / "c.xlsx")

    assert pdf_sections[0].page == 1 and "PDF text" in pdf_sections[0].text
    assert docx_sections[0].page is None and docx_sections[0].text == "Word text"
    assert xlsx_sections[0].page == 1 and "Excel text" in xlsx_sections[0].text


@pytest.mark.parametrize("name", ["notes.txt", "old.doc", "old.xls", "no_extension"])
def test_extract_document_rejects_unsupported_types(tmp_path, name):
    with pytest.raises(ValueError, match="Unsupported file type"):
        extract_document(tmp_path / name)


# --- Chunking sections from these files ------------------------------------------


def test_docx_section_chunks_have_no_page_and_cover_the_whole_text(tmp_path):
    path = tmp_path / "long.docx"
    word = docx.Document()
    word.add_heading("Long document", level=1)
    for number in range(40):
        word.add_paragraph(f"Sentence number {number} has several words in it.")
    word.save(path)

    (section,) = extract_docx(path)
    chunks = chunk_documents(section, chunk_size=50, overlap=10)

    assert len(chunks) > 1
    assert all(chunk.page is None for chunk in chunks)
    assert [chunk.chunk_id for chunk in chunks[:2]] == ["chunk-001", "chunk-002"]

    # Raises if the chunks do not reproduce the section's text.
    validate_chunks(section, chunks, chunk_size=50, overlap=10)


def test_xlsx_chunks_carry_their_sheet_position_and_never_cross_sheets(tmp_path):
    path = tmp_path / "two-sheets.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.title = "First"
    workbook.active.append(["alpha", "beta"])
    workbook.create_sheet("Second").append(["gamma", "delta"])
    workbook.save(path)

    chunks = [
        chunk
        for section in extract_xlsx(path)
        for chunk in chunk_documents(section)
    ]

    assert [(chunk.page, chunk.chunk_id) for chunk in chunks] == [
        (1, "page-001-chunk-001"),
        (2, "page-002-chunk-001"),
    ]
    assert "alpha" in chunks[0].text and "gamma" not in chunks[0].text
    assert "gamma" in chunks[1].text and "alpha" not in chunks[1].text
