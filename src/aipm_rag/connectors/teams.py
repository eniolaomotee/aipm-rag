"""Microsoft Teams, through Microsoft Graph, as the user who approved this
application on Microsoft's own sign-in page.

Read: `list_channels`. Write, which runs only after the user has confirmed
it: `post_message`. Messages are not read: that permission
(`ChannelMessage.Read.All`) always needs an organization admin's consent.

What this module guarantees, whatever Graph or the model does:

- **Only Microsoft is called**: the token endpoint for work and school
  accounts, and Graph under `https://graph.microsoft.com/v1.0/`. Redirects
  are not followed.
- **IDs are checked** before they are put in an address, so what the model
  wrote cannot reach another path.
- **The channel named in the summary is the one posted to.** Before
  posting, Graph is asked the channel's own name; a mismatch posts nothing.
- **A message is plain text** (`contentType` `text`): nothing in it becomes
  a mention or markup.
- **Nothing Microsoft says is repeated in an error.** A failure is one of
  the fixed `ConnectorError`s, chosen from the status code alone.
- **Text from Teams is data.** Names are only ever inside `Result.data`,
  cut to length; summaries are written here from counts and checked names.

The calls follow Microsoft's published description of the identity
platform's authorization code flow and Graph v1.0, checked on 16 December
2026. Tested against a fake Microsoft (`httpx.MockTransport`), not yet
against a real tenant.
"""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx

from aipm_rag.connectors.base import (
    Connector,
    ConnectorUnavailable,
    Credentials,
    InvalidArguments,
    Operation,
    OperationFailed,
    RejectedCredentials,
    Result,
)
from aipm_rag.connectors.oauth import ServiceSignIn

GRAPH_URL = "https://graph.microsoft.com/v1.0/"
# Work and school accounts only: Teams is not offered to personal accounts here.
LOGIN_URL = "https://login.microsoftonline.com/organizations/oauth2/v2.0/"
TIMEOUT_S = 10.0

MAX_TEAMS = 20
MAX_CHANNELS = 100
MAX_TEXT = 3000
MAX_NAME = 100

_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CHANNEL = re.compile(r"19:[A-Za-z0-9._-]{1,200}@thread\.(tacv2|skype)")
_GRAPH_PREFIX = "https://graph.microsoft.com/"


class MicrosoftSignIn(ServiceSignIn):
    """The Microsoft identity platform's authorization code flow, for work
    and school accounts. None of the scopes needs an admin's consent in
    Microsoft's own list, though a school can turn off users' consent to
    apps altogether. Microsoft replaces the refresh token when it renews."""

    SERVICE = "Microsoft"
    AUTHORIZE_URL = LOGIN_URL + "authorize"
    TOKEN_URL = LOGIN_URL + "token"
    SCOPES = ("offline_access", "User.Read", "Team.ReadBasic.All", "Channel.ReadBasic.All", "ChannelMessage.Send")
    # `offline_access` is never listed back; the refresh token shows it was given.
    REQUIRED = frozenset(scope.lower() for scope in SCOPES[1:])
    CLIENT_ID_SETTING = "AIPM_MICROSOFT_OAUTH_CLIENT_ID"
    CLIENT_SECRET_SETTING = "AIPM_MICROSOFT_OAUTH_CLIENT_SECRET"

    def authorize_params(self, state: str) -> dict[str, str]:
        return {**super().authorize_params(state), "response_mode": "query", "prompt": "select_account"}

    def _post(self, form: dict[str, str]) -> dict:
        # Microsoft wants the scopes again on every token request.
        return super()._post({**form, "scope": " ".join(self.SCOPES)})

    def granted(self, reply: dict) -> set[str] | None:
        # Listed back as "User.Read …" or "https://graph.microsoft.com/User.Read …".
        scope = reply.get("scope")

        if not isinstance(scope, str):
            return None

        return {part.removeprefix(_GRAPH_PREFIX).lower() for part in scope.split()}


def _plural(count: int, word: str) -> str:
    return f"1 {word}" if count == 1 else f"{count} {word}s"


def _text(value: object, limit: int) -> str | None:
    return " ".join(value.split())[:limit] if isinstance(value, str) else None


def _target(arguments: dict) -> tuple[str, str]:
    team, channel = arguments["team"].strip().lower(), arguments["channel"].strip()

    if not _GUID.fullmatch(team):
        raise InvalidArguments("arguments.team: must be a team ID from list_channels")

    if not _CHANNEL.fullmatch(channel):
        raise InvalidArguments("arguments.channel: must be a channel ID from list_channels, such as 19:…@thread.tacv2")

    return team, channel


def _message(arguments: dict) -> tuple[str, str]:
    name, text = " ".join(arguments["channel_name"].split()), arguments["text"].strip()

    if not name:
        raise InvalidArguments("arguments.channel_name: must not be blank")

    if not text:
        raise InvalidArguments("arguments.text: must not be blank")

    return name, text


class TeamsConnector(Connector):
    name = "teams"
    title = "Microsoft Teams"
    # Connected only on Microsoft's page: there is nothing to type.
    fields = ()
    auth = "oauth"

    def __init__(self, transport: httpx.BaseTransport | None = None, oauth: MicrosoftSignIn | None = None):
        # Tests pass a fake Microsoft here; nothing else is ever given.
        self._transport = transport
        self.oauth = oauth
        self.operations = (
            Operation(
                name="list_channels",
                description=(
                    "List the Teams channels of the teams the user is a member of, with the team's ID and name "
                    "and the channel's ID and name. Use those IDs and the channel's name to post."
                ),
                arguments={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_CHANNELS}},
                    "required": ["limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda a: f"List up to {_plural(a['limit'], 'Teams channel')}",
                run=self._list_channels,
            ),
            Operation(
                name="post_message",
                description=(
                    "Post one message to a Teams channel, such as a stand-up digest or a sprint summary. "
                    "`team` and `channel` are IDs from list_channels, and `channel_name` is that channel's name "
                    "exactly as listed. Plain text."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "team": {"type": "string", "minLength": 36, "maxLength": 36},
                        "channel": {"type": "string", "minLength": 10, "maxLength": 220},
                        "channel_name": {"type": "string", "minLength": 1, "maxLength": MAX_NAME},
                        "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT},
                    },
                    "required": ["team", "channel", "channel_name", "text"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=self._summarize_post,
                run=self._post_message,
            ),
        )

    # --- Connecting ------------------------------------------------------------

    def check(self, credentials: Credentials) -> str:
        me = self._call(credentials, "GET", "me", params={"$select": "displayName"}, refused=RejectedCredentials)

        return _text(me.get("displayName"), MAX_NAME) or "Microsoft account"

    # --- Read -------------------------------------------------------------------

    def _list_channels(self, arguments: dict, credentials: Credentials) -> Result:
        joined = self._call(credentials, "GET", "me/joinedTeams", params={"$select": "id,displayName"}).get("value")
        channels: list[dict] = []

        for team in (joined if isinstance(joined, list) else [])[:MAX_TEAMS]:
            if len(channels) >= arguments["limit"]:
                break

            if not isinstance(team, dict) or not isinstance(team.get("id"), str) or not _GUID.fullmatch(team["id"]):
                continue

            listed = self._call(
                credentials, "GET", f"teams/{team['id']}/channels", params={"$select": "id,displayName"}
            ).get("value")

            for channel in listed if isinstance(listed, list) else []:
                if isinstance(channel, dict) and isinstance(channel.get("id"), str) and _CHANNEL.fullmatch(channel["id"]):
                    channels.append({
                        "team": team["id"], "team_name": _text(team.get("displayName"), MAX_NAME),
                        "channel": channel["id"], "channel_name": _text(channel.get("displayName"), MAX_NAME),
                    })

        channels = channels[: arguments["limit"]]

        return Result(f"Listed {_plural(len(channels), 'Teams channel')}", channels)

    # --- Write ------------------------------------------------------------------

    def _summarize_post(self, arguments: dict) -> str:
        _target(arguments)
        name, text = _message(arguments)

        return f"Post a message of {_plural(len(text), 'character')} to the Teams channel “{name}”"

    def _post_message(self, arguments: dict, credentials: Credentials) -> Result:
        team, channel = _target(arguments)
        name, text = _message(arguments)
        path = f"teams/{team}/channels/{quote(channel, safe='')}"

        # The name the user confirmed must be the channel's own, or nothing is posted.
        actual = _text(self._call(credentials, "GET", path, params={"$select": "displayName"}).get("displayName"), MAX_NAME)

        if actual is None or actual.casefold() != name.casefold():
            raise OperationFailed("That channel is not called that in Teams. Nothing was posted.")

        posted = self._call(credentials, "POST", f"{path}/messages", json={"body": {"contentType": "text", "content": text}})
        link = posted.get("webUrl")

        # `key` is what the page lists as made, like a Jira issue key.
        return Result(
            f"Posted 1 message to the Teams channel “{actual}”",
            {"key": actual, "url": link if isinstance(link, str) and link.startswith("https://") else None},
        )

    # --- The one place Graph is called --------------------------------------------

    def _call(self, credentials: Credentials, method: str, path: str, *, params=None, json=None,
              refused: type[Exception] = OperationFailed) -> dict:
        """One request to Graph. Returns the JSON body. Raises only
        ConnectorErrors with fixed messages: nothing of Microsoft's reply or
        the token is in them.

        `refused` is what a 403 means: bad credentials while connecting, an
        operation the account may not do afterwards.
        """

        token = credentials.get("access_token", "")

        if not token or any(character.isspace() or not character.isprintable() for character in token):
            raise RejectedCredentials("The stored Microsoft approval is not in the right form.")

        try:
            with httpx.Client(
                base_url=GRAPH_URL,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.request(method, path, params=params, json=json)
        except httpx.HTTPError:
            status = None
        else:
            status = response.status_code

        if status is None or status == 429 or status >= 500 or 300 <= status < 400:
            raise ConnectorUnavailable("Microsoft Teams could not be reached.")

        if status == 401:
            raise RejectedCredentials("Microsoft refused the approval.")

        if status == 403:
            raise refused("Microsoft does not allow this account to do that.")

        if status >= 400:
            raise OperationFailed("Microsoft Teams refused the request.")

        try:
            body = response.json()
        except ValueError:
            raise ConnectorUnavailable("Microsoft Teams did not answer as expected.") from None

        if not isinstance(body, dict):
            raise ConnectorUnavailable("Microsoft Teams did not answer as expected.")

        return body
