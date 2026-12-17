"""The digest routes: a scheduled job hands in a draft, an admin reads them.

A digest is plain text written outside this API by a script that Hermes
Agent runs on a schedule (docs/hermes.md). The API stores it and shows it.
It does not write, send or act on one.

Off unless `AIPM_DIGEST_ACCOUNT` names the one account that may hand
drafts in: without it the routes are not registered, so they answer 404
like any path the API does not have. That account is an ordinary one made
for the job. Being an admin does not let an account hand drafts in, and
the job's account cannot read them back.

Failures are raised and turned into the API's error shape by the handlers
in `aipm_rag.api`.
"""

import os
from typing import Literal

from fastapi import FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aipm_rag.api_conversations import timestamp
from aipm_rag.api_feedback import require_admin
from aipm_rag.app_models import DIGEST_MAX_LENGTH
from aipm_rag.auth import Forbidden
from aipm_rag.digest_store import StoredDigest, add_digest, list_digests
from aipm_rag.sign_in_store import normalise_email

SETTING = "AIPM_DIGEST_ACCOUNT"
# Every draft begins with this line, so what is stored is always labelled.
DRAFT_LINE = "DRAFT — a person reviews this before it is sent."

Kind = Literal["standup", "overdue", "weekly", "critical"]


class DigestConfigurationError(RuntimeError):
    """The digest setting cannot be used. Names the setting, never its value."""


def account_from_env(environ=os.environ) -> str | None:
    """The address of the account that may hand drafts in, or None when
    digests are off. Raises when the setting is not one email address."""

    raw = environ.get(SETTING, "").strip()

    if not raw:
        return None

    address = normalise_email(raw)

    if address is None:
        raise DigestConfigurationError(f"{SETTING} must be one email address.")

    return address


class HandIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Kind
    text: str = Field(min_length=1, max_length=DIGEST_MAX_LENGTH)

    @field_validator("text")
    @classmethod
    def labelled_a_draft(cls, value: str) -> str:
        if value.split("\n", 1)[0].strip() != DRAFT_LINE:
            raise ValueError(f"must begin with the line: {DRAFT_LINE}")

        return value


def digest_body(digest: StoredDigest) -> dict:
    return {
        "id": str(digest.id),
        "kind": digest.kind,
        "text": digest.text,
        "created_at": timestamp(digest.created_at),
    }


def register(app: FastAPI, account: str) -> None:
    """Add the digest routes to `app`. `account` is the normalised address
    of the one account that may hand drafts in."""

    @app.post("/digests", status_code=201)
    def hand_in(body: HandIn, request: Request):
        """Store a draft from the scheduled job."""

        # The verified address of the session, and nothing the request says.
        if normalise_email(request.state.principal.identity.email) != account:
            raise Forbidden()

        return digest_body(add_digest(request.app.state.storage, body.kind, body.text))

    @app.get("/admin/digests")
    def read(request: Request, kind: Kind | None = Query(default=None)):
        """The newest drafts, most recent first, for an admin."""

        require_admin(request)

        return {"digests": [digest_body(digest) for digest in list_digests(request.app.state.storage, kind)]}
