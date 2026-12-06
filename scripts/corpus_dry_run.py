"""Extract and chunk every file in a corpus manifest without touching a database.

Run with: python -m scripts.corpus_dry_run <path/to/manifest.json> [--json out.json]

The manifest is a JSON file {"documents": [...]}, each entry giving `path`
(relative to the manifest), `document_id`, `title`, `source_type` and
`collection`. This script only reads files and prints counts and warnings; it
imports no database code and prints no document text.

Exit status: 0 if every entry was extracted, 1 if any entry failed, 2 if the
manifest itself cannot be used.
"""

import argparse
import json
import zipfile
from collections import Counter
from pathlib import Path

import openpyxl
import pymupdf

from aipm_rag.extraction import extract_document
from aipm_rag.ingestion import chunk_documents, validate_chunks

CHUNK_SIZE = 300
OVERLAP = 50

# A document this short is probably a near-empty form or a failed extraction.
LOW_WORD_COUNT = 80


def docx_warnings(path: Path) -> list[str]:
    """Content the Word extractor does not read."""

    warnings = []

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        body = archive.read("word/document.xml").decode("utf-8", "ignore")

        if "<w:txbxContent" in body:
            warnings.append(f"{body.count('<w:txbxContent')} text boxes not extracted")

        nested = body.count("<w:tc>") and "<w:tbl>" in body.split("<w:tc>", 1)[-1]
        if nested and _has_nested_table(body):
            warnings.append("nested tables not extracted")

        for part, label in (("header", "header"), ("footer", "footer")):
            with_text = [
                name
                for name in names
                if name.startswith(f"word/{part}")
                and "<w:t" in archive.read(name).decode("utf-8", "ignore")
            ]
            if with_text:
                warnings.append(f"{label} text not extracted")

        for part in ("footnotes", "endnotes", "comments"):
            name = f"word/{part}.xml"
            if name in names:
                text_runs = archive.read(name).decode("utf-8", "ignore").count("<w:t")
                # Word always writes two empty separator notes.
                if text_runs > 0 and part == "comments" or text_runs > 2:
                    warnings.append(f"{part} not extracted")

        images = [name for name in names if name.startswith("word/media/")]
        if images:
            warnings.append(f"{len(images)} images (no text read from them)")

    return warnings


def _has_nested_table(body: str) -> bool:
    depth = 0

    for token in body.replace("<w:tbl>", "\x00<").replace("</w:tbl>", "\x01<").split("<"):
        if token.startswith("\x00"):
            depth += 1
            if depth > 1:
                return True
        elif token.startswith("\x01"):
            depth -= 1

    return False


def xlsx_warnings(path: Path) -> list[str]:
    warnings = []

    formulas = openpyxl.load_workbook(path, read_only=True, data_only=False)
    values = openpyxl.load_workbook(path, read_only=True, data_only=True)

    try:
        formula_cells = 0
        uncalculated = 0

        for sheet in formulas.worksheets:
            value_rows = values[sheet.title].iter_rows(values_only=True)

            for formula_row, value_row in zip(sheet.iter_rows(values_only=True), value_rows):
                for formula, value in zip(formula_row, value_row):
                    if isinstance(formula, str) and formula.startswith("="):
                        formula_cells += 1
                        uncalculated += value is None

        if uncalculated:
            warnings.append(
                f"{uncalculated} of {formula_cells} formula cells have no "
                "calculated value and are skipped"
            )

        hidden = [s.title for s in formulas.worksheets if s.sheet_state != "visible"]
        if hidden:
            warnings.append(f"{len(hidden)} hidden sheets included")

        if formulas.chartsheets:
            warnings.append(f"{len(formulas.chartsheets)} chart sheets skipped")
    finally:
        formulas.close()
        values.close()

    return warnings


def pdf_warnings(path: Path) -> list[str]:
    warnings = []

    with pymupdf.open(path) as pdf:
        without_text = sum(1 for page in pdf if not page.get_text().strip())
        with_images = sum(1 for page in pdf if page.get_images())

        if without_text:
            warnings.append(f"{without_text} of {len(pdf)} pages have no text")
        if with_images:
            warnings.append(f"{with_images} pages contain images (no OCR)")

    return warnings


FORMAT_WARNINGS = {".docx": docx_warnings, ".xlsx": xlsx_warnings, ".pdf": pdf_warnings}


REQUIRED_KEYS = ("path", "document_id", "title", "source_type", "collection")


def malformed_entry_report(position: int, entry) -> dict | None:
    """A failure report for an entry the dry run cannot read, else None."""

    if not isinstance(entry, dict):
        problem = "is not an object"
    else:
        bad = [
            key
            for key in REQUIRED_KEYS
            if not isinstance(entry.get(key), str) or not entry[key].strip()
        ]
        problem = f"missing or not text: {', '.join(bad)}" if bad else None

    if problem is None:
        return None

    document_id = entry.get("document_id") if isinstance(entry, dict) else None

    return {
        "document_id": document_id if isinstance(document_id, str) and document_id.strip() else f"(entry {position})",
        "title": "",
        "source_type": "",
        "collection": "",
        "file_type": "",
        "sections": 0,
        "empty_sections": 0,
        "chunks": 0,
        "words": 0,
        "warnings": [],
        "failure": f"malformed manifest entry {position}: {problem}",
    }


def inspect_document(root: Path, entry: dict) -> dict:
    path = root / entry["path"]
    report = {
        "document_id": entry["document_id"],
        "title": entry["title"],
        "source_type": entry["source_type"],
        "collection": entry["collection"],
        "file_type": path.suffix.lower().lstrip("."),
        "sections": 0,
        "empty_sections": 0,
        "chunks": 0,
        "words": 0,
        "warnings": [],
        "failure": None,
    }

    try:
        sections = extract_document(path)

        for section in sections:
            chunks = chunk_documents(section, chunk_size=CHUNK_SIZE, overlap=OVERLAP)
            validate_chunks(section, chunks, CHUNK_SIZE, OVERLAP)

            report["chunks"] += len(chunks)
            report["words"] += len(section.text.split())
            report["empty_sections"] += not section.text.strip()

        report["sections"] = len(sections)
        report["warnings"] = FORMAT_WARNINGS[path.suffix.lower()](path)

        if report["empty_sections"]:
            report["warnings"].insert(
                0, f"{report['empty_sections']} of {len(sections)} sections are empty"
            )
        if report["words"] < LOW_WORD_COUNT:
            report["warnings"].insert(0, f"only {report['words']} words extracted")

    except Exception as error:  # a dry run reports every failure, it never stops
        report["failure"] = f"{type(error).__name__}: {error}"

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--json", type=Path, help="also write the report as JSON")
    arguments = parser.parse_args(argv)

    root = arguments.manifest.parent

    try:
        manifest = json.loads(arguments.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"Manifest cannot be read: {error}")
        return 2

    entries = manifest.get("documents") if isinstance(manifest, dict) else None

    if not isinstance(entries, list) or not entries:
        print('Manifest is invalid: expected {"documents": [...]} with at least one entry')
        return 2

    reports = []
    seen_ids = set()

    for position, entry in enumerate(entries, start=1):
        report = malformed_entry_report(position, entry)

        if report is None and entry["document_id"] in seen_ids:
            report = malformed_entry_report(position, {})
            report["document_id"] = entry["document_id"]
            report["failure"] = f"duplicate document_id in manifest entry {position}"

        if report is None:
            seen_ids.add(entry["document_id"])
            report = inspect_document(root, entry)

        reports.append(report)

    for report in reports:
        status = "FAILED" if report["failure"] else "ok"
        print(
            f"{status:6} {report['document_id']:<58} {report['file_type']:<5}"
            f"{report['source_type']:<9} {report['collection']:<8}"
            f"sections={report['sections']:<3} chunks={report['chunks']:<4}"
            f"words={report['words']}"
        )
        for note in [report["failure"]] if report["failure"] else report["warnings"]:
            print(f"         - {note}")

    extracted = [r for r in reports if not r["failure"]]
    chunk_counts = sorted(r["chunks"] for r in extracted)

    print(f"\nFiles in manifest:   {len(reports)}")
    print(f"Extracted:           {len(extracted)}")
    print(f"Failures:            {len(reports) - len(extracted)}")
    print(f"Total sections:      {sum(r['sections'] for r in extracted)}")
    print(f"Total chunks:        {sum(chunk_counts)}")
    print(f"Total words:         {sum(r['words'] for r in extracted)}")
    if chunk_counts:
        print(
            f"Chunks per document: min {chunk_counts[0]}, "
            f"median {chunk_counts[len(chunk_counts) // 2]}, max {chunk_counts[-1]}"
        )

    if arguments.json:
        arguments.json.write_text(json.dumps(reports, indent=2, ensure_ascii=False) + "\n")

    return 1 if len(extracted) < len(reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
