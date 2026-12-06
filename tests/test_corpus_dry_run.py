"""Tests for scripts/corpus_dry_run.py. It uses no database."""

import json

import pytest

from conftest import write_pdf
from scripts import corpus_dry_run

CATS = "Cats purr when they are content. Felines sleep for most of the day."


def entry(path: str, document_id: str, **overrides) -> dict:
    values = {
        "path": path,
        "document_id": document_id,
        "title": document_id,
        "source_type": "general",
        "collection": "general",
    }
    return {**values, **overrides}


def write_manifest(root, entries):
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"documents": entries}))
    return manifest


@pytest.fixture
def root(tmp_path):
    write_pdf(tmp_path / "cats.pdf", CATS)
    write_pdf(tmp_path / "more.pdf", CATS)
    (tmp_path / "broken.pdf").write_text("this is not a PDF")
    return tmp_path


def test_all_documents_extracted_exits_zero(root, capsys):
    manifest = write_manifest(root, [entry("cats.pdf", "cats"), entry("more.pdf", "more")])

    assert corpus_dry_run.main([str(manifest)]) == 0

    output = capsys.readouterr().out
    assert "Extracted:           2" in output
    assert "Failures:            0" in output
    assert "purr" not in output


@pytest.mark.parametrize("path", ["broken.pdf", "missing.pdf", "notes.txt"])
def test_failed_document_exits_non_zero_and_the_rest_are_reported(root, capsys, path):
    manifest = write_manifest(root, [entry(path, "bad"), entry("cats.pdf", "cats")])

    assert corpus_dry_run.main([str(manifest)]) == 1

    output = capsys.readouterr().out
    assert "FAILED bad" in output
    assert "ok     cats" in output
    assert "Failures:            1" in output


@pytest.mark.parametrize(
    ("bad_entry", "problem"),
    [
        ({"document_id": "bad", "title": "No path"}, "missing or not text: path, source_type, collection"),
        (entry("cats.pdf", "bad", title=None), "missing or not text: title"),
        (entry("cats.pdf", "bad", collection=3), "missing or not text: collection"),
        (entry("cats.pdf", ""), "missing or not text: document_id"),
        ("not an object", "is not an object"),
        (None, "is not an object"),
    ],
)
def test_malformed_entry_is_reported_without_stopping_the_run(root, capsys, tmp_path, bad_entry, problem):
    manifest = write_manifest(root, [entry("cats.pdf", "cats"), bad_entry, entry("more.pdf", "more")])
    report_path = tmp_path / "report.json"

    assert corpus_dry_run.main([str(manifest), "--json", str(report_path)]) == 1

    output = capsys.readouterr().out
    assert f"malformed manifest entry 2: {problem}" in output
    assert "ok     cats" in output
    assert "ok     more" in output
    assert "Files in manifest:   3" in output
    assert "Failures:            1" in output

    report = json.loads(report_path.read_text())
    assert [bool(item["failure"]) for item in report] == [False, True, False]


def test_duplicate_document_id_is_reported_as_a_failure(root, capsys):
    manifest = write_manifest(root, [entry("cats.pdf", "cats"), entry("more.pdf", "cats")])

    assert corpus_dry_run.main([str(manifest)]) == 1
    assert "duplicate document_id in manifest entry 2" in capsys.readouterr().out


@pytest.mark.parametrize("content", ["not json", "[]", "{}", '{"documents": []}', '{"documents": 5}'])
def test_unusable_manifest_exits_with_a_message(tmp_path, capsys, content):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(content)

    assert corpus_dry_run.main([str(manifest)]) == 2
    assert "Manifest" in capsys.readouterr().out


def test_missing_manifest_exits_with_a_message(tmp_path, capsys):
    assert corpus_dry_run.main([str(tmp_path / "none.json")]) == 2
    assert "Manifest cannot be read" in capsys.readouterr().out
