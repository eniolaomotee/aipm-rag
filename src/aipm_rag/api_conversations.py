"""The conversation routes: create, list, read and delete one's own.

Each route takes the owner from the verified token (`request.state.principal`,
set by the sign-in middleware) and from nowhere else: no route accepts a
user identifier. The store functions put that owner in every query, so
someone else's conversation is simply not found.

Failures are raised and turned into the API's error shape by the handlers in
`aipm_rag.api`.
"""

from datetime import datetime, timezone

from fastapi import FastAPI, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aipm_rag.api_queue import QuestionInProgress
from aipm_rag.app_models import TITLE_MAX_LENGTH
from aipm_rag.workflows import state_of
from aipm_rag.app_store import (
    ConversationNotFound,
    StoredConversation,
    StoredFeedback,
    StoredMessage,
    StoredUser,
    as_uuid,
    create_conversation,
    delete_conversation,
    get_conversation,
    leave_workflow,
    list_conversations,
    remember_user,
)

DEFAULT_PAGE = 20
MAX_PAGE = 100


class CreateConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str | None = Field(default=None, max_length=TITLE_MAX_LENGTH)

    @field_validator("title")
    @classmethod
    def not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")

        return value.strip() if value is not None else None


def current_user(request: Request) -> StoredUser:
    """The stored user behind this request's token."""

    return remember_user(request.app.state.storage, request.state.principal.identity)


def timestamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def feedback_body(feedback: StoredFeedback | None) -> dict | None:
    if feedback is None:
        return None

    return {
        "message_id": str(feedback.message_id),
        "rating": feedback.rating,
        "reason": feedback.reason,
        "created_at": timestamp(feedback.created_at),
        "updated_at": timestamp(feedback.updated_at),
    }


def message_body(message: StoredMessage) -> dict:
    return {
        "id": str(message.id),
        "role": message.role,
        "content": message.content,
        "created_at": timestamp(message.created_at),
        "answer": message.answer,
        "feedback": feedback_body(message.feedback),
    }


def conversation_body(conversation: StoredConversation) -> dict:
    body = {
        "id": str(conversation.id),
        "title": conversation.title,
        "created_at": timestamp(conversation.created_at),
        "updated_at": timestamp(conversation.updated_at),
        "message_count": conversation.message_count,
    }

    if conversation.messages is not None:
        body["messages"] = [message_body(message) for message in conversation.messages]

    return body


def conversation_id_of(value: str):
    """An identifier that is not a UUID names nothing: the route's 404."""

    identifier = as_uuid(value)

    if identifier is None:
        raise ConversationNotFound()

    return identifier


def register(app: FastAPI) -> None:
    """Add the conversation routes to `app`.

    Directly on the application, not through a router: its routes then
    appear in `app.routes`, which the tests walk to check that every route
    requires a token and that none was added by accident.
    """

    @app.post("/conversations", status_code=201)
    def create(body: CreateConversation, request: Request):
        """Start a conversation. It belongs to the caller."""

        user = current_user(request)

        return conversation_body(create_conversation(request.app.state.storage, user.id, body.title))


    @app.get("/conversations")
    def list_own(
        request: Request,
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
        cursor: str | None = Query(default=None, max_length=512),
    ):
        """The caller's conversations, most recently updated first."""

        user = current_user(request)
        page, next_cursor = list_conversations(request.app.state.storage, user.id, limit, cursor)

        return {
            "conversations": [conversation_body(conversation) for conversation in page],
            "next_cursor": next_cursor,
        }


    @app.get("/conversations/{conversation_id}")
    def read(conversation_id: str, request: Request):
        """One of the caller's conversations, with its messages, oldest first."""

        identifier = conversation_id_of(conversation_id)
        user = current_user(request)

        conversation = get_conversation(request.app.state.storage, user.id, identifier)
        # Where it stands in a guided workflow: the only statement of that.
        state = state_of(conversation.messages) if request.app.state.workflows else None

        return {**conversation_body(conversation), "workflow": state.public() if state else None}


    @app.delete("/conversations/{conversation_id}/workflow", status_code=204)
    def leave(conversation_id: str, request: Request):
        """Leave the guided workflow the conversation is in. The same
        answer when it is in none."""

        identifier = conversation_id_of(conversation_id)
        user = current_user(request)

        leave_workflow(request.app.state.storage, user.id, identifier)

        return Response(status_code=204)


    @app.delete("/conversations/{conversation_id}", status_code=204)
    def remove(conversation_id: str, request: Request):
        """Delete one of the caller's conversations, with its messages and
        their feedback, permanently."""

        identifier = conversation_id_of(conversation_id)
        user = current_user(request)

        # Only the caller's own question can be in the way: the check names
        # the asker, so it says nothing about anyone else's conversation.
        if request.app.state.questions.conversation_in_progress(identifier, request.app.state.asker(request)):
            raise QuestionInProgress()

        delete_conversation(request.app.state.storage, user.id, identifier)

        return Response(status_code=204)
