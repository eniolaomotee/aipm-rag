"""What the connector routes keep in the application database: each user's
credentials, encrypted, and the writes the assistant proposed.

As in `app_store`, every function takes the owner's user ID and puts it in
the WHERE clause: there is no way to read or change someone else's
credentials or actions by ID alone. A database failure is raised as
`StorageUnavailable`, without the driver's message.

Credentials are sealed with AES-GCM under `AIPM_CONNECTOR_KEY`, with the user
and the connector as associated data: a sealed value copied to another row
does not open. They are opened only to run an operation, never returned.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import secrets
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import (
    ACCOUNT_MAX_LENGTH,
    ConnectorActionDB,
    ConnectorCredentialDB,
    ConnectorOAuthStateDB,
)
from aipm_rag.app_store import StorageUnavailable
from aipm_rag.connectors.base import Credentials, RejectedCredentials
from aipm_rag.connectors.dispatch import ProposedWrite
from aipm_rag.connectors.registry import KEY_SETTING, ConnectorConfigurationError

logger = logging.getLogger(__name__)

ACTION_TTL = timedelta(minutes=30)
# An action still `running` this long after it was confirmed was interrupted
# (the server stopped mid-way). It is closed as failed and never run again.
RUNNING_LIMIT = timedelta(minutes=10)
OUTCOME_UNKNOWN = {
    "code": "outcome_unknown",
    "message": "The action was interrupted, and it is not known whether it was done. "
               "Check the service before asking again.",
}
# How long a user has to approve on the service's page and come back.
OAUTH_STATE_TTL = timedelta(minutes=10)
# Approved, but the account reaches several sites and none is chosen yet:
# kept under this name, which no connector has, so it counts as not connected.
PENDING_SUFFIX = ".pending"
SEALED_PREFIX = "v1."
NONCE_BYTES = 12
KEY_BYTES = 32

PENDING, RUNNING, DONE, FAILED, CANCELLED, EXPIRED = (
    "pending", "running", "done", "failed", "cancelled", "expired",
)


class ActionNotFound(Exception):
    """No such action, or it is not this user's. The two are not told apart."""


class ActionNotPending(Exception):
    """The action has been confirmed, cancelled, or has expired."""


class OAuthStateInvalid(Exception):
    """The `state` is unknown, expired, already used, or another user's.
    The four are not told apart."""


class CredentialsUnreadable(Exception):
    """Stored credentials that do not open with the current key: the key has
    changed, or the row was moved. Treated as not connected."""


# --- Sealing -----------------------------------------------------------------


class CredentialBox:
    """Seals and opens credentials with one key. Its repr shows no key."""

    def __init__(self, key: bytes):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if len(key) != KEY_BYTES:
            raise ConnectorConfigurationError(f"{KEY_SETTING} must hold {KEY_BYTES} bytes.")

        self._aead = AESGCM(key)

    @classmethod
    def from_setting(cls, value: str) -> CredentialBox:
        """From `AIPM_CONNECTOR_KEY`: 32 random bytes, URL-safe base64, as
        `python -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`
        prints. Raises ConnectorConfigurationError, naming the setting only."""

        try:
            key = base64.urlsafe_b64decode(value.strip().encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError):
            raise ConnectorConfigurationError(
                f"{KEY_SETTING} must be {KEY_BYTES} random bytes in URL-safe base64. See docs/connectors.md."
            ) from None

        if len(key) != KEY_BYTES:
            raise ConnectorConfigurationError(
                f"{KEY_SETTING} must be {KEY_BYTES} random bytes in URL-safe base64. See docs/connectors.md."
            )

        return cls(key)

    def __repr__(self) -> str:
        return "CredentialBox()"

    @staticmethod
    def _bound_to(user_id: uuid.UUID, connector: str) -> bytes:
        return f"{user_id}:{connector}".encode()

    def seal(self, user_id: uuid.UUID, connector: str, values: Mapping[str, str]) -> str:
        nonce = os.urandom(NONCE_BYTES)
        plain = json.dumps(dict(values), sort_keys=True).encode()
        sealed = self._aead.encrypt(nonce, plain, self._bound_to(user_id, connector))

        return SEALED_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")

    def open(self, user_id: uuid.UUID, connector: str, sealed: str) -> Credentials:
        from cryptography.exceptions import InvalidTag

        if not sealed.startswith(SEALED_PREFIX):
            raise CredentialsUnreadable()

        try:
            raw = base64.urlsafe_b64decode(sealed[len(SEALED_PREFIX):].encode("ascii"))
            plain = self._aead.decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], self._bound_to(user_id, connector))
            values = json.loads(plain)
        except (InvalidTag, binascii.Error, ValueError):
            raise CredentialsUnreadable() from None

        return Credentials(values)


# --- Credentials -------------------------------------------------------------


@dataclass(frozen=True)
class StoredConnection:
    connector: str
    account: str | None
    connected_at: datetime


def _sessions(SessionLocal: sessionmaker | None) -> sessionmaker:
    if SessionLocal is None:
        raise StorageUnavailable()

    return SessionLocal


def save_credentials(
    SessionLocal, box: CredentialBox, user_id: uuid.UUID, connector: str,
    values: Mapping[str, str], account: str | None,
) -> StoredConnection:
    """Store credentials the service has accepted, replacing any before."""

    sealed = box.seal(user_id, connector, values)
    account = account[:ACCOUNT_MAX_LENGTH] if account else None
    statement = (
        insert(ConnectorCredentialDB)
        .values(id=uuid.uuid4(), user_id=user_id, connector=connector, sealed=sealed, account=account)
        .on_conflict_do_update(
            constraint="uq_connector_credentials_user",
            set_={"sealed": sealed, "account": account, "connected_at": func.now()},
        )
        .returning(ConnectorCredentialDB.connector, ConnectorCredentialDB.account, ConnectorCredentialDB.connected_at)
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            row = session.execute(statement).one()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return StoredConnection(row.connector, row.account, row.connected_at)


def connections(SessionLocal, user_id: uuid.UUID) -> dict[str, StoredConnection]:
    """This user's connected connectors, by name. Nothing secret is read."""

    statement = select(
        ConnectorCredentialDB.connector, ConnectorCredentialDB.account, ConnectorCredentialDB.connected_at
    ).where(ConnectorCredentialDB.user_id == user_id)

    try:
        with _sessions(SessionLocal)() as session:
            rows = session.execute(statement).all()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return {row.connector: StoredConnection(row.connector, row.account, row.connected_at) for row in rows}


def forget_credentials(SessionLocal, user_id: uuid.UUID, connector: str) -> None:
    """Delete this user's credentials for a connector and cancel their
    pending actions on it, together."""

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(
                delete(ConnectorCredentialDB).where(
                    ConnectorCredentialDB.user_id == user_id,
                    ConnectorCredentialDB.connector.in_((connector, connector + PENDING_SUFFIX)),
                )
            )
            session.execute(
                update(ConnectorActionDB)
                .where(
                    ConnectorActionDB.user_id == user_id,
                    ConnectorActionDB.connector == connector,
                    ConnectorActionDB.status == PENDING,
                )
                .values(status=CANCELLED, updated_at=func.now())
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def _cancel_pending(session, user_id: uuid.UUID, connector: str) -> None:
    session.execute(
        update(ConnectorActionDB)
        .where(
            ConnectorActionDB.user_id == user_id,
            ConnectorActionDB.connector == connector,
            ConnectorActionDB.status == PENDING,
        )
        .values(status=CANCELLED, updated_at=func.now())
    )


def credentials_lookup(
    SessionLocal, box: CredentialBox, user_id: uuid.UUID, registry=None
) -> Callable[[str], Credentials | None]:
    """`connector name -> this user's credentials, or None`, for the
    dispatcher. Credentials that no longer open count as not connected.

    With `registry`, the access of a connector approved on the service's own
    page is renewed here when it is about to run out. The row is locked
    while the service is asked, so two requests never renew at once: the
    service replaces the refresh token each time, and the second would
    present one that is no longer valid. When the service says the approval
    is gone, the credentials are deleted, the user's pending actions on that
    connector are cancelled, and the answer is None: not connected.
    """

    def lookup(connector: str) -> Credentials | None:
        oauth = None

        for known in registry or ():
            if known.name == connector.removesuffix(PENDING_SUFFIX):
                oauth = known.oauth
        statement = select(ConnectorCredentialDB).where(
            ConnectorCredentialDB.user_id == user_id, ConnectorCredentialDB.connector == connector
        )

        try:
            with _sessions(SessionLocal).begin() as session:
                row = session.execute(statement.with_for_update() if oauth else statement).scalar_one_or_none()

                if row is None:
                    return None

                try:
                    credentials = box.open(user_id, connector, row.sealed)
                except CredentialsUnreadable:
                    logger.warning("connector credentials cannot be opened with the current key; treated as not connected")
                    return None

                if oauth is None or "refresh_token" not in credentials or not oauth.due(credentials):
                    return credentials

                try:
                    renewed = oauth.renew(credentials)
                except RejectedCredentials:
                    # Withdrawn at the service, the password changed, or unused too long.
                    session.delete(row)
                    _cancel_pending(session, user_id, connector)
                    logger.info("connector approval is gone; credentials forgotten connector=%s", connector)

                    return None

                # Stored in the same step: the old refresh token no longer works.
                row.sealed = box.seal(user_id, connector, renewed)

                return Credentials(renewed)
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error

    return lookup


# --- A connection made on the service's own sign-in page ------------------------


def _state_hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def create_oauth_state(
    SessionLocal, user_id: uuid.UUID, connector: str, return_to: str | None
) -> tuple[str, datetime]:
    """A new `state` for this user and connector: 256 random bits, of which
    only the hash is stored. -> (the state, when it stops working). States
    that have run out are removed on the way."""

    state = secrets.token_urlsafe(32)

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(delete(ConnectorOAuthStateDB).where(ConnectorOAuthStateDB.expires_at < func.now()))
            expires_at = session.execute(
                insert(ConnectorOAuthStateDB)
                .values(
                    id=uuid.uuid4(), user_id=user_id, connector=connector, state_hash=_state_hash(state),
                    return_to=return_to, expires_at=func.now() + OAUTH_STATE_TTL,
                )
                .returning(ConnectorOAuthStateDB.expires_at)
            ).scalar_one()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return state, expires_at


def use_oauth_state(SessionLocal, user_id: uuid.UUID, connector: str, state: str) -> str | None:
    """Use up a `state`, once, in one statement. -> its `return_to`.
    Raises OAuthStateInvalid for one that is unknown, expired, already used,
    for another connector, or another user's."""

    statement = (
        update(ConnectorOAuthStateDB)
        .where(
            ConnectorOAuthStateDB.state_hash == _state_hash(state),
            ConnectorOAuthStateDB.user_id == user_id,
            ConnectorOAuthStateDB.connector == connector,
            ConnectorOAuthStateDB.used_at.is_(None),
            ConnectorOAuthStateDB.expires_at > func.now(),
        )
        .values(used_at=func.now())
        .returning(ConnectorOAuthStateDB.return_to)
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            found = session.execute(statement).first()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if found is None:
        raise OAuthStateInvalid()

    return found.return_to


def forget_pending(SessionLocal, user_id: uuid.UUID, connector: str) -> None:
    """Drop an approval that was waiting for a site to be chosen."""

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(
                delete(ConnectorCredentialDB).where(
                    ConnectorCredentialDB.user_id == user_id,
                    ConnectorCredentialDB.connector == connector + PENDING_SUFFIX,
                )
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def cancel_pending_actions(SessionLocal, user_id: uuid.UUID, connector: str) -> None:
    try:
        with _sessions(SessionLocal).begin() as session:
            _cancel_pending(session, user_id, connector)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


# --- Actions -----------------------------------------------------------------


@dataclass(frozen=True)
class StoredAction:
    id: uuid.UUID
    connector: str
    operation: str
    arguments: dict
    summary: str
    status: str
    result: dict | None
    conversation_id: uuid.UUID | None
    message_id: uuid.UUID | None
    created_at: datetime
    expires_at: datetime

    @property
    def write(self) -> ProposedWrite:
        return ProposedWrite(self.connector, self.operation, self.arguments, self.summary)


def _stored(row: ConnectorActionDB) -> StoredAction:
    return StoredAction(
        id=row.id,
        connector=row.connector,
        operation=row.operation,
        arguments=row.arguments,
        summary=row.summary,
        status=row.status,
        result=row.result,
        conversation_id=row.conversation_id,
        message_id=row.message_id,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


def _yours(user_id: uuid.UUID, action_id: uuid.UUID):
    return and_(ConnectorActionDB.id == action_id, ConnectorActionDB.user_id == user_id)


def _expire(session, condition) -> None:
    """A pending action past its time is expired, for good; and one left
    `running` past RUNNING_LIMIT is failed with `outcome_unknown`."""

    session.execute(
        update(ConnectorActionDB)
        .where(condition, ConnectorActionDB.status == PENDING, ConnectorActionDB.expires_at <= func.now())
        .values(status=EXPIRED, updated_at=func.now())
    )
    session.execute(
        update(ConnectorActionDB)
        .where(
            condition,
            ConnectorActionDB.status == RUNNING,
            ConnectorActionDB.updated_at <= func.now() - RUNNING_LIMIT,
        )
        .values(status=FAILED, result=OUTCOME_UNKNOWN, updated_at=func.now())
    )


def propose_action(
    SessionLocal, user_id: uuid.UUID, write: ProposedWrite,
    conversation_id: uuid.UUID | None = None, message_id: uuid.UUID | None = None,
) -> StoredAction:
    """Keep a write to be confirmed within `ACTION_TTL`."""

    statement = (
        insert(ConnectorActionDB)
        .values(
            id=uuid.uuid4(),
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            connector=write.connector,
            operation=write.operation,
            arguments=write.arguments,
            summary=write.summary,
            status=PENDING,
            expires_at=func.now() + ACTION_TTL,
        )
        .returning(ConnectorActionDB)
    )

    try:
        with _sessions(SessionLocal).begin() as session:
            return _stored(session.execute(statement).scalar_one())
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def get_action(SessionLocal, user_id: uuid.UUID, action_id: uuid.UUID) -> StoredAction:
    try:
        with _sessions(SessionLocal).begin() as session:
            _expire(session, _yours(user_id, action_id))
            row = session.execute(select(ConnectorActionDB).where(_yours(user_id, action_id))).scalar_one_or_none()
            action = _stored(row) if row is not None else None
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if action is None:
        raise ActionNotFound()

    return action


def claim_action(SessionLocal, user_id: uuid.UUID, action_id: uuid.UUID) -> StoredAction:
    """Move a pending, unexpired action of this user's to `running`, in one
    statement: of two confirmations at once, one gets it and the other is
    refused. Raises ActionNotFound or ActionNotPending."""

    try:
        with _sessions(SessionLocal).begin() as session:
            _expire(session, _yours(user_id, action_id))
            row = session.execute(
                update(ConnectorActionDB)
                .where(_yours(user_id, action_id), ConnectorActionDB.status == PENDING)
                .values(status=RUNNING, updated_at=func.now())
                .returning(ConnectorActionDB)
            ).scalar_one_or_none()
            claimed = _stored(row) if row is not None else None
            exists = claimed is not None or session.execute(
                select(ConnectorActionDB.id).where(_yours(user_id, action_id))
            ).first() is not None
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if claimed is None:
        raise ActionNotPending() if exists else ActionNotFound()

    return claimed


def finish_action(SessionLocal, user_id: uuid.UUID, action_id: uuid.UUID, status: str, result: dict) -> StoredAction:
    """Record how a running action ended: `done` or `failed`."""

    if status not in (DONE, FAILED):
        raise ValueError("an action finishes as done or failed")

    try:
        with _sessions(SessionLocal).begin() as session:
            row = session.execute(
                update(ConnectorActionDB)
                .where(_yours(user_id, action_id), ConnectorActionDB.status == RUNNING)
                .values(status=status, result=result, updated_at=func.now())
                .returning(ConnectorActionDB)
            ).scalar_one_or_none()
            finished = _stored(row) if row is not None else None
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if finished is None:
        raise ActionNotPending()

    return finished


def cancel_action(SessionLocal, user_id: uuid.UUID, action_id: uuid.UUID) -> StoredAction:
    """Cancel a pending action. Cancelling a cancelled one is accepted."""

    try:
        with _sessions(SessionLocal).begin() as session:
            _expire(session, _yours(user_id, action_id))
            session.execute(
                update(ConnectorActionDB)
                .where(_yours(user_id, action_id), ConnectorActionDB.status == PENDING)
                .values(status=CANCELLED, updated_at=func.now())
            )
            row = session.execute(select(ConnectorActionDB).where(_yours(user_id, action_id))).scalar_one_or_none()
            action = _stored(row) if row is not None else None
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if action is None:
        raise ActionNotFound()

    if action.status != CANCELLED:
        raise ActionNotPending()

    return action


def attach_action(SessionLocal, user_id: uuid.UUID, action_id: uuid.UUID, message_id: uuid.UUID) -> None:
    """Record which stored answer proposed the action."""

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(
                update(ConnectorActionDB).where(_yours(user_id, action_id)).values(message_id=message_id)
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error
