"""The question queue and the limits, shared by every API worker.

`api_queue.QuestionQueue` and `api_sign_in.AttemptLimiter` keep their
counts in the memory of one process. With several workers each would have
its own: a student could ask several times their limit, more questions
than the model server can take would run at once, and the daily cap on
sign-in emails would be multiplied.

The two classes here do the same jobs with the same methods and the same
refusals, and keep their state in two tables of the application database:

- `queue_tickets`: one row per question waiting or being answered;
- `limit_events`: one row per counted attempt.

**Order.** Whoever changes the queue first takes one database advisory lock
for the length of a short transaction, so joins and promotions happen one
at a time across all workers. Places are given in order of joining.

**A worker that dies** must not hold a place for ever. Every ticket is
marked as seen every few seconds by the worker that holds it; a ticket not
seen for `STALE_S` is removed by whichever worker looks next.

**What is stored.** Users, conversations, addresses and clients are stored
only as SHA-256 hashes: the tables can count, not say who.

**Time** is the database's clock, so workers need not agree on theirs.
"""

import hashlib
import logging
import math
import threading
import uuid
from collections.abc import Callable, Hashable

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from aipm_rag.api_queue import DAY_S, Busy, QuestionInProgress, RateLimited
from aipm_rag.app_store import StorageUnavailable

logger = logging.getLogger(__name__)

# Any constant: the one lock every worker takes to change the queue.
QUEUE_LOCK = 4_715_001

# A ticket not seen for this long belongs to a worker that is gone.
STALE_S = 30.0
# How often a worker marks its tickets as seen.
HEARTBEAT_S = 5.0
# How often a waiting question looks at its place.
POLL_S = 0.5

HOURLY, DAILY = "ask_period", "ask_day"


def hashed(scope: str, value: Hashable) -> str:
    return hashlib.sha256(f"{scope}\n{value}".encode("utf-8")).hexdigest()


def _sessions(storage: Callable[[], object]):
    SessionLocal = storage()

    if SessionLocal is None:
        raise StorageUnavailable()

    return SessionLocal


# --- Counted attempts -------------------------------------------------------------------


def _wait(session, scope: str, key: str, limit: int, period_s: float) -> float | None:
    """Seconds until one more attempt is allowed, or None if it is now."""

    count, wait = session.execute(
        text(
            "SELECT count(*), "
            "extract(epoch FROM min(at) + make_interval(secs => :period) - clock_timestamp()) "
            "FROM limit_events WHERE scope = :scope AND key = :key "
            "AND at > clock_timestamp() - make_interval(secs => :period)"
        ),
        {"scope": scope, "key": key, "period": period_s},
    ).one()

    return float(wait) if count >= limit else None


def _counted(session, scope: str, key: str) -> int:
    return session.execute(
        text("INSERT INTO limit_events (scope, key) VALUES (:scope, :key) RETURNING id"),
        {"scope": scope, "key": key},
    ).scalar_one()


def _forget_old(session) -> None:
    # No limit looks back further than a day.
    session.execute(
        text("DELETE FROM limit_events WHERE at < clock_timestamp() - make_interval(secs => :age)"),
        {"age": DAY_S + 3600},
    )


class SharedAttemptLimiter:
    """`AttemptLimiter`, counted in the database: at most `limit` attempts
    per key in any `period_s` seconds, across every worker."""

    def __init__(self, storage: Callable[[], object], scope: str, limit: int, period_s: float):
        self._storage = storage
        self.scope = scope
        self.limit = limit
        self.period_s = period_s

    def retry_after(self, key: Hashable) -> int | None:
        """Seconds until `key` may try again, or None if it may now."""

        try:
            with _sessions(self._storage)() as session:
                wait = _wait(session, self.scope, hashed(self.scope, key), self.limit, self.period_s)
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error

        return None if wait is None else max(1, int(wait) + 1)

    def count(self, key: Hashable) -> None:
        try:
            with _sessions(self._storage).begin() as session:
                _counted(session, self.scope, hashed(self.scope, key))
                _forget_old(session)
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error


# --- The queue ----------------------------------------------------------------------------


class SharedTicket:
    """One question's place, as `api_queue.Ticket`."""

    def __init__(self, queue: "SharedQuestionQueue", ticket_id: uuid.UUID, running: bool, events: list[int]):
        self._queue = queue
        self.id = ticket_id
        self.running = running
        self.done = False
        self._events = events

    def wait(
        self,
        on_position: Callable[[int], None] | None = None,
        gone: threading.Event | None = None,
        poll_s: float | None = None,
    ) -> bool:
        """Block until it is this question's turn. True when it is; False
        if `gone` was set while it waited, and the place is given up."""

        told = None
        pause = threading.Event()

        while True:
            position = self._queue.position(self)

            if position == 0:
                return True

            if gone is not None and gone.is_set():
                self._queue.leave(self)
                return False

            if on_position is not None and position != told:
                on_position(position)
                told = position

            (gone or pause).wait(self._queue.poll_s if poll_s is None else poll_s)

    def release(self) -> None:
        """The question is finished, however it ended. Safe to call twice."""

        self._queue.leave(self)


class SharedQuestionQueue:
    """`QuestionQueue`, kept in the database. Same rules, same refusals."""

    def __init__(
        self,
        storage: Callable[[], object],
        max_concurrent: int,
        max_queue: int,
        rate_limit: int = 0,
        rate_period_s: float = 3600.0,
        daily_limit: int = 0,
        stale_s: float = STALE_S,
        heartbeat_s: float = HEARTBEAT_S,
        poll_s: float = POLL_S,
    ):
        self._storage = storage
        self.max_concurrent = max_concurrent
        self.max_queue = max_queue
        self.rate_limit = rate_limit
        self.rate_period_s = rate_period_s
        self.daily_limit = daily_limit
        self.stale_s = stale_s
        self.heartbeat_s = heartbeat_s
        self.poll_s = poll_s
        self._lock = threading.Lock()
        self._held: set[uuid.UUID] = set()
        self._beating = False

    # --- Pieces, all inside a transaction that holds the queue lock -----------

    def _locked(self, session) -> None:
        session.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": QUEUE_LOCK})
        session.execute(
            text("DELETE FROM queue_tickets WHERE seen_at < clock_timestamp() - make_interval(secs => :stale)"),
            {"stale": self.stale_s},
        )

    @staticmethod
    def _sizes(session) -> tuple[int, int]:
        return session.execute(
            text("SELECT count(started_at), count(*) - count(started_at) FROM queue_tickets")
        ).one()

    # --- Joining -----------------------------------------------------------------

    def join(self, user: Hashable | None = None, conversation: Hashable | None = None) -> SharedTicket:
        """A place for one question, or a refusal. Never waits for a turn.

        Checked in this order, as in memory: the user's question in
        progress, the user's rate, room in the queue. Only a question that
        gets a place counts towards the rate.
        """

        user_key = None if user is None else hashed("user", user)
        conversation_key = None if conversation is None else hashed("conversation", conversation)
        limits = [
            (scope, limit, period_s)
            for scope, limit, period_s in (
                (HOURLY, self.rate_limit, self.rate_period_s), (DAILY, self.daily_limit, DAY_S),
            )
            if limit and user_key is not None
        ]

        try:
            with _sessions(self._storage).begin() as session:
                self._locked(session)

                if user_key is not None:
                    if session.execute(
                        text("SELECT 1 FROM queue_tickets WHERE user_key = :user LIMIT 1"), {"user": user_key}
                    ).first():
                        raise QuestionInProgress()

                    waits = [
                        wait for scope, limit, period_s in limits
                        if (wait := _wait(session, scope, user_key, limit, period_s)) is not None
                    ]

                    if waits:
                        # The longer wait is the one to report when both are used up.
                        raise RateLimited(max(1, math.ceil(max(waits))))

                running, waiting = self._sizes(session)

                if running >= self.max_concurrent and waiting >= self.max_queue:
                    raise Busy()

                starts = running < self.max_concurrent
                ticket_id = uuid.uuid4()
                session.execute(
                    text(
                        "INSERT INTO queue_tickets (id, user_key, conversation_key, started_at) "
                        "VALUES (:id, :user, :conversation, CASE WHEN :starts THEN clock_timestamp() END)"
                    ),
                    {"id": ticket_id, "user": user_key, "conversation": conversation_key, "starts": starts},
                )
                events = [_counted(session, scope, user_key) for scope, _, _ in limits]
                _forget_old(session)
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error

        with self._lock:
            self._held.add(ticket_id)
            self._keep_alive()

        return SharedTicket(self, ticket_id, starts, events)

    # --- Waiting and leaving -------------------------------------------------------

    def position(self, ticket: SharedTicket) -> int:
        """0 when the question is being answered; otherwise its place in the
        queue, 1 being next. A waiting question at the head takes a free
        slot here."""

        if ticket.running:
            return 0

        try:
            with _sessions(self._storage).begin() as session:
                self._locked(session)
                mine = session.execute(
                    text(
                        "UPDATE queue_tickets SET seen_at = clock_timestamp() WHERE id = :id "
                        "RETURNING seq, started_at"
                    ),
                    {"id": ticket.id},
                ).first()

                if mine is None:
                    # Removed as stale: this worker could not reach the
                    # database for longer than a ticket may go unseen.
                    raise StorageUnavailable()

                ahead = session.execute(
                    text("SELECT count(*) FROM queue_tickets WHERE started_at IS NULL AND seq < :seq"),
                    {"seq": mine.seq},
                ).scalar_one()

                if mine.started_at is None and ahead == 0 and self._sizes(session)[0] < self.max_concurrent:
                    session.execute(
                        text("UPDATE queue_tickets SET started_at = clock_timestamp() WHERE id = :id"),
                        {"id": ticket.id},
                    )
                    ticket.running = True
                elif mine.started_at is not None:
                    ticket.running = True
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error

        return 0 if ticket.running else ahead + 1

    def leave(self, ticket: SharedTicket) -> None:
        """Give the place up. Never raises: a place that cannot be given
        up now is removed as stale shortly."""

        with self._lock:
            if ticket.done:
                return

            ticket.done = True
            self._held.discard(ticket.id)

        try:
            with _sessions(self._storage).begin() as session:
                started = session.execute(
                    text("DELETE FROM queue_tickets WHERE id = :id RETURNING started_at"), {"id": ticket.id}
                ).scalar_one_or_none()

                if not ticket.running and started is None and ticket._events:
                    # It was never answered, so it does not count.
                    session.execute(
                        text("DELETE FROM limit_events WHERE id = ANY(:ids)"), {"ids": ticket._events}
                    )
        except (SQLAlchemyError, StorageUnavailable) as error:
            logger.warning("queue: a place could not be given up (%s)", type(error).__name__)

    # --- Staying alive ---------------------------------------------------------------

    def _keep_alive(self) -> None:
        """Start, once, the thread that marks this worker's tickets as seen. Lock held."""

        if self._beating:
            return

        self._beating = True
        threading.Thread(target=self._beat, name="queue-heartbeat", daemon=True).start()

    def _beat(self) -> None:
        pause = threading.Event()

        while True:
            pause.wait(self.heartbeat_s)

            with self._lock:
                if not self._held:
                    # Nothing to keep alive; the next question starts it again.
                    self._beating = False
                    return

            self.mark_seen()

    def mark_seen(self) -> None:
        with self._lock:
            held = list(self._held)

        if not held:
            return

        try:
            with _sessions(self._storage).begin() as session:
                session.execute(
                    text("UPDATE queue_tickets SET seen_at = clock_timestamp() WHERE id = ANY(:ids)"),
                    {"ids": held},
                )
        except (SQLAlchemyError, StorageUnavailable) as error:
            logger.warning("queue: places could not be marked as held (%s)", type(error).__name__)

    # --- Looking -------------------------------------------------------------------

    def conversation_in_progress(self, conversation: Hashable, user: Hashable | None) -> bool:
        """Whether this user has a question waiting or being answered in
        this conversation, on any worker."""

        try:
            with _sessions(self._storage)() as session:
                return session.execute(
                    text(
                        "SELECT 1 FROM queue_tickets WHERE conversation_key = :conversation "
                        "AND user_key IS NOT DISTINCT FROM :user "
                        "AND seen_at >= clock_timestamp() - make_interval(secs => :stale) LIMIT 1"
                    ),
                    {
                        "conversation": hashed("conversation", conversation),
                        "user": None if user is None else hashed("user", user),
                        "stale": self.stale_s,
                    },
                ).first() is not None
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error

    def counts(self) -> tuple[int, int]:
        """(being answered, waiting), across every worker."""

        try:
            with _sessions(self._storage)() as session:
                running, waiting = session.execute(
                    text(
                        "SELECT count(started_at), count(*) - count(started_at) FROM queue_tickets "
                        "WHERE seen_at >= clock_timestamp() - make_interval(secs => :stale)"
                    ),
                    {"stale": self.stale_s},
                ).one()
        except SQLAlchemyError as error:
            raise StorageUnavailable() from error

        return running, waiting
