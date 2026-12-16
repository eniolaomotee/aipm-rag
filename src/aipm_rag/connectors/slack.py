"""Slack, as the user who approved this application on Slack's own page.

Reads: `list_channels`, `read_channel`. Write, which runs only after the user
has confirmed it: `post_message`.

In the application the user connects on Slack's sign-in page (`SlackSignIn`):
the approval gives a user token, and nothing is typed. Without it the
connector takes a pasted app token: only the tests build it that way.

What this module guarantees, whatever Slack or the model does:

- **Only Slack's Web API is called**, at its one fixed address,
  `https://slack.com/api/`. Redirects are not followed.
- **Nothing Slack says is repeated in an error.** Slack answers most failures
  with status 200 and `{"ok": false, "error": "…"}`; the error code picks one
  of the fixed `ConnectorError`s and is then dropped.
- **Channel IDs are checked** before they are sent, so what the model wrote
  cannot become another parameter.
- **A posted message cannot ping or link anything the user did not see.**
  `&`, `<` and `>` are escaped as Slack asks, so `<!channel>`, `<@U…>` and
  links in the text arrive as plain text.
- **Text from Slack is data.** Messages are only ever inside `Result.data`, cut
  to length; summaries are written here from counts and IDs.

The calls follow Slack's published Web API description. Tested against a fake
Slack (`httpx.MockTransport`), not yet against a real workspace.
"""

from __future__ import annotations

import re

import httpx

from aipm_rag.connectors.base import (
    Connector,
    ConnectorUnavailable,
    Credentials,
    Field,
    InvalidArguments,
    Operation,
    OperationFailed,
    RejectedCredentials,
    Result,
)
from aipm_rag.connectors.oauth import ServiceSignIn

BASE_URL = "https://slack.com/api/"
TIMEOUT_S = 10.0

MAX_CHANNELS = 100
MAX_MESSAGES = 50
MAX_TEXT = 3000
# How much of one message a read keeps.
SHOWN_TEXT = 500

_CHANNEL = re.compile(r"[CG][A-Z0-9]{6,20}")
# A user token is `xoxe.xoxp-…` when the Slack app has token rotation on.
_TOKEN = re.compile(r"(xoxe\.)?xox[bp]-[A-Za-z0-9-]{10,250}")

TOKEN_PROBLEM = "must be a Slack app token that starts with xoxb- or xoxp-, with no spaces"

# Slack's error codes that mean the token itself is no good.
_REFUSED = frozenset(
    {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired", "no_permission"}
)


class SlackSignIn(ServiceSignIn):
    """Slack's OAuth v2, asking for user scopes only: the connector reads and
    posts as the user who approved, in the workspace they chose on Slack's
    page. Checked against api.slack.com, "Installing with OAuth" and
    "Token rotation", on 16 December 2026."""

    SERVICE = "Slack"
    AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
    TOKEN_URL = "https://slack.com/api/oauth.v2.access"
    SCOPES = ("channels:read", "groups:read", "channels:history", "groups:history", "chat:write")
    REQUIRED = frozenset(SCOPES)
    # A user token lasts until it is revoked, unless the app has token rotation on.
    NEEDS_REFRESH = False
    CLIENT_ID_SETTING = "AIPM_SLACK_OAUTH_CLIENT_ID"
    CLIENT_SECRET_SETTING = "AIPM_SLACK_OAUTH_CLIENT_SECRET"

    def authorize_params(self, state: str) -> dict[str, str]:
        # `user_scope`, not `scope`: no bot is installed.
        return {
            "client_id": self.client.client_id,
            "user_scope": ",".join(self.SCOPES),
            "redirect_uri": self.client.redirect_uri,
            "state": state,
        }

    def accepted(self, reply: dict) -> dict:
        # Slack answers a refusal with status 200 and `ok: false`.
        if reply.get("ok") is not True:
            if reply.get("error") == "ratelimited":
                raise ConnectorUnavailable("Slack could not be reached.")

            raise RejectedCredentials("Slack refused the approval.")

        # The user's own token is under `authed_user` after an approval;
        # a renewal answers with it at the top level.
        user = reply.get("authed_user")

        return user if isinstance(user, dict) and "access_token" in user else reply

    def granted(self, reply: dict) -> set[str] | None:
        scope = reply.get("scope")

        return {part.strip() for part in scope.split(",")} if isinstance(scope, str) else None

    def _tokens(self, reply: dict, previous_refresh: str | None = None) -> dict[str, str]:
        tokens = super()._tokens(reply, previous_refresh)

        if not _TOKEN.fullmatch(tokens["access_token"]):
            raise RejectedCredentials("Slack did not give a user token.")

        return tokens


def _plural(count: int, word: str) -> str:
    return f"1 {word}" if count == 1 else f"{count} {word}s"


def _channel(arguments: dict) -> str:
    channel = arguments["channel"].strip()

    if not _CHANNEL.fullmatch(channel):
        raise InvalidArguments("arguments.channel: must be a Slack channel ID, such as C0123ABCD, from list_channels")

    return channel


def _message(arguments: dict) -> str:
    text = arguments["text"].strip()

    if not text:
        raise InvalidArguments("arguments.text: must not be blank")

    return text


def escaped(text: str) -> str:
    """Text as Slack shows it literally: its three control characters
    escaped, so nothing in it becomes a mention, a broadcast or a link."""

    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _text(value: object, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else None


class SlackConnector(Connector):
    name = "slack"
    title = "Slack"
    fields = (Field("token", "Slack app token", secret=True),)

    def __init__(self, transport: httpx.BaseTransport | None = None, oauth: SlackSignIn | None = None):
        # Tests pass a fake Slack here; nothing else is ever given.
        self._transport = transport

        # In the application the user approves access on Slack's page
        # (`oauth`), and nothing is typed (`registry.from_env`).
        if oauth is not None:
            self.oauth = oauth
            self.auth = "oauth"
            self.fields = ()
        self.operations = (
            Operation(
                name="list_channels",
                description=(
                    "List the Slack channels the app can see, with their IDs and whether the app is a member. "
                    "Use the ID to read or post."
                ),
                arguments={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_CHANNELS}},
                    "required": ["limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda a: f"List up to {_plural(a['limit'], 'Slack channel')}",
                run=self._list_channels,
            ),
            Operation(
                name="read_channel",
                description="Read the most recent messages of one Slack channel, newest first. `channel` is its ID.",
                arguments={
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string", "minLength": 7, "maxLength": 21},
                        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_MESSAGES},
                    },
                    "required": ["channel", "limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda a: f"Read up to {_plural(a['limit'], 'message')} in Slack channel {_channel(a)}",
                run=self._read_channel,
            ),
            Operation(
                name="post_message",
                description=(
                    "Post one message to a Slack channel, such as a stand-up digest or a sprint summary. "
                    "`channel` is its ID. Plain text; mentions and links are shown as text."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string", "minLength": 7, "maxLength": 21},
                        "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT},
                    },
                    "required": ["channel", "text"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=lambda a: (
                    f"Post a message of {_plural(len(_message(a)), 'character')} to Slack channel {_channel(a)}"
                ),
                run=self._post_message,
            ),
        )

    # --- Connecting ------------------------------------------------------------

    def credential_problems(self, values: dict[str, str]) -> dict[str, str]:
        return {} if _TOKEN.fullmatch(values.get("token", "")) else {"token": TOKEN_PROBLEM}

    def check(self, credentials: Credentials) -> str:
        who = self._call(credentials, "GET", "auth.test", refused=RejectedCredentials)
        user, team = _text(who.get("user"), 80), _text(who.get("team"), 80)

        if user and team:
            return f"{user} in {team}"

        return team or "Slack workspace"

    # --- Reads ------------------------------------------------------------------

    def _list_channels(self, arguments: dict, credentials: Credentials) -> Result:
        page = self._call(
            credentials, "GET", "conversations.list",
            params={"types": "public_channel,private_channel", "exclude_archived": "true", "limit": arguments["limit"]},
        )
        listed = page.get("channels")
        channels = [
            {
                "id": channel["id"],
                "name": _text(channel.get("name"), 80),
                "private": channel.get("is_private") is True,
                "member": channel.get("is_member") is True,
            }
            for channel in (listed if isinstance(listed, list) else [])[: arguments["limit"]]
            if isinstance(channel, dict) and isinstance(channel.get("id"), str) and _CHANNEL.fullmatch(channel["id"])
        ]

        return Result(f"Listed {_plural(len(channels), 'Slack channel')}", channels)

    def _read_channel(self, arguments: dict, credentials: Credentials) -> Result:
        channel = _channel(arguments)
        page = self._call(
            credentials, "GET", "conversations.history", params={"channel": channel, "limit": arguments["limit"]}
        )
        listed = page.get("messages")
        messages = [
            {
                "user": _text(message.get("user") or message.get("bot_id"), 30),
                "text": _text(message.get("text"), SHOWN_TEXT),
                "ts": _text(message.get("ts"), 30),
            }
            for message in (listed if isinstance(listed, list) else [])[: arguments["limit"]]
            if isinstance(message, dict)
        ]

        return Result(f"Read {_plural(len(messages), 'message')} in Slack channel {channel}", messages)

    # --- Write ------------------------------------------------------------------

    def _post_message(self, arguments: dict, credentials: Credentials) -> Result:
        channel = _channel(arguments)
        posted = self._call(
            credentials, "POST", "chat.postMessage",
            json={"channel": channel, "text": escaped(_message(arguments)), "unfurl_links": False, "unfurl_media": False},
        )

        # `key` is what the page lists as made, like a Jira issue key.
        return Result(f"Posted 1 message to Slack channel {channel}", {"key": channel, "ts": _text(posted.get("ts"), 30)})

    # --- The one place Slack is called -------------------------------------------

    def _call(self, credentials: Credentials, method: str, endpoint: str, *, params=None, json=None,
              refused: type[Exception] = OperationFailed) -> dict:
        """One request to Slack's Web API. Returns the JSON body, which Slack
        said is `ok`. Raises only ConnectorErrors with fixed messages: nothing
        of Slack's reply or the token is in them.

        `refused` is what a permission error means: bad credentials while
        connecting, an operation the app may not do afterwards.
        """

        # Approved on Slack's page: `access_token`. Pasted (tests only): `token`.
        token = credentials.get("access_token") or credentials.get("token", "")

        if not _TOKEN.fullmatch(token):
            raise RejectedCredentials("The stored Slack token is not a Slack app token.")

        try:
            with httpx.Client(
                base_url=BASE_URL,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.request(method, endpoint, params=params, json=json)
        except httpx.HTTPError:
            status = None
        else:
            status = response.status_code

        if status is None or status == 429 or status >= 500 or 300 <= status < 400:
            raise ConnectorUnavailable("Slack could not be reached.")

        if status in (401, 403):
            raise RejectedCredentials("Slack refused the token.")

        if status >= 400:
            raise OperationFailed("Slack refused the request.")

        try:
            body = response.json()
        except ValueError:
            raise ConnectorUnavailable("Slack did not answer as expected.") from None

        if not isinstance(body, dict):
            raise ConnectorUnavailable("Slack did not answer as expected.")

        if body.get("ok") is True:
            return body

        error = body.get("error")

        if error in _REFUSED:
            raise RejectedCredentials("Slack refused the token.")

        if error == "ratelimited":
            raise ConnectorUnavailable("Slack could not be reached.")

        if error in ("missing_scope", "not_in_channel", "restricted_action"):
            raise refused("Slack does not allow this app to do that. Check its scopes, or add it to the channel.")

        raise OperationFailed("Slack refused the request.")
