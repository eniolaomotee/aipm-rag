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
    PENDING_SUFFIX,
    ActionNotFound,
    CredentialBox,
    StoredAction,
    cancel_pending_actions,
    claim_action,
    cancel_action,
    connections,
    create_oauth_state,
    credentials_lookup,
    finish_action,
    forget_credentials,
    forget_pending,
    get_action,
    save_credentials,
    use_oauth_state,
)
from aipm_rag.connectors.base import (
    Connector,
    ConnectorError,
    ConnectorNotFound,
    Credentials,
    ConnectorUnavailable,
    NotConnected,
    OperationFailed,
    RejectedCredentials,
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


class ConnectorUsesOAuth(Exception):
    """This connector is connected on the service's own page, not with typed credentials."""


class ConnectorUsesCredentials(Exception):
    """This connector is connected with typed credentials, not on the service's page."""


MAX_OAUTH_VALUE = 2000
MAX_RETURN_TO = 200


def return_path(value: str | None) -> str | None:
    """A path on the page's own site, or raises ValueError. The server never
    redirects to it; the rule keeps the page from being handed another site."""

    if value is None:
        return None

    if (
        not value.startswith("/") or "//" in value or "\\" in value or len(value) > MAX_RETURN_TO
        or any(not character.isprintable() or character.isspace() for character in value)
    ):
        raise ValueError("must be a path on this site, starting with one /")

    return value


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

    return ConnectorContext(user, connected, credentials_lookup(storage, setup.box, user.id, setup.registry))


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


class StartOAuth(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    return_to: str | None = BodyField(default=None, max_length=MAX_RETURN_TO)


class FinishOAuth(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str = BodyField(min_length=1, max_length=MAX_OAUTH_VALUE)
    state: str = BodyField(min_length=1, max_length=MAX_OAUTH_VALUE)


class ChooseSite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = BodyField(min_length=1, max_length=64)


def site_of(credentials) -> dict | None:
    """The site in use, from stored values. Nothing secret."""

    if not credentials or not credentials.get("site_id"):
        return None

    return {"id": credentials["site_id"], "name": credentials.get("site_name", ""), "url": credentials.get("site_url", "")}


def connector_body(connector: Connector, connection, site: dict | None = None) -> dict:
    return {
        "name": connector.name,
        "title": connector.title,
        "connected": connection is not None,
        "account": connection.account if connection else None,
        "connected_at": timestamp(connection.connected_at) if connection else None,
        "fields": [{"name": f.name, "label": f.label, "secret": f.secret} for f in connector.fields],
        "auth": connector.auth,
        "site": site if connection is not None else None,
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


def guarded_oauth(call):
    """Run one of the OAuth client's calls. A ConnectorError passes: its text
    is fixed. Anything else becomes "unavailable", raised outside the handler
    so that the original, which may hold a code or a token, is in no chain."""

    failed = False

    try:
        return call()
    except ConnectorError:
        raise
    except Exception as error:  # noqa: BLE001
        logger.warning("connector sign-in step failed (%s)", type(error).__name__)
        failed = True

    if failed:
        raise ConnectorUnavailable("The service could not be reached.")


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
        storage = request.app.state.storage
        connected = connections(storage, user.id)
        # Opened only to read which site is in use; no service is called.
        stored = credentials_lookup(storage, setup.box, user.id)

        return {"connectors": [
            connector_body(c, connected.get(c.name), site_of(stored(c.name)) if c.auth == "oauth" and c.name in connected else None)
            for c in registry
        ]}

    @app.put("/connectors/{name}/credentials")
    def connect(name: str, body: PutCredentials, request: Request):
        """Try the credentials with the service, then store them, encrypted."""

        connector = registry.get(name)

        if connector.auth == "oauth":
            raise ConnectorUsesOAuth()

        values = credentials_given(connector, body)
        user = current_user(request)

        # Raises TooManyAttempts: counted before the service is called.
        admit((connects, str(user.id)))

        # Raises RejectedCredentials or ConnectorUnavailable; nothing stored.
        account = check_credentials(connector, Credentials(values))
        connection = save_credentials(request.app.state.storage, setup.box, user.id, connector.name, values, account)

        logger.info("connector connected request_id=%s connector=%s", request.state.request_id, connector.name)

        return connector_body(connector, connection)

    # --- Connecting on the service's own sign-in page --------------------------

    def oauth_connector(name: str, sites: bool = False) -> Connector:
        connector = registry.get(name)

        if connector.auth != "oauth":
            raise ConnectorUsesCredentials()

        # The sites routes exist only for a service whose approval reaches several (Jira).
        if sites and not getattr(connector.oauth, "has_sites", True):
            raise ConnectorNotFound("No connector by this name is switched on.")

        return connector

    def connect_account(request: Request, user, connector: Connector, tokens: dict):
        """Store an approval that reaches one account, and show it."""

        storage = request.app.state.storage
        # One read, as for typed credentials: it also names the account.
        try:
            account = check_credentials(connector, Credentials(tokens))
        except OperationFailed:
            raise ConnectorUnavailable("The account could not be checked.") from None

        earlier = connections(storage, user.id).get(connector.name)
        connection = save_credentials(storage, setup.box, user.id, connector.name, tokens, account)

        if earlier is not None and earlier.account != account:
            # Proposed for another account or workspace: never run on this one.
            cancel_pending_actions(storage, user.id, connector.name)

        logger.info("connector connected request_id=%s connector=%s", request.state.request_id, connector.name)

        return connector_body(connector, connection)

    def connect_site(request: Request, user, connector: Connector, tokens: dict, site: dict):
        """Store the approval with the one site it will use, and show it."""

        storage = request.app.state.storage
        values = {**tokens, "site_id": site["id"], "site_name": site["name"], "site_url": site["url"]}
        # One read on that site, as for typed credentials: it also names the account.
        try:
            account = check_credentials(connector, Credentials(values))
        except OperationFailed:
            # The site answered, but not as a Jira site this approval can read.
            raise ConnectorUnavailable("The site could not be checked.") from None

        earlier = site_of(credentials_lookup(storage, setup.box, user.id)(connector.name))
        connection = save_credentials(storage, setup.box, user.id, connector.name, values, account)
        forget_pending(storage, user.id, connector.name)

        if earlier and earlier["id"] != site["id"]:
            # Proposed for another site: never run on this one.
            cancel_pending_actions(storage, user.id, connector.name)

        logger.info("connector connected request_id=%s connector=%s", request.state.request_id, connector.name)

        return connector_body(connector, connection, site)

    @app.post("/connectors/{name}/oauth/start")
    def start_oauth(name: str, request: Request, body: StartOAuth | None = None):
        """Where to send the browser so the user can approve access."""

        connector = oauth_connector(name)

        try:
            return_to = return_path(body.return_to if body else None)
        except ValueError as problem:
            refuse(("return_to",), str(problem))

        user = current_user(request)
        admit((connects, str(user.id)))
        state, expires_at = create_oauth_state(request.app.state.storage, user.id, connector.name, return_to)

        return {"authorize_url": connector.oauth.authorize_url(state), "expires_at": timestamp(expires_at)}

    @app.post("/connectors/{name}/oauth/callback")
    def finish_oauth(name: str, body: FinishOAuth, request: Request):
        """Exchange the code the service gave the browser, and store the approval."""

        connector = oauth_connector(name)
        user = current_user(request)
        storage = request.app.state.storage
        # Raises OAuthStateInvalid; used up before the service is called, so a
        # second post of the same code and state stops here.
        return_to = use_oauth_state(storage, user.id, connector.name, body.state.strip())
        tokens = guarded_oauth(lambda: connector.oauth.exchange(body.code.strip()))

        if not getattr(connector.oauth, "has_sites", True):
            return {"connector": connect_account(request, user, connector, tokens), "return_to": return_to}

        sites = guarded_oauth(lambda: connector.oauth.sites(tokens["access_token"]))

        if not sites:
            raise RejectedCredentials(f"This account reaches no {connector.title} site.")

        if len(sites) == 1:
            return {"connector": connect_site(request, user, connector, tokens, sites[0]), "return_to": return_to}

        # Several sites: kept apart, and not connected, until one is chosen.
        save_credentials(storage, setup.box, user.id, connector.name + PENDING_SUFFIX, tokens, None)
        connected = connections(storage, user.id).get(connector.name)
        site = site_of(credentials_lookup(storage, setup.box, user.id)(connector.name)) if connected else None

        return {"connector": connector_body(connector, connected, site), "return_to": return_to}

    def approval(request: Request, user, connector: Connector):
        """This user's tokens: those waiting for a site first, else those in use.
        Raises NotConnected."""

        lookup = credentials_lookup(request.app.state.storage, setup.box, user.id, registry)
        tokens = lookup(connector.name + PENDING_SUFFIX) or lookup(connector.name)

        if tokens is None or "access_token" not in tokens:
            raise NotConnected(f"{connector.title} is not connected.")

        return tokens

    @app.get("/connectors/{name}/sites")
    def list_sites(name: str, request: Request):
        """The sites the user's approval reaches, asked of the service now."""

        connector = oauth_connector(name, sites=True)
        tokens = approval(request, current_user(request), connector)

        return {"sites": guarded_oauth(lambda: connector.oauth.sites(tokens["access_token"]))}

    @app.put("/connectors/{name}/site")
    def choose_site(name: str, body: ChooseSite, request: Request):
        """Use one of those sites."""

        connector = oauth_connector(name, sites=True)
        user = current_user(request)
        tokens = approval(request, user, connector)
        sites = guarded_oauth(lambda: connector.oauth.sites(tokens["access_token"]))
        chosen = next((site for site in sites if site["id"] == body.id.strip()), None)

        if chosen is None:
            refuse(("id",), "must be one of the sites this account reaches")

        kept = {key: tokens[key] for key in ("access_token", "refresh_token", "expires_at")}

        return connect_site(request, user, connector, kept, chosen)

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
        lookup = credentials_lookup(storage, setup.box, user.id, registry)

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
