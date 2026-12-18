"""Answers to identical first questions, kept and given again.

Students in one class ask the same things. A first question that has been
answered before, word for word, under the same conditions, is answered from
the stored answer: no retrieval, no model call, no place in the queue.

**What "the same conditions" means** is the key. It is a SHA-256 over the
question (case and spacing ignored, nothing else), `k`, the model, the
instructions the model is given (system prompt and answer schema), the
generation settings that shape an answer, and the searchable corpus. Change
any of them and the key is different, so nothing stale is served; the old
entries simply expire.

**What is kept** is the answer as it was returned: text, sources, evidence
level. It passed the citation check when it was made, and its sources were
approved documents then; the corpus is part of the key, so a document that
is withdrawn or replaced makes the entry unreachable.

**What is not kept:** the question, who asked, or anything of a
conversation. Follow-up questions are never cached: what they mean depends
on the conversation they are in.

The cache is a table of the application database, so every worker shares
it. It must never stand between a student and an answer: if it cannot be
read or written, the question is answered the ordinary way and the failure
is logged by its type.
"""

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from aipm_generation import GenerationConfig
from aipm_generation.prompt import SYSTEM_PROMPT
from aipm_rag import general_answer as general_answers
from aipm_generation.schema import MODEL_OUTPUT_SCHEMA
from aipm_rag.app_models import AnswerCacheDB
from aipm_rag.assistant import AssistantAnswer, Source

logger = logging.getLogger(__name__)

TTL_SETTING = "AIPM_API_CACHE_TTL_S"
DEFAULT_TTL_S = 24 * 60 * 60
MAX_TTL_S = 30 * 24 * 60 * 60

# Part of every key. Raise it to abandon every stored answer at once, for
# example after a change to how answers are built that the key does not see.
# 2 (2026-12-18): a partly covered question is answered from general
# knowledge when general answers are on; answers stored before that carried
# a remark on what the documents lack.
KEY_VERSION = 2

# The generation settings an answer depends on. Not the host or the timeout.
ANSWER_SETTINGS = (
    "model", "temperature", "top_p", "top_k", "seed", "max_output_tokens", "think",
    "num_ctx", "chars_per_token", "prompt_overhead_tokens", "max_retries", "abstention_message",
)


class CacheConfigurationError(RuntimeError):
    """The cache setting is not usable. Names the setting, not its value."""


def ttl_from_env() -> int:
    """How long an answer is kept, in seconds. 0 turns the cache off."""

    raw = os.environ.get(TTL_SETTING, "").strip()

    try:
        value = int(raw) if raw else DEFAULT_TTL_S
    except ValueError:
        value = -1

    if not 0 <= value <= MAX_TTL_S:
        raise CacheConfigurationError(
            f"{TTL_SETTING} must be a whole number of seconds from 0 (off) to {MAX_TTL_S}."
        )

    return value


def normalise(question: str) -> str:
    """The question as it is compared: case and runs of spaces ignored.
    Punctuation and wording are not touched: two questions are the same
    only if a reader would call them the same text."""

    return " ".join(question.split()).casefold()


def instructions_sha256() -> str:
    payload = SYSTEM_PROMPT + "\n" + json.dumps(MODEL_OUTPUT_SCHEMA, sort_keys=True)

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def cache_key(question: str, k: int, config: GenerationConfig, corpus: object) -> str:
    """The key of the answer to this question under these conditions.

    `corpus` identifies what can be searched: anything that changes when the
    approved documents do.
    """

    parts = {
        "version": KEY_VERSION,
        "question": normalise(question),
        "k": k,
        "settings": {name: getattr(config, name) for name in ANSWER_SETTINGS},
        "instructions": instructions_sha256(),
        "corpus": corpus,
    }

    if general_answers.enabled():
        # With general answers on, an uncovered question has another answer.
        parts["general"] = general_answers.instructions_sha256()

    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _to_answer(stored: dict) -> AssistantAnswer:
    return AssistantAnswer(
        answer=stored["answer"],
        sources=tuple(Source(**source) for source in stored["sources"]),
        insufficient_context=stored["insufficient_context"],
        evidence_level=stored["evidence_level"],
        limitation=stored["limitation"],
        retrieved_chunk_ids=tuple(stored["retrieved_chunk_ids"]),
        rejected_citations=tuple(stored.get("rejected_citations", ())),
        # Answers stored before `basis` existed were from the documents or declined.
        basis=stored.get("basis")
        or (
            general_answers.BASIS_NONE
            if stored["insufficient_context"]
            else general_answers.BASIS_DOCUMENTS
        ),
    )


@dataclass
class AnswerCache:
    """The cache as the API uses it. With no storage or a TTL of 0 it holds
    nothing and finds nothing."""

    SessionLocal: sessionmaker | None
    ttl_s: int = DEFAULT_TTL_S

    @property
    def enabled(self) -> bool:
        return self.SessionLocal is not None and self.ttl_s > 0

    def get(self, key: str, now: datetime | None = None) -> AssistantAnswer | None:
        """The stored answer, or None. Never raises."""

        if not self.enabled:
            return None

        try:
            with self.SessionLocal.begin() as session:
                stored = session.execute(
                    update(AnswerCacheDB)
                    .where(AnswerCacheDB.key == key, AnswerCacheDB.expires_at > _now(now))
                    .values(hits=AnswerCacheDB.hits + 1)
                    .returning(AnswerCacheDB.answer)
                ).scalar_one_or_none()

            return None if stored is None else _to_answer(stored)
        except (SQLAlchemyError, KeyError, TypeError) as error:
            # A row from an older shape is a miss, like a database that is down.
            logger.warning("cache: could not be read (%s)", type(error).__name__)
            return None

    def put(self, key: str, answer: AssistantAnswer, now: datetime | None = None) -> None:
        """Keep an answer. Never raises. Expired entries are removed on the way."""

        if not self.enabled:
            return

        now = _now(now)
        expires = now + timedelta(seconds=self.ttl_s)
        statement = insert(AnswerCacheDB).values(
            key=key, answer=answer.to_dict(), created_at=now, expires_at=expires, hits=0
        )

        try:
            with self.SessionLocal.begin() as session:
                session.execute(delete(AnswerCacheDB).where(AnswerCacheDB.expires_at <= now))
                session.execute(
                    statement.on_conflict_do_update(
                        index_elements=[AnswerCacheDB.key],
                        set_={"answer": statement.excluded.answer, "created_at": now,
                              "expires_at": expires, "hits": 0},
                    )
                )
        except SQLAlchemyError as error:
            logger.warning("cache: could not be written (%s)", type(error).__name__)

    def forget(self, key: str) -> bool:
        """Remove one answer. Never raises. True if there was one."""

        if not self.enabled:
            return False

        try:
            with self.SessionLocal.begin() as session:
                return session.execute(delete(AnswerCacheDB).where(AnswerCacheDB.key == key)).rowcount > 0
        except SQLAlchemyError as error:
            logger.warning("cache: could not be changed (%s)", type(error).__name__)
            return False

    def clear(self) -> int:
        """Remove every answer. Raises SQLAlchemyError: this one is asked for."""

        with self.SessionLocal.begin() as session:
            return session.execute(delete(AnswerCacheDB)).rowcount

    def counts(self) -> tuple[int, int]:
        """(entries in force, answers given from them). Raises SQLAlchemyError."""

        with self.SessionLocal() as session:
            entries, hits = session.execute(
                func.count(AnswerCacheDB.key).select().add_columns(func.coalesce(func.sum(AnswerCacheDB.hits), 0))
                .where(AnswerCacheDB.expires_at > datetime.now(UTC))
            ).one()

        return entries, hits
