"""Tests for scripts/ingest_corpus.py, on aipm_rag_test with generated files."""

import json

import pytest
from conftest import FakeEmbeddingModel, write_pdf
from sqlalchemy import func, select
from test_ingestion_service import write_docx, write_xlsx

from aipm_rag.db_models import (
    ChunkDB,
    ChunkEmbeddingDB,
    DocumentVersionDB,
    SourceDocumentDB,
)
from scripts import ingest_corpus

TEST_DATABASE = "aipm_rag_test"

CATS = "Cats purr when they are content. Felines sleep for most of the day."
DOGS = "Dogs bark at strangers. Puppies chew on shoes and furniture."
PARROTS = "Parrots mimic human speech. Macaws live for many decades."
HELD = "Hamsters run on wheels at night."


class FailsOnDogs(FakeEmbeddingModel):
    """Fails while embedding one document, after its rows have been written."""

    def encode(self, texts, **kwargs):
        if any("Dogs" in text for text in texts):
            raise RuntimeError("embedding failed")
        return super().encode(texts, **kwargs)


def entry(path: str, document_id: str, **overrides) -> dict:
    values = {
        "path": path,
        "document_id": document_id,
        "title": f"Title of {document_id}",
        "source_type": "general",
        "collection": "general",
        "approved": True,
        "attribution": f"© Owner of {document_id}",
        "usage_conditions": "Source-stated terms: none. Project basis: test.",
        # Keys the script does not use are allowed.
        "rights_holder": "ignored",
    }
    return {**values, **overrides}


# Fingerprint of the reviewed approvals last recorded for each test corpus.
FINGERPRINTS: dict[str, str] = {}


def write_manifest(root, entries, inventory: bool = True, approvals: bool | None = None):
    """Write the manifest and, unless told otherwise, fresh records beside it."""

    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"documents": entries}))

    if inventory:
        (root / ingest_corpus.INVENTORY_NAME).unlink(missing_ok=True)
        assert ingest_corpus.main([str(manifest), "--write-inventory"]) == 0

    if inventory if approvals is None else approvals:
        (root / ingest_corpus.APPROVALS_NAME).unlink(missing_ok=True)
        _, FINGERPRINTS[str(root)] = ingest_corpus.write_reviewed_approvals(root, entries)

    return manifest


@pytest.fixture
def no_connection(monkeypatch):
    """Fail the test if the script tries to open any database."""

    def refuse(*args, **kwargs):
        raise AssertionError("no database connection may be opened")

    monkeypatch.setattr(ingest_corpus, "create_database_engine", refuse)


@pytest.fixture
def corpus(tmp_path):
    """Three approved documents, one per file type, and one held back."""

    (tmp_path / "knowledge").mkdir()
    (tmp_path / "templates").mkdir()

    write_pdf(tmp_path / "knowledge" / "cats.pdf", CATS)
    write_docx(tmp_path / "knowledge" / "dogs.docx", "Dogs", [DOGS])
    write_xlsx(tmp_path / "templates" / "parrots.xlsx", {"Birds": [[PARROTS]]})
    write_pdf(tmp_path / "knowledge" / "held.pdf", HELD)

    entries = [
        entry("knowledge/cats.pdf", "pm-general/cats"),
        entry(
            "knowledge/dogs.docx",
            "school/dogs",
            source_type="school",
            collection="school",
            attribution=None,
        ),
        entry(
            "templates/parrots.xlsx",
            "templates/parrots",
            source_type="template",
            usage_conditions=None,
        ),
        entry("knowledge/held.pdf", "pm-general/held", approved=False),
    ]

    return tmp_path, entries


def run(manifest, database=TEST_DATABASE, model=None, allowed=None) -> int:
    """Run as the command line does, but against the test database.

    The test database is reached only through these keyword arguments; the
    command line itself (`main`) refuses it.
    """

    return ingest_corpus.run(
        manifest,
        database,
        model or FakeEmbeddingModel(),
        allowed_database=allowed or TEST_DATABASE,
        approvals_sha256=FINGERPRINTS.get(str(manifest.parent), "no approvals recorded"),
    )


def counts(SessionLocal) -> tuple[int, int, int, int]:
    with SessionLocal() as session:
        return tuple(
            session.scalar(select(func.count()).select_from(model))
            for model in (SourceDocumentDB, DocumentVersionDB, ChunkDB, ChunkEmbeddingDB)
        )


def document_ids(SessionLocal) -> set[str]:
    with SessionLocal() as session:
        return set(session.scalars(select(SourceDocumentDB.document_id)))


def test_approved_documents_are_ingested_and_unapproved_skipped(SessionLocal, corpus, capsys):
    root, entries = corpus

    assert run(write_manifest(root, entries)) == 0

    assert document_ids(SessionLocal) == {"pm-general/cats", "school/dogs", "templates/parrots"}
    assert counts(SessionLocal) == (3, 3, 3, 3)

    output = capsys.readouterr().out
    assert "skipped   pm-general/held" in output
    assert "approved is false" in output
    assert "Ingested:            3" in output
    assert "Skipped, unapproved: 1" in output
    assert "Failed:              0" in output
    # The report never includes document text.
    assert "purr" not in output


def test_metadata_is_stored_exactly_as_the_manifest_gives_it(SessionLocal, corpus):
    root, entries = corpus

    assert run(write_manifest(root, entries)) == 0

    with SessionLocal() as session:
        stored = {
            document.document_id: document
            for document in session.scalars(select(SourceDocumentDB))
        }

    for given in entries[:3]:
        document = stored[given["document_id"]]

        assert document.title == given["title"]
        assert document.source_type == given["source_type"]
        assert document.collection == given["collection"]
        assert document.approved is True
        assert document.project_id is None
        assert document.user_id is None
        assert document.attribution == given["attribution"]
        assert document.usage_conditions == given["usage_conditions"]
        # Relative to the manifest, never a path on this machine.
        assert document.source == given["path"]

    # null stays NULL; nothing is invented in its place.
    assert stored["school/dogs"].attribution is None
    assert stored["templates/parrots"].usage_conditions is None


def test_all_eight_metadata_fields_are_passed_to_the_service(corpus, monkeypatch):
    root, entries = corpus
    calls = []

    def record(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("stop before writing")

    monkeypatch.setattr(ingest_corpus, "ingest_shared_document", record)

    outcomes = ingest_corpus.ingest_corpus(_NoDatabase(), root, entries, FakeEmbeddingModel())

    assert [call["document_id"] for call in calls] == [
        "pm-general/cats",
        "school/dogs",
        "templates/parrots",
    ]
    assert [outcome.status for outcome in outcomes] == ["failed"] * 3 + ["skipped"]

    for call, given in zip(calls, entries):
        metadata = call["metadata"]

        assert call["path"] == given["path"]
        assert vars(metadata) == {
            "title": given["title"],
            "source_type": given["source_type"],
            "collection": given["collection"],
            "approved": True,
            "project_id": None,
            "user_id": None,
            "attribution": given["attribution"],
            "usage_conditions": given["usage_conditions"],
        }


class _NoDatabase:
    """A session factory whose transactions do nothing."""

    class _Transaction:
        def __enter__(self):
            return object()

        def __exit__(self, *error):
            return False

    def begin(self):
        return self._Transaction()


def test_rerun_creates_no_duplicate_versions_or_chunks(SessionLocal, corpus, capsys):
    root, entries = corpus
    manifest = write_manifest(root, entries)

    assert run(manifest) == 0
    first = counts(SessionLocal)
    capsys.readouterr()

    assert run(manifest) == 0

    assert counts(SessionLocal) == first
    output = capsys.readouterr().out
    assert "Ingested:            0" in output
    assert "Already stored:      3" in output


def test_failed_document_is_rolled_back_and_the_rest_are_kept(SessionLocal, corpus, capsys):
    root, entries = corpus
    manifest = write_manifest(root, entries)

    assert run(manifest, model=FailsOnDogs()) == 1

    # The failing document left no document, version, chunk or embedding.
    assert document_ids(SessionLocal) == {"pm-general/cats", "templates/parrots"}
    assert counts(SessionLocal) == (2, 2, 2, 2)

    output = capsys.readouterr().out
    assert "failed    school/dogs" in output
    assert "RuntimeError: embedding failed" in output
    assert "Failed:              1" in output

    # A second run ingests only what is missing.
    assert run(manifest) == 0
    assert counts(SessionLocal) == (3, 3, 3, 3)
    assert "Ingested:            1" in capsys.readouterr().out


def test_changed_metadata_on_rerun_fails_that_document_only(SessionLocal, corpus, capsys):
    root, entries = corpus
    assert run(write_manifest(root, entries)) == 0

    entries[0] = {**entries[0], "attribution": "Someone else"}

    assert run(write_manifest(root, entries)) == 1
    assert "MetadataConflictError" in capsys.readouterr().out

    with SessionLocal() as session:
        stored = session.get(SourceDocumentDB, "pm-general/cats")
        assert stored.attribution == "© Owner of pm-general/cats"

    assert counts(SessionLocal) == (3, 3, 3, 3)


@pytest.mark.parametrize("value", [None, "true", "yes", 1, 0, "", []])
def test_invalid_approval_is_rejected_before_anything_is_ingested(
    SessionLocal, corpus, capsys, value
):
    root, entries = corpus
    entries[3] = {**entries[3], "approved": value}

    assert run(write_manifest(root, entries, inventory=False)) == 2

    assert counts(SessionLocal) == (0, 0, 0, 0)
    output = capsys.readouterr().out
    assert "Nothing was ingested" in output
    assert "entry 4 (pm-general/held): approved must be true or false" in output


def test_missing_approval_is_rejected(SessionLocal, corpus, capsys):
    root, entries = corpus
    del entries[0]["approved"]

    assert run(write_manifest(root, entries, inventory=False)) == 2

    assert counts(SessionLocal) == (0, 0, 0, 0)
    assert "entry 1 (pm-general/cats): missing approved" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"attribution": ...}, "missing attribution"),
        ({"usage_conditions": ...}, "missing usage_conditions"),
        ({"title": ...}, "missing title"),
        ({"attribution": ""}, "attribution must be null or a non-empty string"),
        ({"usage_conditions": "  "}, "usage_conditions must be null or a non-empty string"),
        ({"attribution": 7}, "attribution must be null or a non-empty string"),
        ({"title": " \t"}, "title must be a non-empty string"),
        ({"title": 3}, "title must be a non-empty string"),
        ({"document_id": ""}, "document_id must be a non-empty string"),
        ({"source_type": "book"}, "source_type must be one of"),
        ({"source_type": "project_file"}, "source_type must be one of"),
        ({"collection": None}, "collection must be one of"),
        ({"collection": "private"}, "collection must be one of"),
        ({"project_id": "p1"}, "project_id is not allowed"),
        ({"user_id": "u1"}, "user_id is not allowed"),
        ({"path": "knowledge/missing.pdf"}, "file not found"),
        ({"path": "../outside.pdf"}, "path must be relative"),
        ({"path": "/etc/hosts.pdf"}, "path must be relative"),
        ({"path": "knowledge/cats.txt"}, "path must end in"),
        ({"path": "knowledge/cats.pdf"}, "duplicate path"),
        ({"document_id": "pm-general/cats"}, "duplicate document_id"),
    ],
)
def test_malformed_entry_fails_before_ingestion_begins(
    SessionLocal, corpus, capsys, change, problem
):
    root, entries = corpus
    # The last entry is the malformed one: the valid ones before it must not
    # be ingested either.
    last = {**entries[3], "approved": True, **change}
    entries[3] = {key: value for key, value in last.items() if value is not ...}

    assert run(write_manifest(root, entries, inventory=False)) == 2

    assert counts(SessionLocal) == (0, 0, 0, 0)
    output = capsys.readouterr().out
    assert "Refused: Manifest is invalid. Nothing was ingested." in output
    assert problem in output


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", "{}", '{"documents": []}', '{"documents": {}}', '{"documents": ["x"]}'],
)
def test_malformed_manifest_file_is_refused(SessionLocal, tmp_path, content):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(content)

    assert run(manifest) == 2
    assert counts(SessionLocal) == (0, 0, 0, 0)


def test_every_problem_is_reported_at_once(SessionLocal, corpus, capsys):
    root, entries = corpus
    entries[0] = {**entries[0], "approved": "true", "title": ""}
    del entries[1]["usage_conditions"]

    assert run(write_manifest(root, entries, inventory=False)) == 2

    output = capsys.readouterr().out
    assert "approved must be true or false" in output
    assert "title must be a non-empty string" in output
    assert "missing usage_conditions" in output


@pytest.mark.parametrize(
    "name",
    [
        "aipm_rag",
        "aipm_rag_test",
        "postgres",
        "aipm_rag_knowledge_2",
        "AIPM_RAG_KNOWLEDGE",
        " aipm_rag_knowledge",
        "",
    ],
)
def test_command_line_refuses_every_database_but_the_corpus_one(
    corpus, capsys, monkeypatch, no_connection, name
):
    root, entries = corpus
    # Naming the corpus database in the environment changes nothing.
    monkeypatch.setenv("DB_NAME", "aipm_rag_knowledge")

    assert ingest_corpus.main([str(write_manifest(root, entries)), "--database", name]) == 2

    output = capsys.readouterr().out
    assert f"Refused: Refusing to ingest into '{name}'. Nothing was ingested." in output
    assert "the only database this script ingests into is 'aipm_rag_knowledge'" in output


def test_command_line_accepts_the_corpus_database_name_but_not_an_unreviewed_corpus(
    corpus, capsys, no_connection
):
    root, entries = corpus
    manifest = write_manifest(root, entries)

    # The name passes, then the generated corpus fails the approvals check
    # against the fingerprint in the code, before any connection.
    assert ingest_corpus.main([str(manifest), "--database", "aipm_rag_knowledge"]) == 2

    output = capsys.readouterr().out
    assert "Refusing to ingest into" not in output
    assert "Reviewed approvals do not match the reviewed fingerprint" in output


def test_benchmark_database_is_refused_even_when_named_as_allowed(corpus, capsys, no_connection):
    root, entries = corpus

    assert run(write_manifest(root, entries), database="aipm_rag", allowed="aipm_rag") == 2
    assert "Refusing to ingest into 'aipm_rag'" in capsys.readouterr().out


def test_command_line_has_no_way_to_change_the_allowed_database():
    import inspect

    assert list(inspect.signature(ingest_corpus.main).parameters) == ["argv"]
    assert ingest_corpus.CORPUS_DATABASE == "aipm_rag_knowledge"
    assert inspect.signature(ingest_corpus.run).parameters["allowed_database"].default == (
        "aipm_rag_knowledge"
    )


def test_database_named_in_the_environment_is_ignored(SessionLocal, corpus, monkeypatch):
    root, entries = corpus
    # Even with DB_NAME pointing at the benchmark, the named database decides.
    monkeypatch.setenv("DB_NAME", "aipm_rag")

    assert run(write_manifest(root, entries)) == 0
    assert counts(SessionLocal) == (3, 3, 3, 3)


def test_database_argument_is_required(corpus, monkeypatch):
    root, entries = corpus
    monkeypatch.setenv("DB_NAME", "aipm_rag_knowledge")

    with pytest.raises(SystemExit) as exit_info:
        ingest_corpus.main([str(write_manifest(root, entries))])

    assert exit_info.value.code == 2


def test_missing_database_is_reported_and_not_created(corpus, capsys):
    root, entries = corpus
    name = "aipm_rag_does_not_exist"

    assert run(write_manifest(root, entries), database=name, allowed=name) == 2

    output = capsys.readouterr().out
    assert "Cannot connect to database 'aipm_rag_does_not_exist'" in output
    assert "does not create databases" in output


def test_approving_a_held_document_is_refused(SessionLocal, corpus, capsys, no_connection):
    root, entries = corpus
    write_manifest(root, entries)

    entries[3] = {**entries[3], "approved": True}
    manifest = write_manifest(root, entries, inventory=False, approvals=False)

    assert run(manifest) == 2

    output = capsys.readouterr().out
    assert "Refused: Approvals differ from the reviewed decisions. Nothing was ingested." in output
    assert "approved in the manifest but held in the review: pm-general/held" in output


def test_holding_an_approved_document_is_refused(corpus, capsys, no_connection):
    root, entries = corpus
    write_manifest(root, entries)

    entries[0] = {**entries[0], "approved": False}

    assert run(write_manifest(root, entries, inventory=False, approvals=False)) == 2
    assert "held in the manifest but approved in the review: pm-general/cats" in (
        capsys.readouterr().out
    )


def test_added_or_removed_documents_are_refused(corpus, capsys, no_connection):
    root, entries = corpus
    write_manifest(root, entries)

    write_pdf(root / "knowledge" / "new.pdf", "A new file.")
    added = entries + [entry("knowledge/new.pdf", "pm-general/new")]

    assert run(write_manifest(root, added, inventory=False, approvals=False)) == 2
    assert "not reviewed: pm-general/new" in capsys.readouterr().out

    assert run(write_manifest(root, entries[:3], inventory=False, approvals=False)) == 2
    assert "reviewed but not in the manifest: pm-general/held" in capsys.readouterr().out


def test_editing_the_approvals_record_to_match_is_refused(corpus, capsys, no_connection):
    root, entries = corpus
    write_manifest(root, entries)

    # Approve the held document in both the manifest and the record.
    entries[3] = {**entries[3], "approved": True}
    manifest = write_manifest(root, entries, inventory=False, approvals=False)
    record = root / ingest_corpus.APPROVALS_NAME
    record.write_text(
        json.dumps({"approved": [e["document_id"] for e in entries], "held": []})
    )

    assert run(manifest) == 2
    assert "Reviewed approvals do not match the reviewed fingerprint" in capsys.readouterr().out


@pytest.mark.parametrize("content", [None, "not json", "{}", '{"approved": "x", "held": []}'])
def test_missing_or_unreadable_approvals_record_is_refused(
    corpus, capsys, no_connection, content
):
    root, entries = corpus
    manifest = write_manifest(root, entries)
    record = root / ingest_corpus.APPROVALS_NAME

    record.unlink()
    if content is not None:
        record.write_text(content)

    assert run(manifest) == 2
    assert "Reviewed approvals cannot be read" in capsys.readouterr().out


def test_approvals_record_is_never_overwritten(corpus, capsys):
    root, entries = corpus
    manifest = write_manifest(root, entries)
    before = (root / ingest_corpus.APPROVALS_NAME).read_bytes()

    assert json.loads(before) == {
        "approved": ["pm-general/cats", "school/dogs", "templates/parrots"],
        "held": ["pm-general/held"],
    }

    assert ingest_corpus.main([str(manifest), "--write-approvals"]) == 2
    assert (root / ingest_corpus.APPROVALS_NAME).read_bytes() == before
    assert "Reviewed approvals already recorded" in capsys.readouterr().out


def test_write_approvals_prints_the_fingerprint(corpus, capsys):
    root, entries = corpus
    manifest = write_manifest(root, entries, inventory=False)

    assert ingest_corpus.main([str(manifest), "--write-approvals"]) == 0

    output = capsys.readouterr().out
    assert "Wrote 3 approved and 1 held IDs" in output
    assert ingest_corpus.approvals_fingerprint(
        ["pm-general/cats", "school/dogs", "templates/parrots"], ["pm-general/held"]
    ) in output


def test_database_without_the_schema_is_refused(engine, corpus, capsys):
    root, entries = corpus

    # The `engine` fixture gives aipm_rag_test with no tables at all.
    assert run(write_manifest(root, entries)) == 2
    assert "the schema is missing" in capsys.readouterr().out


def test_changed_file_stops_the_run(SessionLocal, corpus, capsys):
    root, entries = corpus
    manifest = write_manifest(root, entries)

    # Even a held-back file counts: the inventory covers every source file.
    write_pdf(root / "knowledge" / "held.pdf", "Different text now.")

    assert run(manifest) == 2

    assert counts(SessionLocal) == (0, 0, 0, 0)
    output = capsys.readouterr().out
    assert "Refused: Files do not match the inventory. Nothing was ingested." in output
    assert "content changed since the inventory was written: knowledge/held.pdf" in output


def test_missing_inventory_stops_the_run(SessionLocal, corpus, capsys):
    root, entries = corpus

    assert run(write_manifest(root, entries, inventory=False, approvals=True)) == 2

    assert counts(SessionLocal) == (0, 0, 0, 0)
    assert "Inventory cannot be read" in capsys.readouterr().out


def test_inventory_must_list_exactly_the_manifest_files(SessionLocal, corpus, capsys):
    root, entries = corpus
    write_manifest(root, entries)

    # The inventory was written for four files; the manifest now has three.
    manifest = write_manifest(root, entries[:3], inventory=False, approvals=True)

    assert run(manifest) == 2
    assert "in the inventory but not in the manifest: knowledge/held.pdf" in capsys.readouterr().out

    write_pdf(root / "knowledge" / "new.pdf", "A new file.")
    manifest = write_manifest(
        root,
        entries + [entry("knowledge/new.pdf", "pm-general/new")],
        inventory=False,
        approvals=True,
    )

    assert run(manifest) == 2
    assert "not in the inventory: knowledge/new.pdf" in capsys.readouterr().out
    assert counts(SessionLocal) == (0, 0, 0, 0)


def test_inventory_records_every_file_and_is_never_overwritten(corpus, capsys):
    root, entries = corpus
    manifest = write_manifest(root, entries)

    inventory = json.loads((root / ingest_corpus.INVENTORY_NAME).read_text())

    assert inventory["algorithm"] == "sha256"
    assert [item["path"] for item in inventory["files"]] == sorted(e["path"] for e in entries)
    assert all(len(item["sha256"]) == 64 for item in inventory["files"])

    before = (root / ingest_corpus.INVENTORY_NAME).read_bytes()
    write_pdf(root / "knowledge" / "cats.pdf", "Changed.")

    assert ingest_corpus.main([str(manifest), "--write-inventory"]) == 2
    assert (root / ingest_corpus.INVENTORY_NAME).read_bytes() == before
    assert "Inventory already exists" in capsys.readouterr().out


def test_source_files_and_manifest_are_left_untouched(SessionLocal, corpus):
    root, entries = corpus
    manifest = write_manifest(root, entries)

    def snapshot():
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

    before = snapshot()

    assert run(manifest) == 0
    assert snapshot() == before
