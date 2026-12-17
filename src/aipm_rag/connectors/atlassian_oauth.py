"""Atlassian's OAuth 2.0 (3LO): the calls that let a user approve this
application on Atlassian's own page, so nobody types a token into ours.

Three addresses are called and no other: the token endpoint, the list of
sites the approval reaches, and (by the Jira connector) the API gateway.
Every failure is a ConnectorError with fixed text: nothing of Atlassian's
reply, the client secret, a code or a token is in a message or a log line.

Checked against developer.atlassian.com, "OAuth 2.0 (3LO) apps" and
"Refresh tokens", on 15 December 2026.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx

from aipm_rag.connectors.base import ConnectorUnavailable, RejectedCredentials

AUTHORIZE_URL = "https://auth.atlassian.com/authorize"
TOKEN_URL = "https://auth.atlassian.com/oauth/token"
SITES_URL = "https://api.atlassian.com/oauth/token/accessible-resources"
API_HOST = "api.atlassian.com"
# Read and write issues, read the user's own profile, and a refresh token.
SCOPES = ("read:jira-work", "write:jira-work", "read:jira-user", "offline_access")
JIRA_SCOPES = frozenset(SCOPES[:3])
CLIENT_ID_SETTING = "AIPM_JIRA_OAUTH_CLIENT_ID"
CLIENT_SECRET_SETTING = "AIPM_JIRA_OAUTH_CLIENT_SECRET"
CALLBACK_PATH = "/connectors/jira/callback"
TIMEOUT_S = 15.0
# Renew a little before the end, so a token does not run out mid-operation.
RENEW_BEFORE_S = 120
MAX_SITES = 20

_SITE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SITE_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.atlassian\.net")


def is_site_id(value: object) -> bool:
    return isinstance(value, str) and _SITE_ID.fullmatch(value) is not None


@dataclass(frozen=True)
class OAuthClient:
    """This application, as registered in the Atlassian developer console."""

    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str], page_address: str) -> OAuthClient | None:
        """None unless both settings and the page's address are set.

        `page_address` is the address of a page on the site, such as the
        sign-in page: only its scheme and host are used, since the callback
        page is at the top of the site whatever path that address has.
        A setting holding whitespace inside (a pasted command, two lines)
        is not a client ID or a secret, and counts as not set."""

        client_id = environ.get(CLIENT_ID_SETTING, "").strip()
        secret = environ.get(CLIENT_SECRET_SETTING, "").strip()
        page = urlsplit(page_address.strip())

        if not client_id or not secret or any(c.isspace() for c in client_id + secret):
            return None

        if page.scheme not in ("https", "http") or not page.netloc or "@" in page.netloc:
            return None

        return cls(client_id, secret, f"{page.scheme}://{page.netloc}{CALLBACK_PATH}")


class AtlassianOAuth:
    # An approval can reach several Jira sites: the user chooses one.
    has_sites = True

    def __init__(self, client: OAuthClient, transport: httpx.BaseTransport | None = None, clock=time.time):
        # Tests pass a fake Atlassian as `transport`; nothing else is ever given.
        self.client = client
        self._transport = transport
        self._clock = clock

    def authorize_url(self, state: str) -> str:
        """Where the browser is sent. Built here only, from fixed parts."""

        return AUTHORIZE_URL + "?" + urlencode({
            "audience": API_HOST,
            "client_id": self.client.client_id,
            "scope": " ".join(SCOPES),
            "redirect_uri": self.client.redirect_uri,
            "state": state,
            "response_type": "code",
            "prompt": "consent",
        })

    def _request(self, method: str, url: str, *, json=None, bearer: str | None = None) -> httpx.Response | None:
        try:
            with httpx.Client(
                timeout=TIMEOUT_S, follow_redirects=False, trust_env=False, transport=self._transport,
                headers={"Accept": "application/json", **({"Authorization": f"Bearer {bearer}"} if bearer else {})},
            ) as client:
                return client.request(method, url, json=json)
        except httpx.HTTPError:
            return None

    def _tokens(self, body: dict, previous_refresh: str | None = None) -> dict[str, str]:
        response = self._request("POST", TOKEN_URL, json={
            **body, "client_id": self.client.client_id, "client_secret": self.client.client_secret,
        })

        if response is None or response.status_code == 429 or response.status_code >= 500 or 300 <= response.status_code < 400:
            raise ConnectorUnavailable("Atlassian could not be reached.")

        # A code or a refresh token Atlassian no longer accepts: 400 or 403.
        if response.status_code != 200:
            raise RejectedCredentials("Atlassian refused the approval.")

        try:
            reply = response.json()
        except ValueError:
            raise ConnectorUnavailable("Atlassian did not answer as expected.") from None

        access = reply.get("access_token") if isinstance(reply, dict) else None
        refresh = (reply.get("refresh_token") if isinstance(reply, dict) else None) or previous_refresh
        lasts = reply.get("expires_in") if isinstance(reply, dict) else None

        if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
            # No refresh token means the approval could not be kept: treat as refused.
            raise RejectedCredentials("Atlassian refused the approval.")

        if not isinstance(lasts, int) or isinstance(lasts, bool) or lasts <= 0:
            lasts = 600

        return {"access_token": access, "refresh_token": refresh, "expires_at": str(int(self._clock()) + lasts)}

    def exchange(self, code: str) -> dict[str, str]:
        """The tokens for an authorization code, once."""

        return self._tokens({"grant_type": "authorization_code", "code": code, "redirect_uri": self.client.redirect_uri})

    def due(self, values: Mapping[str, str]) -> bool:
        try:
            return int(values.get("expires_at", "0")) - RENEW_BEFORE_S <= self._clock()
        except ValueError:
            return True

    def renew(self, values: Mapping[str, str]) -> dict[str, str]:
        """The stored values with new tokens. Atlassian replaces the refresh
        token each time, so the result must be stored before it is used.
        Raises RejectedCredentials when the approval is gone."""

        fresh = self._tokens({"grant_type": "refresh_token", "refresh_token": values.get("refresh_token", "")})

        return {**values, **fresh}

    def sites(self, access_token: str) -> list[dict[str, str]]:
        """The Jira sites this approval reaches: id, name, url."""

        response = self._request("GET", SITES_URL, bearer=access_token)

        if response is None or response.status_code == 429 or response.status_code >= 500 or 300 <= response.status_code < 400:
            raise ConnectorUnavailable("Atlassian could not be reached.")

        if response.status_code != 200:
            raise RejectedCredentials("Atlassian refused the approval.")

        try:
            listed = response.json()
        except ValueError:
            raise ConnectorUnavailable("Atlassian did not answer as expected.") from None

        sites: dict[str, dict[str, str]] = {}

        for item in listed if isinstance(listed, list) else []:
            if not isinstance(item, dict) or not is_site_id(item.get("id")):
                continue

            scopes = item.get("scopes") if isinstance(item.get("scopes"), list) else []
            url = item.get("url") if isinstance(item.get("url"), str) else ""
            host = url.removeprefix("https://").rstrip("/").lower()

            # The same id can appear once per product: keep the Jira one, on a Jira Cloud address.
            if not JIRA_SCOPES & set(scopes) or not url.startswith("https://") or not _SITE_HOST.fullmatch(host):
                continue

            name = item.get("name") if isinstance(item.get("name"), str) and item["name"].strip() else host
            sites.setdefault(item["id"], {"id": item["id"], "name": " ".join(name.split())[:200], "url": f"https://{host}"})

        return list(sites.values())[:MAX_SITES]
