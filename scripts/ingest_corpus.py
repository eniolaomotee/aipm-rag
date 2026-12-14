"""Ingest the approved documents of a corpus manifest into a named database.

Run with:
    python -m scripts.ingest_corpus <manifest.json> --database aipm_rag_knowledge
    python -m scripts.ingest_corpus <manifest.json> --write-inventory
    python -m scripts.ingest_corpus <manifest.json> --write-approvals

The manifest is a JSON file {"documents": [...]}. Each entry gives `path`
(relative to the manifest), `document_id`, `title`, `source_type`,
`collection`, `approved`, `attribution` and `usage_conditions`. Other keys are
ignored.

Nothing is ingested, and no database is opened, unless:
- the whole manifest is valid;
- its approved and held document IDs are exactly the reviewed ones, recorded
  in `reviewed_approvals.json` beside the manifest, whose fingerprint is
  REVIEWED_APPROVALS_SHA256 below;
- every file matches `sha256_inventory.json` beside the manifest.

Entries with `approved: false` are skipped and listed: retrieval does not
filter on approval, so a document that must not be retrieved must not be
stored. Each document is ingested in its own transaction, and running the
script again stores nothing new.

The only database accepted is `aipm_rag_knowledge`. It must be named with
--database (DB_NAME and `.env` are not used for it) and must already exist.
Exit status: 0 on success, 1 if any document failed, 2 if the run was refused
before ingesting anything.
"""

import argparse
import contextlib
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError

from aipm_rag.database import create_database_engine, create_session_factory
from aipm_rag.db_models import COLLECTIONS, SOURCE_TYPES
from aipm_rag.embeddings import load_embedding_model
from aipm_rag.identity import calculate_file_hash
from aipm_rag.ingestion_service import ingest_shared_document
from aipm_rag.models import DocumentMetadata

# The one database this script ingests into. The benchmark (`aipm_rag`), the
# test database and every other name are refused.
CORPUS_DATABASE = "aipm_rag_knowledge"
BENCHMARK_DATABASE = "aipm_rag"

# Fingerprint of the reviewed approval decisions (see approvals_fingerprint).
# Changing which documents are approved means reviewing the change, writing a
# new reviewed_approvals.json and updating this value in a reviewed commit.
REVIEWED_APPROVALS_SHA256 = "bef607f3f07fe89189fe31ac6798f75d393a9d265d98a33aec682d3c0541f29d"

INVENTORY_NAME = "sha256_inventory.json"
APPROVALS_NAME = "reviewed_approvals.json"
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".xlsx"}
# Project files have their own, ownership-checked entry points.
SHARED_SOURCE_TYPES = tuple(t for t in SOURCE_TYPES if t != "project_file")
REQUIRED_KEYS = (
    "path",
    "document_id",
    "title",
    "source_type",
    "collection",
    "approved",
    "attribution",
    "usage_conditions",
)

EXIT_OK = 0
EXIT_DOCUMENT_FAILED = 1
EXIT_REFUSED = 2


class Refused(Exception):
    """The run cannot start. Holds one line per problem found."""

    def __init__(self, heading: str, problems: list[str]):
        super().__init__(heading)
        self.heading = heading
        self.problems = problems


@dataclass(frozen=True)
class Outcome:
    document_id: str
    # "ingested", "unchanged", "skipped" or "failed"
    status: str
    detail: str


def _is_filled_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _entry_problems(root: Path, entry) -> list[str]:
    if not isinstance(entry, dict):
        return ["is not an object"]

    missing = [key for key in REQUIRED_KEYS if key not in entry]
    if missing:
        return [f"missing {', '.join(missing)}"]

    problems = []

    for key in ("path", "document_id", "title"):
        if not _is_filled_text(entry[key]):
            problems.append(f"{key} must be a non-empty string")

    if entry["source_type"] not in SHARED_SOURCE_TYPES:
        problems.append(f"source_type must be one of {', '.join(SHARED_SOURCE_TYPES)}")

    if entry["collection"] not in COLLECTIONS:
        problems.append(f"collection must be one of {', '.join(COLLECTIONS)}")

    # `is`, not truthiness: "true", 1 and null are all rejected.
    if entry["approved"] is not True and entry["approved"] is not False:
        problems.append("approved must be true or false")

    # null means "none recorded" and is stored as NULL. An empty string would
    # look like a recorded value, so it is refused instead of guessed at.
    for key in ("attribution", "usage_conditions"):
        if entry[key] is not None and not _is_filled_text(entry[key]):
            problems.append(f"{key} must be null or a non-empty string")

    for key in ("project_id", "user_id"):
        if entry.get(key) is not None:
            problems.append(f"{key} is not allowed for a shared document")

    if _is_filled_text(entry["path"]):
        relative = PurePosixPath(entry["path"])

        if relative.is_absolute() or ".." in relative.parts:
            problems.append("path must be relative to the manifest and inside its folder")
        elif relative.suffix.lower() not in SUPPORTED_EXTENSIONS:
            problems.append("path must end in .pdf, .docx or .xlsx")
        elif not (root / relative).is_file():
            problems.append("file not found")

    return problems


def load_manifest(manifest_path: Path) -> list[dict]:
    """Return every entry of the manifest, or raise Refused listing all problems."""

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Refused("Manifest cannot be read", [str(error)]) from error

    entries = manifest.get("documents") if isinstance(manifest, dict) else None

    if not isinstance(entries, list) or not entries:
        raise Refused("Manifest is invalid", ['expected {"documents": [...]} with at least one entry'])

    problems = []

    for position, entry in enumerate(entries, start=1):
        label = f"entry {position}"
        if isinstance(entry, dict) and _is_filled_text(entry.get("document_id")):
            label += f" ({entry['document_id']})"

        problems.extend(f"{label}: {problem}" for problem in _entry_problems(manifest_path.parent, entry))

    for key in ("document_id", "path"):
        seen = set()
        for entry in entries:
            value = entry.get(key) if isinstance(entry, dict) else None
            if isinstance(value, str) and value in seen:
                problems.append(f"duplicate {key}: {value}")
            if isinstance(value, str):
                seen.add(value)

    if problems:
        raise Refused("Manifest is invalid", problems)

    return entries


def write_inventory(root: Path, entries: list[dict]) -> Path:
    """Record the SHA256 of every manifest file. Never overwrites an inventory."""

    inventory_path = root / INVENTORY_NAME

    if inventory_path.exists():
        raise Refused(
            "Inventory already exists",
            [f"delete {INVENTORY_NAME} by hand if the files were changed on purpose"],
        )

    files = [
        {"path": entry["path"], "sha256": calculate_file_hash(str(root / entry["path"]))}
        for entry in sorted(entries, key=lambda entry: entry["path"])
    ]
    inventory_path.write_text(
        json.dumps({"algorithm": "sha256", "files": files}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    return inventory_path


def verify_inventory(root: Path, entries: list[dict]) -> None:
    """Check every manifest file against the inventory, or raise Refused."""

    inventory_path = root / INVENTORY_NAME

    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        recorded = {item["path"]: item["sha256"] for item in inventory["files"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused(
            "Inventory cannot be read",
            [f"{INVENTORY_NAME}: {type(error).__name__}: {error}"],
        ) from error

    paths = {entry["path"] for entry in entries}
    problems = [f"not in the inventory: {path}" for path in sorted(paths - recorded.keys())]
    problems += [f"in the inventory but not in the manifest: {path}" for path in sorted(recorded.keys() - paths)]
    problems += [
        f"content changed since the inventory was written: {path}"
        for path in sorted(paths & recorded.keys())
        if calculate_file_hash(str(root / path)) != recorded[path]
    ]

    if problems:
        raise Refused("Files do not match the inventory", problems)


def approvals_fingerprint(approved: list[str], held: list[str]) -> str:
    """SHA256 over the sorted decisions, one "approved<TAB>id" or "held<TAB>id" per line."""

    lines = sorted(f"approved\t{document_id}" for document_id in approved)
    lines += sorted(f"held\t{document_id}" for document_id in held)

    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _decisions(entries: list[dict]) -> tuple[list[str], list[str]]:
    approved = sorted(e["document_id"] for e in entries if e["approved"] is True)
    held = sorted(e["document_id"] for e in entries if e["approved"] is False)
    return approved, held


def write_reviewed_approvals(root: Path, entries: list[dict]) -> tuple[Path, str]:
    """Record the manifest's current decisions as reviewed. Never overwrites."""

    approvals_path = root / APPROVALS_NAME

    if approvals_path.exists():
        raise Refused(
            "Reviewed approvals already recorded",
            [f"delete {APPROVALS_NAME} by hand only after the change has been reviewed"],
        )

    approved, held = _decisions(entries)
    approvals_path.write_text(
        json.dumps({"approved": approved, "held": held}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    return approvals_path, approvals_fingerprint(approved, held)


def verify_approvals(root: Path, entries: list[dict], expected_fingerprint: str) -> None:
    """Check the manifest's decisions against the reviewed ones, or raise Refused."""

    approvals_path = root / APPROVALS_NAME

    try:
        record = json.loads(approvals_path.read_text(encoding="utf-8"))
        reviewed_approved, reviewed_held = record["approved"], record["held"]

        if not all(
            isinstance(ids, list) and all(isinstance(i, str) for i in ids)
            for ids in (reviewed_approved, reviewed_held)
        ):
            raise TypeError("approved and held must be lists of document IDs")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused(
            "Reviewed approvals cannot be read",
            [f"{APPROVALS_NAME}: {type(error).__name__}: {error}"],
        ) from error

    if approvals_fingerprint(reviewed_approved, reviewed_held) != expected_fingerprint:
        raise Refused(
            "Reviewed approvals do not match the reviewed fingerprint",
            [f"{APPROVALS_NAME} was changed, or is not the record this script was reviewed with"],
        )

    approved, held = (set(ids) for ids in _decisions(entries))
    reviewed_approved, reviewed_held = set(reviewed_approved), set(reviewed_held)
    reviewed = reviewed_approved | reviewed_held

    problems = [
        f"approved in the manifest but held in the review: {i}"
        for i in sorted(approved & reviewed_held)
    ]
    problems += [
        f"held in the manifest but approved in the review: {i}"
        for i in sorted(held & reviewed_approved)
    ]
    problems += [f"not reviewed: {i}" for i in sorted((approved | held) - reviewed)]
    problems += [f"reviewed but not in the manifest: {i}" for i in sorted(reviewed - approved - held)]

    if problems:
        raise Refused("Approvals differ from the reviewed decisions", problems)


def check_database_name(database: str, allowed_database: str) -> None:
    # The benchmark is refused even if a caller names it as the allowed one.
    if database != allowed_database or database == BENCHMARK_DATABASE:
        raise Refused(
            f"Refusing to ingest into '{database}'",
            [f"the only database this script ingests into is '{allowed_database}'"],
        )


def open_database(database: str, allowed_database: str):
    """Connect to the existing, migrated corpus database. Creates nothing."""

    check_database_name(database, allowed_database)
    engine = create_database_engine(database_name=database)

    try:
        with engine.connect() as connection:
            connected_to = connection.execute(text("SELECT current_database()")).scalar_one()
            has_schema = inspect(connection).has_table("source_documents")
    except OperationalError as error:
        engine.dispose()
        raise Refused(
            f"Cannot connect to database '{database}'",
            ["it must be created and migrated first; this script does not create databases",
             str(error.orig).strip().splitlines()[0]],
        ) from error

    problems = []
    if connected_to != allowed_database:
        problems.append(f"connected to '{connected_to}', not '{database}'")
    if not has_schema:
        problems.append("the schema is missing; run the Alembic migrations on it first")

    if problems:
        engine.dispose()
        raise Refused(f"Database '{database}' cannot be used", problems)

    return engine


def metadata_for(entry: dict) -> DocumentMetadata:
    """Every field comes from the manifest as written; nothing is filled in."""

    return DocumentMetadata(
        title=entry["title"],
        source_type=entry["source_type"],
        collection=entry["collection"],
        approved=entry["approved"],
        project_id=None,
        user_id=None,
        attribution=entry["attribution"],
        usage_conditions=entry["usage_conditions"],
    )


def ingest_corpus(SessionLocal, root: Path, entries: list[dict], embedding_model) -> list[Outcome]:
    """Ingest the approved entries, one transaction each, and report every entry."""

    outcomes = []

    # Paths are opened and stored relative to the manifest, so the database
    # holds "knowledge/…" and never a path on this machine.
    with contextlib.chdir(root):
        for entry in entries:
            document_id = entry["document_id"]

            if entry["approved"] is not True:
                outcomes.append(Outcome(document_id, "skipped", "approved is false"))
                continue

            try:
                with SessionLocal.begin() as session:
                    result = ingest_shared_document(
                        session=session,
                        path=entry["path"],
                        document_id=document_id,
                        metadata=metadata_for(entry),
                        embedding_model=embedding_model,
                    )
            except Exception as error:  # report it and carry on with the rest
                message = str(error).strip().splitlines()[0] if str(error).strip() else ""
                outcomes.append(Outcome(document_id, "failed", f"{type(error).__name__}: {message}"))
                continue

            if result.created:
                detail = f"version {result.version_number}, {result.chunk_count} chunks"
                outcomes.append(Outcome(document_id, "ingested", detail))
            else:
                detail = f"version {result.version_number} already stored"
                outcomes.append(Outcome(document_id, "unchanged", detail))

    return outcomes


def print_report(database: str, outcomes: list[Outcome]) -> None:
    for outcome in outcomes:
        print(f"{outcome.status:<10}{outcome.document_id:<60}{outcome.detail}")

    def count(status: str) -> int:
        return sum(outcome.status == status for outcome in outcomes)

    print(f"\nDatabase:            {database}")
    print(f"Manifest entries:    {len(outcomes)}")
    print(f"Ingested:            {count('ingested')}")
    print(f"Already stored:      {count('unchanged')}")
    print(f"Skipped, unapproved: {count('skipped')}")
    print(f"Failed:              {count('failed')}")


def _print_refusal(refusal: Refused) -> int:
    print(f"Refused: {refusal.heading}. Nothing was ingested.")
    for problem in refusal.problems:
        print(f"  - {problem}")
    return EXIT_REFUSED


def run(
    manifest_path: Path,
    database: str,
    embedding_model=None,
    *,
    allowed_database: str = CORPUS_DATABASE,
    approvals_sha256: str = REVIEWED_APPROVALS_SHA256,
) -> int:
    """Check everything, then ingest. Returns the exit status.

    The keyword arguments exist so tests can use the test database and their
    own generated corpus. `main` never passes them, so the command line always
    gets the production values.
    """

    root = manifest_path.resolve().parent
    engine = None

    try:
        # Every check below runs before a database connection is opened.
        check_database_name(database, allowed_database)
        entries = load_manifest(manifest_path)
        verify_approvals(root, entries, approvals_sha256)
        verify_inventory(root, entries)

        engine = open_database(database, allowed_database)

        if embedding_model is None:
            embedding_model = load_embedding_model()

        outcomes = ingest_corpus(create_session_factory(engine), root, entries, embedding_model)

    except Refused as refusal:
        return _print_refusal(refusal)

    finally:
        if engine is not None:
            engine.dispose()

    print_report(database, outcomes)

    return EXIT_DOCUMENT_FAILED if any(o.status == "failed" for o in outcomes) else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("manifest", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--database",
        help=f"must be {CORPUS_DATABASE}; never read from DB_NAME",
    )
    action.add_argument(
        "--write-inventory",
        action="store_true",
        help=f"write {INVENTORY_NAME} beside the manifest and exit; uses no database",
    )
    action.add_argument(
        "--write-approvals",
        action="store_true",
        help=f"write {APPROVALS_NAME} beside the manifest, print its fingerprint and exit",
    )
    arguments = parser.parse_args(argv)

    if arguments.database is not None:
        return run(arguments.manifest, arguments.database)

    root = arguments.manifest.resolve().parent

    try:
        entries = load_manifest(arguments.manifest)

        if arguments.write_inventory:
            inventory_path = write_inventory(root, entries)
            print(f"Wrote {len(entries)} hashes to {inventory_path.name}")
        else:
            approvals_path, fingerprint = write_reviewed_approvals(root, entries)
            approved, held = _decisions(entries)
            print(f"Wrote {len(approved)} approved and {len(held)} held IDs to {approvals_path.name}")
            print(f"Fingerprint: {fingerprint}")
            print("Set REVIEWED_APPROVALS_SHA256 in scripts/ingest_corpus.py to this value.")

    except Refused as refusal:
        return _print_refusal(refusal)

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
