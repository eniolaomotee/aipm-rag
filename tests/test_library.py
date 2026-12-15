"""GET /documents: the approved documents, and nothing more about them."""

import json
import uuid

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from aipm_rag.api_library import decode_cursor, encode_cursor, list_library
from aipm_rag.app_store import InvalidCursor
from conftest import write_pdf
from test_api import error_of, serve_with
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    ATTRIBUTION,
    CHARTER,
    RISKS,
    TERMS,
    cite,
    corpus,
    pipeline,
    read_only,
)
from test_auth import bearer, http  # noqa: F401  (http is a fixture)
from test_followup import ALICE, BOB
from test_ingestion_service import ingest, shared_metadata

TEACHER = bearer(oid="teacher", preferred_username="teacher@school.example")
FIELDS = {
    "document_id", "title", "file_type", "source_type", "collection",
    "attribution", "usage_conditions", "version_number",
}


def listed(http, who=TEACHER, **params):  # noqa: F811
    response = http.get("/documents", params=params, headers=who)
    assert response.status_code == 200, response.text

    return response.json()


def add_document(SessionLocal, document_id, title, source, chunks=1, **columns):
    """A document written straight into the tables, for shapes ingestion
    would not produce."""

    values = {
        "source_type": "general", "collection": "general", "approved": True,
        "project_id": None, "user_id": None, **columns,
    }
    version_id = str(uuid.uuid4())

    with SessionLocal.begin() as session:
        session.execute(
            text("""
                INSERT INTO source_documents
                    (document_id, source, title, source_type, collection, approved, project_id, user_id)
                VALUES (:document_id, :source, :title, :source_type, :collection, :approved, :project_id, :user_id)
            """),
            {"document_id": document_id, "source": source, "title": title, **values},
        )
        session.execute(
            text("""
                INSERT INTO document_versions (version_id, document_id, content_hash, version_number)
                VALUES (:version_id, :document_id, :hash, 1)
            """),
            {"version_id": version_id, "document_id": document_id, "hash": "0" * 64},
        )
        for index in range(chunks):
            session.execute(
                text("INSERT INTO chunks (version_id, chunk_index, text) VALUES (:v, :i, 'Some text.')"),
                {"v": version_id, "i": index},
            )


# --- What is listed ---------------------------------------------------------------------


def test_the_library_lists_every_approved_document_by_title(http):
    body = listed(http)

    assert [document["title"] for document in body["documents"]] == [
        "Charte informatique", "Project Charter Guide", "Project Workbook", "Risk Register Template",
    ]
    assert body["next_cursor"] is None
    assert set(body) == {"documents", "next_cursor"}


def test_a_document_carries_exactly_the_fields_of_the_contract(http):
    charter = next(d for d in listed(http)["documents"] if d["document_id"] == "pm-general/charter")

    assert charter == {
        "document_id": "pm-general/charter",
        "title": "Project Charter Guide",
        "file_type": "pdf",
        "source_type": "general",
        "collection": "general",
        "attribution": ATTRIBUTION,
        "usage_conditions": TERMS,
        "version_number": 1,
    }


def test_the_type_collection_and_missing_terms_of_each_document(http):
    documents = {d["document_id"]: d for d in listed(http)["documents"]}

    assert all(set(document) == FIELDS for document in documents.values())
    assert {key: d["file_type"] for key, d in documents.items()} == {
        "pm-general/charter": "pdf",
        "templates/risk-register": "docx",
        "pm-general/workbook": "xlsx",
        "school/charte-informatique": "pdf",
    }
    assert documents["templates/risk-register"]["source_type"] == "template"
    assert documents["school/charte-informatique"]["collection"] == "school"
    # Nothing recorded is null, not an empty string and not invented.
    assert documents["pm-general/workbook"]["attribution"] is None
    assert documents["pm-general/workbook"]["usage_conditions"] is None


def test_the_document_id_is_the_one_a_source_carries(http):
    source = http.post("/ask", json={"question": "What does a project charter contain?"}, headers=ALICE)
    cited = source.json()["sources"][0]
    in_library = {d["document_id"]: d for d in listed(http)["documents"]}[cited["document_id"]]

    assert in_library["title"] == cited["document_title"]
    assert in_library["version_number"] == cited["version_number"]
    assert in_library["attribution"] == cited["attribution"]


# --- What is never shown ----------------------------------------------------------------


def test_no_file_path_chunk_text_or_version_identifier_is_returned(http, corpus, SessionLocal):  # noqa: F811
    raw = http.get("/documents", headers=TEACHER).text

    with SessionLocal() as session:
        sources = session.execute(text("SELECT source FROM source_documents")).scalars().all()
        versions = session.execute(text("SELECT version_id FROM document_versions")).scalars().all()

    assert sources and versions
    for hidden in [str(corpus), "charter-source", "-source.", *sources, *versions]:
        assert hidden not in raw
    # No sentence of any document.
    for passage in (CHARTER, RISKS):
        assert passage[:40] not in raw
    assert "/" not in "".join(d["title"] for d in json.loads(raw)["documents"])


def test_the_query_selects_no_path_and_no_chunk_text(pipeline):  # noqa: F811
    engine = pipeline.SessionLocal.kw["bind"]
    seen = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, statement, *rest: seen.append(statement))

    list_library(pipeline.SessionLocal, 10)

    [statement] = [s for s in seen if "source_documents" in s]
    selected = statement.split("FROM source_documents")[0]
    assert statement.lstrip().upper().startswith("SELECT")
    # The path is used for its extension only, and chunk text not at all.
    assert selected.count("sd.source ") == 1 and "substring(sd.source" in selected
    assert "c.text" not in statement and "project_id," not in selected and "user_id," not in selected


def test_an_unrecognised_extension_is_reported_as_other_not_passed_through(http, SessionLocal):
    add_document(SessionLocal, "pm-general/odd", "Odd one", "knowledge/secret-folder/odd.final.PPTX")
    add_document(SessionLocal, "pm-general/bare", "Bare one", "knowledge/no-extension")
    add_document(SessionLocal, "pm-general/upper", "Upper one", "knowledge/UPPER.PDF")

    documents = {d["document_id"]: d for d in listed(http)["documents"]}

    assert documents["pm-general/odd"]["file_type"] == "other"
    assert documents["pm-general/bare"]["file_type"] == "other"
    assert documents["pm-general/upper"]["file_type"] == "pdf"
    assert "secret-folder" not in json.dumps(documents)


# --- What is left out -------------------------------------------------------------------


def test_an_unapproved_document_is_not_listed(http, SessionLocal, tmp_path):
    write_pdf(tmp_path / "draft.pdf", "A draft that nobody has approved yet.")
    ingest(SessionLocal, tmp_path / "draft.pdf", "pm-general/draft",
           shared_metadata(title="Unapproved Draft", approved=False))

    assert "pm-general/draft" not in {d["document_id"] for d in listed(http)["documents"]}
    assert len(listed(http)["documents"]) == 4


def test_a_project_file_is_never_listed_even_if_approved(http, SessionLocal):
    add_document(SessionLocal, "project/alice-notes", "Alice's notes", "uploads/alice/notes.pdf",
                 source_type="project_file", collection=None, project_id="p1", user_id="alice")

    assert "project/alice-notes" not in {d["document_id"] for d in listed(http)["documents"]}


def test_a_document_with_nothing_to_search_is_not_listed(http, SessionLocal):
    add_document(SessionLocal, "pm-general/empty", "Empty Scan", "knowledge/empty.pdf", chunks=0)

    assert "pm-general/empty" not in {d["document_id"] for d in listed(http)["documents"]}


def test_a_replaced_document_is_listed_once_at_its_current_version(http, SessionLocal, tmp_path):
    write_pdf(tmp_path / "charter-v2.pdf", CHARTER + " A revised edition adds a section on closure.")
    ingest(SessionLocal, tmp_path / "charter-v2.pdf", "pm-general/charter",
           shared_metadata(title="Project Charter Guide", attribution=ATTRIBUTION, usage_conditions=TERMS))

    charters = [d for d in listed(http)["documents"] if d["document_id"] == "pm-general/charter"]

    assert [d["version_number"] for d in charters] == [2]


# --- Filtering and paging ---------------------------------------------------------------


def test_the_list_filters_by_collection(http):
    assert [d["document_id"] for d in listed(http, collection="school")["documents"]] == [
        "school/charte-informatique"
    ]
    general = listed(http, collection="general")["documents"]
    assert len(general) == 3 and {d["collection"] for d in general} == {"general"}


def test_paging_with_a_cursor_returns_every_document_once_in_order(http, SessionLocal):
    # Titles that differ only by case, and two that are the same.
    add_document(SessionLocal, "pm-general/b", "project charter guide", "knowledge/b.pdf")
    add_document(SessionLocal, "pm-general/a", "Project Charter Guide", "knowledge/a.pdf")
    everything = [d["document_id"] for d in listed(http, limit=100)["documents"]]
    assert len(everything) == 6

    seen, cursor, pages = [], None, 0
    while True:
        body = listed(http, limit=2, **({"cursor": cursor} if cursor else {}))
        seen += [d["document_id"] for d in body["documents"]]
        cursor, pages = body["next_cursor"], pages + 1
        if cursor is None:
            break

    assert seen == everything and pages == 3


def test_a_cursor_keeps_the_collection_filter(http):
    first = listed(http, collection="general", limit=2)
    second = listed(http, collection="general", limit=2, cursor=first["next_cursor"])

    assert len(first["documents"]) == 2 and len(second["documents"]) == 1
    assert second["next_cursor"] is None


def test_a_cursor_holds_a_position_and_nothing_else():
    cursor = encode_cursor("project charter guide", "pm-general/charter")

    assert decode_cursor(cursor) == ("project charter guide", "pm-general/charter")


@pytest.mark.parametrize(
    "cursor", ["nonsense", "e30", encode_cursor("a", "b")[:-3], "W10", "WzEsMl0", "WyJhIiwiYlx1MDAwMCJd"]
)
def test_a_cursor_this_server_did_not_issue_is_refused(http, cursor):
    with pytest.raises(InvalidCursor):
        decode_cursor(cursor)

    response = http.get("/documents", params={"cursor": cursor}, headers=TEACHER)

    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_request"


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"limit": "many"}, {"collection": "project"},
     {"collection": ""}, {"cursor": "x" * 1025}],
)
def test_invalid_parameters_are_refused(http, params):
    response = http.get("/documents", params=params, headers=TEACHER)

    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_request"


# --- Who may read it, and what it may do ----------------------------------------------------


def test_the_library_needs_a_token(http):
    response = http.get("/documents")

    assert response.status_code == 401
    assert error_of(response)["code"] == "unauthenticated"


@pytest.mark.parametrize("params", [{}, {"limit": 1}, {"collection": "school"}, {"cursor": "anything"}])
def test_a_student_is_not_shown_the_library(http, params):
    for student in (ALICE, BOB):
        response = http.get("/documents", params=params, headers=student)

        assert response.status_code == 403, response.text
        assert error_of(response)["code"] == "forbidden"
        assert "documents" not in response.json()
        assert "charter" not in response.text.lower()


def test_a_student_is_refused_before_anything_is_read(http, read_only):
    """With the knowledge database unreachable an admin gets 503; a student
    still gets 403, so the refusal did not wait for a read."""

    engine = read_only.kw["bind"]
    attempts = []

    def refuse(dialect, connection_record, cargs, cparams):
        attempts.append(1)
        raise OperationalError("connect", {}, Exception("unreachable"))

    event.listen(engine, "do_connect", refuse)
    engine.dispose()

    try:
        assert http.get("/documents", headers=ALICE).status_code == 403
        assert attempts == []
        assert http.get("/documents", headers=TEACHER).status_code == 503
        assert attempts
    finally:
        event.remove(engine, "do_connect", refuse)
        engine.dispose()


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_the_library_cannot_be_changed_through_the_api(http, method):
    response = getattr(http, method)("/documents", headers=ALICE)

    assert response.status_code == 405
    assert http.get("/documents/pm-general/charter", headers=ALICE).status_code == 404


def test_reading_the_library_writes_nothing_and_calls_no_model(pipeline, SessionLocal):  # noqa: F811
    client = cite(1)
    served = serve_with(pipeline, client)
    engine = pipeline.SessionLocal.kw["bind"]
    statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, statement, *rest: statements.append(statement))

    def counts():
        with SessionLocal() as session:
            return session.execute(text(
                "SELECT (SELECT count(*) FROM source_documents), (SELECT count(*) FROM chunks)"
            )).one()

    before = counts()
    assert served.get("/documents").status_code == 200

    assert counts() == before and client.calls == []
    words = {statement.split()[0].upper() for statement in statements}
    assert words <= {"SELECT", "SHOW", "BEGIN", "ROLLBACK", "SET"}, words


def test_a_database_outage_is_reported_without_the_drivers_words(http, read_only, caplog):  # noqa: F811
    engine = read_only.kw["bind"]

    def refuse(dialect, connection_record, cargs, cparams):
        raise OperationalError("connect", {}, Exception("could not connect to db.internal as aipm_serving"))

    event.listen(engine, "do_connect", refuse)
    engine.dispose()

    response = http.get("/documents", headers=TEACHER)

    assert response.status_code == 503
    assert error_of(response)["code"] == "retrieval_unavailable"
    for hidden in ("db.internal", "aipm_serving", "OperationalError", "connect"):
        assert hidden not in response.text
    assert "db.internal" not in caplog.text and "aipm_serving" not in caplog.text
