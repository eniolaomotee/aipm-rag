"""The connector and action routes of `docs/api.md`, "Connectors and actions".

The owner is the verified user of the request, as for conversations: no
route takes a user identifier, and the store puts the owner in every query.

- `/connectors`: which connectors are on, and connecting or forgetting one.
  Credentials are tried with the service before they are stored, encrypted,
  and are never returned.
- `/actions/{id}`: a write the assistant proposed. It runs only through
  `POST /actions/{id}/confirm`, once, with the arguments that were stored.

Off unless `AIPM_CONNECTORS` names a connector: then no connector is listed
and every other route here answers 404.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field as BodyField

from aipm_rag.api_conversations import current_user, timestamp
from aipm_rag.api_sign_in import AttemptLimiter, admit
from aipm_rag.app_store import StoredUser, as_uuid, remember_user
from aipm_rag.connector_answer import BASIS_CONNECTORS, ConnectorOutcome
from aipm_rag.connector_store import (
    DONE,
    FAILED,
    ActionNotFound,
    CredentialBox,
    StoredAction,
    claim_action,
    cancel_action,
    connections,
    credentials_lookup,
    finish_action,
    forget_credentials,
    get_action,
    save_credentials,
)
from aipm_rag.connectors.base import (
    Connector,
    ConnectorError,
    Credentials,
    OperationFailed,
)
from aipm_rag.connectors.dispatch import check_credentials, run_confirmed
from aipm_rag.connectors.registry import KEY_SETTING, Registry, from_env

logger = logging.getLogger(__name__)

MAX_CREDENTIAL_LENGTH = 1000
# Each attempt to connect makes this server call the outside service with
# values the user chose, so one user gets only this many in the period.
CONNECT_ATTEMPTS = 10
CONNECT_PERIOD_S = 600
CONNECT_SCOPE = "connector_connect"

# What a failed action's `result.message` says, by code: fixed text, never
# the service's own reply.
FAILURE_MESSAGES = {
    "connector_not_connected": "The service is not connected. Connect it in your account, then ask again.",
    "connector_rejected_credentials": "The service refused the stored credentials. Connect it again.",
    "connector_unavailable": "The service could not be reached. Nothing may have been done; check before asking again.",
    "invalid_arguments": "The action no longer matches what the service accepts. Nothing was done.",
    "operation_failed": "The service refused or failed the action.",
    "connector_not_found": "This connector is no longer switched on. Nothing was done.",
    "operation_not_found": "This connector no longer offers this action. Nothing was done.",
    "internal_error": "The action could not be completed.",
}


@dataclass(frozen=True)
class ConnectorSetup:
    """The connectors switched on and the key their credentials are sealed with."""

    registry: Registry = field(default_factory=Registry)
    box: CredentialBox | None = None

    @property
    def on(self) -> bool:
        return bool(self.registry)


@dataclass(frozen=True)
class ConnectorContext:
    """What one question may use: the asker, the connectors they are
    connected to, and their credentials, opened only when an operation runs."""

    user: StoredUser
    connected: frozenset[str]
    credentials_for: object


def connector_context(setup: ConnectorSetup, request: Request, user: StoredUser | None = None):
    """The asker's context, or None when no connector is on or the asker
    is connected to none: the question is then answered exactly as before."""

    if not setup.on:
        return None

    storage = request.app.state.storage
    user = user or remember_user(storage, request.state.principal.identity)
    connected = frozenset(connections(storage, user.id)) & frozenset(setup.registry.names)

    if not connected:
        return None

    return ConnectorContext(user, connected, credentials_lookup(storage, setup.box, user.id))


class ConnectorResult:
    """An answer about the user's own services, in the shape `POST /ask`
    returns: the fields of a document answer, with no sources, plus
    `connector_reads` and `proposed_action`. Never cached."""

    sources = ()
    insufficient_context = False
    evidence_level = "none"
    limitation = None
    retrieved_chunk_ids = ()
    rejected_citations = ()
    basis = BASIS_CONNECTORS

    def __init__(self, outcome: ConnectorOutcome, action: StoredAction | None = None):
        self.answer = outcome.answer
        self.reads = outcome.reads
        self.action = action

    def to_dict(self) -> dict:
        return {
            "answer": self.answer,
            "sources": [],
            "insufficient_context": self.insufficient_context,
            "evidence_level": self.evidence_level,
            "limitation": self.limitation,
            "retrieved_chunk_ids": [],
            "rejected_citations": [],
            "basis": self.basis,
            "connector_reads": [read.public() for read in self.reads],
            "proposed_action": action_body(self.action) if self.action else None,
        }


def connectors_from_env(environ=os.environ) -> ConnectorSetup:
    """From `AIPM_CONNECTORS` and `AIPM_CONNECTOR_KEY`. Raises
    ConnectorConfigurationError: a bad setting, no server."""

    registry = from_env(environ)

    if not registry:
        return ConnectorSetup()

    return ConnectorSetup(registry, CredentialBox.from_setting(environ[KEY_SETTING]))


class PutCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    credentials: dict[str, str] = BodyField(max_length=20)


def connector_body(connector: Connector, connection) -> dict:
    return {
        "name": connector.name,
        "title": connector.title,
        "connected": connection is not None,
        "account": connection.account if connection else None,
        "connected_at": timestamp(connection.connected_at) if connection else None,
        "fields": [{"name": f.name, "label": f.label, "secret": f.secret} for f in connector.fields],
    }


def action_body(action: StoredAction) -> dict:
    return {
        "id": str(action.id),
        "connector": action.connector,
        "operation": action.operation,
        "summary": action.summary,
        "details": action.arguments,
        "status": action.status,
        "result": action.result,
        "conversation_id": str(action.conversation_id) if action.conversation_id else None,
        "message_id": str(action.message_id) if action.message_id else None,
        "created_at": timestamp(action.created_at),
        "expires_at": timestamp(action.expires_at),
    }


def failure(code: str, partial: object = None) -> dict:
    result = {"code": code, "message": FAILURE_MESSAGES.get(code, FAILURE_MESSAGES["internal_error"])}

    if partial is not None:
        result["partial"] = partial

    return result


def refuse(where: tuple, problem: str):
    """422 `invalid_request`, through the API's own handler. The value is not repeated."""

    raise RequestValidationError([{"loc": ("body", *where), "msg": problem, "type": "value_error"}])


def register(app: FastAPI, setup: ConnectorSetup, limiter=None) -> None:
    """Add the connector and action routes to `app`. `limiter` builds a
    limiter from (scope, limit, period_s): the API's own, shared between
    workers when it runs several."""

    registry = setup.registry
    connects = (
        limiter(CONNECT_SCOPE, CONNECT_ATTEMPTS, CONNECT_PERIOD_S)
        if limiter is not None
        else AttemptLimiter(CONNECT_ATTEMPTS, period_s=CONNECT_PERIOD_S)
    )

    def credentials_given(connector: Connector, body: PutCredentials) -> dict[str, str]:
        expected = {f.name for f in connector.fields}
        given = body.credentials

        if set(given) != expected:
            refuse(("credentials",), f"give exactly {', '.join(sorted(expected))}")

        for name, value in given.items():
            if not value.strip() or len(value) > MAX_CREDENTIAL_LENGTH:
                refuse(("credentials", name), f"must not be blank or longer than {MAX_CREDENTIAL_LENGTH} characters")

        values = {name: value.strip() for name, value in given.items()}

        # The connector's own rules, before the service is called at all.
        for name, problem in connector.credential_problems(values).items():
            refuse(("credentials", name), problem)

        return values

    def action_id_of(value: str):
        identifier = as_uuid(value)

        # Not a UUID, or connectors off: nothing to find.
        if identifier is None or not setup.on:
            raise ActionNotFound()

        return identifier

    @app.get("/connectors")
    def list_connectors(request: Request):
        """The connectors switched on, with this user's state."""

        if not setup.on:
            return {"connectors": []}

        user = current_user(request)
        connected = connections(request.app.state.storage, user.id)

        return {"connectors": [connector_body(c, connected.get(c.name)) for c in registry]}

    @app.put("/connectors/{name}/credentials")
    def connect(name: str, body: PutCredentials, request: Request):
        """Try the credentials with the service, then store them, encrypted."""

        connector = registry.get(name)
        values = credentials_given(connector, body)
        user = current_user(request)

        # Raises TooManyAttempts: counted before the service is called.
        admit((connects, str(user.id)))

        # Raises RejectedCredentials or ConnectorUnavailable; nothing stored.
        account = check_credentials(connector, Credentials(values))
        connection = save_credentials(request.app.state.storage, setup.box, user.id, connector.name, values, account)

        logger.info("connector connected request_id=%s connector=%s", request.state.request_id, connector.name)

        return connector_body(connector, connection)

    @app.delete("/connectors/{name}/credentials", status_code=204)
    def disconnect(name: str, request: Request):
        """Forget this user's credentials and cancel their pending actions on it."""

        connector = registry.get(name)
        user = current_user(request)
        forget_credentials(request.app.state.storage, user.id, connector.name)

        return Response(status_code=204)

    @app.get("/actions/{action_id}")
    def read_action(action_id: str, request: Request):
        identifier = action_id_of(action_id)
        user = current_user(request)

        return action_body(get_action(request.app.state.storage, user.id, identifier))

    @app.post("/actions/{action_id}/confirm")
    def confirm(action_id: str, request: Request):
        """Run a pending action, once, with its stored arguments."""

        identifier = action_id_of(action_id)
        user = current_user(request)
        storage = request.app.state.storage

        # Raises ActionNotFound or ActionNotPending. From here it is ours alone.
        action = claim_action(storage, user.id, identifier)
        lookup = credentials_lookup(storage, setup.box, user.id)

        try:
            result = run_confirmed(action.write, registry, lookup)
            status, outcome = DONE, {"summary": result.summary, "data": result.data}
        except OperationFailed as error:
            status, outcome = FAILED, failure(error.code, error.partial)
        except ConnectorError as error:
            status, outcome = FAILED, failure(error.code)
        except Exception as error:
            # Never left `running`: it would look as if it might still happen.
            # The type only: the message may hold a credential or an address.
            logger.error(
                "action failed unexpectedly request_id=%s error=%s",
                request.state.request_id, type(error).__name__,
            )
            status, outcome = FAILED, failure("internal_error")

        finished = finish_action(storage, user.id, identifier, status, outcome)

        # Which action and how it ended; never its arguments or its result.
        logger.info(
            "action request_id=%s connector=%s operation=%s status=%s code=%s",
            request.state.request_id, action.connector, action.operation, status,
            outcome.get("code", "-"),
        )

        return action_body(finished)

    @app.post("/actions/{action_id}/cancel")
    def cancel(action_id: str, request: Request):
        identifier = action_id_of(action_id)
        user = current_user(request)

        return action_body(cancel_action(request.app.state.storage, user.id, identifier))
