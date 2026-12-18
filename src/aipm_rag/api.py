"""HTTP API for the PM Assistant.

    uv run python -m scripts.serve

    POST /ask     {"question": "...", "k": 5}  ->  the answer and its sources
    GET  /health  the process is up; needs no session
    /auth, /admin/invites  sign-in by invitation (aipm_rag.api_sign_in)
    GET  /me      who the caller is
    /conversations  the caller's own conversations (aipm_rag.api_conversations)
    GET  /ready   the corpus can be searched and the model is loaded

This module holds no retrieval logic and no prompt. `POST /ask` calls
`aipm_rag.assistant.answer` (through `aipm_rag.followup` when the question
continues a conversation) and returns what it returns; everything about
which documents may be searched is decided in `aipm_rag.serving`, exactly as
for `scripts.ask`. Nothing here writes to the knowledge database, and there
is deliberately no route that ingests, approves or deletes a document. What
the API stores goes to a separate application database, through sessions
that cannot reach the corpus; see `aipm_rag.app_database`.

Needs the optional dependency: uv sync --extra api
"""

import asyncio
import importlib.util
import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from aipm_generation import GenerationConfig, GenerationUnavailable
from aipm_generation.clients import default_client
from aipm_rag import general_answer as general_answers
from aipm_rag.assistant import (
    DEFAULT_K,
    AssistantConfigurationError,
    GenerationError,
    InvalidCitationError,
    InvalidGenerationOutputError,
    ModelUnavailableError,
    RetrievalError,
    build_pm_assistant,
)
from aipm_rag.retrieval.pipeline import FROZEN_BASELINE
from aipm_rag.app_database import open_app_engine, storage_problem
from aipm_rag.api_connectors import (
    ConnectorResult,
    ConnectorSetup,
    ConnectorUsesCredentials,
    ConnectorUsesOAuth,
    connector_context,
    connectors_from_env,
)
from aipm_rag.connector_answer import ConnectorTurnFailed, connector_turn
from aipm_rag.api_connectors import register as register_connectors
from aipm_rag.api_conversations import register as register_conversations
from aipm_rag.api_digests import DigestConfigurationError, account_from_env as digest_account_from_env
from aipm_rag.api_public import PATH as PUBLIC_SCHEDULES_PATH
from aipm_rag.api_public import REQUESTS_PER_MINUTE as PUBLIC_SCHEDULES_PER_MINUTE
from aipm_rag.api_public import PublicSchedulesConfigurationError
from aipm_rag.api_public import enabled as public_schedules_enabled
from aipm_rag.api_public import register as register_public_schedules
from aipm_rag.api_digests import register as register_digests
from aipm_rag.api_saved_schedules import register as register_saved_schedules
from aipm_rag.draft_plan import DraftFailed, draft as draft_plan, parse_request as parse_draft_request
from aipm_rag.saved_schedule_store import MAX_SAVED_SCHEDULES, SavedScheduleLimit, SavedScheduleNotFound
from aipm_rag.schedule import InvalidSchedule, build as build_schedule, parse_request as parse_schedule_request
from aipm_rag.workflows import (
    LEAVE,
    State as WorkflowState,
    Workflow,
    WorkflowAnswer,
    WorkflowConfigurationError,
    WorkflowNotFound,
    WorkflowResultFailed,
    catalogue as workflow_catalogue,
    enabled as workflows_enabled,
    find as find_workflow,
    first_question,
    reply_to,
    state_of,
)
from aipm_rag.api_feedback import register as register_feedback
from aipm_rag.api_library import register as register_library
from aipm_rag.api_queue import Busy, QuestionInProgress, QuestionQueue, RateLimited
from aipm_rag.shared_limits import SharedAttemptLimiter, SharedQuestionQueue
from aipm_rag.api_progress import (
    KEEPALIVE,
    KEEPALIVE_S,
    SEARCHING,
    WRITING,
    ProgressClient,
    first_token_client,
    sse,
)
from aipm_rag.app_store import (
    ConversationNotFound,
    InvalidCursor,
    MessageNotFound,
    StorageUnavailable,
    StoredConversation,
    append_turn,
    as_uuid,
    get_conversation,
    remember_user,
)
from aipm_rag.connector_store import (
    ActionNotFound,
    ActionNotPending,
    OAuthStateInvalid,
    attach_action,
    propose_action,
)
from aipm_rag.connectors.base import NotConnected
from aipm_rag.connectors import (
    ConnectorConfigurationError,
    ConnectorNotFound,
    ConnectorUnavailable,
    RejectedCredentials,
)
from aipm_rag.answer_cache import AnswerCache, CacheConfigurationError, cache_key, ttl_from_env
from aipm_rag.api_metrics import Metrics, StepTimes
from aipm_rag.api_metrics import register as register_metrics
from aipm_rag.api_sign_in import PUBLIC_PATHS, AttemptLimiter, InvalidEmail, TooManyAttempts
from aipm_rag.api_sign_in import register as register_sign_in
from aipm_rag.model_provider import ALLOW_EXTERNAL_SETTING, ModelProviderConfigurationError
from aipm_rag.model_provider import resolve as resolve_model
from aipm_rag.auth import (
    Authenticator,
    AuthSettings,
    Forbidden,
    Principal,
    Unauthenticated,
)
from aipm_rag.sign_in_email import EmailSender, sender_from_env
from aipm_rag.password_store import InvalidCredentials, has_password
from aipm_rag.passwords import MAX_LENGTH as PASSWORD_MAX_LENGTH
from aipm_rag.passwords import MIN_LENGTH as PASSWORD_MIN_LENGTH
from aipm_rag.passwords import WeakPassword
from aipm_rag.sign_in_store import InvalidLink, InviteExists, InviteNotFound
from aipm_rag.database import create_session_factory
from aipm_rag.followup import Turn, answer_in_conversation, check_before_answering
from aipm_rag.serving import searchable_corpus

logger = logging.getLogger(__name__)

# The reranker only ever orders this many candidates, so a larger k cannot
# return more.
MAX_K = FROZEN_BASELINE.candidate_k

MAX_CONCURRENT_SETTING = "AIPM_API_MAX_CONCURRENT"
CORS_ORIGINS_SETTING = "AIPM_API_CORS_ORIGINS"
DEFAULT_MAX_CONCURRENT = 2
MAX_QUEUE_SETTING = "AIPM_API_MAX_QUEUE"
RATE_LIMIT_SETTING = "AIPM_API_RATE_LIMIT"
RATE_PERIOD_SETTING = "AIPM_API_RATE_PERIOD_S"
DAILY_LIMIT_SETTING = "AIPM_API_DAILY_LIMIT"
# Questions that may wait for a slot. 0: refuse at once, as before the queue.
DEFAULT_MAX_QUEUE = 8
# Questions one user may ask per period. 0: no limit.
DEFAULT_RATE_LIMIT = 20
DEFAULT_RATE_PERIOD_S = 3600
SHARED_STATE_SETTING = "AIPM_API_SHARED_STATE"
# How long the count of searchable documents is trusted, for the answer cache.
CORPUS_MEMO_S = 15.0
# Questions one user may ask in any 24 hours. Sign-in is open to anyone, so
# this is what one address can cost.
DEFAULT_DAILY_LIMIT = 100
# What a refused caller is told to wait, in seconds, before trying again.
BUSY_RETRY_AFTER_S = 10
# How often an event stream looks for its next event, in seconds.
STREAM_POLL_S = 0.05

REQUEST_ID_HEADER = "X-Request-ID"
# The one route that needs no token.
PUBLIC_PATH = "/health"


# --- What goes over the wire --------------------------------------------------
#
# The response models repeat the fields of `AssistantAnswer` and `Source` so
# that they appear in the OpenAPI schema. A test fails if the two drift apart.


class AskRequest(BaseModel):
    # Unknown fields are refused, so nothing can look like an option that
    # selects a database or lifts the approval filter. Strict: "5" is not 5.
    model_config = ConfigDict(extra="forbid", strict=True)

    question: str
    k: int = Field(default=DEFAULT_K, ge=1, le=MAX_K)
    # One of the caller's conversations. The question is answered as its
    # next turn and stored in it.
    conversation_id: str | None = None
    # A guided workflow's name starts it in the conversation; "none" leaves
    # the one in progress.
    workflow: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _a_workflow_lives_in_a_conversation(self):
        if self.workflow not in (None, LEAVE) and self.conversation_id is None:
            raise ValueError("workflow: starting one needs a conversation_id")

        return self


class SourceResponse(BaseModel):
    chunk_id: int
    document_id: str
    document_title: str
    # Page number (PDF), sheet position (XLSX) or null (DOCX).
    page: int | None
    chunk_index: int
    version_number: int
    source_type: str
    collection: str | None
    attribution: str | None
    usage_conditions: str | None


class AskResponse(BaseModel):
    answer: str
    sources: list[SourceResponse]
    insufficient_context: bool
    evidence_level: str
    limitation: str | None
    retrieved_chunk_ids: list[int]
    rejected_citations: list[str]
    # "documents", "general_knowledge" or "none".
    basis: str
    # Where the answer was stored, if it was.
    conversation_id: str | None
    message_id: str | None
    # What was searched for: the question, or the self-contained question a
    # follow-up was turned into.
    retrieval_query: str


class MeResponse(BaseModel):
    id: str
    email: str
    name: str | None
    role: str
    has_password: bool


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


# --- Errors -------------------------------------------------------------------
#
# Every failure has a stable code and a fixed message. The exception's own
# text is not sent: a model client's message can name a host, and a database
# driver's can name a host and a user. An invalid question is the exception;
# its message is written by our own code and says what to correct.


# The stage sent on `POST /ask/events` while a connector is read.
USING_CONNECTOR = "using_connector"

_FAILURES: tuple[tuple[type[Exception], int, str, str], ...] = (
    # Most specific first: the first match wins.
    (Busy, 503, "busy", "The assistant is answering other questions. Try again shortly."),
    # One message each, whatever the reason: why a session or a link is not
    # accepted is not the caller's to know.
    (Unauthenticated, 401, "unauthenticated", "Sign in to use the assistant."),
    (InvalidLink, 401, "invalid_link", "This sign-in link cannot be used. Ask for a new one."),
    (InvalidCredentials, 401, "invalid_credentials", "The email address or password is not right."),
    (WeakPassword, 422, "weak_password",
     f"password: use {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters"),
    (Forbidden, 403, "forbidden", "This account may not do this."),
    (InviteExists, 409, "invite_exists", "This address is already invited."),
    (InviteNotFound, 404, "invite_not_found", "No such invite."),
    (InvalidEmail, 422, "invalid_request", "email: not an email address"),
    (TooManyAttempts, 429, "rate_limited", "Too many attempts for now. Try again later."),
    (StorageUnavailable, 503, "storage_unavailable",
     "Stored data cannot be reached right now. Nothing was stored."),
    # The same for a conversation that is someone else's and one that does
    # not exist.
    (ConversationNotFound, 404, "conversation_not_found", "No such conversation."),
    (MessageNotFound, 404, "message_not_found", "No such answer."),
    (SavedScheduleNotFound, 404, "saved_schedule_not_found", "No such saved schedule."),
    (SavedScheduleLimit, 409, "saved_schedule_limit",
     f"You already have {MAX_SAVED_SCHEDULES} saved schedules. Delete one to save another."),
    (ConnectorNotFound, 404, "connector_not_found", "No connector by this name is switched on."),
    (OAuthStateInvalid, 422, "oauth_state_invalid",
     "This connection attempt is no longer valid. Start connecting again."),
    (ConnectorUsesOAuth, 409, "connector_uses_oauth",
     "This service is connected by signing in to it, not with typed credentials."),
    (ConnectorUsesCredentials, 409, "connector_uses_credentials",
     "This service is connected with typed credentials."),
    (NotConnected, 409, "connector_not_connected", "This service is not connected."),
    (RejectedCredentials, 422, "connector_rejected_credentials",
     "The service refused these credentials. Nothing was stored."),
    (ConnectorUnavailable, 503, "connector_unavailable",
     "The service could not be reached right now. Nothing was stored."),
    (WorkflowNotFound, 404, "workflow_not_found", "No such workflow."),
    (ActionNotFound, 404, "action_not_found", "No such action."),
    (ActionNotPending, 409, "action_not_pending",
     "This action has already been confirmed, cancelled or has expired."),
    (QuestionInProgress, 409, "question_in_progress",
     "A question is already waiting or being answered. Wait for it to finish."),
    (RateLimited, 429, "rate_limited", "Too many questions for now. Try again later."),
    (InvalidCursor, 422, "invalid_request", "cursor: not a cursor this server issued"),
    (ModelUnavailableError, 503, "model_unavailable",
     "The language model cannot be reached. This says nothing about the documents."),
    (InvalidCitationError, 502, "invalid_citation",
     "The model cited a passage that was not retrieved, so no answer is returned."),
    (InvalidGenerationOutputError, 502, "invalid_model_output",
     "The model did not produce a valid, citable answer."),
    (GenerationError, 502, "generation_failed", "An answer could not be generated."),
    (RetrievalError, 503, "retrieval_unavailable",
     "The documents could not be searched. This says nothing about their content."),
    (AssistantConfigurationError, 500, "configuration_error",
     "The assistant is not configured correctly."),
)


def describe_failure(error: Exception) -> tuple[int, str, str]:
    """HTTP status, error code and public message for `error`."""

    for kind, status, code, message in _FAILURES:
        if isinstance(error, kind):
            return status, code, message

    if isinstance(error, InvalidSchedule):
        # Written by `schedule` from task ids it has checked.
        return 422, "invalid_schedule", str(error)

    if isinstance(error, ValueError):
        return 422, "invalid_question", str(error)

    return 500, "internal_error", "The request could not be completed."


def _cause_names(error: BaseException) -> str:
    """The types in an exception's chain, without their messages."""

    names = []

    while error is not None and len(names) < 5:
        names.append(type(error).__name__)
        error = error.__cause__

    return " <- ".join(names)


def _error_response(
    request: Request, status: int, code: str, message: str, retry_after_s: int | None = None
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or uuid4().hex
    headers = {REQUEST_ID_HEADER: request_id}

    if code == "busy":
        headers["Retry-After"] = str(BUSY_RETRY_AFTER_S)

    if code == "rate_limited" and retry_after_s is not None:
        # After this many seconds one more question is accepted.
        headers["Retry-After"] = str(retry_after_s)

    if code == "unauthenticated":
        headers["WWW-Authenticate"] = "Bearer"

    if code in ("invalid_link", "invalid_credentials"):
        # A refused link must not be remembered by anything in between.
        headers["Cache-Control"] = "no-store"

    return JSONResponse(
        {"error": {"code": code, "message": message, "request_id": request_id}},
        status_code=status,
        headers=headers,
    )


def earlier_turns(conversation: StoredConversation) -> list[Turn]:
    """The turns of a stored conversation, as the rewrite of a follow-up is
    shown them: what each turn searched for, and its answer unless the
    assistant declined."""

    return [
        Turn(
            question=message.answer.get("retrieval_query") or message.content,
            answer=None if message.answer.get("insufficient_context") else message.content,
        )
        for message in conversation.messages or ()
        if message.role == "assistant" and isinstance(message.answer, dict)
    ]


# --- Settings -----------------------------------------------------------------


def _whole_number(setting: str, default: int, least: int) -> int:
    raw = os.environ.get(setting, "").strip()

    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        value = least - 1

    if value < least:
        raise AssistantConfigurationError(f"{setting} must be a whole number of at least {least}.")

    return value


def max_concurrent_questions() -> int:
    return _whole_number(MAX_CONCURRENT_SETTING, DEFAULT_MAX_CONCURRENT, 1)


def shared_state() -> bool:
    """Whether the queue and the limits are kept in the application
    database, for several workers, and not in this process's memory."""

    value = os.environ.get(SHARED_STATE_SETTING, "").strip().lower() or "memory"

    if value not in ("memory", "database"):
        raise AssistantConfigurationError(f"{SHARED_STATE_SETTING} must be 'memory' or 'database'.")

    return value == "database"


def question_queue(storage=None) -> QuestionQueue | SharedQuestionQueue:
    """The queue and the limits, from the environment. Raises
    AssistantConfigurationError for a value that is not a usable number.

    `storage` is a callable giving the application database's sessions; it
    is used when the state is shared between workers.
    """

    limits = dict(
        max_concurrent=max_concurrent_questions(),
        max_queue=_whole_number(MAX_QUEUE_SETTING, DEFAULT_MAX_QUEUE, 0),
        rate_limit=_whole_number(RATE_LIMIT_SETTING, DEFAULT_RATE_LIMIT, 0),
        rate_period_s=_whole_number(RATE_PERIOD_SETTING, DEFAULT_RATE_PERIOD_S, 1),
        daily_limit=_whole_number(DAILY_LIMIT_SETTING, DEFAULT_DAILY_LIMIT, 0),
    )

    if shared_state() and storage is not None:
        return SharedQuestionQueue(storage, **limits)

    return QuestionQueue(**limits)


def cors_origins() -> list[str]:
    """Origins a browser may call from. None by default."""

    raw = os.environ.get(CORS_ORIGINS_SETTING, "")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def _generation_settings(config: GenerationConfig | None) -> GenerationConfig:
    """Read once at startup, so a value that cannot be parsed stops the
    server from starting. `answer` checks the rest on every question."""

    if config is not None:
        return config

    try:
        return GenerationConfig.from_env()
    except (TypeError, ValueError) as error:
        names = sorted(name for name in os.environ if name.startswith("AIPM_GEN_"))
        raise AssistantConfigurationError(
            f"A generation setting in the environment is invalid ({error}). "
            f"Set: {', '.join(names)}."
        ) from error


# --- The model server ---------------------------------------------------------


def ollama_model_problem(config: GenerationConfig) -> str | None:
    """Why the configured Ollama model cannot answer right now, or None.

    Asks Ollama to load the model, with the context window questions use,
    and waits until it is in memory. Being installed is not enough: a model
    that needs more memory than the machine has free is installed and still
    cannot answer. Nothing is generated or downloaded.

    A model that is already loaded answers in milliseconds. One that is not
    takes as long as loading it does, which is what the first question would
    otherwise wait for; the limit is the time one model call is allowed. The
    model then stays loaded for as long as Ollama keeps an idle model.

    The reason returned never includes the host.
    """

    try:
        import httpx
        import ollama
    except ImportError:
        return "the 'ollama' package is not installed"

    try:
        # No prompt: Ollama loads the model and returns. The context window
        # is part of what is loaded, so it must be the one questions use, or
        # the first question would load the model again at another size.
        ollama.Client(host=config.host, timeout=config.request_timeout_s).generate(
            model=config.model,
            prompt="",
            options={"num_ctx": config.num_ctx},
        )
    except ollama.ResponseError as error:
        if getattr(error, "status_code", None) == 404:
            return "the model is not installed"
        # Ollama's own message says why, for example how much memory the
        # model needs. It describes the model, not the connection.
        logger.warning("ready: the model could not be loaded (%s)", error)
        return "the model server could not load the model"
    except httpx.TimeoutException:
        return "the model did not load in time"
    except (ConnectionError, httpx.HTTPError):
        return "the model server cannot be reached"

    return None


# --- The application ----------------------------------------------------------


class _OneSearchAtATime:
    """The pipeline, with searches taking turns.

    Questions are answered on several threads. The embedding model and the
    reranker tokenize with objects that must not be used by two threads at
    once, and a search takes about a second, so searches queue here while
    the slow part, the model call, runs in parallel.
    """

    def __init__(self, pipeline):
        self._pipeline = pipeline
        self._lock = threading.Lock()
        # How long the current thread's question has spent searching, its
        # wait for a turn included. Set to zero by `searched_ms`.
        self._spent = threading.local()

    @property
    def approved_only(self):
        return self._pipeline.approved_only

    def retrieve(self, question: str, k: int):
        started = time.monotonic()

        try:
            with self._lock:
                return self._pipeline.retrieve(question, k)
        finally:
            self._spent.ms = getattr(self._spent, "ms", 0.0) + (time.monotonic() - started) * 1000

    def searched_ms(self) -> float:
        """What this thread has spent searching since the last call."""

        spent, self._spent.ms = getattr(self._spent, "ms", 0.0), 0.0

        return spent


def _require_approved_only(pipeline) -> None:
    # `answer` refuses such a pipeline on every question. Refusing here as
    # well means the server does not start at all.
    if getattr(pipeline, "approved_only", False) is not True:
        raise AssistantConfigurationError(
            "This pipeline is not restricted to approved documents. "
            "Build it with build_pm_assistant()."
        )


def create_app(
    *,
    pipeline=None,
    client=None,
    config: GenerationConfig | None = None,
    model_probe: Callable[[GenerationConfig], str | None] | None = None,
    storage=None,
    auth: Authenticator | None = None,
    email: EmailSender | None = None,
    connectors: ConnectorSetup | None = None,
    workflows: bool | None = None,
    digest_account: str | None = None,
    public_schedules: bool | None = None,
) -> FastAPI:
    """The API as an ASGI application.

    With no arguments this is the real thing: at startup it builds retrieval
    with `build_pm_assistant()` (the knowledge database, read-only, approved
    documents only) and refuses to start if that fails. The model is reached
    through Ollama, first when a question is asked.

    The arguments exist for `scripts.serve`, which builds the pipeline itself
    to report a configuration error cleanly, and for tests:

    pipeline:    an already-built serving pipeline.
    client:      the model client; tests pass a scripted one.
    config:      generation settings; by default read from `AIPM_GEN_*`.
    model_probe: `(config) -> reason or None`, used by `/ready`. By default
                 Ollama is asked, unless `client` is given, in which case the
                 model is reported as not checked.
    storage:     a session factory for the application database, from
                 `aipm_rag.app_database`. `/ready` then reports it as
                 `checks.storage`. It is never the knowledge database:
                 retrieval keeps its own read-only sessions.
    auth:        who may call. By default sign-in is enforced as the
                 `AIPM_AUTH_*` settings say, and the server does not start
                 if they are incomplete.
    email:       what sends a sign-in link. By default as the `AIPM_EMAIL_*`
                 and `AIPM_SMTP_*` settings say, and the server does not
                 start if they are incomplete. Not used with sign-in
                 disabled.
    connectors:  the connectors switched on and the key that seals their
                 credentials. By default from `AIPM_CONNECTORS` and
                 `AIPM_CONNECTOR_KEY`; none unless set, and the server does
                 not start if they are invalid.
    digest_account: the address of the one account that may hand in digest
                 drafts (`aipm_rag.api_digests`). By default from
                 `AIPM_DIGEST_ACCOUNT`; "" or unset means the digest routes
                 do not exist.
    """

    settings = _generation_settings(config)

    if client is None:
        # Which model answers, and which one stands in when it cannot, are
        # settings. For Ollama alone nothing changes here: the answer path
        # builds that client itself.
        try:
            resolved = resolve_model(settings, first_token_client, ollama_model_problem)
        except ModelProviderConfigurationError as error:
            raise AssistantConfigurationError(str(error)) from error

        settings = resolved.config

        if resolved.client is not None:
            client = resolved.client

            if model_probe is None:
                model_probe = resolved.probe

        if resolved.external:
            logger.warning(
                "Answers can come from a model provider that is not on this machine: each "
                "question and the passages retrieved for it are sent to it (%s is set).",
                ALLOW_EXTERNAL_SETTING,
            )

    try:
        if general_answers.enabled():
            logger.warning(
                "General answers are on (%s): a question the documents do not cover is "
                "answered from the model's own knowledge, labelled and without sources.",
                general_answers.SETTING,
            )
    except general_answers.GeneralAnswersConfigurationError as error:
        raise AssistantConfigurationError(str(error)) from error

    if connectors is None:
        try:
            connectors = connectors_from_env()
        except ConnectorConfigurationError as error:
            raise AssistantConfigurationError(str(error)) from error

    if workflows is None:
        try:
            workflows = workflows_enabled()
        except WorkflowConfigurationError as error:
            raise AssistantConfigurationError(str(error)) from error

    # The one account that may hand in digest drafts; none means the digest
    # routes do not exist. Tests pass "" for off, or an address.
    if digest_account is None:
        try:
            digest_account = digest_account_from_env()
        except DigestConfigurationError as error:
            raise AssistantConfigurationError(str(error)) from error

    # The scheduler without sign-in, for other developers. Off unless set.
    if public_schedules is None:
        try:
            public_schedules = public_schedules_enabled()
        except PublicSchedulesConfigurationError as error:
            raise AssistantConfigurationError(str(error)) from error

    if public_schedules:
        logger.warning(
            "The open scheduler is on: POST %s computes a schedule for anyone, without sign-in. "
            "It reads and stores nothing.",
            PUBLIC_SCHEDULES_PATH,
        )

    if connectors.on:
        logger.warning(
            "Connectors are on (%s): users may connect outside services; a write runs only "
            "when its user confirms it.",
            ", ".join(connectors.registry.names),
        )

    if auth is None:
        # Raises AuthConfigurationError: no settings, no server.
        auth = Authenticator(AuthSettings.from_env())

    if email is None and auth.enforced:
        # Raises EmailConfigurationError: sign-in that cannot send its link
        # lets nobody in.
        email = sender_from_env()

    questions = question_queue(lambda: app.state.storage)
    metrics = Metrics()

    def answered(context, steps: StepTimes, body, turns, conversation_id, config, model, on_read=None,
                 documents_model=None, flow=None, on_stage=None):
        """-> (result, retrieval_query, waiting). For a user connected to a
        connector, the model may first read from it, or propose a write;
        otherwise, and whenever it leaves the question to the documents,
        exactly the ordinary answer, from `documents_model` when one is given.

        `flow` is a workflow to start, or the one the conversation is in. A
        workflow's own answer is returned at once. If the user asked a
        question of their own instead of replying, it is answered as above
        and `waiting` is the workflow, still where it was."""

        searches = app.state.searches
        waiting = None

        if isinstance(flow, Workflow):
            return first_question(flow), body.question, None

        if isinstance(flow, WorkflowState):
            if on_stage is not None:
                on_stage(WRITING)

            began = time.monotonic()

            try:
                own = reply_to(flow, body.question.strip(), model or default_client(config), config)
            except GenerationUnavailable as error:
                raise ModelUnavailableError(str(error)) from error
            except WorkflowResultFailed as error:
                raise InvalidGenerationOutputError(str(error)) from error
            finally:
                steps.answering_ms += (time.monotonic() - began) * 1000

            if own is not None:
                return own, body.question, None

            waiting = flow.public()

            if on_stage is not None:
                on_stage(SEARCHING)

        if context is not None:
            began = time.monotonic()

            try:
                outcome = connector_turn(
                    body.question, turns, connectors.registry, set(context.connected),
                    context.credentials_for, model or default_client(config), config, on_read,
                )
            except GenerationUnavailable as error:
                raise ModelUnavailableError(str(error)) from error
            except ConnectorTurnFailed as error:
                raise InvalidGenerationOutputError(str(error)) from error
            finally:
                steps.answering_ms += (time.monotonic() - began) * 1000

            if outcome is not None:
                action = None

                if outcome.proposed is not None:
                    action = propose_action(
                        app.state.storage, context.user.id, outcome.proposed, conversation_id=conversation_id
                    )

                return ConnectorResult(outcome, action), body.question, waiting

        return (*answered_timed(
            steps, searches, body.question, turns, searches, body.k, config=config,
            client=documents_model or model,
        ), waiting)

    def connector_payload(context, result, payload):
        """Link a proposed action to the answer stored for it."""

        if isinstance(result, ConnectorResult) and result.action is not None and payload["message_id"]:
            attach_action(app.state.storage, context.user.id, result.action.id, UUID(payload["message_id"]))
            payload["proposed_action"]["message_id"] = payload["message_id"]

        return payload

    def answered_timed(steps: StepTimes, searches, *arguments, **keywords):
        """`answer_in_conversation`, with the time it and its search took."""

        spent = getattr(searches, "searched_ms", lambda: 0.0)
        spent()
        began = time.monotonic()

        try:
            return answer_in_conversation(*arguments, **keywords)
        finally:
            steps.answering_ms = (time.monotonic() - began) * 1000
            steps.search_ms = spent()

    try:
        cache_ttl_s = ttl_from_env()
    except CacheConfigurationError as error:
        raise AssistantConfigurationError(str(error)) from error

    def answer_cache(request: Request) -> AnswerCache:
        # Built per use: the storage may only exist once the server has started.
        return AnswerCache(request.app.state.storage, cache_ttl_s)

    # What can be searched, as part of a cache key: looked up at most every
    # few seconds, so that a cached answer costs one read, not two.
    corpus_seen: dict = {}

    def searchable_now(request: Request):
        if time.monotonic() - corpus_seen.get("at", float("-inf")) > CORPUS_MEMO_S:
            corpus_seen["corpus"] = list(searchable_corpus(request.app.state.pipeline.SessionLocal))
            corpus_seen["at"] = time.monotonic()

        return corpus_seen["corpus"]

    def kept_answer(body: AskRequest, turns: list, request: Request):
        """-> (key, answer). The key under which this question's answer is
        kept, and the answer if it is there. (None, None) for a follow-up,
        and whenever the cache cannot be used: the question is then answered
        the ordinary way."""

        cache = answer_cache(request)

        if turns or not cache.enabled:
            return None, None

        try:
            key = cache_key(body.question, body.k, settings, searchable_now(request))
        except SQLAlchemyError as error:
            logger.warning("cache: the corpus could not be read (%s)", type(error).__name__)
            return None, None

        return key, cache.get(key)

    def asker(request: Request):
        """Who a question is counted against: the verified account. None with
        sign-in disabled, where everyone is the same local developer and the
        per-user rules would only get in the way."""

        if not auth.enforced:
            return None

        identity = request.state.principal.identity

        return (identity.tenant_id, identity.object_id)


    if model_probe is None and client is None:
        model_probe = ollama_model_problem

    def install(app: FastAPI, built) -> None:
        _require_approved_only(built)
        app.state.pipeline = built
        app.state.searches = _OneSearchAtATime(built)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.pipeline is None:
            # Loads the retrieval models and checks the database and the
            # role. Any failure stops the server from starting.
            install(app, build_pm_assistant())

            if app.state.storage is None:
                app.state.storage = create_session_factory(open_app_engine())

        yield

    app = FastAPI(
        title="AIPM PM Assistant",
        description="Answers project-management questions from the approved "
        "knowledge corpus, with cited sources.",
        version="0.1.0",
        lifespan=lifespan,
        # The interactive documentation describes the whole API to anyone
        # who asks, so it is served only while sign-in is switched off.
        docs_url=None if auth.enforced else "/docs",
        redoc_url=None,
        openapi_url=None if auth.enforced else "/openapi.json",
    )
    app.state.pipeline = None
    app.state.storage = storage
    app.state.keepalive_s = KEEPALIVE_S
    app.state.questions = questions
    app.state.workflows = workflows
    app.state.asker = asker

    if pipeline is not None:
        install(app, pipeline)

    # Middleware added later runs earlier. Sign-in is added first, so it is
    # the innermost: the request ID exists when it refuses, CORS has already
    # answered a preflight (which carries no token), and a refusal still
    # gets the CORS headers a browser needs in order to read it.
    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        path = request.url.path

        if (
            path == PUBLIC_PATH
            or (auth.enforced and path in PUBLIC_PATHS)
            or (public_schedules and path == PUBLIC_SCHEDULES_PATH)
        ):
            return await call_next(request)

        try:
            # On a worker thread: looking a session up reads the database.
            request.state.principal = await run_in_threadpool(
                auth.principal, request.headers.get("Authorization"), request.app.state.storage
            )
        except (Unauthenticated, StorageUnavailable) as error:
            status, code, message = describe_failure(error)
            # Neither the token nor the address is logged, and of a database
            # failure only its type.
            logger.log(
                logging.WARNING if status >= 500 else logging.INFO,
                "auth request_id=%s status=%s code=%s path=%s cause=%s",
                request.state.request_id, status, code, path, _cause_names(error),
            )
            return _error_response(request, status, code, message)

        return await call_next(request)

    origins = cors_origins()

    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Content-Type", "Authorization"],
            expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
        )

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        # Always our own: a caller's value would end up in the log.
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request.state.request_id
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'] if part != 'body') or 'body'}: "
            f"{item['msg']}"
            for item in error.errors()
        )
        return _error_response(request, 422, "invalid_request", problems)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(error.status_code, "http_error")
        return _error_response(request, error.status_code, code, str(error.detail))

    @app.exception_handler(StorageUnavailable)
    @app.exception_handler(ConversationNotFound)
    @app.exception_handler(MessageNotFound)
    @app.exception_handler(QuestionInProgress)
    @app.exception_handler(Forbidden)
    @app.exception_handler(InvalidCursor)
    @app.exception_handler(RetrievalError)
    @app.exception_handler(InvalidLink)
    @app.exception_handler(InvalidCredentials)
    @app.exception_handler(WeakPassword)
    @app.exception_handler(InviteExists)
    @app.exception_handler(InviteNotFound)
    @app.exception_handler(InvalidEmail)
    @app.exception_handler(TooManyAttempts)
    @app.exception_handler(ConnectorNotFound)
    @app.exception_handler(OAuthStateInvalid)
    @app.exception_handler(ConnectorUsesOAuth)
    @app.exception_handler(ConnectorUsesCredentials)
    @app.exception_handler(NotConnected)
    @app.exception_handler(RejectedCredentials)
    @app.exception_handler(ConnectorUnavailable)
    @app.exception_handler(ActionNotFound)
    @app.exception_handler(ActionNotPending)
    @app.exception_handler(InvalidSchedule)
    @app.exception_handler(SavedScheduleNotFound)
    @app.exception_handler(SavedScheduleLimit)
    async def stored_data_failure(request: Request, error: Exception):
        status, code, message = describe_failure(error)
        # Types only: a driver's message can name the host and the user.
        logger.log(
            logging.WARNING if status >= 500 else logging.INFO,
            "%s %s request_id=%s status=%s code=%s cause=%s",
            request.method, request.scope["route"].path if "route" in request.scope else "-",
            request.state.request_id, status, code, _cause_names(error),
        )
        return _error_response(
            request, status, code, message, getattr(error, "retry_after_s", None)
        )

    @app.exception_handler(Exception)
    async def unexpected(request: Request, error: Exception):
        logger.exception("Unhandled error, request_id=%s", getattr(request.state, "request_id", "-"))
        return _error_response(request, *describe_failure(error))

    failures = {
        503: {"model": ErrorResponse, "description": "Busy, or the database or the model is unavailable"},
        502: {"model": ErrorResponse, "description": "The model's output could not be used"},
        422: {"model": ErrorResponse, "description": "Invalid question or k"},
        500: {"model": ErrorResponse, "description": "Configuration or internal error"},
    }

    def prepare(body: AskRequest, request: Request):
        """Whose conversation the question continues, what was said in it
        and the workflow it starts or is in. Before a slot is taken: someone else's is refused without the
        model being touched."""

        start = None

        if body.workflow not in (None, LEAVE):
            # Refused before anything else: off, or no such workflow.
            if not workflows:
                raise WorkflowNotFound()

            start = find_workflow(body.workflow)

        if body.conversation_id is None:
            return None, None, [], None

        conversation_id = as_uuid(body.conversation_id)

        if conversation_id is None:
            raise ConversationNotFound()

        storage = request.app.state.storage
        user = remember_user(storage, request.state.principal.identity)
        conversation = get_conversation(storage, user.id, conversation_id)
        # A workflow to start, the one the conversation is in, or None:
        # also None when the request leaves it, or workflows are off.
        flow = start

        if flow is None and workflows and body.workflow != LEAVE:
            flow = state_of(conversation.messages)

        return conversation_id, user, earlier_turns(conversation), flow

    def complete(body: AskRequest, storage, conversation_id, user, result, retrieval_query, kept_as=None,
                 waiting=None) -> dict:
        """The response body, stored first when the question continues a
        conversation. If it cannot be stored it is not returned, so the page
        and the conversation never differ."""

        def response(message_id=None) -> dict:
            return {
                **result.to_dict(),
                "conversation_id": str(conversation_id) if conversation_id else None,
                "message_id": str(message_id) if message_id else None,
                "retrieval_query": retrieval_query,
                # An ordinary answer given while a workflow waits says so.
                **({"workflow": waiting} if waiting is not None else {}),
            }

        if conversation_id is None:
            return response()

        message_id = append_turn(
            storage, user.id, conversation_id, body.question.strip(),
            result.answer, retrieval_query, response, cache_key=kept_as,
        )

        return response(message_id)

    def log_failure(route: str, request_id: str, body: AskRequest, started: float, error: Exception):
        status, code, message = describe_failure(error)
        log = logger.exception if code == "internal_error" else logger.warning
        # Types only for an expected failure: a driver's message can name
        # the host and the user.
        causes = _cause_names(error)
        log(
            "%s request_id=%s status=%s code=%s k=%s duration_ms=%.0f cause=%s",
            route, request_id, status, code, body.k,
            (time.monotonic() - started) * 1000, causes,
        )
        metrics.count(f"errors.{code}")

        if code == "model_unavailable":
            # The innermost type says what the provider did: throttled, refused, unreachable.
            metrics.count(f"model_failures.{causes.rsplit(' <- ', 1)[-1]}")

        return status, code, message

    def log_answer(route: str, request_id: str, body: AskRequest, started: float, result, turns,
                   in_conversation, cache: str = "off", steps: StepTimes | None = None):
        steps = steps or StepTimes()
        total_ms = (time.monotonic() - started) * 1000
        # The question and the answer are not logged.
        logger.info(
            "%s request_id=%s status=200 evidence=%s k=%s retrieved=%s sources=%s "
            "turn=%s rewritten=%s duration_ms=%.0f cache=%s queue_ms=%.0f search_ms=%.0f generate_ms=%.0f",
            route, request_id, result.evidence_level, body.k,
            len(result.retrieved_chunk_ids), len(result.sources),
            len(turns) + 1 if in_conversation else "-", bool(turns),
            total_ms, cache, steps.queue_ms, steps.search_ms, steps.generate_ms,
        )
        metrics.count("answers")
        metrics.count(f"cache.{cache}")

        if result.insufficient_context:
            metrics.count("declined")
        if turns:
            metrics.count("follow_ups")

        if cache != "hit":
            metrics.observe("total", total_ms)
            metrics.observe("queue", steps.queue_ms)
            metrics.observe("search", steps.search_ms)
            metrics.observe("generate", steps.generate_ms)
        else:
            metrics.observe("from_cache", total_ms)

    # A plain function, so FastAPI runs it on a worker thread: retrieval and
    # the model call block, and must not block the event loop.
    @app.post("/ask", response_model=AskResponse, responses=failures)
    def ask(body: AskRequest, request: Request):
        """Answer a question from the approved documents.

        Having too little evidence is not an error: the status is 200,
        `insufficient_context` is true and `sources` is empty.
        """

        request_id = request.state.request_id
        started = time.monotonic()
        turns: list[Turn] = []
        conversation_id = None
        steps = StepTimes()

        try:
            conversation_id, user, turns, flow = prepare(body, request)
            # A question that would be refused anyway is refused before it
            # takes a place or counts towards the asker's limit.
            check_before_answering(body.question, request.app.state.searches, settings)
            # None unless the asker is connected to a connector that is on.
            context = connector_context(connectors, request, user)
            # An identical first question answered before is answered from
            # what was kept: no place in the queue, no search, no model. Not
            # for a connected user: their answer can depend on their own data.
            # Nor for a workflow's turn: it is not an answer to keep.
            kept_as, result = (
                kept_answer(body, turns, request) if context is None and flow is None else (None, None)
            )
            from_cache = result is not None
            waiting_flow = None

            if from_cache:
                retrieval_query = body.question
            else:
                # Refused here, or given a place. Then wait for the turn: the
                # position is not visible on this route.
                ticket = questions.join(asker(request), conversation_id)

                try:
                    waiting = time.monotonic()
                    ticket.wait()
                    steps.queue_ms = (time.monotonic() - waiting) * 1000
                    # With no earlier turns this is `answer(question, ...)` and
                    # nothing more. With some, the question is first rewritten
                    # to stand on its own; the answer never sees the history.
                    result, retrieval_query, waiting_flow = answered(
                        context, steps, body, turns, conversation_id, settings, client, flow=flow
                    )
                finally:
                    ticket.release()

                if kept_as is not None:
                    answer_cache(request).put(kept_as, result)

            payload = connector_payload(context, result, complete(
                body, request.app.state.storage, conversation_id, user, result, retrieval_query,
                kept_as=kept_as, waiting=waiting_flow,
            ))
        except Exception as error:
            status, code, message = log_failure("ask", request_id, body, started, error)
            return _error_response(
                request, status, code, message, getattr(error, "retry_after_s", None)
            )

        log_answer(
            "ask", request_id, body, started, result, turns, conversation_id is not None,
            cache="off" if kept_as is None else "hit" if from_cache else "miss", steps=steps,
        )

        if isinstance(result, (ConnectorResult, WorkflowAnswer)) or "workflow" in payload:
            # Their extra fields are not in AskResponse, which lists the
            # shape of an answer when no connector or workflow is used.
            return JSONResponse(payload)

        return payload

    @app.post(
        "/ask/events",
        responses={
            200: {
                "content": {"text/event-stream": {}},
                "description": "Server-sent events: `queued`, `stage`, then `answer` or `error`",
            },
            **failures,
        },
    )
    def ask_events(body: AskRequest, request: Request):
        """The same question as `POST /ask`, answered as a stream of events
        that say which stage the answer has reached.

        No answer text is sent before the final `answer` event: the citation
        check and the rule for declining run after the model has finished.
        """

        request_id = request.state.request_id
        started = time.monotonic()
        searches = request.app.state.searches
        storage = request.app.state.storage

        # Everything that refuses a question is checked before the stream
        # starts, and answered with an ordinary JSON error.
        try:
            conversation_id, user, turns, flow = prepare(body, request)
            checked = check_before_answering(body.question, searches, settings)
            context = connector_context(connectors, request, user)

            kept_as, kept = (
                kept_answer(body, turns, request) if context is None and flow is None else (None, None)
            )

            if kept is not None:
                # Answered before: the stream is the search stage and the
                # answer. Nothing is searched and no model is asked.
                payload = complete(
                    body, storage, conversation_id, user, kept, body.question, kept_as=kept_as
                )
                log_answer(
                    "ask_events", request_id, body, started, kept, turns,
                    conversation_id is not None, cache="hit",
                )

                return StreamingResponse(
                    iter([sse("stage", {"stage": SEARCHING, "attempt": 1}), sse("answer", payload)]),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
                )

            if client is not None:
                model = client
            elif importlib.util.find_spec("ollama") is None:
                raise AssistantConfigurationError("The 'ollama' package is not installed.")
            else:
                model = first_token_client(checked)

            ticket = questions.join(asker(request), conversation_id)
        except Exception as error:
            status, code, message = log_failure("ask_events", request_id, body, started, error)
            return _error_response(
                request, status, code, message, getattr(error, "retry_after_s", None)
            )

        events: queue.Queue = queue.Queue()
        # Set when the client has gone. It matters only while the question
        # is still waiting: it is then dropped.
        gone = threading.Event()

        steps = StepTimes()

        def work() -> None:
            """Answers the question whether or not anyone is still listening:
            once started it runs to the end and, in a conversation, is stored."""

            try:
                try:
                    waiting = time.monotonic()

                    if not ticket.wait(
                        on_position=lambda position: events.put(sse("queued", {"position": position})),
                        gone=gone,
                    ):
                        logger.info(
                            "ask_events request_id=%s left the queue duration_ms=%.0f",
                            request_id, (time.monotonic() - started) * 1000,
                        )
                        metrics.count("left_the_queue")
                        return

                    steps.queue_ms = (time.monotonic() - waiting) * 1000
                    def report(stage, attempt=1):
                        events.put(sse("stage", {"stage": stage, "attempt": attempt}))

                    if flow is None:
                        # A workflow's turn searches nothing; it reports its own stage.
                        report(SEARCHING)

                    # The connector step uses the plain model: its calls are not
                    # stages of writing an answer from the documents.
                    result, retrieval_query, waiting_flow = answered(
                        context, steps, body, turns, conversation_id, checked, model,
                        on_read=lambda: report(USING_CONNECTOR),
                        documents_model=ProgressClient(model, report),
                        flow=flow, on_stage=report,
                    )
                finally:
                    ticket.release()

                if kept_as is not None:
                    AnswerCache(storage, cache_ttl_s).put(kept_as, result)

                payload = connector_payload(context, result, complete(
                    body, storage, conversation_id, user, result, retrieval_query, kept_as=kept_as,
                    waiting=waiting_flow,
                ))
            except Exception as error:
                status, code, message = log_failure("ask_events", request_id, body, started, error)
                events.put(
                    sse(
                        "error",
                        {
                            "status": status,
                            "error": {"code": code, "message": message, "request_id": request_id},
                        },
                    )
                )
            else:
                log_answer(
                    "ask_events", request_id, body, started, result, turns, conversation_id is not None,
                    cache="off" if kept_as is None else "miss", steps=steps,
                )
                # The only event that carries answer text, and the last.
                events.put(sse("answer", payload))
            finally:
                events.put(None)

        threading.Thread(target=work, name=f"ask-events-{request_id}", daemon=True).start()

        async def stream():
            # On the event loop, not a worker thread: a waiting stream costs
            # no thread, and a client that leaves is noticed at once, either
            # because the server cancels this generator or by asking.
            quiet = 0.0

            try:
                while True:
                    try:
                        event = events.get_nowait()
                    except queue.Empty:
                        if await request.is_disconnected():
                            return

                        await asyncio.sleep(STREAM_POLL_S)
                        quiet += STREAM_POLL_S

                        if quiet >= app.state.keepalive_s:
                            quiet = 0.0
                            yield KEEPALIVE

                        continue

                    if event is None:
                        return

                    quiet = 0.0
                    yield event
            finally:
                # Reached when the stream ends and when the client leaves.
                gone.set()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            # Not to be cached, and not to be held back by a proxy.
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    app.state.answer_cache = answer_cache
    app.state.metrics = metrics
    register_metrics(app, metrics, questions, answer_cache)
    register_conversations(app)

    @app.get("/workflows")
    def list_workflows():
        """The guided workflows a conversation can start. Empty when they
        are switched off."""

        return {"workflows": workflow_catalogue() if workflows else []}

    @app.post("/schedules")
    async def compute_schedule(request: Request):
        """A schedule with its critical path, computed from a task list. No
        model is asked and nothing is stored."""

        try:
            payload = await request.json()
        except ValueError:
            raise InvalidSchedule("The request must be JSON with start_date and tasks.") from None

        start, tasks, holidays = parse_schedule_request(payload)

        return {"schedule": build_schedule(tasks, start, holidays)}

    @app.post("/schedules/draft")
    async def draft_schedule(request: Request):
        """A draft task list for a described project, proposed by the model
        and checked and scheduled here. It counts as a question."""

        if not workflows:
            raise StarletteHTTPException(status_code=404, detail="Not Found")

        request_id = request.state.request_id
        started = time.monotonic()

        try:
            payload = await request.json()
        except ValueError:
            payload = None

        def work() -> dict:
            description, start = parse_draft_request(payload)
            # Refused here, or given a place; then it waits for its turn.
            ticket = questions.join(asker(request), None)

            try:
                ticket.wait()

                try:
                    return draft_plan(
                        description, start, client if client is not None else default_client(settings), settings
                    )
                except GenerationUnavailable as error:
                    raise ModelUnavailableError(str(error)) from error
                except DraftFailed as error:
                    raise InvalidGenerationOutputError(str(error)) from error
            finally:
                ticket.release()

        try:
            body = await run_in_threadpool(work)
        except Exception as error:
            status, code, message = describe_failure(error)
            log = logger.exception if code == "internal_error" else logger.warning
            # Types only, and never the description.
            log(
                "draft request_id=%s status=%s code=%s duration_ms=%.0f cause=%s",
                request_id, status, code, (time.monotonic() - started) * 1000, _cause_names(error),
            )
            metrics.count(f"errors.{code}")

            return _error_response(request, status, code, message, getattr(error, "retry_after_s", None))

        logger.info(
            "draft request_id=%s status=200 tasks=%s duration_ms=%.0f",
            request_id, len(body["draft"]["tasks"]), (time.monotonic() - started) * 1000,
        )
        metrics.count("drafts")

        return body

    register_saved_schedules(app)

    if digest_account:
        register_digests(app, digest_account)

    register_feedback(app)
    register_library(app)
    shared = shared_state()

    def sign_in_limiter(scope: str, limit: int, period_s: float):
        """A limiter of attempts (sign-in, connecting a service): shared
        between workers or not."""

        if shared:
            return SharedAttemptLimiter(lambda: app.state.storage, scope, limit, period_s)

        return AttemptLimiter(limit, period_s=period_s)

    register_sign_in(app, auth, email, sign_in_limiter)

    if public_schedules:
        register_public_schedules(
            app, sign_in_limiter("public_schedules", PUBLIC_SCHEDULES_PER_MINUTE, 60)
        )
    register_connectors(app, connectors, sign_in_limiter)

    @app.get("/me", response_model=MeResponse)
    def me(request: Request):
        """Who the session belongs to, as the API sees it."""

        principal: Principal = request.state.principal

        try:
            user = remember_user(request.app.state.storage, principal.identity)
            # With sign-in disabled there are no passwords to have.
            password = auth.enforced and has_password(request.app.state.storage, user.email)
        except StorageUnavailable as error:
            status, code, message = describe_failure(error)
            logger.warning(
                "me request_id=%s status=%s code=%s cause=%s",
                request.state.request_id, status, code, _cause_names(error),
            )
            return _error_response(request, status, code, message)

        return {
            "id": str(user.id), "email": user.email, "name": user.name, "role": principal.role,
            "has_password": password,
        }

    @app.get("/health")
    def health():
        """The process is up. Touches neither the database nor the model."""

        return {"status": "ok"}

    @app.get("/ready")
    def ready(request: Request):
        """Whether a question can be answered right now.

        200 when the database can be read, has something to search, the
        model is loaded in memory and the application database can be used;
        503 otherwise, with the failing check
        named. Loads the model if it is not loaded, so the first call can
        take as long as that does.
        """

        checks = {}
        corpus = None

        try:
            documents, chunks = searchable_corpus(request.app.state.pipeline.SessionLocal)
        except SQLAlchemyError as error:
            logger.warning("ready: database check failed (%s)", type(error).__name__)
            checks["database"] = {"ok": False, "reason": "the database cannot be read"}
        else:
            corpus = {"documents": documents, "chunks": chunks}
            checks["database"] = (
                {"ok": True}
                if chunks
                else {"ok": False, "reason": "no approved document is searchable"}
            )

        if model_probe is None:
            checks["model"] = {"ok": True, "checked": False}
        else:
            reason = model_probe(settings)
            checks["model"] = {"ok": True} if reason is None else {"ok": False, "reason": reason}

            if reason is not None:
                logger.warning("ready: model check failed (%s)", reason)

        if request.app.state.storage is not None:
            reason = storage_problem(request.app.state.storage)
            checks["storage"] = {"ok": True} if reason is None else {"ok": False, "reason": reason}

        is_ready = all(check["ok"] for check in checks.values())

        return JSONResponse(
            {
                "status": "ready" if is_ready else "not_ready",
                "checks": checks,
                "corpus": corpus,
                "model": settings.model,
            },
            status_code=200 if is_ready else 503,
        )

    return app
