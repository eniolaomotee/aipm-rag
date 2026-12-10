"""Sign-in: who a request comes from, and whether they may use the service.

Users sign in with Microsoft. The page obtains a token from Microsoft Entra
ID and sends it as `Authorization: Bearer <token>`. This module verifies the
token and decides access from its claims. It stores nothing, and it never
sees a password.

A token is accepted only when all of these hold:

- it is signed, with RS256, by a key Microsoft publishes for the configured
  tenant. The algorithm is fixed here and never taken from the token, and
  the keys are fetched from an address built from the configured tenant,
  never from one in the token;
- its issuer is the configured tenant, and its `tid` claim says the same;
- its audience is the configured one;
- it has not expired and is already valid;
- it names an account (`oid`) and an address.

Access is then decided from configuration on every request:

- the address is on the allow-list, or its domain is an allowed domain;
- the role is `admin` when the address is on the admin list, else `student`.

Every way a token can be wrong raises the same `Unauthenticated`, with no
detail; the reason goes to the log, without the token. See
docs/auth-threat-model.md.

Needs the optional dependency: uv sync --extra api
"""

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)

MODE_SETTING = "AIPM_AUTH_MODE"
TENANT_SETTING = "AIPM_AUTH_TENANT_ID"
AUDIENCE_SETTING = "AIPM_AUTH_AUDIENCE"
ALLOWED_EMAILS_SETTING = "AIPM_AUTH_ALLOWED_EMAILS"
ALLOWED_DOMAINS_SETTING = "AIPM_AUTH_ALLOWED_DOMAINS"
ADMIN_EMAILS_SETTING = "AIPM_AUTH_ADMIN_EMAILS"

ENTRA = "entra"
DISABLED = "disabled"

STUDENT = "student"
ADMIN = "admin"

# The only signature algorithm Entra ID uses for these tokens.
ALGORITHMS = ("RS256",)
# Allowance for the difference between this clock and Microsoft's.
CLOCK_SKEW_S = 60
# Microsoft's keys change rarely. A token signed by a key we have not seen
# makes us ask again, but not more often than this, so that tokens with
# invented key IDs cannot make the server call Microsoft on every request.
KEY_REFRESH_INTERVAL_S = 60
KEY_FETCH_TIMEOUT_S = 5

AUTHORITY = "https://login.microsoftonline.com"


class AuthConfigurationError(RuntimeError):
    """Sign-in cannot be enforced safely as configured."""


class Unauthenticated(Exception):
    """No token, or one that cannot be accepted. Deliberately carries no reason."""


class Forbidden(Exception):
    """A valid token for an account that may not do this. Carries no reason."""


class AuthUnavailable(Exception):
    """Microsoft's signing keys could not be fetched."""


@dataclass(frozen=True)
class Identity:
    """Who a verified token belongs to."""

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
    mode: str = ENTRA
    tenant_id: str = ""
    audiences: frozenset[str] = frozenset()
    allowed_emails: frozenset[str] = frozenset()
    allowed_domains: frozenset[str] = frozenset()
    admin_emails: frozenset[str] = frozenset()

    @property
    def enforced(self) -> bool:
        return self.mode == ENTRA

    @classmethod
    def from_env(cls) -> "AuthSettings":
        """Read and check the settings. Raises AuthConfigurationError, naming
        settings and never their values.

        Nothing here has a default that grants access: with sign-in enforced
        and no allow rule, the server does not start.
        """

        mode = os.environ.get(MODE_SETTING, "").strip().lower() or ENTRA

        if mode not in (ENTRA, DISABLED):
            # A misspelt "disabled" must not become something else quietly,
            # and a misspelt "entra" must not turn sign-in off.
            raise AuthConfigurationError(f"{MODE_SETTING} must be '{ENTRA}' or '{DISABLED}'.")

        if mode == DISABLED:
            return cls(mode=DISABLED)

        settings = cls(
            mode=ENTRA,
            tenant_id=os.environ.get(TENANT_SETTING, "").strip().lower(),
            # Case is kept: an audience is compared exactly.
            audiences=frozenset(
                item.strip()
                for item in os.environ.get(AUDIENCE_SETTING, "").split(",")
                if item.strip()
            ),
            allowed_emails=_listed(ALLOWED_EMAILS_SETTING),
            allowed_domains=frozenset(domain.lstrip("@") for domain in _listed(ALLOWED_DOMAINS_SETTING)),
            admin_emails=_listed(ADMIN_EMAILS_SETTING),
        )
        settings.check()

        return settings

    def check(self) -> None:
        missing = [
            name
            for name, value in ((TENANT_SETTING, self.tenant_id), (AUDIENCE_SETTING, self.audiences))
            if not value
        ]

        if missing:
            raise AuthConfigurationError(
                f"Sign-in is enforced but {' and '.join(missing)} "
                f"{'is' if len(missing) == 1 else 'are'} not set. See docs/sign-in.md."
            )

        if not _is_tenant_id(self.tenant_id):
            # "common", "organizations" and "consumers" would accept tokens
            # from any tenant, and so would a value with a path in it.
            raise AuthConfigurationError(
                f"{TENANT_SETTING} must be the tenant's ID (a GUID), not a name or an alias."
            )

        if not self.allowed_emails and not self.allowed_domains:
            raise AuthConfigurationError(
                f"Sign-in is enforced but nobody is allowed in: set {ALLOWED_EMAILS_SETTING} "
                f"or {ALLOWED_DOMAINS_SETTING}."
            )

        for name, values in (
            (ALLOWED_EMAILS_SETTING, self.allowed_emails),
            (ADMIN_EMAILS_SETTING, self.admin_emails),
        ):
            if any(value.count("@") != 1 or value.startswith("@") or value.endswith("@") for value in values):
                raise AuthConfigurationError(f"{name} must list email addresses.")

        if any("@" in domain or "." not in domain or "*" in domain for domain in self.allowed_domains):
            raise AuthConfigurationError(
                f"{ALLOWED_DOMAINS_SETTING} must list domains, such as example.edu."
            )

    # --- What the configured tenant looks like in a token ---

    @property
    def issuers(self) -> frozenset[str]:
        """Both forms Entra uses, depending on the token version the app
        registration asks for. Both name the configured tenant."""

        return frozenset(
            {
                f"{AUTHORITY}/{self.tenant_id}/v2.0",
                f"https://sts.windows.net/{self.tenant_id}/",
            }
        )

    @property
    def keys_url(self) -> str:
        return f"{AUTHORITY}/{self.tenant_id}/discovery/v2.0/keys"


def _is_tenant_id(value: str) -> bool:
    parts = value.split("-")

    return [len(part) for part in parts] == [8, 4, 4, 4, 12] and all(
        character in "0123456789abcdef" for part in parts for character in part
    )


# --- Access --------------------------------------------------------------------


def authorize(identity: Identity, settings: AuthSettings) -> Principal:
    """The identity with its role, or Forbidden.

    Decided from configuration every time, so removing an address takes
    effect at the next request.
    """

    email = identity.email
    domain = email.rpartition("@")[2]

    if email not in settings.allowed_emails and domain not in settings.allowed_domains:
        raise Forbidden()

    return Principal(identity, ADMIN if email in settings.admin_emails else STUDENT)


# --- Keys ----------------------------------------------------------------------


class KeySource(Protocol):
    def signing_key(self, key_id: str):
        """The public key with this ID. Raises Unauthenticated if Microsoft
        publishes no such key, AuthUnavailable if it cannot be asked."""


class MicrosoftKeys:
    """Microsoft's published signing keys for one tenant, cached."""

    def __init__(self, url: str, fetch=None, clock=time.monotonic):
        self._url = url
        self._fetch = fetch or self._download
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, object] = {}
        self._fetched_at: float | None = None

    def _download(self) -> dict:
        import jwt

        try:
            return jwt.PyJWKClient(self._url, cache_keys=False, timeout=KEY_FETCH_TIMEOUT_S).fetch_data()
        except jwt.PyJWKClientError as error:
            raise AuthUnavailable() from error

    def _refresh(self) -> None:
        import jwt

        try:
            data = self._fetch()
            keys = jwt.PyJWKSet.from_dict(data).keys
        except AuthUnavailable:
            raise
        except Exception as error:
            # An unreadable answer is as good as none.
            raise AuthUnavailable() from error

        self._keys = {key.key_id: key.key for key in keys if key.key_id}
        self._fetched_at = self._clock()

    def signing_key(self, key_id: str):
        with self._lock:
            if key_id in self._keys:
                return self._keys[key_id]

            recently = (
                self._fetched_at is not None
                and self._clock() - self._fetched_at < KEY_REFRESH_INTERVAL_S
            )

            if not recently:
                try:
                    self._refresh()
                except AuthUnavailable:
                    logger.warning("auth: the signing keys could not be fetched")

                    # With no keys at all nothing can be verified. With some,
                    # an unknown key ID is simply not one of them.
                    if not self._keys:
                        raise

            if key_id not in self._keys:
                raise Unauthenticated()

            return self._keys[key_id]


# --- Tokens --------------------------------------------------------------------

REQUIRED_CLAIMS = ("exp", "iat", "iss", "aud")


class TokenVerifier:
    """Turns a bearer token into an Identity, or raises Unauthenticated."""

    def __init__(self, settings: AuthSettings, keys: KeySource | None = None):
        self._settings = settings
        self._keys = keys or MicrosoftKeys(settings.keys_url)

    def verify(self, token: str) -> Identity:
        import jwt

        settings = self._settings

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise self._refused("unreadable") from None

        if header.get("alg") not in ALGORITHMS or not isinstance(header.get("kid"), str):
            raise self._refused("algorithm or key ID")

        try:
            key = self._keys.signing_key(header["kid"])
        except Unauthenticated:
            raise self._refused("unknown key") from None

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=list(ALGORITHMS),
                audience=list(settings.audiences),
                leeway=CLOCK_SKEW_S,
                options={"require": list(REQUIRED_CLAIMS), "verify_iss": False},
            )
        except jwt.PyJWTError as error:
            # The type says which check failed. It goes to the log only.
            raise self._refused(type(error).__name__) from None

        # Compared here, exactly, against the configured tenant's two forms.
        if claims.get("iss") not in settings.issuers:
            raise self._refused("issuer")

        if str(claims.get("tid", "")).lower() != settings.tenant_id:
            raise self._refused("tenant")

        object_id = claims.get("oid")
        email = _address(claims)

        if not isinstance(object_id, str) or not object_id or email is None:
            raise self._refused("no account or address")

        name = claims.get("name")

        return Identity(
            tenant_id=settings.tenant_id,
            object_id=object_id,
            email=email,
            name=name.strip()[:255] if isinstance(name, str) and name.strip() else None,
        )

    @staticmethod
    def _refused(reason: str) -> Unauthenticated:
        logger.info("auth: token refused (%s)", reason)
        return Unauthenticated()


def _address(claims: dict) -> str | None:
    """The account's address, in lower case.

    The sign-in name first: within one tenant it is set by the tenant's
    administrators. `email` is a fallback for tokens that carry nothing else.
    """

    for claim in ("preferred_username", "upn", "email"):
        value = claims.get(claim)

        if isinstance(value, str):
            value = value.strip().lower()

            if value.count("@") == 1 and not value.startswith("@") and not value.endswith("@") and len(value) <= 320:
                return value

    return None


def bearer_token(header: str | None) -> str:
    """The token of an `Authorization` header, or Unauthenticated."""

    if not header:
        raise Unauthenticated()

    scheme, _, token = header.partition(" ")

    if scheme.lower() != "bearer" or not token.strip() or " " in token.strip():
        raise Unauthenticated()

    return token.strip()


class Authenticator:
    """What the API asks: who is this request from?"""

    def __init__(self, settings: AuthSettings, keys: KeySource | None = None):
        self.settings = settings
        self._verifier = TokenVerifier(settings, keys) if settings.enforced else None

    @property
    def enforced(self) -> bool:
        return self.settings.enforced

    def principal(self, authorization: str | None) -> Principal:
        """Raises Unauthenticated, Forbidden or AuthUnavailable."""

        if self._verifier is None:
            return LOCAL_DEVELOPER

        identity = self._verifier.verify(bearer_token(authorization))

        return authorize(identity, self.settings)
