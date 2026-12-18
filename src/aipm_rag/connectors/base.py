"""The interface every connector implements.

A connector is a group of operations on one outside service, such as Jira.
Each operation says, in data, what it does, which arguments it takes and
whether it writes. Nothing else in the API needs to know which service it is:

- a **read** is run while a question is answered, and its result is given to
  the model as data;
- a **write** is never run then. It becomes a proposed action, with a summary
  this side writes from the exact arguments, and runs only once the user has
  confirmed it (see `docs/api.md`, "Connectors and actions").

Credentials are the signed-in user's own. They reach an operation as a
`Credentials` object, which never shows its values in a repr, a log line or
an error.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

from aipm_rag.connectors.schema import SchemaError, check_schema


class ConnectorError(Exception):
    """Something a connector reports. The message is fixed text: it never
    holds a credential, an address or the service's own reply."""

    code = "connector_error"


class ConnectorNotFound(ConnectorError):
    """No connector by this name is switched on."""

    code = "connector_not_found"


class OperationNotFound(ConnectorError):
    """The connector has no operation by this name."""

    code = "operation_not_found"


class InvalidArguments(ConnectorError):
    """The arguments do not match the operation's schema. The message lists
    what is wrong, by path, without repeating the values."""

    code = "invalid_arguments"


class NotConnected(ConnectorError):
    """The user has given this connector no credentials."""

    code = "connector_not_connected"


class RejectedCredentials(ConnectorError):
    """The service refused the credentials."""

    code = "connector_rejected_credentials"


class ConnectorUnavailable(ConnectorError):
    """The service could not be reached or did not answer in time."""

    code = "connector_unavailable"


class OperationFailed(ConnectorError):
    """The service refused or failed the operation. `partial` holds what was
    done before it failed, such as the issues already created."""

    code = "operation_failed"

    def __init__(self, message: str, partial: object = None):
        super().__init__(message)
        self.partial = partial


class UnknownTarget(ConnectorError):
    """What a write names (a project, a channel) does not exist for this
    user. Raised before the write is proposed, so nothing is offered that
    is certain to fail. It reaches the model, never a client."""

    code = "unknown_target"


class UnexpectedFailure(ConnectorError):
    """A connector raised something that is not a ConnectorError. What it
    raised is dropped, message and all: it may hold a credential or an
    address. Only its type is logged."""

    code = "internal_error"


class Credentials(Mapping[str, str]):
    """One user's credentials for one connector: a read-only mapping from
    field name to value. Its repr names the fields, never the values."""

    def __init__(self, values: Mapping[str, str]):
        self._values = dict(values)

    def __getitem__(self, key: str) -> str:
        return self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f"Credentials(fields={sorted(self._values)!r})"

    __str__ = __repr__


@dataclass(frozen=True)
class Field:
    """One value `PUT /connectors/{name}/credentials` asks for."""

    name: str
    label: str
    secret: bool = False


@dataclass(frozen=True)
class Result:
    """What an operation returns.

    summary: one sentence for the user, written by the connector from what
             the service returned, never copied from outside text.
    data:    JSON-serialisable. For a read, what the model is given (as
             data); for a write, the action's `result`.
    """

    summary: str
    data: object = None


@dataclass(frozen=True)
class Operation:
    """One thing a connector can do.

    name:        stable identifier, such as `list_issues`.
    description: what the model is told about it. Plain and short.
    arguments:   JSON schema of the arguments: an object, closed, every
                 property required. Only the keywords in
                 `connectors.schema.SUPPORTED` are allowed, and all of them
                 are enforced here, whatever the model does.
    writes:      True for anything that creates, changes, deletes or sends.
    summarize:   arguments -> the one sentence a user confirms. Written from
                 the arguments, never by the model.
    run:         (arguments, credentials) -> Result. Raises ConnectorError.
    prepare:     optional, for a write: (arguments, credentials) ->
                 (arguments, note). Looks at the service before the write is
                 proposed and returns the arguments to propose, which it may
                 have corrected, and a clause saying what it changed ("" for
                 nothing). It reads only. Raises ConnectorError.
    """

    name: str
    description: str
    arguments: dict
    writes: bool
    summarize: Callable[[dict], str]
    run: Callable[[dict, Credentials], Result] = field(repr=False)
    prepare: Callable[[dict, Credentials], tuple[dict, str]] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        check_schema(self.arguments, where=f"operation {self.name!r}")

        # Arguments are always a JSON object: that is what the model sends.
        if self.arguments["type"] != "object":
            raise SchemaError(f"operation {self.name!r}: the arguments must be an object")


class Connector:
    """Base class. A subclass sets `name`, `title`, `fields` and
    `operations`, and implements `check`."""

    name: str = ""
    title: str = ""
    fields: tuple[Field, ...] = ()
    operations: tuple[Operation, ...] = ()
    # "credentials": the user types `fields`. "oauth": the user approves
    # access on the service's own page and `fields` is empty; the connector
    # then has an `oauth` object (see `atlassian_oauth.AtlassianOAuth`).
    auth: str = "credentials"
    oauth = None

    def check(self, credentials: Credentials) -> str:
        """Try the credentials with one read. Returns how the service names
        the account, for display. Raises RejectedCredentials or
        ConnectorUnavailable."""

        raise NotImplementedError

    def credential_problems(self, values: dict[str, str]) -> dict[str, str]:
        """What is wrong with the values a user gave, by field, before the
        service is called at all: {} when nothing is. The text is fixed and
        never repeats a value. For a rule the service itself cannot be
        trusted to apply, such as which address may be called."""

        return {}

    def operation(self, name: str) -> Operation:
        for operation in self.operations:
            if operation.name == name:
                return operation

        raise OperationNotFound(f"{self.title} has no such operation.")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(name={self.name!r})"
