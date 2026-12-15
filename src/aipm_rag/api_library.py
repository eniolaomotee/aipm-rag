"""The library: which documents the assistant can answer from.

One read-only route over the knowledge database, through the same
read-only connection retrieval uses. It returns what a Source already
shows about a document, and nothing else: no chunk text, no file path,
no version identifier, and no way to fetch a document.
"""

import base64
import binascii
import json
import logging
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, Query, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.api_feedback import require_admin
from aipm_rag.api_conversations import DEFAULT_PAGE, MAX_PAGE
from aipm_rag.app_store import InvalidCursor
from aipm_rag.assistant import RetrievalError
from aipm_rag.retrieval.chunks import candidate_filter

logger = logging.getLogger(__name__)

# What a file's extension is reported as. Anything else is "other": the
# extension of a stored path is not passed through as it is.
FILE_TYPES = ("pdf", "docx", "xlsx")


@dataclass(frozen=True)
class LibraryDocument:
    document_id: str
    title: str
    file_type: str
    source_type: str
    collection: str | None
    attribution: str | None
    usage_conditions: str | None
    version_number: int


# The documents retrieval can return: approved, at their latest version, and
# only if that version has text to search. Shared documents only: a file that
# belongs to one user's project is never listed to everyone.
#
# The stored path is read for its extension alone, inside the database; the
# path itself is never selected.
_LIBRARY = text(f"""
    SELECT sd.document_id,
           sd.title,
           lower(substring(sd.source from '\\.([A-Za-z0-9]+)$')) AS extension,
           sd.source_type,
           sd.collection,
           sd.attribution,
           sd.usage_conditions,
           dv.version_number,
           lower(sd.title) AS title_key
    FROM source_documents sd
    JOIN document_versions dv ON dv.document_id = sd.document_id
    WHERE {candidate_filter(approved_only=True)}
        AND sd.project_id IS NULL
        AND sd.user_id IS NULL
        AND EXISTS (SELECT 1 FROM chunks c WHERE c.version_id = dv.version_id)
        AND (CAST(:collection AS text) IS NULL OR sd.collection = :collection)
        AND (
            CAST(:after_title AS text) IS NULL
            OR (lower(sd.title), sd.document_id) > (:after_title, :after_id)
        )
    ORDER BY lower(sd.title), sd.document_id
    LIMIT :limit;
""")


def encode_cursor(title_key: str, document_id: str) -> str:
    raw = json.dumps([title_key, document_id]).encode()

    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> tuple[str, str]:
    """Where a page ended. A position in a public list, not a permission."""

    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        title_key, document_id = json.loads(raw)
    except (ValueError, TypeError, binascii.Error):
        raise InvalidCursor() from None

    if not isinstance(title_key, str) or not isinstance(document_id, str) or "\x00" in title_key + document_id:
        raise InvalidCursor()

    return title_key, document_id


def list_library(
    SessionLocal: sessionmaker, limit: int, cursor: str | None = None, collection: str | None = None
) -> tuple[list[LibraryDocument], str | None]:
    """One page of the library by title, and the cursor of the next page or
    None. Raises InvalidCursor, and SQLAlchemyError when the database cannot
    be read."""

    after_title, after_id = decode_cursor(cursor) if cursor else (None, None)

    with SessionLocal() as session:
        rows = session.execute(
            _LIBRARY,
            {
                "collection": collection,
                "after_title": after_title,
                "after_id": after_id,
                # One more than asked for, to know whether there is a next page.
                "limit": limit + 1,
            },
        ).all()

    page = rows[:limit]
    next_cursor = encode_cursor(page[-1].title_key, page[-1].document_id) if len(rows) > limit else None

    return [
        LibraryDocument(
            document_id=row.document_id,
            title=row.title,
            file_type=row.extension if row.extension in FILE_TYPES else "other",
            source_type=row.source_type,
            collection=row.collection,
            attribution=row.attribution,
            usage_conditions=row.usage_conditions,
            version_number=row.version_number,
        )
        for row in page
    ], next_cursor


def register(app: FastAPI) -> None:
    """Add the library route to `app`."""

    @app.get("/documents")
    def documents(
        request: Request,
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
        cursor: str | None = Query(default=None, max_length=1024),
        collection: Literal["school", "general"] | None = Query(default=None),
    ):
        """The approved documents the assistant can answer from, by title.
        For admins: a student is not shown what the library holds."""

        # Before anything is read, as on the other admin routes.
        require_admin(request)

        try:
            page, next_cursor = list_library(
                request.app.state.pipeline.SessionLocal, limit, cursor, collection
            )
        except SQLAlchemyError as error:
            # The type only: a driver's message can name the host and the user.
            logger.warning(
                "documents request_id=%s database read failed (%s)",
                getattr(request.state, "request_id", "-"), type(error).__name__,
            )
            raise RetrievalError("The knowledge database could not be read.") from None

        return {
            "documents": [
                {
                    "document_id": document.document_id,
                    "title": document.title,
                    "file_type": document.file_type,
                    "source_type": document.source_type,
                    "collection": document.collection,
                    "attribution": document.attribution,
                    "usage_conditions": document.usage_conditions,
                    "version_number": document.version_number,
                }
                for document in page
            ],
            "next_cursor": next_cursor,
        }
