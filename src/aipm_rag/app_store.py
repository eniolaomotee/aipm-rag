"""What the API reads and writes in the application database.

Every function takes the application's own session factory (see
`aipm_rag.app_database`) and nothing else that could reach a database. A
failure of the database is raised as `StorageUnavailable`, without the
driver's message, which can name a host and a user.
"""

import base64
import binascii
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased, selectinload, sessionmaker

from aipm_rag.app_models import ConversationDB, FeedbackDB, MessageDB, UserDB
from aipm_rag.auth import Identity


class StorageUnavailable(Exception):
    """The application database could not be read or written."""


@dataclass(frozen=True)
class StoredUser:
    id: uuid.UUID
    email: str
    name: str | None


def remember_user(SessionLocal: sessionmaker | None, identity: Identity) -> StoredUser:
    """The stored user for a verified identity, created at first sight.

    A user is the identity (`tenant_id` and `object_id`), not the address:
    an address that changes keeps its user, and its latest value is kept.
    One statement, so two first requests at once make one user.
    """

    if SessionLocal is None:
        raise StorageUnavailable()

    statement = (
        insert(UserDB)
        .values(
            id=uuid.uuid4(),
            tenant_id=identity.tenant_id,
            object_id=identity.object_id,
            email=identity.email,
            name=identity.name,
        )
        .on_conflict_do_update(
            constraint="uq_users_identity",
            set_={"email": identity.email, "name": identity.name, "last_seen_at": func.now()},
        )
        .returning(UserDB.id, UserDB.email, UserDB.name)
    )

    try:
        with SessionLocal.begin() as session:
            row = session.execute(statement).one()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return StoredUser(id=row.id, email=row.email, name=row.name)


# --- Conversations ---------------------------------------------------------------
#
# Every function here takes the owner's user ID and puts it in the WHERE
# clause. There is no function that finds a conversation by its ID alone, so
# there is nothing a route could call to reach someone else's.


class ConversationNotFound(Exception):
    """No such conversation, or it is not this user's. The two are not told apart."""


class InvalidCursor(Exception):
    """A cursor this server did not issue."""


@dataclass(frozen=True)
class StoredFeedback:
    message_id: uuid.UUID
    rating: str
    reason: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class StoredMessage:
    id: uuid.UUID
    role: str
    content: str
    created_at: datetime
    answer: dict | None
    feedback: StoredFeedback | None


@dataclass(frozen=True)
class StoredConversation:
    id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime
    message_count: int
    # Filled only when a single conversation is read.
    messages: tuple[StoredMessage, ...] | None = None


def _sessions(SessionLocal: sessionmaker | None) -> sessionmaker:
    if SessionLocal is None:
        raise StorageUnavailable()

    return SessionLocal


def as_uuid(value: str) -> uuid.UUID | None:
    """The UUID an identifier in a path stands for, or None."""

    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None

    # Only the canonical spelling, so that one conversation has one address.
    return parsed if str(parsed) == value.lower() else None


def _message_count():
    return (
        select(func.count(MessageDB.id))
        .where(MessageDB.conversation_id == ConversationDB.id)
        .correlate(ConversationDB)
        .scalar_subquery()
    )


def create_conversation(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, title: str | None
) -> StoredConversation:
    try:
        with _sessions(SessionLocal).begin() as session:
            # The row comes back from the INSERT itself, so nothing here
            # reads a conversation by its ID alone.
            row = session.execute(
                insert(ConversationDB)
                .values(id=uuid.uuid4(), user_id=user_id, title=title)
                .returning(ConversationDB.id, ConversationDB.created_at, ConversationDB.updated_at)
            ).one()

            return StoredConversation(
                id=row.id,
                title=title,
                created_at=row.created_at,
                updated_at=row.updated_at,
                message_count=0,
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def encode_cursor(updated_at: datetime, identifier: uuid.UUID) -> str:
    raw = json.dumps([updated_at.isoformat(), str(identifier)]).encode()

    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Where a page ended. A cursor is a position, not a permission: it
    names no user, and every query that uses one still filters by owner."""

    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        moment, identifier = json.loads(raw)
        moment = datetime.fromisoformat(moment)
        identifier = uuid.UUID(identifier)
    except (ValueError, TypeError, binascii.Error):
        raise InvalidCursor() from None

    if moment.tzinfo is None:
        raise InvalidCursor()

    return moment, identifier


def list_conversations(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, limit: int, cursor: str | None
) -> tuple[list[StoredConversation], str | None]:
    """This user's conversations, most recently updated first, and the
    cursor of the next page or None."""

    statement = (
        select(ConversationDB, _message_count())
        .where(ConversationDB.user_id == user_id)
        .order_by(ConversationDB.updated_at.desc(), ConversationDB.id.desc())
        .limit(limit + 1)
    )

    if cursor is not None:
        statement = statement.where(
            tuple_(ConversationDB.updated_at, ConversationDB.id) < decode_cursor(cursor)
        )

    try:
        with _sessions(SessionLocal)() as session:
            rows = session.execute(statement).all()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    page = [
        StoredConversation(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
            message_count=count,
        )
        for conversation, count in rows[:limit]
    ]
    more = len(rows) > limit

    return page, encode_cursor(page[-1].updated_at, page[-1].id) if more else None


def get_conversation(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> StoredConversation:
    statement = (
        select(ConversationDB)
        .where(ConversationDB.id == conversation_id, ConversationDB.user_id == user_id)
        .options(selectinload(ConversationDB.messages).selectinload(MessageDB.feedback))
    )

    try:
        with _sessions(SessionLocal)() as session:
            conversation = session.execute(statement).scalar_one_or_none()

            if conversation is None:
                raise ConversationNotFound()

            messages = tuple(
                StoredMessage(
                    id=message.id,
                    role=message.role,
                    content=message.content,
                    created_at=message.created_at,
                    answer=message.answer,
                    feedback=(
                        StoredFeedback(
                            message_id=message.id,
                            rating=message.feedback.rating,
                            reason=message.feedback.reason,
                            created_at=message.feedback.created_at,
                            updated_at=message.feedback.updated_at,
                        )
                        if message.feedback is not None
                        else None
                    ),
                )
                for message in conversation.messages
            )

            return StoredConversation(
                id=conversation.id,
                title=conversation.title,
                created_at=conversation.created_at,
                updated_at=conversation.updated_at,
                message_count=len(messages),
                messages=messages,
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def delete_conversation(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> None:
    """Delete it with its messages and their feedback. The database cascades."""

    statement = delete(ConversationDB).where(
        ConversationDB.id == conversation_id, ConversationDB.user_id == user_id
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            deleted = session.execute(statement).rowcount
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if not deleted:
        raise ConversationNotFound()


# --- Turns -----------------------------------------------------------------------

TITLE_FROM_QUESTION_CHARS = 80


def append_turn(
    SessionLocal: sessionmaker | None,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    question: str,
    answer_text: str,
    retrieval_query: str,
    response: Callable[[uuid.UUID], dict],
    cache_key: str | None = None,
) -> uuid.UUID:
    """Store a question and its answer as the next turn of this user's
    conversation, in one transaction. Returns the answer message's ID.

    `response(message_id)` gives the response body to keep with the answer;
    it is built here because it contains the ID this function assigns.

    The conversation row is locked while the turn is added, so two answers
    arriving at once take consecutive positions. A conversation that is not
    this user's, or was deleted while the model was writing, is not found.
    """

    message_id = uuid.uuid4()

    try:
        with _sessions(SessionLocal).begin() as session:
            conversation = session.execute(
                select(ConversationDB)
                .where(ConversationDB.id == conversation_id, ConversationDB.user_id == user_id)
                .with_for_update()
            ).scalar_one_or_none()

            if conversation is None:
                raise ConversationNotFound()

            position = session.execute(
                select(func.coalesce(func.max(MessageDB.position), -1) + 1).where(
                    MessageDB.conversation_id == conversation_id
                )
            ).scalar_one()

            session.add_all(
                [
                    MessageDB(
                        conversation_id=conversation_id,
                        position=position,
                        role="user",
                        content=question,
                    ),
                    MessageDB(
                        id=message_id,
                        conversation_id=conversation_id,
                        position=position + 1,
                        role="assistant",
                        content=answer_text,
                        answer=response(message_id),
                        retrieval_query=retrieval_query,
                        cache_key=cache_key,
                    ),
                ]
            )

            conversation.updated_at = func.now()

            if conversation.title is None:
                conversation.title = " ".join(question.split())[:TITLE_FROM_QUESTION_CHARS]
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return message_id


def leave_workflow(
    SessionLocal: sessionmaker | None, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> None:
    """Mark the workflow this user's conversation is in as left. Nothing is
    added to the conversation: the stored copy of the last answer's
    `workflow` gains `left`. Does nothing when that answer carries no
    workflow in progress. A conversation that is not this user's is not
    found."""

    try:
        with _sessions(SessionLocal).begin() as session:
            conversation = session.execute(
                select(ConversationDB)
                .where(ConversationDB.id == conversation_id, ConversationDB.user_id == user_id)
                .with_for_update()
            ).scalar_one_or_none()

            if conversation is None:
                raise ConversationNotFound()

            last = session.execute(
                select(MessageDB)
                .where(MessageDB.conversation_id == conversation_id, MessageDB.role == "assistant")
                .order_by(MessageDB.position.desc())
                .limit(1)
            ).scalar_one_or_none()
            answer = last.answer if last is not None else None
            stored = answer.get("workflow") if isinstance(answer, dict) else None

            if isinstance(stored, dict) and stored.get("done") is False and stored.get("left") is not True:
                # A new object: a change inside the stored one is not seen.
                last.answer = {**answer, "workflow": {**stored, "left": True}}
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


# --- Feedback --------------------------------------------------------------------


class MessageNotFound(Exception):
    """No such answer, it is not this user's, or it is a question. Not told apart."""


@dataclass(frozen=True)
class FeedbackEntry:
    """A rating as an admin sees it: with the question and the answer it is
    about, and with nothing that says whose it is."""

    id: uuid.UUID
    message_id: uuid.UUID
    rating: str
    reason: str | None
    created_at: datetime
    updated_at: datetime
    question: str | None
    retrieval_query: str | None
    answer: dict | None


def _own_answer(session, user_id: uuid.UUID, message_id: uuid.UUID) -> None:
    """Raises MessageNotFound unless `message_id` is an answer in one of this
    user's conversations. The conversation row is locked until the
    transaction ends, so the answer cannot be deleted under the rating."""

    found = session.execute(
        select(MessageDB.id)
        .join(ConversationDB, ConversationDB.id == MessageDB.conversation_id)
        .where(
            MessageDB.id == message_id,
            MessageDB.role == "assistant",
            ConversationDB.user_id == user_id,
        )
        .with_for_update(of=ConversationDB)
    ).scalar_one_or_none()

    if found is None:
        raise MessageNotFound()


def set_feedback(
    SessionLocal: sessionmaker | None,
    user_id: uuid.UUID,
    message_id: uuid.UUID,
    rating: str,
    reason: str | None,
) -> StoredFeedback:
    """Rate one of this user's answers. A second rating replaces the first,
    reason included."""

    statement = (
        insert(FeedbackDB)
        .values(message_id=message_id, user_id=user_id, rating=rating, reason=reason)
        .on_conflict_do_update(
            constraint="uq_feedback_message",
            set_={"rating": rating, "reason": reason, "updated_at": func.now()},
        )
        .returning(FeedbackDB.rating, FeedbackDB.reason, FeedbackDB.created_at, FeedbackDB.updated_at)
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            _own_answer(session, user_id, message_id)
            row = session.execute(statement).one()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return StoredFeedback(
        message_id=message_id,
        rating=row.rating,
        reason=row.reason,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def answer_cache_key(SessionLocal: sessionmaker | None, message_id: uuid.UUID) -> str | None:
    """The answer-cache entry this answer is or came from, if any."""

    try:
        with _sessions(SessionLocal)() as session:
            return session.execute(
                select(MessageDB.cache_key).where(MessageDB.id == message_id)
            ).scalar_one_or_none()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def delete_feedback(SessionLocal: sessionmaker | None, user_id: uuid.UUID, message_id: uuid.UUID) -> None:
    """Remove this user's rating of one of their answers, if there is one."""

    try:
        with _sessions(SessionLocal).begin() as session:
            _own_answer(session, user_id, message_id)
            session.execute(
                delete(FeedbackDB).where(FeedbackDB.message_id == message_id, FeedbackDB.user_id == user_id)
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def list_feedback(
    SessionLocal: sessionmaker | None, limit: int, cursor: str | None, rating: str | None = None
) -> tuple[list[FeedbackEntry], str | None]:
    """Every rating, newest first, for an admin. The caller checks the role.

    No column of `users` or `conversations` is selected, and the user's and
    the conversation's identifiers are not either: the result cannot say
    whose a rating is.
    """

    answer = aliased(MessageDB)
    question = aliased(MessageDB)
    statement = (
        select(
            FeedbackDB.id,
            FeedbackDB.message_id,
            FeedbackDB.rating,
            FeedbackDB.reason,
            FeedbackDB.created_at,
            FeedbackDB.updated_at,
            question.content.label("question"),
            answer.retrieval_query,
            answer.answer,
        )
        .join(answer, answer.id == FeedbackDB.message_id)
        .outerjoin(
            question,
            (question.conversation_id == answer.conversation_id)
            & (question.position == answer.position - 1)
            & (question.role == "user"),
        )
        .order_by(FeedbackDB.created_at.desc(), FeedbackDB.id.desc())
        .limit(limit + 1)
    )

    if rating is not None:
        statement = statement.where(FeedbackDB.rating == rating)
    if cursor is not None:
        statement = statement.where(tuple_(FeedbackDB.created_at, FeedbackDB.id) < decode_cursor(cursor))

    try:
        with _sessions(SessionLocal)() as session:
            rows = session.execute(statement).all()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    page = [
        FeedbackEntry(
            id=row.id,
            message_id=row.message_id,
            rating=row.rating,
            reason=row.reason,
            created_at=row.created_at,
            updated_at=row.updated_at,
            question=row.question,
            retrieval_query=row.retrieval_query,
            answer=row.answer,
        )
        for row in rows[:limit]
    ]
    more = len(rows) > limit

    return page, encode_cursor(page[-1].created_at, page[-1].id) if more else None
