"""Passwords in the application database: registering one, signing in with
one, and setting or changing one.

The rules, all enforced here:

- A password counts only once the address is confirmed. Registering stores
  it as pending together with the hash of one link; exchanging that link
  (aipm_rag.sign_in_store.exchange_link) confirms it. No other link does.
- Registering never touches the password of an address that already has an
  account. The caller sends that address an ordinary sign-in link.
- Signing in with a password asks the same question as every other way in:
  may this address sign in now?
- Hashing happens outside any database transaction: it takes a noticeable
  time, and a connection must not be held for it.
"""

import uuid
from collections.abc import Collection
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import (
    SESSION_BY_LINK,
    SESSION_BY_PASSWORD,
    PasswordDB,
    SessionDB,
    SignInLinkDB,
    UserDB,
)
from aipm_rag.app_store import StorageUnavailable, StoredUser
from aipm_rag.passwords import hash_password, verify_password
from aipm_rag.sign_in_store import (
    LINK_LIFETIME,
    NewSession,
    _allowed,
    _now,
    _sessions,
    new_token,
    open_session,
    password_confirmed,
    token_hash,
)


class InvalidCredentials(Exception):
    """The address and password sign nobody in, or the current password is
    missing or wrong. Deliberately carries no reason."""


def has_password(SessionLocal: sessionmaker | None, email: str) -> bool:
    """Whether the address has a confirmed password."""

    try:
        with _sessions(SessionLocal)() as session:
            return password_confirmed(session, email)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def register(
    SessionLocal: sessionmaker | None,
    email: str,
    password: str,
    admin_emails: Collection[str] = (),
    now: datetime | None = None,
    open_sign_up: bool = False,
) -> str | None:
    """Register `password` for `email`. Returns the token of a link to
    email, or None when the address may not sign in.

    For an address with no account, the password is stored as pending and
    the link confirms it. For an address that already has one, nothing
    about its password changes and the link is an ordinary sign-in link.
    The caller cannot tell the two apart, and does not need to.
    """

    now = _now(now)
    # Before the transaction, and whatever the address turns out to be, so
    # that the work done does not depend on it.
    hashed = hash_password(password)

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(delete(SignInLinkDB).where(SignInLinkDB.expires_at <= now))
            # A pending password whose link has expired can never be confirmed.
            session.execute(
                delete(PasswordDB).where(
                    PasswordDB.confirmed_at.is_(None), PasswordDB.updated_at <= now - LINK_LIFETIME
                )
            )

            if not _allowed(session, email, admin_emails, open_sign_up):
                return None

            token = new_token()
            link_hash = token_hash(token)
            session.add(
                SignInLinkDB(
                    id=uuid.uuid4(), email=email, token_hash=link_hash, expires_at=now + LINK_LIFETIME
                )
            )

            has_account = session.execute(
                select(
                    exists().where(UserDB.email == email)
                    | exists().where(PasswordDB.email == email, PasswordDB.confirmed_at.is_not(None))
                )
            ).scalar_one()

            if not has_account:
                session.execute(
                    insert(PasswordDB)
                    .values(
                        email=email, password_hash=hashed, confirm_token_hash=link_hash,
                        confirmed_at=None, updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=[PasswordDB.email],
                        set_={
                            "password_hash": hashed, "confirm_token_hash": link_hash,
                            "confirmed_at": None, "updated_at": now,
                        },
                    )
                )

            return token
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def sign_in(
    SessionLocal: sessionmaker | None,
    email: str,
    password: str,
    session_lifetime: timedelta,
    admin_emails: Collection[str] = (),
    now: datetime | None = None,
    open_sign_up: bool = False,
) -> NewSession:
    """Start a session with a password. Raises InvalidCredentials.

    One hash is computed on every call, also when the address has no
    password, so the time taken does not say which case it was.
    """

    now = _now(now)

    try:
        with _sessions(SessionLocal)() as session:
            stored = session.execute(
                select(PasswordDB.password_hash).where(
                    PasswordDB.email == email, PasswordDB.confirmed_at.is_not(None)
                )
            ).scalar_one_or_none()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if not verify_password(password, stored):
        raise InvalidCredentials()

    try:
        with _sessions(SessionLocal).begin() as session:
            # Asked again inside the transaction that starts the session,
            # together with whether the address may sign in at all.
            still = session.execute(
                select(PasswordDB.password_hash).where(
                    PasswordDB.email == email, PasswordDB.confirmed_at.is_not(None)
                )
            ).scalar_one_or_none()

            if still != stored or not _allowed(session, email, admin_emails, open_sign_up):
                raise InvalidCredentials()

            session_token, expires_at, user = open_session(
                session, email, now, session_lifetime, SESSION_BY_PASSWORD
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return NewSession(
        token=session_token,
        expires_at=expires_at,
        user=StoredUser(id=user.id, email=user.email, name=user.name),
        has_password=True,
    )


def set_password(
    SessionLocal: sessionmaker | None,
    session_token: str,
    email: str,
    password: str,
    current_password: str | None = None,
    now: datetime | None = None,
) -> None:
    """Set the first password of the session's account, or replace it, and
    end the account's other sessions. Raises InvalidCredentials.

    The current password is required when there is one, unless the session
    was started by an emailed link: that is how a forgotten password is
    replaced.
    """

    now = _now(now)
    this_session = token_hash(session_token)

    try:
        with _sessions(SessionLocal)() as session:
            row = session.execute(
                select(SessionDB.id, SessionDB.user_id, SessionDB.started_by)
                .join(UserDB, UserDB.id == SessionDB.user_id)
                .where(
                    SessionDB.token_hash == this_session,
                    SessionDB.expires_at > now,
                    UserDB.email == email,
                )
            ).one_or_none()
            stored = session.execute(
                select(PasswordDB.password_hash).where(
                    PasswordDB.email == email, PasswordDB.confirmed_at.is_not(None)
                )
            ).scalar_one_or_none()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if row is None:
        # The middleware accepted this session a moment ago; it has ended since.
        raise InvalidCredentials()

    if stored is not None and row.started_by != SESSION_BY_LINK:
        if current_password is None or not verify_password(current_password, stored):
            raise InvalidCredentials()

    hashed = hash_password(password)

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(
                insert(PasswordDB)
                .values(
                    email=email, password_hash=hashed, confirm_token_hash=None,
                    confirmed_at=now, updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=[PasswordDB.email],
                    set_={
                        "password_hash": hashed, "confirm_token_hash": None,
                        "confirmed_at": now, "updated_at": now,
                    },
                )
            )
            session.execute(
                delete(SessionDB).where(SessionDB.user_id == row.user_id, SessionDB.id != row.id)
            )
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error
