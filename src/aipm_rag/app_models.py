"""Tables of the application database: users, conversations, messages,
feedback, and what sign-in keeps: invites, sign-in links and sessions.

These live in their own database, `aipm_rag_app`, and have their own
declarative base and their own migrations (`alembic_app/`). Nothing here is
part of the knowledge database, and no table name is shared with it; see
docs/app-database.md.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# The migration a running server expects. A test fails if this is not the
# head of alembic_app/versions.
APP_SCHEMA_REVISION = "f7a9b1c3d5e7"

APP_TABLES = (
    "users", "conversations", "messages", "feedback",
    "invites", "sign_in_links", "sessions", "passwords",
    "answer_cache",
    "queue_tickets", "limit_events",
    "connector_credentials", "connector_actions",
    "saved_schedules",
    "connector_oauth_states",
    "digests",
)

# SHA-256, in hexadecimal.
TOKEN_HASH_LENGTH = 64
EMAIL_MAX_LENGTH = 320
# The longest text aipm_rag.passwords.hash_password returns, with room.
PASSWORD_HASH_MAX_LENGTH = 160
SESSION_BY_LINK = "link"
SESSION_BY_PASSWORD = "password"

MESSAGE_ROLES = ("user", "assistant")
FEEDBACK_RATINGS = ("up", "down")

TITLE_MAX_LENGTH = 200
REASON_MAX_LENGTH = 1000

CONNECTOR_NAME_MAX_LENGTH = 32
ACCOUNT_MAX_LENGTH = 200
ACTION_STATUSES = ("pending", "running", "done", "failed", "cancelled", "expired")


class AppBase(DeclarativeBase):
    """Base class of the application database's models only."""


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserDB(AppBase):
    """Someone who has signed in. `tenant_id` and `object_id` together are
    the identity a sign-in method gives; they are the unique key, and `id` is
    what everything else refers to. No role is stored: it is decided from
    configuration on every request. A password, if any, is in `passwords`.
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
    # For an answer that is, or came from, an entry of the answer cache: the
    # entry's key, so that a thumbs-down can remove it. Never returned.
    cache_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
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


# --- Sign-in ----------------------------------------------------------------------
#
# Nothing below holds a secret. A link and a session are each a random token
# that exists in full only in the email or the browser; these tables keep
# its SHA-256 hash.


class InviteDB(AppBase):
    """An address that may sign in. In force while `revoked_at` is null.

    Revoking keeps the row, so the list shows who was invited and when. An
    address can be invited again afterwards, as a new row; at most one row
    per address is in force.
    """

    __tablename__ = "invites"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="ck_invites_email_lower"),
        Index(
            "uq_invites_email_in_force", "email", unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        Index("ix_invites_created", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sign_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SignInLinkDB(AppBase):
    """A link that was emailed and has not been used. Using it deletes it."""

    __tablename__ = "sign_in_links"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_sign_in_links_token_hash"),
        CheckConstraint("email = lower(email)", name="ck_sign_in_links_email_lower"),
        Index("ix_sign_in_links_email", "email"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(TOKEN_HASH_LENGTH), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SessionDB(AppBase):
    """A signed-in browser. Signing out, or revoking the invite, deletes it."""

    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        Index("ix_sessions_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(TOKEN_HASH_LENGTH), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # "link" or "password": how the person proved who they are. A session
    # started by an emailed link may set a password without the old one.
    started_by: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=SESSION_BY_LINK
    )


class PasswordDB(AppBase):
    """The password of an address, as a salted hash (aipm_rag.passwords).

    Keyed by the address, not the user: someone registers before their
    first sign-in creates the user. It counts only once `confirmed_at` is
    set. Until then it is pending, and only the link whose hash is in
    `confirm_token_hash`, the one emailed for that registration, confirms
    it; so registering someone else's address gains nothing.
    """

    __tablename__ = "passwords"

    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(PASSWORD_HASH_MAX_LENGTH), nullable=False)
    confirm_token_hash: Mapped[str | None] = mapped_column(String(TOKEN_HASH_LENGTH), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = _created_at()


# --- Answers kept for identical questions --------------------------------------------


class AnswerCacheDB(AppBase):
    """An answer to a first question, kept to be given again.

    The key is a SHA-256 over the question and everything the answer
    depends on (`answer_cache.cache_key`); the question itself is not
    stored, and neither is who asked. See docs/answer-cache.md.
    """

    __tablename__ = "answer_cache"
    __table_args__ = (Index("ix_answer_cache_expires", "expires_at"),)

    key: Mapped[str] = mapped_column(String(TOKEN_HASH_LENGTH), primary_key=True)
    answer: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    hits: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


# --- The queue and the limits, when several workers share them -----------------------


class QueueTicketDB(AppBase):
    """One question waiting or being answered, on any worker.

    `user_key` and `conversation_key` are SHA-256 hashes: the table can say
    that two tickets are the same user's, not whose they are. `seen_at` is
    refreshed while the worker holding the ticket is alive; a ticket not
    seen for a while is removed, so a worker that dies holds no place.
    """

    __tablename__ = "queue_tickets"
    __table_args__ = (Index("ix_queue_tickets_seq", "seq", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    user_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    conversation_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class LimitEventDB(AppBase):
    """One counted attempt: a question asked, a sign-in link requested.

    `scope` names the limit; `key` is a SHA-256 hash of who or what is being
    counted within it, never an address.
    """

    __tablename__ = "limit_events"
    __table_args__ = (
        Index("ix_limit_events_scope_key_at", "scope", "key", "at"),
        Index("ix_limit_events_at", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


# --- Connectors ----------------------------------------------------------------------


class ConnectorCredentialDB(AppBase):
    """One user's credentials for one connector.

    `sealed` is the credentials encrypted with `AIPM_CONNECTOR_KEY`, bound to
    this user and this connector: a row copied to another user or connector
    cannot be opened. The values are never stored in clear. See
    `aipm_rag.connector_store`.
    """

    __tablename__ = "connector_credentials"
    __table_args__ = (UniqueConstraint("user_id", "connector", name="uq_connector_credentials_user"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    connector: Mapped[str] = mapped_column(String(CONNECTOR_NAME_MAX_LENGTH), nullable=False)
    sealed: Mapped[str] = mapped_column(Text, nullable=False)
    account: Mapped[str | None] = mapped_column(String(ACCOUNT_MAX_LENGTH), nullable=True)
    connected_at: Mapped[datetime] = _created_at()


class ConnectorActionDB(AppBase):
    """A write the assistant proposed, and what became of it.

    `arguments` are exactly what runs when the user confirms; `summary` was
    written from them by the server. Only a `pending` action that has not
    expired can be claimed, and claiming it moves it to `running` in the
    same statement, so it runs once.
    """

    __tablename__ = "connector_actions"
    __table_args__ = (
        CheckConstraint(
            "status IN (" + ", ".join(f"'{status}'" for status in ACTION_STATUSES) + ")",
            name="ck_connector_actions_status",
        ),
        Index("ix_connector_actions_user_status", "user_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    connector: Mapped[str] = mapped_column(String(CONNECTOR_NAME_MAX_LENGTH), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    arguments: Mapped[dict] = mapped_column(JSONB, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = _created_at()


SAVED_SCHEDULE_NAME_MAX_LENGTH = 120
RETURN_TO_MAX_LENGTH = 200


class ConnectorOAuthStateDB(AppBase):
    """The one-time `state` of a connection being made on a service's own
    sign-in page. Only its hash is stored. It belongs to one user and one
    connector, and is used at most once. See `aipm_rag.connector_store`."""

    __tablename__ = "connector_oauth_states"
    __table_args__ = (Index("ix_connector_oauth_states_expires", "expires_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    connector: Mapped[str] = mapped_column(String(CONNECTOR_NAME_MAX_LENGTH), nullable=False)
    state_hash: Mapped[str] = mapped_column(String(TOKEN_HASH_LENGTH), nullable=False, unique=True)
    return_to: Mapped[str | None] = mapped_column(String(RETURN_TO_MAX_LENGTH), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SavedScheduleDB(AppBase):
    """The input of a schedule, kept under a name by the user who saved it:
    the start date, the tasks and the holidays. The computed dates are not
    stored; `aipm_rag.schedule.build` makes them again. Checked by
    `aipm_rag.schedule` before it is written, so what is here can always
    be scheduled."""

    __tablename__ = "saved_schedules"
    __table_args__ = (
        # Listing a user's saved schedules, most recently updated first.
        Index("ix_saved_schedules_user_updated", "user_id", "updated_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(SAVED_SCHEDULE_NAME_MAX_LENGTH), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    tasks: Mapped[list] = mapped_column(JSONB, nullable=False)
    holidays: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


DIGEST_KINDS = ("standup", "overdue", "weekly", "critical")
DIGEST_MAX_LENGTH = 20_000


class DigestDB(AppBase):
    """A draft handed in by a scheduled job (docs/hermes.md): a Jira
    stand-up, an overdue list, a weekly summary, or this week's critical
    tasks. Plain text, written elsewhere; only ever stored and shown. It
    belongs to no user: the one account that may hand drafts in is a
    setting, and admins read them."""

    __tablename__ = "digests"
    __table_args__ = (
        # The newest of a kind, and the newest of all.
        Index("ix_digests_kind_created", "kind", "created_at", "id"),
        Index("ix_digests_created", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()
