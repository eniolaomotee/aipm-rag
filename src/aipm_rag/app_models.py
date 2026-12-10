"""Tables of the application database: users, conversations, messages, feedback.

These live in their own database, `aipm_rag_app`, and have their own
declarative base and their own migrations (`alembic_app/`). Nothing here is
part of the knowledge database, and no table name is shared with it; see
docs/app-database.md.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# The migration a running server expects. A test fails if this is not the
# head of alembic_app/versions.
APP_SCHEMA_REVISION = "a1f0c3d2e4b5"

APP_TABLES = ("users", "conversations", "messages", "feedback")

MESSAGE_ROLES = ("user", "assistant")
FEEDBACK_RATINGS = ("up", "down")

TITLE_MAX_LENGTH = 200
REASON_MAX_LENGTH = 1000


class AppBase(DeclarativeBase):
    """Base class of the application database's models only."""


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserDB(AppBase):
    """Someone who has signed in. Identified by Microsoft's tenant and object
    IDs, which do not change when an address does. No password and no role
    are stored: the role is decided from configuration on every request.
    """

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "object_id", name="uq_users_identity"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    last_seen_at: Mapped[datetime] = _created_at()

    conversations: Mapped[list["ConversationDB"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class ConversationDB(AppBase):
    __tablename__ = "conversations"
    __table_args__ = (
        # Listing a user's conversations, most recently updated first.
        Index("ix_conversations_user_updated", "user_id", "updated_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(String(TITLE_MAX_LENGTH), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()

    user: Mapped[UserDB] = relationship(back_populates="conversations")
    messages: Mapped[list["MessageDB"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="MessageDB.position",
    )


class MessageDB(AppBase):
    """One question or one answer. `position` orders a conversation.

    `answer` holds, for an assistant message, the response body that was
    returned for it. `retrieval_query` is what was searched for.
    """

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position", name="uq_messages_position"),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        CheckConstraint("position >= 0", name="ck_messages_position"),
        CheckConstraint(
            "(role = 'assistant') = (answer IS NOT NULL)", name="ck_messages_answer"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    retrieval_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created_at()

    conversation: Mapped[ConversationDB] = relationship(back_populates="messages")
    feedback: Mapped["FeedbackDB | None"] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True, uselist=False
    )


class FeedbackDB(AppBase):
    """A user's rating of one answer. At most one per message."""

    __tablename__ = "feedback"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_feedback_message"),
        CheckConstraint("rating IN ('up', 'down')", name="ck_feedback_rating"),
        Index("ix_feedback_created", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    rating: Mapped[str] = mapped_column(String(8), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()

    message: Mapped[MessageDB] = relationship(back_populates="feedback")
