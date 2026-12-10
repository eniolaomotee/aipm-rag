"""What sign-in stores: invites, sign-in links and sessions.

In the application database, beside the users they belong to. Three rules
hold for everything here:

- **No token is stored.** A link and a session are random tokens that are
  returned once, to be emailed or sent to the browser. The tables keep the
  SHA-256 hash. The tokens are 256 random bits, so the hash needs no salt
  and a copy of the database signs nobody in.
- **A link works once.** It is consumed by one DELETE that also checks the
  expiry, so two exchanges at the same moment cannot both succeed.
- **Being allowed in is asked every time**: when a link is made, when it
  is exchanged, and whenever a session is used. Who is allowed depends on
  the sign-in mode (`_allowed`). By invitation: an address with an invite
  in force. Open: every address except one that was shut out, which is one
  whose invite was revoked and not given again. The configured admins are
  always allowed.

One address is one user. The user's identity is derived from the address,
so it stays the same across sign-ins and across an invite being revoked and
given again.
"""

import base64
import binascii
import hashlib
import json
import secrets
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_rag.app_models import (
    EMAIL_MAX_LENGTH,
    SESSION_BY_LINK,
    InviteDB,
    PasswordDB,
    SessionDB,
    SignInLinkDB,
    UserDB,
)
from aipm_rag.app_store import InvalidCursor, StorageUnavailable, StoredUser
from aipm_rag.auth import Identity

# How long an emailed link can be used.
LINK_LIFETIME = timedelta(minutes=15)
# What `users.tenant_id` holds for a user who signs in by invitation.
INVITE_REALM = "invite"
# Bytes of randomness in a link or session token.
TOKEN_BYTES = 32


class InviteExists(Exception):
    """The address already has an invite in force."""


class InviteNotFound(Exception):
    """No such invite."""


class InvalidLink(Exception):
    """The link is unknown, used or expired, or its address is no longer
    invited. Deliberately carries no reason."""


@dataclass(frozen=True)
class StoredInvite:
    id: uuid.UUID
    email: str
    created_at: datetime
    revoked_at: datetime | None
    last_sign_in_at: datetime | None


@dataclass(frozen=True)
class NewSession:
    # The only time the token exists outside the browser.
    token: str
    expires_at: datetime
    user: StoredUser
    # Whether the address has a confirmed password.
    has_password: bool = False


# --- Addresses and tokens ---------------------------------------------------------


def normalise_email(value: object) -> str | None:
    """The address in lower case, or None if it is not shaped like one.

    A shape check and nothing more: one `@` with something on both sides,
    no whitespace or control characters, and a bounded length. It never
    depends on who is invited.
    """

    if not isinstance(value, str):
        return None

    email = value.strip().lower()

    if not email or len(email) > EMAIL_MAX_LENGTH or email.count("@") != 1:
        return None

    local, _, domain = email.partition("@")

    if not local or not domain or domain.startswith(".") or domain.endswith("."):
        return None

    # Also keeps an address out of an email header's line structure.
    if any(character.isspace() or not character.isprintable() for character in email):
        return None

    return email


def identity_of(email: str) -> Identity:
    """The identity of an address. The same address is always the same user."""

    return Identity(
        tenant_id=INVITE_REALM,
        object_id=hashlib.sha256(email.encode()).hexdigest(),
        email=email,
        name=None,
    )


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


def _sessions(SessionLocal: sessionmaker | None) -> sessionmaker:
    if SessionLocal is None:
        raise StorageUnavailable()

    return SessionLocal


def _allowed(session, email: str, admin_emails: Collection[str], open_sign_up: bool = False) -> bool:
    """Whether this address may sign in, and stay signed in."""

    if email in admin_emails:
        return True

    in_force, revoked = session.execute(
        select(
            exists().where(InviteDB.email == email, InviteDB.revoked_at.is_(None)),
            exists().where(InviteDB.email == email, InviteDB.revoked_at.is_not(None)),
        )
    ).one()

    return _lets_in(in_force, revoked, open_sign_up)


def _lets_in(in_force: bool, revoked: bool, open_sign_up: bool) -> bool:
    """The rule, for an address that is not an admin. With open sign-up a
    revoked invite shuts the address out until it is invited again."""

    return in_force or (open_sign_up and not revoked)


def _stored(invite: InviteDB) -> StoredInvite:
    return StoredInvite(
        id=invite.id,
        email=invite.email,
        created_at=invite.created_at,
        revoked_at=invite.revoked_at,
        last_sign_in_at=invite.last_sign_in_at,
    )


# --- Invites ----------------------------------------------------------------------


def create_invite(SessionLocal: sessionmaker | None, email: str) -> StoredInvite:
    """Invite an address (already normalised). Raises InviteExists."""

    try:
        with _sessions(SessionLocal).begin() as session:
            invite = InviteDB(id=uuid.uuid4(), email=email)
            session.add(invite)
            session.flush()
            session.refresh(invite)

            return _stored(invite)
    except IntegrityError as error:
        # The partial unique index: one invite in force per address. Decided
        # by the database, so two admins at once cannot both succeed.
        if "uq_invites_email_in_force" in str(error.orig):
            raise InviteExists() from None

        raise StorageUnavailable() from error
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def encode_cursor(created_at: datetime, identifier: uuid.UUID) -> str:
    raw = json.dumps([created_at.isoformat(), str(identifier)]).encode()

    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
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


def list_invites(
    SessionLocal: sessionmaker | None, limit: int, cursor: str | None = None
) -> tuple[list[StoredInvite], str | None]:
    """Invites, newest first, revoked ones included, and the next cursor."""

    statement = select(InviteDB).order_by(InviteDB.created_at.desc(), InviteDB.id.desc())

    if cursor:
        statement = statement.where(
            tuple_(InviteDB.created_at, InviteDB.id) < decode_cursor(cursor)
        )

    try:
        with _sessions(SessionLocal)() as session:
            rows = session.execute(statement.limit(limit + 1)).scalars().all()
            page = [_stored(row) for row in rows[:limit]]
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None

    return page, next_cursor


def revoke_invite(
    SessionLocal: sessionmaker | None, invite_id: uuid.UUID, now: datetime | None = None
) -> StoredInvite:
    """Revoke an invite, end every session of its address and cancel its
    unused links, in one transaction. Revoking twice changes nothing.
    Raises InviteNotFound."""

    try:
        with _sessions(SessionLocal).begin() as session:
            invite = session.execute(
                select(InviteDB).where(InviteDB.id == invite_id).with_for_update()
            ).scalar_one_or_none()

            if invite is None:
                raise InviteNotFound()

            if invite.revoked_at is None:
                invite.revoked_at = _now(now)

            _end_everything(session, invite.email)
            session.flush()

            return _stored(invite)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def _end_everything(session, email: str) -> None:
    """Sessions and unused links of one address."""

    identity = identity_of(email)
    session.execute(
        delete(SessionDB).where(
            SessionDB.user_id.in_(
                select(UserDB.id).where(
                    UserDB.tenant_id == identity.tenant_id, UserDB.object_id == identity.object_id
                )
            )
        )
    )
    session.execute(delete(SignInLinkDB).where(SignInLinkDB.email == email))


# --- Links ------------------------------------------------------------------------


def has_signed_in(SessionLocal: sessionmaker | None, email: str) -> bool:
    """Whether a user is stored for this address: it has signed in before."""

    try:
        with _sessions(SessionLocal)() as session:
            return session.execute(select(exists().where(UserDB.email == email))).scalar_one()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def create_link(
    SessionLocal: sessionmaker | None,
    email: str,
    admin_emails: Collection[str] = (),
    now: datetime | None = None,
    open_sign_up: bool = False,
) -> str | None:
    """A new link token for an address that may sign in, or None if it may
    not, in which case nothing is stored.

    The token is returned here and nowhere else. Expired links, of anyone,
    are removed on the way.
    """

    now = _now(now)

    try:
        with _sessions(SessionLocal).begin() as session:
            session.execute(delete(SignInLinkDB).where(SignInLinkDB.expires_at <= now))

            if not _allowed(session, email, admin_emails, open_sign_up):
                return None

            token = new_token()
            session.add(
                SignInLinkDB(
                    id=uuid.uuid4(),
                    email=email,
                    token_hash=token_hash(token),
                    expires_at=now + LINK_LIFETIME,
                )
            )

            return token
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error


def password_confirmed(session, email: str) -> bool:
    return session.execute(
        select(exists().where(PasswordDB.email == email, PasswordDB.confirmed_at.is_not(None)))
    ).scalar_one()


def open_session(session, email: str, now: datetime, session_lifetime: timedelta, started_by: str):
    """Inside a transaction, for an address already found to be allowed:
    store its user if this is the first sign-in, and start a session.
    Returns the session token, when it expires, and the user's row."""

    identity = identity_of(email)
    user = session.execute(
        insert(UserDB)
        .values(
            id=uuid.uuid4(),
            tenant_id=identity.tenant_id,
            object_id=identity.object_id,
            email=email,
            name=None,
        )
        .on_conflict_do_update(
            constraint="uq_users_identity",
            set_={"email": email, "last_seen_at": func.now()},
        )
        .returning(UserDB.id, UserDB.email, UserDB.name)
    ).one()

    # One sign-in uses up every link that was sent to the address.
    session.execute(delete(SignInLinkDB).where(SignInLinkDB.email == email))
    session.execute(delete(SessionDB).where(SessionDB.expires_at <= now))
    session.execute(
        update(InviteDB)
        .where(InviteDB.email == email, InviteDB.revoked_at.is_(None))
        .values(last_sign_in_at=now)
    )

    session_token = new_token()
    expires_at = now + session_lifetime
    session.add(
        SessionDB(
            id=uuid.uuid4(),
            user_id=user.id,
            token_hash=token_hash(session_token),
            expires_at=expires_at,
            started_by=started_by,
        )
    )

    return session_token, expires_at, user


def exchange_link(
    SessionLocal: sessionmaker | None,
    token: str,
    session_lifetime: timedelta,
    admin_emails: Collection[str] = (),
    now: datetime | None = None,
    open_sign_up: bool = False,
) -> NewSession:
    """Use a link: consume it and start a session. Raises InvalidLink.

    The link is gone after this whatever happens next, including when its
    address turns out not to be invited any more.
    """

    now = _now(now)
    refused = False

    try:
        with _sessions(SessionLocal).begin() as session:
            # One statement finds, checks and consumes the link.
            email = session.execute(
                delete(SignInLinkDB)
                .where(SignInLinkDB.token_hash == token_hash(token), SignInLinkDB.expires_at > now)
                .returning(SignInLinkDB.email)
            ).scalar_one_or_none()

            if email is None or not _allowed(session, email, admin_emails, open_sign_up):
                # Leave the block normally, so that consuming the link is
                # committed, and refuse afterwards.
                refused = True
            else:
                link_hash = token_hash(token)
                # A password registered with this very link is now confirmed.
                # Any other link leaves a pending password pending.
                session.execute(
                    update(PasswordDB)
                    .where(
                        PasswordDB.email == email,
                        PasswordDB.confirmed_at.is_(None),
                        PasswordDB.confirm_token_hash == link_hash,
                    )
                    .values(confirmed_at=now, confirm_token_hash=None)
                )
                session_token, expires_at, user = open_session(
                    session, email, now, session_lifetime, SESSION_BY_LINK
                )
                has_password = password_confirmed(session, email)
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if refused:
        raise InvalidLink()

    return NewSession(
        token=session_token,
        expires_at=expires_at,
        user=StoredUser(id=user.id, email=user.email, name=user.name),
        has_password=has_password,
    )


# --- Sessions ---------------------------------------------------------------------


def session_user(
    SessionLocal: sessionmaker | None,
    token: str,
    admin_emails: Collection[str] = (),
    now: datetime | None = None,
    open_sign_up: bool = False,
) -> StoredUser | None:
    """Whose session this token is, or None.

    None for a token that is unknown or expired, and for one whose address
    is no longer allowed in: the session's row may still exist, and it is
    refused all the same. One read.
    """

    now = _now(now)
    in_force = exists().where(InviteDB.email == UserDB.email, InviteDB.revoked_at.is_(None))
    revoked = exists().where(InviteDB.email == UserDB.email, InviteDB.revoked_at.is_not(None))
    statement = (
        select(
            UserDB.id, UserDB.email, UserDB.name,
            in_force.label("has_invite"), revoked.label("was_revoked"),
        )
        .join(SessionDB, SessionDB.user_id == UserDB.id)
        .where(SessionDB.token_hash == token_hash(token), SessionDB.expires_at > now)
    )

    try:
        with _sessions(SessionLocal)() as session:
            row = session.execute(statement).one_or_none()
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    if row is None:
        return None

    if row.email not in admin_emails and not _lets_in(row.has_invite, row.was_revoked, open_sign_up):
        return None

    return StoredUser(id=row.id, email=row.email, name=row.name)


def end_session(SessionLocal: sessionmaker | None, token: str) -> bool:
    """Sign out. True if there was such a session."""

    try:
        with _sessions(SessionLocal).begin() as session:
            ended = session.execute(
                delete(SessionDB).where(SessionDB.token_hash == token_hash(token))
            ).rowcount
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return bool(ended)


def purge_expired(SessionLocal: sessionmaker | None, now: datetime | None = None) -> tuple[int, int]:
    """Delete expired links and sessions. Returns how many of each."""

    now = _now(now)

    try:
        with _sessions(SessionLocal).begin() as session:
            links = session.execute(
                delete(SignInLinkDB).where(SignInLinkDB.expires_at <= now)
            ).rowcount
            sessions = session.execute(delete(SessionDB).where(SessionDB.expires_at <= now)).rowcount
    except SQLAlchemyError as error:
        raise StorageUnavailable() from error

    return links, sessions
