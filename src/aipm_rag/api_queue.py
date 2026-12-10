"""Who may ask a question now, who waits, and who is refused.

One `QuestionQueue` per application. A question joins it before any work is
done for it:

- up to `max_concurrent` questions are answered at once;
- up to `max_queue` more wait their turn, first come first served;
- one beyond that is refused: `Busy`;
- a user with a question waiting or being answered may not add another:
  `QuestionInProgress`. This also keeps the turns of a conversation in order;
- a user who has asked `rate_limit` questions within `rate_period_s` seconds
  is refused until the oldest of them is that old: `RateLimited`.

The per-user rules need a user. With sign-in disabled every request is the
same local developer, so `user` is None and they do not apply.

It lives in the memory of one process. With several workers each would have
its own queue and its own counts: `shared_limits.SharedQuestionQueue` does
the same job in the application database for that case.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable


DAY_S = 24 * 60 * 60


class Busy(Exception):
    """Every slot is taken and the queue is full."""


class QuestionInProgress(Exception):
    """This user, or this conversation, already has a question waiting or
    being answered."""


class RateLimited(Exception):
    """This user has asked too many questions for now."""

    def __init__(self, retry_after_s: int):
        super().__init__()
        self.retry_after_s = retry_after_s


class Ticket:
    """One question's place: waiting, then being answered, then done."""

    def __init__(self, queue: "QuestionQueue", user: Hashable | None, conversation: Hashable | None):
        self._queue = queue
        self.user = user
        self.conversation = conversation
        self.running = False
        self.done = False
        self._changed = threading.Event()

    def wait(
        self,
        on_position: Callable[[int], None] | None = None,
        gone: threading.Event | None = None,
        poll_s: float = 0.2,
    ) -> bool:
        """Block until it is this question's turn. True when it is.

        `on_position(n)` is called on joining the queue and each time the
        position changes; 1 is next. It is not called when a slot was free
        at once. If `gone` is set while the question is still waiting, the
        question leaves the queue and the result is False.
        """

        told = None

        while True:
            position = self._queue.position(self)

            if position == 0:
                return True

            if gone is not None and gone.is_set():
                # It may have been given a slot in the meantime; then the
                # slot is handed straight on.
                self._queue.leave(self)
                return False

            if on_position is not None and position != told:
                on_position(position)
                told = position

            self._changed.wait(poll_s)
            self._changed.clear()

    def release(self) -> None:
        """The question is finished, however it ended. Safe to call twice."""

        self._queue.leave(self)


class QuestionQueue:
    def __init__(
        self,
        max_concurrent: int,
        max_queue: int,
        rate_limit: int = 0,
        rate_period_s: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
        daily_limit: int = 0,
    ):
        self.max_concurrent = max_concurrent
        self.max_queue = max_queue
        self.rate_limit = rate_limit
        self.rate_period_s = rate_period_s
        self._clock = clock
        self._lock = threading.Lock()
        self._running: list[Ticket] = []
        self._waiting: list[Ticket] = []
        # user -> when each of their counted questions was accepted
        self._asked: dict[Hashable, deque[float]] = {}
        # The same, for the longer limit: questions per user in any 24 hours.
        self.daily_limit = daily_limit
        self._asked_today: dict[Hashable, deque[float]] = {}

    # --- Joining -----------------------------------------------------------

    def join(self, user: Hashable | None = None, conversation: Hashable | None = None) -> Ticket:
        """A place for one question, or a refusal. Never blocks.

        Checked in this order: the user's question in progress, the user's
        rate, room in the queue. Only a question that gets a place counts
        towards the rate.
        """

        with self._lock:
            if user is not None:
                if any(ticket.user == user for ticket in self._running + self._waiting):
                    raise QuestionInProgress()

                # The longer wait is the one to report when both are used up.
                waits = [
                    asked[0] + period_s - self._clock()
                    for limit, period_s, asked in (
                        (self.rate_limit, self.rate_period_s, self._recent(user)),
                        (self.daily_limit, DAY_S, self._recent(user, self._asked_today, DAY_S)),
                    )
                    if limit and len(asked) >= limit
                ]

                if waits:
                    raise RateLimited(max(1, math.ceil(max(waits))))

            ticket = Ticket(self, user, conversation)

            if len(self._running) < self.max_concurrent:
                ticket.running = True
                self._running.append(ticket)
            elif len(self._waiting) < self.max_queue:
                self._waiting.append(ticket)
            else:
                raise Busy()

            if user is not None and self.rate_limit:
                self._asked.setdefault(user, deque()).append(self._clock())

            if user is not None and self.daily_limit:
                self._asked_today.setdefault(user, deque()).append(self._clock())

            return ticket

    def _recent(self, user: Hashable, counted: dict | None = None, period_s: float | None = None) -> deque:
        """This user's counted questions still inside the period. Lock held."""

        counted = self._asked if counted is None else counted
        asked = counted.get(user)

        if asked is None:
            return deque()

        cutoff = self._clock() - (self.rate_period_s if period_s is None else period_s)

        while asked and asked[0] <= cutoff:
            asked.popleft()

        if not asked:
            del counted[user]

        return asked

    # --- Waiting and leaving -------------------------------------------------

    def position(self, ticket: Ticket) -> int:
        """0 when the question is being answered; otherwise its place in the
        queue, 1 being next."""

        with self._lock:
            return 0 if ticket.running else self._waiting.index(ticket) + 1

    def leave(self, ticket: Ticket) -> None:
        with self._lock:
            if ticket.done:
                return

            ticket.done = True

            if ticket.running:
                self._running.remove(ticket)
            else:
                self._waiting.remove(ticket)
                # It was never answered, so it does not count.
                asked = self._asked.get(ticket.user)
                if asked:
                    asked.pop()

            while self._waiting and len(self._running) < self.max_concurrent:
                following = self._waiting.pop(0)
                following.running = True
                self._running.append(following)

            moved = self._running + self._waiting

        for other in moved:
            other._changed.set()

    # --- Looking -------------------------------------------------------------

    def conversation_in_progress(self, conversation: Hashable, user: Hashable | None) -> bool:
        """Whether this user has a question waiting or being answered in
        this conversation."""

        with self._lock:
            return any(
                ticket.conversation == conversation and ticket.user == user
                for ticket in self._running + self._waiting
            )

    def counts(self) -> tuple[int, int]:
        """(being answered, waiting)."""

        with self._lock:
            return len(self._running), len(self._waiting)
