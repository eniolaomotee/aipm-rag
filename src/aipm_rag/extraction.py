"""Text extraction for Word and Excel files, and a dispatcher by file type.

Every extractor returns a list of `Document` sections. Chunks never cross a
section, and `Document.page` says where the section sits in the file:

- PDF:  one section per page; `page` is the page number.
- XLSX: one section per sheet; `page` is the sheet position, starting at 1.
- DOCX: one section for the whole file; `page` is None, because a Word file
  has no fixed pages.
"""

from datetime import date, datetime, time
from pathlib import Path

import docx
import openpyxl
from docx.table import Table

from aipm_rag.ingestion import extract_pdf
from aipm_rag.models import Document

MAX_HEADING_LEVEL = 4
CELL_SEPARATOR = " | "


def _heading_level(paragraph) -> int | None:
    """Return 1-4 for a title or heading paragraph, otherwise None."""

    style_name = (paragraph.style.name or "") if paragraph.style is not None else ""

    if style_name == "Title":
        return 1

    if not style_name.startswith("Heading"):
        return None

    suffix = style_name.removeprefix("Heading").strip()
    level = int(suffix) if suffix.isdigit() else 1

    return max(1, min(level, MAX_HEADING_LEVEL))


def _table_lines(table: Table) -> list[str]:
    """One line per row. A merged cell is reported once, at its first position.

    python-docx returns a merged cell once for every grid position it covers,
    each time wrapping the same underlying XML element. Repeats are recognised
    by that element, never by text, so separate cells that happen to hold the
    same value are all kept.
    """

    lines = []
    # Elements hash and compare by identity. Holding the elements themselves,
    # rather than their ids, keeps that identity valid for the whole table.
    seen_elements = set()

    for row in table.rows:
        cells = []

        for cell in row.cells:
            element = cell._tc

            if element in seen_elements:
                continue

            seen_elements.add(element)

            text = " ".join(cell.text.split())

            if text:
                cells.append(text)

        if cells:
            lines.append(CELL_SEPARATOR.join(cells))

    return lines


def extract_docx(docx_path: str | Path) -> list[Document]:
    """Extract a Word file as a single section, in reading order.

    Headings become Markdown-style `#` lines and each table row becomes one
    line with cells joined by " | "; a merged cell appears once. Headers, footers, footnotes, comments and
    text boxes are not extracted.
    """

    source = str(docx_path)
    lines = []

    for block in docx.Document(source).iter_inner_content():
        if isinstance(block, Table):
            lines.extend(_table_lines(block))
            continue

        text = block.text.strip()

        if not text:
            continue

        level = _heading_level(block)
        lines.append(f"{'#' * level} {text}" if level else text)

    if not lines:
        raise ValueError("DOCX contains no extractable text")

    return [Document(source=source, page=None, text="\n".join(lines))]


def _cell_text(value) -> str:
    if value is None:
        return ""

    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    if isinstance(value, datetime):
        if value.time() == time(0):
            return value.date().isoformat()

        return value.isoformat(sep=" ")

    if isinstance(value, (date, time)):
        return value.isoformat()

    return " ".join(str(value).split())


def extract_xlsx(xlsx_path: str | Path) -> list[Document]:
    """Extract an Excel workbook as one section per worksheet.

    A sheet's text is a `## <sheet name>` line followed by one line per
    non-empty row, with non-empty cells joined by " | ". Formulas contribute
    the value Excel last calculated. A sheet with no values gives an empty
    section, so sheet positions stay aligned with the workbook.
    """

    source = str(xlsx_path)
    documents = []

    workbook = openpyxl.load_workbook(source, read_only=True, data_only=True)

    try:
        for position, sheet in enumerate(workbook.worksheets, start=1):
            lines = []

            for row in sheet.iter_rows(values_only=True):
                cells = [text for text in map(_cell_text, row) if text]

                if cells:
                    lines.append(CELL_SEPARATOR.join(cells))

            text = "\n".join([f"## {sheet.title}", *lines]) if lines else ""

            documents.append(Document(source=source, page=position, text=text))
    finally:
        workbook.close()

    if not any(document.text for document in documents):
        raise ValueError("XLSX contains no extractable text")

    return documents


EXTRACTORS = {
    ".pdf": extract_pdf,
    ".docx": extract_docx,
    ".xlsx": extract_xlsx,
}


def extract_document(path: str | Path) -> list[Document]:
    """Extract a file with the extractor for its extension."""

    suffix = Path(path).suffix.lower()
    extractor = EXTRACTORS.get(suffix)

    if extractor is None:
        supported = ", ".join(sorted(EXTRACTORS))
        raise ValueError(
            f"Unsupported file type '{suffix}'. Supported types: {supported}"
        )

    return extractor(path)
