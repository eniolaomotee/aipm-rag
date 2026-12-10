"""The feedback routes: rate one of your own answers, and, for an admin,
read every rating.

A student's routes take the owner from the verified token, as the
conversation routes do, and the store puts that owner in every query: an
answer in someone else's conversation is simply not found.

The admin route is the only one in the API that returns what other people
wrote. It checks the role on every call, and what it returns says nothing
about who wrote it: see `app_store.list_feedback`.
"""

import logging
from typing import Literal

from fastapi import FastAPI, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aipm_rag.api_conversations import DEFAULT_PAGE, MAX_PAGE, current_user, feedback_body, timestamp
from aipm_rag.app_models import REASON_MAX_LENGTH
from aipm_rag.app_store import (
    StorageUnavailable,
    answer_cache_key,
    FeedbackEntry,
    MessageNotFound,
    as_uuid,
    delete_feedback,
    list_feedback,
    set_feedback,
)
from aipm_rag.auth import Forbidden

logger = logging.getLogger(__name__)


class SetFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    rating: Literal["up", "down"]
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)

    @field_validator("reason")
    @classmethod
    def not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")

        return value.strip() if value is not None else None


def message_id_of(value: str):
    """An identifier that is not a UUID names nothing: the route's 404."""

    identifier = as_uuid(value)

    if identifier is None:
        raise MessageNotFound()

    return identifier


def require_admin(request: Request) -> None:
    """Raises Forbidden unless the verified account has the admin role."""

    if not request.state.principal.is_admin:
        raise Forbidden()


def entry_body(entry: FeedbackEntry) -> dict:
    return {
        "id": str(entry.id),
        "message_id": str(entry.message_id),
        "rating": entry.rating,
        "reason": entry.reason,
        "created_at": timestamp(entry.created_at),
        "updated_at": timestamp(entry.updated_at),
        "question": entry.question,
        "retrieval_query": entry.retrieval_query,
        "answer": answer_without_identifiers(entry.answer),
    }


# What a stored answer says about where it belongs. The student who asked
# needs both; the admin list must not carry the conversation, and names the
# message once, at the top of the entry.
ANSWER_IDENTIFIERS = ("conversation_id", "message_id")


def answer_without_identifiers(answer):
    if not isinstance(answer, dict):
        return answer

    return {key: value for key, value in answer.items() if key not in ANSWER_IDENTIFIERS}


def forget_cached_answer(request: Request, message_id) -> None:
    try:
        key = answer_cache_key(request.app.state.storage, message_id)
    except StorageUnavailable:
        return

    if key and request.app.state.answer_cache(request).forget(key):
        logger.info("cache: an answer was removed after a thumbs-down request_id=%s", request.state.request_id)


def register(app: FastAPI) -> None:
    """Add the feedback routes to `app`, directly, as the conversation routes are."""

    @app.put("/messages/{message_id}/feedback")
    def rate(message_id: str, body: SetFeedback, request: Request):
        """Rate one of the caller's answers. Replaces an earlier rating."""

        identifier = message_id_of(message_id)
        user = current_user(request)

        stored = set_feedback(request.app.state.storage, user.id, identifier, body.rating, body.reason)

        if body.rating == "down":
            # An answer someone found wrong is not given to the next person
            # who asks the same thing. Best effort: the rating stands either way.
            forget_cached_answer(request, identifier)

        return feedback_body(stored)


    @app.delete("/messages/{message_id}/feedback", status_code=204)
    def unrate(message_id: str, request: Request):
        """Remove the caller's rating of one of their answers."""

        identifier = message_id_of(message_id)
        user = current_user(request)
        delete_feedback(request.app.state.storage, user.id, identifier)

        return Response(status_code=204)


    @app.get("/admin/feedback")
    def list_all(
        request: Request,
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
        cursor: str | None = Query(default=None, max_length=512),
        rating: Literal["up", "down"] | None = Query(default=None),
    ):
        """Every rating, newest first, without who gave it. Admins only."""

        # Before anything is read.
        require_admin(request)
        page, next_cursor = list_feedback(request.app.state.storage, limit, cursor, rating)

        return {"feedback": [entry_body(entry) for entry in page], "next_cursor": next_cursor}
