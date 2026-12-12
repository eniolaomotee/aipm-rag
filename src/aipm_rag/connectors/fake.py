"""A connector held in memory, for tests and local development.

`AIPM_CONNECTORS=fake` switches it on. It has one read (`list_items`) and one
write (`create_items`), keeps each token's items apart (one token is one
user's account), and can be told to fail, so that every state of the page
and of the API can be reached without an outside service. Refused in
production by the registry.
"""

from __future__ import annotations

import threading

from aipm_rag.connectors.base import (
    Connector,
    ConnectorUnavailable,
    Credentials,
    Field,
    Operation,
    OperationFailed,
    RejectedCredentials,
    Result,
)

MAX_TITLE = 200
MAX_ITEMS = 20

REJECTED_TOKEN = "rejected"


class FakeConnector(Connector):
    name = "fake"
    title = "Fake service"
    fields = (Field("token", "Token", secret=True),)

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, list[dict]] = {}
        self.unavailable = False
        # Create this many items, then fail: a write that is partly applied.
        self.fail_after: int | None = None
        self.calls: list[str] = []
        self.operations = (
            Operation(
                name="list_items",
                description="List the items in the user's fake service, newest last.",
                arguments={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
                    "required": ["limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda arguments: f"List up to {arguments['limit']} items",
                run=self._list,
            ),
            Operation(
                name="create_items",
                description="Create items in the user's fake service, one per title.",
                arguments={
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": MAX_ITEMS,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE}
                                },
                                "required": ["title"],
                                "additionalProperties": False,
                            },
                        }
                    },
                    "required": ["items"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=lambda arguments: (
                    f"Create {len(arguments['items'])} item"
                    f"{'' if len(arguments['items']) == 1 else 's'} in the fake service"
                ),
                run=self._create,
            ),
        )

    def seed(self, token: str, *titles: str) -> None:
        """Put items in one account, as if someone had created them there."""

        with self._lock:
            account = self._items.setdefault(token, [])
            start = len(account)
            account.extend([{"key": f"FAKE-{start + i + 1}", "title": t} for i, t in enumerate(titles)])

    def items(self, token: str) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._items.get(token, [])]

    def check(self, credentials: Credentials) -> str:
        self._token(credentials)
        return "Fake account"

    def _token(self, credentials: Credentials) -> str:
        if self.unavailable:
            raise ConnectorUnavailable("The fake service cannot be reached.")

        token = credentials.get("token", "").strip()

        if not token or token == REJECTED_TOKEN:
            raise RejectedCredentials("The fake service refused the token.")

        return token

    def _list(self, arguments: dict, credentials: Credentials) -> Result:
        token = self._token(credentials)
        self.calls.append("list_items")
        listed = self.items(token)[-arguments["limit"]:]

        return Result(f"Listed {len(listed)} item{'' if len(listed) == 1 else 's'}", listed)

    def _create(self, arguments: dict, credentials: Credentials) -> Result:
        token = self._token(credentials)
        self.calls.append("create_items")
        created = []

        for item in arguments["items"]:
            if self.fail_after is not None and len(created) >= self.fail_after:
                raise OperationFailed("The fake service stopped part way.", partial=created)

            with self._lock:
                account = self._items.setdefault(token, [])
                key = f"FAKE-{len(account) + 1}"
                account.append({"key": key, "title": item["title"]})

            created.append({"key": key})

        return Result(f"Created {len(created)} item{'' if len(created) == 1 else 's'}", created)
