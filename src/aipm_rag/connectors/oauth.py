"""Sign-in on the service's own page (OAuth 2.0, authorization code), for
services whose approval reaches one account: Slack, Google, Microsoft.

The flow is the one `atlassian_oauth` follows for Jira, and the routes,
the one-time `state` and the renewal in `connector_store` are shared. What
differs: there is no site to choose (`has_sites` is False, so the callback
connects at once), and each service has its own addresses, scopes and
reply. A subclass sets those; everything else is here.

Only the service's token endpoint is called here. Every failure is a
ConnectorError with fixed text: nothing of the service's reply, the client
secret, a code or a token is in a message or a log line.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx

from aipm_rag.connectors.base import ConnectorUnavailable, RejectedCredentials

TIMEOUT_S = 15.0
# Renew a little before the end, so a token does not run out mid-operation.
RENEW_BEFORE_S = 120
# What a token may look like: printable, no spaces, not absurdly long.
MAX_TOKEN = 4000


def callback_path(connector: str) -> str:
    """Where the service sends the browser back: the page's callback route."""

    return f"/connectors/{connector}/callback"


def _plain(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_TOKEN
        and not any(character.isspace() or not character.isprintable() for character in value)
    )


@dataclass(frozen=True)
class SignInApp:
    """This application, as registered with the service."""

    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str], page_address: str, id_setting: str, secret_setting: str, connector: str
    ) -> SignInApp | None:
        """None unless both settings and the page's address are set. Only the
        scheme and host of `page_address` are used, as for Jira. A setting
        holding whitespace inside (a pasted command, two lines) counts as
        not set."""

        client_id = environ.get(id_setting, "").strip()
        secret = environ.get(secret_setting, "").strip()
        page = urlsplit(page_address.strip())

        if not client_id or not secret or any(c.isspace() for c in client_id + secret):
            return None

        if page.scheme not in ("https", "http") or not page.netloc or "@" in page.netloc:
            return None

        return cls(client_id, secret, f"{page.scheme}://{page.netloc}{callback_path(connector)}")


class ServiceSignIn:
    """The calls of one service's sign-in. A subclass sets the class
    attributes and, where the service differs, overrides a hook."""

    # No site step: the approval reaches one account, and the callback connects.
    has_sites = False

    SERVICE = ""
    AUTHORIZE_URL = ""
    TOKEN_URL = ""
    SCOPES: tuple[str, ...] = ()
    # Scopes the user must not have unticked on the service's page.
    REQUIRED: frozenset[str] = frozenset()
    # False for a service whose token does not expire unless told to (Slack).
    NEEDS_REFRESH = True
    CLIENT_ID_SETTING = ""
    CLIENT_SECRET_SETTING = ""

    def __init__(self, app: SignInApp, transport: httpx.BaseTransport | None = None, clock=time.time):
        # Tests pass a fake service as `transport`; nothing else is ever given.
        self.client = app
        self._transport = transport
        self._clock = clock

    # --- Hooks --------------------------------------------------------------------

    def authorize_params(self, state: str) -> dict[str, str]:
        return {
            "client_id": self.client.client_id,
            "redirect_uri": self.client.redirect_uri,
            "response_type": "code",
            "scope": " ".join(self.SCOPES),
            "state": state,
        }

    def accepted(self, reply: dict) -> dict:
        """The part of a 200 reply that carries the tokens. Raises when the
        service said no inside a 200 (Slack does)."""

        return reply

    def granted(self, reply: dict) -> set[str] | None:
        """The scopes the user approved, or None when the reply does not say."""

        scope = reply.get("scope")

        return set(scope.split()) if isinstance(scope, str) else None

    # --- The flow -------------------------------------------------------------------

    def authorize_url(self, state: str) -> str:
        """Where the browser is sent. Built here only, from fixed parts."""

        return self.AUTHORIZE_URL + "?" + urlencode(self.authorize_params(state))

    def _post(self, form: dict[str, str]) -> dict:
        try:
            with httpx.Client(
                timeout=TIMEOUT_S, follow_redirects=False, trust_env=False, transport=self._transport,
                headers={"Accept": "application/json"},
            ) as client:
                response = client.post(self.TOKEN_URL, data={
                    **form, "client_id": self.client.client_id, "client_secret": self.client.client_secret,
                })
        except httpx.HTTPError:
            response = None

        if response is None or response.status_code == 429 or response.status_code >= 500 or 300 <= response.status_code < 400:
            raise ConnectorUnavailable(f"{self.SERVICE} could not be reached.")

        # A code or a refresh token the service no longer accepts, or this application refused.
        if response.status_code != 200:
            raise RejectedCredentials(f"{self.SERVICE} refused the approval.")

        try:
            reply = response.json()
        except ValueError:
            raise ConnectorUnavailable(f"{self.SERVICE} did not answer as expected.") from None

        if not isinstance(reply, dict):
            raise ConnectorUnavailable(f"{self.SERVICE} did not answer as expected.")

        return self.accepted(reply)

    def _tokens(self, reply: dict, previous_refresh: str | None = None) -> dict[str, str]:
        access = reply.get("access_token")
        refresh = reply.get("refresh_token") or previous_refresh
        lasts = reply.get("expires_in")

        if not _plain(access):
            raise RejectedCredentials(f"{self.SERVICE} refused the approval.")

        if refresh is not None and not _plain(refresh):
            raise RejectedCredentials(f"{self.SERVICE} refused the approval.")

        if refresh is None:
            if self.NEEDS_REFRESH:
                # No refresh token means the approval could not be kept: treat as refused.
                raise RejectedCredentials(f"{self.SERVICE} refused the approval.")

            # A token that does not run out: nothing to renew.
            return {"access_token": access}

        if not isinstance(lasts, int) or isinstance(lasts, bool) or lasts <= 0:
            lasts = 600

        return {"access_token": access, "refresh_token": refresh, "expires_at": str(int(self._clock()) + lasts)}

    def exchange(self, code: str) -> dict[str, str]:
        """The tokens for an authorization code, once. Refused when the user
        unticked a scope the connector needs."""

        reply = self._post({"grant_type": "authorization_code", "code": code, "redirect_uri": self.client.redirect_uri})
        granted = self.granted(reply)

        if granted is not None and not self.REQUIRED <= granted:
            raise RejectedCredentials(f"{self.SERVICE} was approved without a permission this connector needs.")

        return self._tokens(reply)

    def due(self, values: Mapping[str, str]) -> bool:
        if "expires_at" not in values:
            return False

        try:
            return int(values["expires_at"]) - RENEW_BEFORE_S <= self._clock()
        except ValueError:
            return True

    def renew(self, values: Mapping[str, str]) -> dict[str, str]:
        """The stored values with new tokens, to be stored before they are
        used. Raises RejectedCredentials when the approval is gone."""

        previous = values.get("refresh_token", "")
        reply = self._post({"grant_type": "refresh_token", "refresh_token": previous})

        return {**values, **self._tokens(reply, previous_refresh=previous)}
