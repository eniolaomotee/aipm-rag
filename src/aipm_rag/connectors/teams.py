"""Microsoft Teams, through a channel workflow's webhook address.

Write, which runs only after the user has confirmed it: `post_message`. No
read: a workflow address can only post, and reading Teams needs an
organization admin's consent.

What this module guarantees, whatever Teams or the model does:

- **Only the user's own workflow address is called**, and it must be an
  `https` address under `.logic.azure.com` or
  `.environment.api.powerplatform.com`: checked when the user connects and
  again before every call. Redirects are not followed. This is what stops a
  user from making the server call an address inside its own network.
- **Connecting does not call Teams.** There is nothing to read, and a test
  post would be a write nobody confirmed. So the address is checked for its
  form only; one Teams no longer accepts is found at the first confirmed
  post, as refused credentials.
- **Nothing Teams says is repeated in an error.** A failure is one of the
  fixed `ConnectorError`s, chosen from the status code alone.
- **The message is the model's text and nothing else**, in an Adaptive Card
  with no buttons or actions.

The request follows Microsoft's published description of the "Post to a
channel when a webhook request is received" workflow. Tested against a fake
Teams (`httpx.MockTransport`), not yet against a real channel.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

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

HOST_SUFFIXES = (".logic.azure.com", ".environment.api.powerplatform.com")
TIMEOUT_S = 10.0

MAX_TITLE = 200
MAX_TEXT = 3000
ACCOUNT = "Teams channel workflow"

_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"({_LABEL}\.)+({'|'.join(re.escape(suffix[1:]) for suffix in HOST_SUFFIXES)})")

WEBHOOK_PROBLEM = (
    "must be the address of a Teams workflow, like https://….logic.azure.com/workflows/… or "
    "https://….environment.api.powerplatform.com/…, copied in full"
)


def webhook_url(address: str) -> str | None:
    """The workflow address to post to, or None if it is not one.

    `https`, a host under one of `HOST_SUFFIXES`, port 443 or none, a path,
    and no user, password or fragment. The query is kept: it carries the
    workflow's signature.
    """

    address = address.strip()

    if not address or any(character.isspace() or not character.isprintable() or character == "\\" for character in address):
        return None

    try:
        parts = urlsplit(address)
        port = parts.port
    except ValueError:
        return None

    host = (parts.hostname or "").lower()

    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or parts.path in ("", "/")
        or parts.fragment
        or "#" in address
        or not _HOST.fullmatch(host)
    ):
        return None

    return address


def _plural(count: int, word: str) -> str:
    return f"1 {word}" if count == 1 else f"{count} {word}s"


def _message(arguments: dict) -> tuple[str, str]:
    text = arguments["text"].strip()

    if not text:
        raise InvalidArguments("arguments.text: must not be blank")

    return arguments["title"].strip(), text


def card(title: str, text: str) -> dict:
    """The message as the workflow takes it: one Adaptive Card, text blocks
    only, so it carries no button, link action or input."""

    blocks = [{"type": "TextBlock", "text": text, "wrap": True}]

    if title:
        blocks.insert(0, {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True})

    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": blocks,
                },
            }
        ],
    }


class TeamsConnector(Connector):
    name = "teams"
    title = "Microsoft Teams"
    fields = (Field("webhook", "Workflow address", secret=True),)

    def __init__(self, transport: httpx.BaseTransport | None = None):
        # Tests pass a fake Teams here; nothing else is ever given.
        self._transport = transport
        self.operations = (
            Operation(
                name="post_message",
                description=(
                    "Post one message to the Teams channel the user connected, such as a stand-up digest or a "
                    "sprint summary. `title` may be empty. Teams shows basic Markdown in the text."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "maxLength": MAX_TITLE},
                        "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT},
                    },
                    "required": ["title", "text"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=lambda a: (
                    f"Post a message of {_plural(len(_message(a)[1]), 'character')} "
                    "to the Teams channel of this workflow"
                ),
                run=self._post_message,
            ),
        )

    # --- Connecting ------------------------------------------------------------

    def credential_problems(self, values: dict[str, str]) -> dict[str, str]:
        return {} if webhook_url(values.get("webhook", "")) else {"webhook": WEBHOOK_PROBLEM}

    def check(self, credentials: Credentials) -> str:
        # Nothing to read, and a test post would be an unconfirmed write.
        self._address(credentials)

        return ACCOUNT

    # --- Write ------------------------------------------------------------------

    def _post_message(self, arguments: dict, credentials: Credentials) -> Result:
        title, text = _message(arguments)
        address = self._address(credentials)

        try:
            with httpx.Client(
                headers={"Accept": "application/json"},
                timeout=TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.post(address, json=card(title, text))
        except httpx.HTTPError:
            status = None
        else:
            status = response.status_code

        if status is None or status == 429 or status >= 500 or 300 <= status < 400:
            raise ConnectorUnavailable("Teams could not be reached.")

        # The workflow was turned off or deleted, or its signature changed.
        if status in (401, 403, 404):
            raise RejectedCredentials("Teams no longer accepts this workflow address.")

        if status >= 400:
            raise OperationFailed("Teams refused the message.")

        # `accepted`: the workflow took it; it posts to the channel afterwards.
        return Result("Sent 1 message to the Teams workflow", {"accepted": True})

    def _address(self, credentials: Credentials) -> str:
        address = webhook_url(credentials.get("webhook", ""))

        # Stored before the rule existed, or changed in storage: never called.
        if address is None:
            raise RejectedCredentials("The stored address is not a Teams workflow address.")

        return address
