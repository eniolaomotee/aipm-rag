"""Sign-in: who a request comes from, and what they may do.

Sign-in is by invitation. An invited person asks for a link, receives it by
email, and exchanges it for a session (see `aipm_rag.api_sign_in` for the
routes and `aipm_rag.sign_in_store` for what is stored). From then on the
page sends the session token as `Authorization: Bearer <token>`, and this
module answers the one question the API asks of it: whose request is this?

A request is accepted only when its token is the token of a session that
has not expired or been ended, and whose address is still invited. The role
is then decided from configuration, on every request: `admin` when the
address is on the admin list, else `student`. It is never stored and
nothing in a request can ask for one.

Every way a token can be wrong raises the same `Unauthenticated`, with no
detail. There is one sign-in method; the only other mode is `disabled`,
for development on the local machine. See docs/auth-threat-model.md.
"""

import logging
import os
from functools import partial
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MODE_SETTING = "AIPM_AUTH_MODE"
ADMIN_EMAILS_SETTING = "AIPM_AUTH_ADMIN_EMAILS"
LINK_BASE_URL_SETTING = "AIPM_AUTH_LINK_BASE_URL"
SESSION_HOURS_SETTING = "AIPM_AUTH_SESSION_HOURS"
LINKS_PER_DAY_SETTING = "AIPM_AUTH_MAX_LINKS_PER_DAY"
NEW_LINKS_PER_DAY_SETTING = "AIPM_AUTH_MAX_NEW_ADDRESS_LINKS_PER_DAY"

# Settings of the Microsoft sign-in this replaced. They do nothing now.
REMOVED_SETTINGS = (
    "AIPM_AUTH_TENANT_ID",
    "AIPM_AUTH_AUDIENCE",
    "AIPM_AUTH_ALLOWED_EMAILS",
    "AIPM_AUTH_ALLOWED_DOMAINS",
)

OPEN = "open"       # anyone with an email address may sign in
INVITE = "invite"   # only invited addresses and the configured admins
DISABLED = "disabled"

STUDENT = "student"
ADMIN = "admin"

DEFAULT_SESSION_HOURS = 7 * 24
MAX_SESSION_HOURS = 30 * 24

# Sign-in emails the server will send in any 24 hours, to everyone and to
# addresses that have never signed in. Below what a free mail account may
# send in a day. 0 means no cap.
DEFAULT_LINKS_PER_DAY = 300
DEFAULT_NEW_LINKS_PER_DAY = 100
MAX_LINKS_PER_DAY = 1_000_000

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class AuthConfigurationError(RuntimeError):
    """Sign-in cannot be enforced safely as configured."""


class Unauthenticated(Exception):
    """No session token, or one that cannot be accepted. Deliberately
    carries no reason."""


class Forbidden(Exception):
    """A signed-in user who may not do this. Carries no reason."""


@dataclass(frozen=True)
class Identity:
    """Who a request is from. `tenant_id` and `object_id` are the key of the
    stored user; for someone signed in by invitation they are derived from
    the address (`sign_in_store.identity_of`)."""

    tenant_id: str
    object_id: str
    email: str
    name: str | None = None


@dataclass(frozen=True)
class Principal:
    """An identity that is allowed in, with its role."""

    identity: Identity
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == ADMIN


# With sign-in disabled, every request is this one local user.
LOCAL_DEVELOPER = Principal(
    Identity(
        tenant_id="local",
        object_id="local-development",
        email="developer@localhost",
        name="Local developer",
    ),
    ADMIN,
)


def _listed(name: str) -> frozenset[str]:
    return frozenset(
        item.strip().lower() for item in os.environ.get(name, "").split(",") if item.strip()
    )


@dataclass(frozen=True)
class AuthSettings:
    mode: str = OPEN
    admin_emails: frozenset[str] = frozenset()
    # The page a sign-in link opens. The link is this plus `#token=...`.
    link_base_url: str = ""
    session_lifetime: timedelta = timedelta(hours=DEFAULT_SESSION_HOURS)
    # Caps on sign-in emails per 24 hours; 0 is no cap. See api_sign_in.
    links_per_day: int = DEFAULT_LINKS_PER_DAY
    new_address_links_per_day: int = DEFAULT_NEW_LINKS_PER_DAY

    @property
    def enforced(self) -> bool:
        return self.mode in (OPEN, INVITE)

    @property
    def open_sign_up(self) -> bool:
        """Whether an address needs no invite to sign in."""

        return self.mode == OPEN

    @classmethod
    def from_env(cls) -> "AuthSettings":
        """Read and check the settings. Raises AuthConfigurationError, naming
        settings and never their values.

        By the owner's decision the default lets anyone who can read an
        email address sign in with it (`open`). Nothing here has a default
        that skips sign-in or makes anyone an admin, and without an admin
        the server does not start.
        """

        mode = os.environ.get(MODE_SETTING, "").strip().lower() or OPEN

        if mode not in (OPEN, INVITE, DISABLED):
            # A misspelt "disabled" must not become something else quietly,
            # and a misspelt "invite" must not open sign-in to everyone or
            # turn it off.
            raise AuthConfigurationError(
                f"{MODE_SETTING} must be '{OPEN}', '{INVITE}' or '{DISABLED}'."
            )

        leftover = [name for name in REMOVED_SETTINGS if os.environ.get(name, "").strip()]

        if leftover:
            # Not an error: nothing they once allowed is allowed now.
            logger.warning(
                "auth: %s %s set but no longer used. Microsoft sign-in was removed; "
                "people sign in with a link sent by email. See docs/sign-in.md.",
                ", ".join(leftover), "is" if len(leftover) == 1 else "are",
            )

        if mode == DISABLED:
            return cls(mode=DISABLED)

        raw_hours = os.environ.get(SESSION_HOURS_SETTING, "").strip()

        try:
            hours = int(raw_hours) if raw_hours else DEFAULT_SESSION_HOURS
        except ValueError:
            hours = 0

        if not 1 <= hours <= MAX_SESSION_HOURS:
            raise AuthConfigurationError(
                f"{SESSION_HOURS_SETTING} must be a whole number of hours from 1 to "
                f"{MAX_SESSION_HOURS}."
            )

        caps = {}

        for field, name, default in (
            ("links_per_day", LINKS_PER_DAY_SETTING, DEFAULT_LINKS_PER_DAY),
            ("new_address_links_per_day", NEW_LINKS_PER_DAY_SETTING, DEFAULT_NEW_LINKS_PER_DAY),
        ):
            raw = os.environ.get(name, "").strip()

            try:
                caps[field] = int(raw) if raw else default
            except ValueError:
                caps[field] = -1

            if not 0 <= caps[field] <= MAX_LINKS_PER_DAY:
                raise AuthConfigurationError(
                    f"{name} must be a whole number from 0 (no cap) to {MAX_LINKS_PER_DAY}."
                )

        settings = cls(
            **caps,
            mode=mode,
            admin_emails=_listed(ADMIN_EMAILS_SETTING),
            link_base_url=os.environ.get(LINK_BASE_URL_SETTING, "").strip(),
            session_lifetime=timedelta(hours=hours),
        )
        settings.check()

        return settings

    def check(self) -> None:
        missing = [
            name
            for name, value in (
                (ADMIN_EMAILS_SETTING, self.admin_emails),
                (LINK_BASE_URL_SETTING, self.link_base_url),
            )
            if not value
        ]

        if missing:
            raise AuthConfigurationError(
                f"Sign-in is enforced but {' and '.join(missing)} "
                f"{'is' if len(missing) == 1 else 'are'} not set. See docs/sign-in.md."
            )

        if any(
            value.count("@") != 1 or value.startswith("@") or value.endswith("@") or " " in value
            for value in self.admin_emails
        ):
            raise AuthConfigurationError(f"{ADMIN_EMAILS_SETTING} must list email addresses.")

        if not _is_page_address(self.link_base_url):
            raise AuthConfigurationError(
                f"{LINK_BASE_URL_SETTING} must be the https address of the sign-in page "
                f"(http only for this machine), with no query, fragment or account in it."
            )

    def role_of(self, email: str) -> str:
        return ADMIN if email in self.admin_emails else STUDENT

    def link(self, token: str) -> str:
        """The address to email. The token goes in the fragment, which a
        browser does not send to any server and does not put in a Referer."""

        return f"{self.link_base_url}#token={token}"


def _is_page_address(value: str) -> bool:
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return False

    if not host or parts.query or parts.fragment or "#" in value or "?" in value:
        return False

    if parts.username is not None or parts.password is not None:
        return False

    if any(character.isspace() for character in value):
        return False

    return parts.scheme == "https" or (parts.scheme == "http" and host in LOCAL_HOSTS)


def bearer_token(header: str | None) -> str:
    """The token of an `Authorization` header, or Unauthenticated."""

    if not header:
        raise Unauthenticated()

    scheme, _, token = header.partition(" ")

    if scheme.lower() != "bearer" or not token.strip() or " " in token.strip():
        raise Unauthenticated()

    return token.strip()


# `(storage, token, admin_emails) -> the address of the session's user`, or
# None when the token is not a session in force.
SessionLookup = Callable[[object, str, frozenset[str]], str | None]


def stored_session(
    storage, token: str, admin_emails: frozenset[str], open_sign_up: bool = False
) -> str | None:
    """The real lookup: the application database."""

    from aipm_rag.sign_in_store import session_user

    user = session_user(storage, token, admin_emails, open_sign_up=open_sign_up)

    return None if user is None else user.email


class Authenticator:
    """What the API asks: who is this request from?"""

    def __init__(self, settings: AuthSettings, sessions: SessionLookup | None = None):
        self.settings = settings
        self._sessions = sessions or partial(stored_session, open_sign_up=settings.open_sign_up)

    @property
    def enforced(self) -> bool:
        return self.settings.enforced

    def principal(self, authorization: str | None, storage=None) -> Principal:
        """Raises Unauthenticated, or StorageUnavailable when sessions cannot
        be read."""

        if not self.settings.enforced:
            return LOCAL_DEVELOPER

        from aipm_rag.sign_in_store import identity_of

        email = self._sessions(storage, bearer_token(authorization), self.settings.admin_emails)

        if email is None:
            logger.info("auth: session token refused")
            raise Unauthenticated()

        return Principal(identity_of(email), self.settings.role_of(email))
