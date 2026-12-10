"""The sign-in routes: ask for a link, exchange it, sign out, and, for an
admin, manage invites.

`POST /auth/links` takes an email address and must not reveal whether it is
invited. So it does nothing that depends on the answer before it responds:
the shape of the address and the two rate limits are decided from the text
alone, the response is always the same 202, and looking the address up,
storing a link and sending the email all happen afterwards, in the
background. A failure there is logged by type and reported to nobody.

The three `/auth` routes are the only ones besides `/health` that need no
session; the sign-in middleware lets their paths through.
"""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable

from fastapi import BackgroundTasks, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from aipm_rag.api_conversations import DEFAULT_PAGE, MAX_PAGE, timestamp
from aipm_rag.api_feedback import require_admin
from aipm_rag.api_queue import RateLimited
from aipm_rag.app_models import EMAIL_MAX_LENGTH
from aipm_rag.app_store import StorageUnavailable, as_uuid
from aipm_rag.auth import Authenticator, Unauthenticated, bearer_token
from aipm_rag.sign_in_email import EmailNotSent, EmailSender
from aipm_rag.sign_in_store import (
    InviteNotFound,
    StoredInvite,
    create_invite,
    create_link,
    has_signed_in,
    end_session,
    exchange_link,
    list_invites,
    normalise_email,
    revoke_invite,
)

logger = logging.getLogger(__name__)

LINKS_PATH = "/auth/links"
SESSIONS_PATH = "/auth/sessions"
CURRENT_SESSION_PATH = "/auth/sessions/current"
# Reached without a session. Paths, whatever the method.
PUBLIC_PATHS = frozenset({LINKS_PATH, SESSIONS_PATH, CURRENT_SESSION_PATH})

# In any period of this many seconds:
ATTEMPT_PERIOD_S = 15 * 60
# links asked for one address,
LINKS_PER_ADDRESS = 3
# links asked for by one client, whatever the addresses,
LINKS_PER_CLIENT = 10
# and links one client may try to exchange.
EXCHANGES_PER_CLIENT = 20

DAY_S = 24 * 60 * 60
# The one key of a limiter that counts everybody together.
EVERYONE = "everyone"

# Longer than any token this server issues.
TOKEN_MAX_LENGTH = 512


class InvalidEmail(Exception):
    """`email` is not shaped like an address."""


class TooManyAttempts(RateLimited):
    """Too many sign-in requests from this client or for this address."""


class AttemptLimiter:
    """At most `limit` attempts per key in any `period_s` seconds.

    In the memory of one process, like the question queue. A key is only
    ever text the caller chose or the address they connected from, and it
    is counted the same whatever it is: nothing here knows who is invited.
    """

    # Forget keys with nothing recent once there are this many.
    PRUNE_ABOVE = 10_000

    def __init__(self, limit: int, period_s: float = ATTEMPT_PERIOD_S,
                 clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.period_s = period_s
        self._clock = clock
        self._lock = threading.Lock()
        self._attempts: dict[Hashable, deque[float]] = {}

    def retry_after(self, key: Hashable) -> int | None:
        """Seconds until `key` may try again, or None if it may now.
        Counts nothing."""

        with self._lock:
            recent = self._recent(key)

            if len(recent) < self.limit:
                return None

            return max(1, int(recent[0] + self.period_s - self._clock()) + 1)

    def count(self, key: Hashable) -> None:
        with self._lock:
            self._recent(key).append(self._clock())

            if len(self._attempts) > self.PRUNE_ABOVE:
                for other in list(self._attempts):
                    if not self._recent(other):
                        del self._attempts[other]

    def _recent(self, key: Hashable) -> deque:
        recent = self._attempts.setdefault(key, deque())
        cutoff = self._clock() - self.period_s

        while recent and recent[0] <= cutoff:
            recent.popleft()

        return recent


def admit(*checks: tuple[AttemptLimiter, Hashable]) -> None:
    """Count one attempt against every limiter, or raise TooManyAttempts and
    count it against none."""

    waits = [limiter.retry_after(key) for limiter, key in checks]

    if any(wait is not None for wait in waits):
        raise TooManyAttempts(max(wait for wait in waits if wait is not None))

    for limiter, key in checks:
        limiter.count(key)


def client_of(request: Request) -> str:
    """The address the request came from. Behind a proxy this is the proxy,
    unless the server is told to trust its forwarding header; see
    docs/sign-in.md."""

    return request.client.host if request.client else "unknown"


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # Checked by `normalise_email`, for one fixed message.
    email: str = Field(max_length=EMAIL_MAX_LENGTH + 64)


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    token: str = Field(min_length=1, max_length=TOKEN_MAX_LENGTH)


class InviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    email: str = Field(max_length=EMAIL_MAX_LENGTH + 64)


def address_of(value: str) -> str:
    email = normalise_email(value)

    if email is None:
        raise InvalidEmail()

    return email


def invite_id_of(value: str):
    identifier = as_uuid(value)

    if identifier is None:
        raise InviteNotFound()

    return identifier


def register(app: FastAPI, auth: Authenticator, sender: EmailSender | None, limiter=None) -> None:
    """Add the sign-in routes. The `/auth` routes exist only while sign-in
    is enforced; the invite routes always do."""

    settings = auth.settings

    def invite_body(invite: StoredInvite) -> dict:
        return {
            "id": str(invite.id),
            "email": invite.email,
            "role": settings.role_of(invite.email),
            "created_at": timestamp(invite.created_at),
            "revoked_at": timestamp(invite.revoked_at) if invite.revoked_at else None,
            "last_sign_in_at": timestamp(invite.last_sign_in_at) if invite.last_sign_in_at else None,
        }

    # --- Invites, for an admin ---

    @app.post("/admin/invites", status_code=201)
    def invite(body: InviteRequest, request: Request):
        """Invite an address. No email is sent: the person asks for a link."""

        require_admin(request)

        return invite_body(create_invite(request.app.state.storage, address_of(body.email)))

    @app.get("/admin/invites")
    def invites(
        request: Request,
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
        cursor: str | None = Query(default=None, max_length=512),
    ):
        """Invites, newest first, revoked ones included."""

        require_admin(request)
        page, next_cursor = list_invites(request.app.state.storage, limit, cursor)

        return {"invites": [invite_body(one) for one in page], "next_cursor": next_cursor}

    @app.delete("/admin/invites/{invite_id}", status_code=204)
    def revoke(invite_id: str, request: Request):
        """Revoke an invite and end every session of its address."""

        require_admin(request)
        revoke_invite(request.app.state.storage, invite_id_of(invite_id))

        return Response(status_code=204)

    if not auth.enforced:
        return

    # `limiter(scope, limit, period_s)` builds each limit: in this process's
    # memory by default, in the application database when workers share them.
    limiter = limiter or (lambda scope, limit, period_s: AttemptLimiter(limit, period_s=period_s))
    link_limits = (
        limiter("links_client", LINKS_PER_CLIENT, ATTEMPT_PERIOD_S),
        limiter("links_address", LINKS_PER_ADDRESS, ATTEMPT_PERIOD_S),
    )
    exchange_limit = limiter("exchanges_client", EXCHANGES_PER_CLIENT, ATTEMPT_PERIOD_S)
    # How many sign-in emails go out in a day: to everyone, and to addresses
    # that have never signed in. The second is what a flood of made-up
    # addresses uses up, so it cannot stop returning users from signing in
    # or spend the mail provider's allowance. Admins are never capped.
    all_links = limiter("links_day", settings.links_per_day, DAY_S)
    new_address_links = limiter("links_day_new", settings.new_address_links_per_day, DAY_S)
    app.state.sign_in_limits = (*link_limits, exchange_limit, all_links, new_address_links)

    def within_the_daily_budget(email: str, request_id: str) -> bool:
        """Counts this email against the day's budgets, or says no and
        counts nothing. Runs after the response, like the lookup."""

        if email in settings.admin_emails:
            return True

        budgets = [(all_links, "all addresses")] if settings.links_per_day else []

        if (
            settings.open_sign_up
            and settings.new_address_links_per_day
            and not has_signed_in(app.state.storage, email)
        ):
            budgets.append((new_address_links, "new addresses"))

        for budget, name in budgets:
            if budget.retry_after(EVERYONE) is not None:
                logger.warning(
                    "sign-in link request_id=%s not sent: the daily limit for %s is reached",
                    request_id, name,
                )
                return False

        for budget, _ in budgets:
            budget.count(EVERYONE)

        return True

    def deliver(email: str, request_id: str) -> None:
        """After the response: make a link if the address may sign in, and
        send it. Whatever happens here, the caller is not told."""

        try:
            token = create_link(
                app.state.storage, email, settings.admin_emails,
                open_sign_up=settings.open_sign_up,
            )

            if token is None:
                return

            if not within_the_daily_budget(email, request_id):
                # The link was stored and will not be sent: nobody holds its
                # token, and it expires like any other.
                return

            sender.send_sign_in_link(email, settings.link(token))
        except (StorageUnavailable, EmailNotSent) as error:
            # Neither the address nor the link is logged.
            logger.warning(
                "sign-in link request_id=%s not delivered (%s)", request_id, type(error).__name__
            )
        except Exception as error:  # noqa: BLE001  (nothing may reach the caller)
            logger.error(
                "sign-in link request_id=%s failed (%s)", request_id, type(error).__name__
            )

    @app.post(LINKS_PATH, status_code=202)
    def request_link(body: LinkRequest, request: Request, background: BackgroundTasks):
        """Ask for a sign-in link. The answer is the same for every address."""

        email = address_of(body.email)
        by_client, by_address = link_limits
        admit((by_client, client_of(request)), (by_address, email))
        background.add_task(deliver, email, request.state.request_id)

        return JSONResponse({}, status_code=202, headers={"Cache-Control": "no-store"})

    @app.post(SESSIONS_PATH)
    def start_session(body: SessionRequest, request: Request):
        """Exchange the token of an emailed link for a session."""

        admit((exchange_limit, client_of(request)))
        new = exchange_link(
            request.app.state.storage, body.token, settings.session_lifetime, settings.admin_emails,
            open_sign_up=settings.open_sign_up,
        )
        # The user's own identifier, never the address.
        logger.info("sign-in request_id=%s user=%s", request.state.request_id, new.user.id)

        return JSONResponse(
            {
                "token": new.token,
                "expires_at": timestamp(new.expires_at),
                "user": {
                    "id": str(new.user.id),
                    "email": new.user.email,
                    "name": new.user.name,
                    "role": settings.role_of(new.user.email),
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.delete(CURRENT_SESSION_PATH, status_code=204)
    def sign_out(request: Request):
        """End the session whose token is in the header. 204 also when there
        is none, so that signing out twice is not an error."""

        try:
            token = bearer_token(request.headers.get("Authorization"))
        except Unauthenticated:
            return Response(status_code=204)

        end_session(request.app.state.storage, token)

        return Response(status_code=204)
