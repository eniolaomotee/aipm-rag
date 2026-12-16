"""Which connectors are switched on: `AIPM_CONNECTORS`.

Unset or empty: none, and the connector features are off. Otherwise a
comma-separated list of names from `AVAILABLE`. A name that is not known is
refused, and so is the development connector in production. Any connector
needs `AIPM_CONNECTOR_KEY`, which encrypts the users' credentials.

A new connector is added to `AVAILABLE`, nowhere else.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator

from aipm_rag.connectors.atlassian_oauth import CLIENT_ID_SETTING, CLIENT_SECRET_SETTING, AtlassianOAuth, OAuthClient
from aipm_rag.connectors.base import Connector, ConnectorNotFound
from aipm_rag.connectors.fake import FakeConnector
from aipm_rag.connectors.google_calendar import GoogleCalendarConnector, GoogleSignIn
from aipm_rag.connectors.jira import JiraConnector
from aipm_rag.connectors.oauth import ServiceSignIn, SignInApp
from aipm_rag.connectors.slack import SlackConnector, SlackSignIn
from aipm_rag.connectors.teams import MicrosoftSignIn, TeamsConnector

SETTING = "AIPM_CONNECTORS"
KEY_SETTING = "AIPM_CONNECTOR_KEY"
ENVIRONMENT_SETTING = "AIPM_ENV"
# The address of the page, which a service sends the browser back to.
PAGE_SETTING = "AIPM_AUTH_LINK_BASE_URL"

DEVELOPMENT_ONLY = frozenset({"fake"})

AVAILABLE: dict[str, Callable[[], Connector]] = {
    "fake": FakeConnector,
    "jira": JiraConnector,
    "slack": SlackConnector,
    "google_calendar": GoogleCalendarConnector,
    "teams": TeamsConnector,
}

# Connected on the service's own sign-in page, with no site to choose: the
# connector is built with its sign-in, from this application's registration.
SIGN_IN: dict[str, type[ServiceSignIn]] = {
    "slack": SlackSignIn,
    "google_calendar": GoogleSignIn,
    "teams": MicrosoftSignIn,
}


class ConnectorConfigurationError(RuntimeError):
    """The connector settings cannot be used. Names settings, never values."""


class Registry:
    """The connectors switched on, by name, in the order the setting lists them."""

    def __init__(self, connectors: list[Connector] | tuple[Connector, ...] = ()):
        self._connectors = {connector.name: connector for connector in connectors}

    def __iter__(self) -> Iterator[Connector]:
        return iter(self._connectors.values())

    def __len__(self) -> int:
        return len(self._connectors)

    def __bool__(self) -> bool:
        return bool(self._connectors)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._connectors)

    def get(self, name: str) -> Connector:
        try:
            return self._connectors[name]
        except (KeyError, TypeError):
            raise ConnectorNotFound("No connector by this name is switched on.") from None


def from_env(environ=os.environ) -> Registry:
    """The registry the settings ask for. Raises ConnectorConfigurationError."""

    names: list[str] = []

    for part in environ.get(SETTING, "").split(","):
        name = part.strip().lower()

        if name and name not in names:
            names.append(name)

    if not names:
        return Registry()

    unknown = [name for name in names if name not in AVAILABLE]

    if unknown:
        raise ConnectorConfigurationError(
            f"{SETTING} names a connector that does not exist. Known: {', '.join(sorted(AVAILABLE))}."
        )

    if environ.get(ENVIRONMENT_SETTING, "").strip().lower() == "production" and DEVELOPMENT_ONLY & set(names):
        raise ConnectorConfigurationError(
            f"{SETTING} names a development-only connector, which is refused when "
            f"{ENVIRONMENT_SETTING}=production."
        )

    if not environ.get(KEY_SETTING, "").strip():
        raise ConnectorConfigurationError(
            f"{SETTING} switches connectors on but {KEY_SETTING} is not set. It encrypts the "
            f"users' credentials. See docs/connectors.md."
        )

    connectors = []

    for name in names:
        if name == "jira":
            # Connected through Atlassian's own sign-in: this application's
            # registration there is required, and so is the page's address,
            # which Atlassian sends the browser back to.
            client = OAuthClient.from_env(environ, environ.get(PAGE_SETTING, ""))

            if client is None:
                raise ConnectorConfigurationError(
                    f"{SETTING} switches Jira on but {CLIENT_ID_SETTING}, {CLIENT_SECRET_SETTING} or "
                    f"{PAGE_SETTING} is not set. See docs/connectors.md."
                )

            connectors.append(JiraConnector(oauth=AtlassianOAuth(client)))
        elif name in SIGN_IN:
            sign_in = SIGN_IN[name]
            app = SignInApp.from_env(
                environ, environ.get(PAGE_SETTING, ""), sign_in.CLIENT_ID_SETTING, sign_in.CLIENT_SECRET_SETTING, name
            )

            if app is None:
                raise ConnectorConfigurationError(
                    f"{SETTING} switches {name} on but {sign_in.CLIENT_ID_SETTING}, {sign_in.CLIENT_SECRET_SETTING} or "
                    f"{PAGE_SETTING} is not set. See docs/connectors.md."
                )

            connectors.append(AVAILABLE[name](oauth=sign_in(app)))
        else:
            connectors.append(AVAILABLE[name]())

    return Registry(connectors)
