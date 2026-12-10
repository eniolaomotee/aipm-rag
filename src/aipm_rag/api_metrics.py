"""What the server has been doing, in numbers, for whoever runs it.

Counts and timings since this process started, kept in memory: answers,
declines, errors by code, model failures by type, cache hits, how long the
steps of an answer take, and the queue right now. No question, no answer,
no address and no user is ever recorded here: only how many and how long.

With several workers each has its own numbers; the route reports the one
that answered.
"""

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import FastAPI, Request
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from aipm_rag.app_models import FeedbackDB

logger = logging.getLogger(__name__)

# How many recent timings are kept per step. Enough for a steady picture of
# the last few hundred questions without growing.
RECENT = 500


class Metrics:
    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self.started_at = clock()
        self._counts: dict[str, int] = {}
        self._timings: dict[str, deque[float]] = {}

    def count(self, name: str, by: int = 1) -> None:
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + by

    def observe(self, name: str, milliseconds: float) -> None:
        with self._lock:
            self._timings.setdefault(name, deque(maxlen=RECENT)).append(float(milliseconds))

    @staticmethod
    def _summary(values: list[float]) -> dict:
        ordered = sorted(values)

        def at(fraction: float) -> int:
            return round(ordered[min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1)])

        return {"count": len(ordered), "median_ms": at(0.5), "p95_ms": at(0.95), "max_ms": round(ordered[-1])}

    def snapshot(self) -> dict:
        with self._lock:
            counts = dict(self._counts)
            timings = {name: list(values) for name, values in self._timings.items()}

        def group(prefix: str) -> dict:
            return {name[len(prefix):]: n for name, n in sorted(counts.items()) if name.startswith(prefix)}

        return {
            "uptime_s": round(self._clock() - self.started_at),
            "answers": {
                "total": counts.get("answers", 0),
                "declined": counts.get("declined", 0),
                "follow_ups": counts.get("follow_ups", 0),
            },
            "cache": group("cache."),
            "errors": group("errors."),
            "model_failures": group("model_failures."),
            "left_the_queue": counts.get("left_the_queue", 0),
            # Of the most recent answers that were not from the cache.
            "timings": {name: self._summary(values) for name, values in sorted(timings.items()) if values},
        }


class StepTimes:
    """How long the steps of one question took, in milliseconds."""

    def __init__(self):
        self.queue_ms = 0.0
        self.search_ms = 0.0
        self.answering_ms = 0.0

    @property
    def generate_ms(self) -> float:
        """Answering without the search: the model calls, retries and the
        rewrite of a follow-up included."""

        return max(0.0, self.answering_ms - self.search_ms)


def feedback_totals(SessionLocal) -> dict | None:
    """Thumbs up and down, in all and in the last seven days. None when the
    application database cannot be read."""

    if SessionLocal is None:
        return None

    recent = FeedbackDB.updated_at > func.now() - func.make_interval(0, 0, 0, 7)
    statement = select(
        func.count().filter(FeedbackDB.rating == "up"),
        func.count().filter(FeedbackDB.rating == "down"),
        func.count().filter(FeedbackDB.rating == "up", recent),
        func.count().filter(FeedbackDB.rating == "down", recent),
    )

    try:
        with SessionLocal() as session:
            up, down, up_week, down_week = session.execute(statement).one()
    except SQLAlchemyError as error:
        logger.warning("metrics: feedback could not be counted (%s)", type(error).__name__)
        return None

    def share(downs: int, ups: int) -> float | None:
        return round(downs / (downs + ups), 3) if downs + ups else None

    return {
        "up": up, "down": down, "down_share": share(down, up),
        "last_7_days": {"up": up_week, "down": down_week, "down_share": share(down_week, up_week)},
    }


def register(app: FastAPI, metrics: Metrics, questions, answer_cache) -> None:
    """Add the admin-only metrics route."""

    from aipm_rag.api_feedback import require_admin

    @app.get("/admin/metrics")
    def read(request: Request):
        """Counts and timings since this process started, the queue right
        now, the cache and the ratings. Admins only. Nothing identifies a
        user or repeats a question."""

        require_admin(request)
        running, waiting = questions.counts()
        body = metrics.snapshot()
        body["queue"] = {
            "answering": running, "waiting": waiting,
            "max_concurrent": questions.max_concurrent, "max_waiting": questions.max_queue,
        }
        cache = answer_cache(request)

        if cache.enabled:
            try:
                entries, given = cache.counts()
                body["cache"]["entries"], body["cache"]["given_from_entries"] = entries, given
            except SQLAlchemyError as error:
                logger.warning("metrics: the cache could not be counted (%s)", type(error).__name__)

        body["feedback"] = feedback_totals(request.app.state.storage)

        return body
