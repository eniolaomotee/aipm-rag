# HTTP API

The API puts the [PM Assistant](assistant.md) behind HTTP. It adds no behaviour of its own: `POST /ask` calls `aipm_rag.assistant.answer` and returns its result as JSON. What may be searched is decided in `aipm_rag.serving`, exactly as for `scripts.ask`: the `aipm_rag_knowledge` database, read-only, approved documents only.

Status: built and covered by automated tests with a scripted model. The opt-in live tests pass on the development machine with `gemma4:e2b-it-qat`, the knowledge corpus and the dedicated read-only database role. That shows the parts connect. It is not an evaluation of answer quality.

Every route once specified under [Planned](#planned) is now built; that section is kept as the record of the contract and its changes.

## Running it

```
uv sync --extra api --extra llm
uv run python -m scripts.serve                  # http://127.0.0.1:8000
uv run python -m scripts.serve --host 0.0.0.0 --port 8080
```

Startup opens the [application database](app-database.md), then builds retrieval once (about 4 seconds: two models, the database and role checks). If either is misconfigured the reason is printed, the exit status is 5 and nothing listens. Ollama is not contacted at startup, so the API starts while Ollama is down and `GET /ready` says so.

The model is `gemma4:e2b-it-qat` unless `AIPM_GEN_MODEL` names another; see [the assistant's settings](assistant.md#ollama).

Sign-in with Microsoft is enforced by default, and the server does not start until it is configured; see [sign-in.md](sign-in.md). For development on one machine, without Microsoft:

```
AIPM_AUTH_MODE=disabled uv run python -m scripts.serve
curl -s localhost:8000/ready
curl -s -X POST localhost:8000/ask -H 'Content-Type: application/json' \
     -d '{"question": "What does a project charter contain?"}'
```

With sign-in disabled, interactive documentation is at `/docs` and the OpenAPI schema at `/openapi.json`. With it enforced, neither is served, and every request except `GET /health` and the `/auth` routes needs `-H "Authorization: Bearer <session token>"`.

Settings, in addition to those of [the assistant](assistant.md#ollama) and [the serving role](serving-role.md):

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_API_MAX_CONCURRENT` | `2` | Questions answered at the same time. One more waits in the queue. See [Concurrency](#concurrency). |
| `AIPM_API_MAX_QUEUE` | `8` | Questions that may wait. One more is refused with `busy`. `0`: no queue, refuse at once. |
| `AIPM_API_RATE_LIMIT` | `20` | Questions one user may ask per period. `0` turns the limit off. |
| `AIPM_API_RATE_PERIOD_S` | `3600` | The period, in seconds. |
| `AIPM_API_DAILY_LIMIT` | `100` | Questions one user may ask in any 24 hours, beside the limit above. `0` turns it off. |
| `AIPM_MODEL_PROVIDER` | `ollama` | Which model answers: `ollama`, or `openai` for any provider with an OpenAI-compatible API. See [model-provider.md](model-provider.md). |
| `AIPM_API_CACHE_TTL_S` | `86400` | How long the answer to a first question is kept and given again for an identical question. `0` turns it off. See [answer-cache.md](answer-cache.md). |
| `AIPM_API_SHARED_STATE` | `memory` | Where the queue and the limits are kept: `memory` (one process) or `database` (shared by every worker; required for `--workers` above 1). See [workers.md](workers.md). |
| `AIPM_API_CORS_ORIGINS` | none | Comma-separated origins a browser may call from, for example `http://localhost:5173`. |
| `AIPM_CONNECTORS` | none | **Planned.** Comma-separated connectors switched on, for example `jira`. None: no connector, and nothing below about connectors applies. See [Connectors and actions](#connectors-and-actions). |
| `AIPM_CONNECTOR_KEY` | none | **Planned.** The key that encrypts the users' connector credentials. Required when `AIPM_CONNECTORS` names any connector; the server does not start without it. |
| `AIPM_WORKFLOWS` | `off` | `on` switches on the [guided workflows](#guided-workflows). Off: none is offered and none can be started. Anything but `on` or `off` stops the server from starting. |
| `AIPM_DIGEST_ACCOUNT` | none | The email address of the one account that may hand in [digest](#digests) drafts. Unset: the digest routes do not exist. Not one email address: the server does not start. |
| `AIPM_PUBLIC_SCHEDULES` | `off` | `on` serves [`POST /public/schedules`](#post-publicschedules): the scheduler without sign-in, for other developers. |

## Contract

All bodies are JSON. Every response carries an `X-Request-ID` header, which also appears in the server's log. Every route except `GET /health` and the sign-in routes under `/auth` needs a session token; see [Sign-in](#sign-in).

### Sign-in

Built. Sign-in was by Microsoft Entra ID tokens until 2026-12-10; that is removed, not kept as an option.

Sign-in is by a link sent to an email address. A person asks for a sign-in link, receives it by email, and opening it gives them a session.

**A person can also choose a password** (built, added on 2026-12-11; until then there was no password and nothing to register). They register with an address and a password, confirm the address through one emailed link, and from then on sign in with the password. The emailed link stays, works for every account whether or not it has a password, and is the way back in when a password is forgotten. See [Passwords](#passwords).

**Anyone with an email address may sign in** (changed on 2026-12-10; until then an address had to be invited by an admin). The routes and shapes are the same either way. A server can still be set to invitation only (`AIPM_AUTH_MODE=invite`), and the rest of this section says "invited" for "allowed to sign in"; see **Who is invited** below for what that means in each mode.

1. The page sends the address to [`POST /auth/links`](#post-authlinks).
2. If the address is invited, an email arrives with a link to the page: `<page address>#token=<link token>`. The token is in the fragment, so a browser does not send it to any server and it does not appear in a `Referer`.
3. The page reads the token and sends it to [`POST /auth/sessions`](#post-authsessions), which returns a session token and the user.
4. The page sends the session token on every request:

```
Authorization: Bearer <session token>
```

**Who needs a session.** Every route except `GET /health` and the routes under `/auth`, which are how a session is obtained and ended. That includes `GET /ready`. While sign-in is enforced, `/docs` and `/openapi.json` are not served. A request without a valid session gets 401 whatever its route, method or body, including for routes that do not exist.

**Who is invited**, that is, who may sign in. Always: every address in the server's admin list (`AIPM_AUTH_ADMIN_EMAILS`), which is how the first admin signs in on a fresh install. With open sign-in (`AIPM_AUTH_MODE=open`, the default): every other address too, **except one whose invite was revoked and not given again**. Revoking an invite is therefore how an admin shuts an address out: for someone who was never invited, create the invite and revoke it. Inviting the address again lets it back in. With sign-in by invitation (`AIPM_AUTH_MODE=invite`): only an address with an invite that has not been revoked. A client cannot tell the modes apart, and need not. Addresses are compared in lower case, exactly: no domain rule and no wildcard.

**Roles.** A user is an `admin` if their address is on the admin list, otherwise a `student`. The role is decided from the server's configuration on every request. It is not stored in the session and a client cannot ask for one.

**The link.** Random (256 bits), valid for 15 minutes, and usable once. The server stores only a hash of it. A successful sign-in also cancels any other unused links for the same address.

**The session.** A random token (256 bits) of which the server stores only a hash. It is valid until `expires_at`, 7 days after sign-in by default, and is not extended by use: after that the user asks for a new link. It ends earlier when the user signs out, and when their invite is revoked. Whether the address is still invited is also checked on every request.

**This route set replaces an earlier rule.** The Microsoft design promised that no route takes an email address as input, so that nothing could be asked about someone else's address. `POST /auth/links` now takes one, and it has to. The promise that replaces it: **its response is the same whether or not the address is invited**, in status, body, headers and, as far as is practical, timing, because the lookup and the sending happen after the response.

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 401 | `unauthenticated` | No session token, or one that is unknown, expired, signed out or ended by a revoked invite. Has a `WWW-Authenticate: Bearer` header. | After signing in again |
| 401 | `invalid_link` | Only from `POST /auth/sessions`: the link token is unknown, already used, expired, or its address is no longer invited. | After asking for a new link |
| 403 | `forbidden` | The session is valid and this user may not use this route (the admin routes). | No |

Each has one fixed `message`. `unauthenticated` and `invalid_link` do not say which check failed. `auth_unavailable` (503) is no longer returned by any route: nothing outside the server is consulted to check a session. Checking one does read the application database, so when that cannot be used every route that needs a session answers 503 `storage_unavailable`.

With sign-in disabled (`AIPM_AUTH_MODE=disabled`, development on the local machine only) every request acts as one local admin, and the `/auth` routes and `PUT /me/password` answer 404.

#### `POST /auth/links`

Ask for a sign-in link. No session needed.

```json
{"email": "student@example.edu"}
```

Status 202, always with the same body:

```json
{}
```

The answer does not say whether the address is invited, whether an email was sent, or whether sending worked. An address that is not invited gets no email and no link is created for it.

Errors: 422 `invalid_request` when the body is malformed or `email` is not shaped like an address (one `@`, something on both sides, no spaces, at most 320 characters); this depends on the text alone, never on who is invited. 429 `rate_limited`, with `Retry-After` in seconds: at most 3 requests per address and 10 per client in any 15 minutes, counted the same for invited and uninvited addresses.

#### `POST /auth/sessions`

Exchange the token of an emailed link for a session. No session needed.

```json
{"token": "<link token>"}
```

Status 200:

| Field | Type | Meaning |
|---|---|---|
| `token` | string | The session token, for the `Authorization` header. Returned once; the server keeps only a hash. |
| `expires_at` | string | When the session ends, an ISO 8601 UTC time. The session is not extended by use. |
| `user` | object | The user, exactly as [`GET /me`](#get-me) returns it. |

```json
{"token": "…", "expires_at": "2026-12-17T10:15:00Z",
 "user": {"id": "0b9f6c1e-…", "email": "student@example.edu", "name": null, "role": "student"}}
```

The first sign-in of an address creates its user. The link cannot be used again, whether this call succeeded or the response was lost.

Errors: 401 `invalid_link`; 422 `invalid_request`; 429 `rate_limited`, with `Retry-After` (at most 20 attempts per client in any 15 minutes); 503 `storage_unavailable`.

#### `DELETE /auth/sessions/current`

Sign out: ends the session whose token is in the `Authorization` header. Status 204, also when the token is missing, unknown or already ended. The token cannot be used afterwards.

Errors: 503 `storage_unavailable` when the application database cannot be used. The session is then **not** ended on the server: it lasts until it expires or the invite is revoked. A page may still forget its copy of the token, so that a shared computer is not left signed in; the frontend does.

#### Passwords

Built, and tested automatically only. Three routes and one new field. Everything above is unchanged: a session is the same session however it was started, and who may sign in is decided by the same rule.

**The password.** 10 to 128 characters, counted as Unicode characters, with no rule about which. It is used exactly as typed: not trimmed, not changed in case. The server stores a salted scrypt hash, never the password, and never logs it.

**An account has a password only after its address is confirmed.** Registering stores the password as pending and emails one link. Exchanging **that link** at [`POST /auth/sessions`](#post-authsessions) confirms it and signs the person in. No other link confirms it, so someone who registers another person's address cannot have their password accepted when the owner next signs in by link.

##### `POST /auth/register`

Create an account with a password. No session needed.

```json
{"email": "student@example.edu", "password": "…"}
```

Status 202, always with the same body, `{}`, exactly as [`POST /auth/links`](#post-authlinks) answers. What happens afterwards depends on the address and is never reported:

| The address | What happens |
|---|---|
| May sign in, and has no account yet | The password is stored as pending and a confirmation link is emailed. Registering again before confirming replaces the pending password and the link. |
| Already has an account (it has signed in before, or has a confirmed password) | Its password is **not** touched. An ordinary sign-in link is emailed, so the owner can get in and set a password themselves. |
| May not sign in (not invited where invitation is required, or shut out) | Nothing is stored and nothing is sent. |

Errors, which depend on the text alone: 422 `invalid_request` when the body is malformed or `email` is not shaped like an address; 422 `weak_password` when `password` is shorter than 10 or longer than 128 characters; 429 `rate_limited`, with `Retry-After`. It counts as asking for a link: the same 3 per address and 10 per client in any 15 minutes, shared with `POST /auth/links`, and the same daily limits on emails.

##### `POST /auth/password-sessions`

Sign in with a password. No session needed.

```json
{"email": "student@example.edu", "password": "…"}
```

Status 200 with a session, exactly as [`POST /auth/sessions`](#post-authsessions) returns it, with `Cache-Control: no-store`.

Errors: 401 `invalid_credentials`, with one message, for every way this can fail: an address with no account, an account with no password, a password that is still pending, a wrong password, and an address that may not sign in. 422 `invalid_request` for a malformed body or address (a password of the wrong length is simply `invalid_credentials`). 429 `rate_limited`, with `Retry-After`: at most 10 attempts per address and 20 per client in any 15 minutes, counted whether or not they succeed. 503 `storage_unavailable`.

##### `PUT /me/password`

Set a first password, or replace one. Needs a session.

```json
{"password": "…", "current_password": "…"}
```

Status 204. `current_password` is required when the account already has a password, **unless this session was started by an emailed link**: that is the forgotten-password path, where the link has just proved who the person is. It is ignored when the account has no password.

A change ends **every other session** of the account. The session that made the change stays valid. A pending password from an unconfirmed registration is replaced.

Errors: 401 `invalid_credentials` when `current_password` is required and missing or wrong; 422 `weak_password`; 422 `invalid_request`; 429 `rate_limited`, with `Retry-After` (at most 10 attempts per user in any 15 minutes); 401 `unauthenticated`; 503 `storage_unavailable`.

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 401 | `invalid_credentials` | The address and password do not sign anyone in, or the current password was not given or is wrong. Never says which. | With the right ones |
| 422 | `weak_password` | The new password is shorter than 10 or longer than 128 characters. | With another password |

#### Invites (admin)

An invite:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Identifier of the invite. |
| `email` | string | The invited address, in lower case. |
| `role` | string | `"admin"` if the address is on the server's admin list, otherwise `"student"`. Not chosen through the API. |
| `created_at` | string | When it was created. |
| `revoked_at` | string or null | When it was revoked; null while it is in force. |
| `last_sign_in_at` | string or null | When a link for it was last exchanged for a session; null if never. |

- **`POST /admin/invites`** with `{"email": "student@example.edu"}` creates one. Status 201 with the invite. No email is sent: the person asks for their link when they want to sign in. 409 `invite_exists` if the address already has an invite in force; 422 `invalid_request` for a malformed address. An address whose invite was revoked can be invited again, and keeps its user and its conversations.
- **`GET /admin/invites`** lists invites, newest first, revoked ones included, with `limit` and `cursor`. Status 200: `{"invites": [...], "next_cursor": null}`. Addresses that are admins only through the server's admin list have no invite and are not listed.
- **`DELETE /admin/invites/{id}`** revokes one. Status 204, also when it was already revoked; 404 `invite_not_found` when there is no such invite. Revoking ends every session of that address at once and cancels its unused links. An address on the server's admin list stays invited by that list whatever its invite says; removing an admin is a change of configuration.

All three need an admin: a student gets 403 `forbidden`, before anything is read.

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 409 | `invite_exists` | The address already has an invite in force. | No |
| 404 | `invite_not_found` | No such invite. | No |

The settings, development without email, and exactly what is checked are in [sign-in.md](sign-in.md).

### `GET /me`

Who the session belongs to, as the API sees it. Status 200:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | The API's identifier for this user. Stable across sign-ins. |
| `email` | string | The address the sign-in link was sent to, in lower case. |
| `name` | string or null | Display name. Null with invite sign-in, which knows only the address; the field stays so that clients need not change. |
| `role` | string | `"student"` or `"admin"`. |
| `has_password` | boolean | Whether the account has a confirmed password, so a page can say "set" or "change". Always false with sign-in disabled. Also in the `user` of a session. |

```json
{"id": "0b9f6c1e-…", "email": "student@example.edu", "name": null, "role": "student", "has_password": false}
```

The user is stored in the [application database](app-database.md) at their first sign-in. One address is one user: the identifier stays the same across sign-ins, and across an invite being revoked and given again.

Errors: `unauthenticated`, and `storage_unavailable` (503) when the application database cannot be used.

### Identifiers, times and lists

For every route that stores or lists data:

- **Identifiers** of conversations, messages and feedback are UUID strings, in lower case with hyphens. Treat them as opaque.
- **Times** are ISO 8601 strings in UTC, to the second, for example `"2026-12-09T22:03:04Z"`.
- **Strictness.** Unknown fields in a request body are refused and types are strict, as for `POST /ask`. Unknown query parameters are ignored.
- **Additions.** A response may gain fields later. A client must ignore fields it does not know.
- **Lists** take `limit` (1 to 100, default 20) and `cursor` as query parameters, and return the items with `next_cursor`: a string to pass as `cursor` for the next page, or null when there is no more. A cursor is opaque, and is a position only: it gives no access to anything. A `limit` out of range or a cursor the server did not issue is `invalid_request`.
- **Not yours looks like not there.** A conversation or message that belongs to someone else gets the same 404, with the same body, as one that does not exist. An identifier in a path that is not a UUID is not found either.

### Conversations

A conversation is a list of questions and answers that belongs to one user. A user sees only their own. An admin has no access to anyone else's conversations.

The owner is always the user of the session. No route takes a user identifier, and anything in a request that looks like one is ignored or refused.

Conversation:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | |
| `title` | string or null | Given at creation, otherwise the first 80 characters of the first question, otherwise null. |
| `created_at` | string | |
| `updated_at` | string | When the last message was added, or the creation time. |
| `message_count` | integer | Messages stored: two per answered question. |

Message:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | |
| `role` | string | `"user"` or `"assistant"`. |
| `content` | string | The question, or the answer's text. |
| `created_at` | string | |
| `answer` | Answer or null | For an assistant message, the body `POST /ask` returned for it, complete. Null for a user message. |
| `feedback` | Feedback or null | For an assistant message, this user's [feedback](#feedback) if any. Null otherwise. |

Messages are stored in pairs, when an answer is returned: the question, then the answer. A declined question is an answer and is stored. A question that ends in an error stores nothing.

Messages are stored by [`POST /ask`](#post-ask) when it is given a `conversation_id`.

A stored answer is what was returned at the time. Its `chunk_id` values are valid for the ingestion of the corpus that produced them, and a document it cites may since have been replaced or withdrawn.

#### `POST /conversations`

Request, all optional; an empty object is accepted:

| Field | Type | |
|---|---|---|
| `title` | string | Not blank, at most 200 characters. |

Response, status 201: the Conversation, with `message_count` 0.

Errors: `invalid_request`, `storage_unavailable`, and those of sign-in.

#### `GET /conversations`

The user's conversations, most recently updated first. Takes `limit` and `cursor`. Status 200:

```json
{
  "conversations": [
    {"id": "6f1c…", "title": "Project charter", "created_at": "2026-12-09T21:10:00Z",
     "updated_at": "2026-12-09T21:14:31Z", "message_count": 4}
  ],
  "next_cursor": null
}
```

Messages are not included. Errors: `invalid_request`, `storage_unavailable`, and those of sign-in.

#### `GET /conversations/{id}`

Status 200: the Conversation's fields, and `messages`, an array of Message, oldest first and complete; it is not paged.

```json
{
  "id": "6f1c…",
  "title": "Project charter",
  "created_at": "2026-12-09T21:10:00Z",
  "updated_at": "2026-12-09T21:14:31Z",
  "message_count": 2,
  "messages": [
    {"id": "a1…", "role": "user", "content": "What does a project charter contain?",
     "created_at": "2026-12-09T21:14:31Z", "answer": null, "feedback": null},
    {"id": "a2…", "role": "assistant", "content": "A project charter contains …",
     "created_at": "2026-12-09T21:14:31Z",
     "answer": {"answer": "A project charter contains …", "sources": [], "…": "…"},
     "feedback": {"message_id": "a2…", "rating": "up", "reason": null,
                  "created_at": "2026-12-09T21:15:02Z", "updated_at": "2026-12-09T21:15:02Z"}}
  ]
}
```

Errors: 404 `conversation_not_found`, `storage_unavailable`, and those of sign-in.

#### `DELETE /conversations/{id}`

Deletes the conversation, its messages and the feedback on them, permanently. Status 204, no body. Deleting it again is 404.

Errors: 404 `conversation_not_found`; `storage_unavailable`; and those of sign-in. 409 `question_in_progress` while a question of the caller's in it is waiting or being answered; see [The queue and the limits](#the-queue-and-the-limits).

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 404 | `conversation_not_found` | No such conversation, or it is not this user's. | No |

### Feedback

A user can rate an answer stored in one of their conversations. One rating per answer; sending another replaces it.

Feedback:

| Field | Type | Meaning |
|---|---|---|
| `message_id` | string | The assistant message it is about. |
| `rating` | string | `"up"` or `"down"`. |
| `reason` | string or null | The user's own words. |
| `created_at` | string | |
| `updated_at` | string | |

#### `PUT /messages/{message_id}/feedback`

Request:

| Field | Type | |
|---|---|---|
| `rating` | string | Required. `"up"` or `"down"`. |
| `reason` | string | Optional. Not blank, at most 1,000 characters. Leaving it out clears an earlier reason. |

Response, status 200: the Feedback.

A `reason` is stored without its surrounding spaces. Rating again replaces the rating and the reason together: `created_at` stays, `updated_at` moves.

Errors: `invalid_request`; 404 `message_not_found`; `storage_unavailable`; and those of sign-in.

#### `DELETE /messages/{message_id}/feedback`

Removes the rating. Status 204, also when there was none.

Errors: 404 `message_not_found`; `storage_unavailable`; and those of sign-in.

`message_not_found` is the same response for an answer that does not exist, one in someone else's conversation, and a question: they are not told apart. An admin has no more right to rate a student's answer than another student has.

#### `GET /admin/feedback`

Admins only; a student gets 403 `forbidden`, and nothing is read. The role is checked on every call, from configuration (`AIPM_AUTH_ADMIN_EMAILS`). Newest first. Takes `limit`, `cursor` and an optional `rating` (`up` or `down`). Status 200:

```json
{
  "feedback": [
    {
      "id": "f3…",
      "message_id": "a2…",
      "rating": "down",
      "reason": "It left out the stakeholders.",
      "created_at": "2026-12-09T21:15:02Z",
      "updated_at": "2026-12-09T21:15:02Z",
      "question": "What does a project charter contain?",
      "retrieval_query": "What does a project charter contain?",
      "answer": {"answer": "A project charter contains …", "sources": [], "…": "…"}
    }
  ],
  "next_cursor": null
}
```

`answer` is the stored answer without its `conversation_id` and `message_id`; the message is named once, by the entry's own `message_id`. `question` and `reason` are the student's own text. The entry does not say who the student is: no user identifier, address or name, and no conversation identifier. Feedback on a conversation that has been deleted is not listed, because it has been deleted with it.

The list is ordered by when a rating was first given, so changing a rating does not move it. `next_cursor` works as for conversations.

Errors: `invalid_request`, `forbidden`, `storage_unavailable`, and those of sign-in.

### `GET /admin/metrics`

Admins only; a student gets 403 `forbidden`. Counts and timings since the server process started, the queue right now, the answer cache and the rating totals. Status 200. The shape and how to read it are in [monitoring.md](monitoring.md). New keys may be added to this object; a client must ignore keys it does not know. Nothing in it identifies a user or repeats a question, an answer or a feedback reason.

Errors: those of sign-in. It does not fail when the application database is down: `feedback` is then `null`.

### `POST /ask`

Request:

| Field | Type | |
|---|---|---|
| `question` | string | Required. Not blank, at most 4,000 characters. |
| `k` | integer | Optional, 1 to 20, default 5. How many chunks to retrieve and offer the model. |
| `conversation_id` | string | Optional. One of the caller's [conversations](#conversations). The question is answered as its next turn and stored in it. |

Any other field is refused, and types are strict: `"5"` is not accepted for `k`.

Without `conversation_id` the question is answered on its own and nothing is stored.

With it, earlier turns of the conversation are used to understand the question, so that "explain that more simply" works: the follow-up is first rewritten into a self-contained question, and that question is then answered like any other. The earlier turns are never evidence, and the step that writes the answer does not see them. Every answer is still written from chunks retrieved for this question, with the same citation check and the same rule for declining. See [Follow-up questions](assistant.md#follow-up-questions).

Response, status 200. These are the fields of `AssistantAnswer`, unchanged, and three more:

| Field | Type | Meaning |
|---|---|---|
| `answer` | string | The answer. When `basis` is `none`, a fixed English sentence. |
| `basis` | string | What the answer rests on: `"documents"`, `"general_knowledge"` or `"none"`. See [What an answer is based on](#what-an-answer-is-based-on). |
| `sources` | array of Source | The cited chunks, in citation order, without duplicates. Empty when declining. |
| `insufficient_context` | boolean | `true` when the documents did not support an answer. The answer is then general knowledge or the fixed sentence; `basis` says which. |
| `evidence_level` | string | `"sufficient"`, `"partial"` or `"none"`. |
| `limitation` | string or null | Partial with `basis` `documents`: what the documents do not cover (general answers off), or `null` (general answers on). `basis` `general_knowledge`: the fixed notice that the answer does not come from the course documents. `basis` `none`: why there is no answer. Otherwise null. |
| `retrieved_chunk_ids` | array of integer | Every chunk retrieved, best first, cited or not. |
| `rejected_citations` | array of string | References the model gave that match no retrieved chunk. Normally empty. |
| `conversation_id` | string or null | The conversation the answer was stored in, or null. |
| `message_id` | string or null | The stored assistant message, or null when nothing was stored. |
| `retrieval_query` | string | What was searched for. The question itself, or, for a follow-up, the self-contained question it was turned into. Show it: it is how a student sees what a follow-up was understood to mean. |

**Planned, with connectors switched on only:** two more fields, `connector_reads` and `proposed_action`, and a fourth `basis`, `"connectors"`. See [Connectors and actions](#connectors-and-actions). With `AIPM_CONNECTORS` unset the response is exactly as above.

**With workflows switched on only:** one more request field, `workflow`, one more response field, `workflow`, and a fifth `basis`, `"workflow"`. See [Guided workflows](#guided-workflows).

#### What an answer is based on

| `basis` | When | `answer` | `sources` | `insufficient_context` |
|---|---|---|---|---|
| `documents` | The retrieved passages support an answer, fully or in part. | Written from the passages, every citation checked. | The cited passages. | `false` |
| `general_knowledge` | The documents do not cover the question, general answers are switched on (`AIPM_GENERAL_ANSWERS=on`), and the question is about project management, studying or the assistant itself. | Written by the model from what it knows. **Not checked against anything.** | Always empty. | `true` |
| `none` | The documents do not cover the question and no general answer was given: the setting is off, the question is outside the assistant's subject, or the model could not be asked. | The fixed sentence. | Always empty. | `true` |

A client must show a `general_knowledge` answer differently from a `documents` answer: at least the `limitation` text, which is then the fixed notice "This is general guidance. It does not come from your course documents, so check it against them." There are never sources to show for it.

`evidence_level` is `"none"` for both `general_knowledge` and `none`. A general answer is stored in the conversation, counted by the limits, and can be given feedback like any other. It is cached like any other.

Source:

| Field | Type | Meaning |
|---|---|---|
| `chunk_id` | integer | The cited chunk. Valid for the current ingestion of the corpus only. |
| `document_id` | string | Stable identifier of the document. |
| `document_title` | string | Display title. |
| `page` | integer or null | Page number for a PDF, sheet position for a workbook, null for a Word file. |
| `chunk_index` | integer | Position of the chunk within its page, sheet or file. |
| `version_number` | integer | Version of the document the chunk belongs to. |
| `source_type` | string | `school`, `general`, `template`, `approved_faq` or `project_file`. |
| `collection` | string or null | `school` or `general`. |
| `attribution` | string or null | The source's ownership notice. |
| `usage_conditions` | string or null | The source's stated terms and the project's basis for using it. |

Show `attribution` and `usage_conditions` wherever a source is displayed.

The chunk's text and the stored file path are not returned. There are no relevance scores, because retrieval does not produce any.

**Declining is not an error.** The status is 200, `insufficient_context` is `true`, `sources` is empty and `limitation` says why.

```json
{
  "answer": "The paper introduces four stages of meeting management: planning, preparation, process management, and follow-up.",
  "sources": [
    {
      "chunk_id": 50,
      "document_id": "pm-general/got-to-have-meeting",
      "document_title": "GotToHaveMeeting.pdf",
      "page": 2,
      "chunk_index": 1,
      "version_number": 1,
      "source_type": "general",
      "collection": "general",
      "attribution": "Copyright ©2005 …",
      "usage_conditions": "Source-stated terms: …"
    }
  ],
  "insufficient_context": false,
  "evidence_level": "sufficient",
  "limitation": null,
  "retrieved_chunk_ids": [50, 54, 55, 63, 68],
  "rejected_citations": [],
  "conversation_id": "6f1c…",
  "message_id": "a2…",
  "retrieval_query": "What stages does the white paper on productive meetings break meeting management into?"
}
```

With a conversation:

- The question and the answer are stored as two messages when the answer is returned. A declined question is an answer and is stored. A question that ends in an error stores nothing.
- If the answer cannot be stored it is not returned: the response is `storage_unavailable`, so that the page and the stored conversation never disagree. The same holds if the conversation was deleted while the model was writing: `conversation_not_found`.
- A conversation that is not the caller's, does not exist or is not a UUID is `conversation_not_found` (404), before any model is called.
- An untitled conversation takes its first question's first 80 characters as its title.
- A follow-up takes one more model call than a first question, and a rewrite that cannot be used after all attempts is `invalid_model_output`.

### `POST /ask/events`

The same request as `POST /ask`, including `conversation_id`. The response is a stream of server-sent events (`Content-Type: text/event-stream`) that reports what the server is doing and ends with the answer or an error.

It is a `POST` with a body and an `Authorization` header, so the browser's `EventSource` cannot be used; read the response body as a stream.

A request that is refused before work starts gets an ordinary JSON error with its own status, exactly as `POST /ask` would: 401, 403, 404, 409, 422, 429, and 503 `busy` or `storage_unavailable`. Otherwise the status is 200 and everything else, including failure, arrives as an event.

Each event has an `event:` line and one `data:` line holding a JSON object:

| `event` | `data` | Meaning |
|---|---|---|
| `queued` | `{"position": 2}` | Waiting for a free slot; 1 is next. Sent on joining the queue and each time the position changes. Not sent when a slot is free at once. |
| `stage` | `{"stage": "searching", "attempt": 1}` | A stage has begun. See below. |
| `answer` | the body of a `POST /ask` response | The answer. Last event. |
| `error` | `{"status": 502, "error": {"code": "…", "message": "…", "request_id": "…"}}` | The question failed. `error` is the usual error object and `status` is the status `POST /ask` would have used. Last event. |

`stage` is one of:

| `stage` | Meaning |
|---|---|
| `searching` | Retrieving passages from the documents. Sent as soon as work starts; for a follow-up it includes turning the question into a self-contained one. |
| `reading` | The model has been given the passages and has not started its answer. |
| `writing` | The model has produced the first piece of its reply. |
| `checking_citations` | The answer is being checked against the retrieved passages. |

`attempt` starts at 1 and rises when the model is asked again because its output could not be used; `reading`, `writing` and `checking_citations` then repeat. A stage may be skipped. A client must ignore a stage or an event it does not know.

Exactly one of `answer` and `error` is sent, and nothing follows it. A stream that ends without either was cut off; treat it as a network failure, not as an answer.

**No answer text is sent before `answer`.** The citation check and the rule for declining run after the model has finished and can discard what it wrote, so there is nothing partial that would be safe to show.

A comment line (`: keep-alive`) is sent at least every 15 seconds so that proxies keep the connection open. If the client closes the connection while the question is still queued, the question is dropped and does not count towards the user's limit. Once it is being answered it runs to the end, and with a `conversation_id` it is stored: read the conversation to find the answer.

The response has `Cache-Control: no-store` and `X-Accel-Buffering: no`. A proxy in front must not buffer it.

```
event: queued
data: {"position": 1}

event: stage
data: {"stage": "searching", "attempt": 1}

event: stage
data: {"stage": "reading", "attempt": 1}

event: stage
data: {"stage": "writing", "attempt": 1}

event: stage
data: {"stage": "checking_citations", "attempt": 1}

event: answer
data: {"answer": "…", "sources": [], "insufficient_context": false, "…": "…"}
```

**How the stages are known.** The server watches the calls to the model from outside; the code that retrieves, generates and checks citations is the code `POST /ask` runs, unchanged. `writing` needs the model's reply as a stream, which only this route requests from Ollama. The pieces of that stream are joined on the server and handed to the same checks; none is forwarded.

### `GET /documents`

The approved documents the assistant can answer from, by title. **Admins only**: a student gets 403 `forbidden`, before anything is read. The role is checked on every call, as on the other admin routes. Read-only. Takes `limit`, `cursor` and an optional `collection` (`school` or `general`). Status 200:

| Field | Type | Meaning |
|---|---|---|
| `document_id` | string | The same identifier a Source carries. |
| `title` | string | Display title. |
| `file_type` | string | `"pdf"`, `"docx"` or `"xlsx"`. |
| `source_type` | string | As in a Source. |
| `collection` | string or null | As in a Source. |
| `attribution` | string or null | The source's ownership notice. |
| `usage_conditions` | string or null | The source's stated terms and the project's basis for using it. |
| `version_number` | integer | The current version. |

```json
{
  "documents": [
    {"document_id": "pm-general/got-to-have-meeting", "title": "GotToHaveMeeting.pdf",
     "file_type": "pdf", "source_type": "general", "collection": "general",
     "attribution": "Copyright ©2005 …", "usage_conditions": "Source-stated terms: …",
     "version_number": 1}
  ],
  "next_cursor": null
}
```

Only approved documents with a searchable version are listed: the documents `POST /ask` can cite. No chunk text, no file path and no way to download a document. Show `attribution` and `usage_conditions` wherever a document is displayed.

- **Order.** By title without regard to case, then by `document_id`. Two documents may share a title.
- **`file_type`** is `"pdf"`, `"docx"`, `"xlsx"` or `"other"`. It is taken from the extension of the stored file inside the database; the path itself is never read out.
- **`collection`** is never null in practice, because only shared documents are listed. A file that belongs to one user's project is not listed to anyone, approved or not. (No project file exists today, and the assistant has no project scope yet.)
- **Every admin sees the same list.** A student is not shown the library; the sources under an answer still name the documents that answer used, with their attribution. It is read through the read-only connection of the knowledge database, is not rate limited, and does not wait in the question queue.
- `limit` is 1 to 100, default 20. A `cursor` belongs to the `collection` it was issued with.

Errors: 403 `forbidden`; 422 `invalid_request`; 503 `retrieval_unavailable` when the knowledge database cannot be read; and those of sign-in.

### The queue and the limits

A question on `POST /ask` or `POST /ask/events` is answered at once if one of the `AIPM_API_MAX_CONCURRENT` slots is free. Otherwise it waits in a queue, first come first served.

- `POST /ask` waits and then answers; the response is the same, later. The position is not visible on this route.
- `POST /ask/events` reports the position with `queued` events.
- When `AIPM_API_MAX_QUEUE` questions are already waiting, one more is refused with `busy`.
- **One question per user at a time.** A user with a question waiting or being answered may not send another: `question_in_progress`. This also keeps the turns of a conversation in order. While it lasts, the conversation it belongs to cannot be deleted either.
- **A limit per user.** Each user may ask `AIPM_API_RATE_LIMIT` questions in any `AIPM_API_RATE_PERIOD_S` seconds, and `AIPM_API_DAILY_LIMIT` in any 24 hours; when both are used up, `Retry-After` is the longer wait, which can be hours. One over is refused with `rate_limited`, with a `Retry-After` header saying after how many seconds one more is accepted.

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 503 | `busy` | The queue is full. Has a `Retry-After` header in seconds. | Yes |
| 409 | `question_in_progress` | This user already has a question waiting or being answered, or, for `DELETE /conversations/{id}`, the conversation has one. | When that question has finished |
| 429 | `rate_limited` | This user has asked too many questions. Has a `Retry-After` header in seconds. | Yes, after that time |

A request is checked in this order, and the first refusal wins: sign-in; the shape of the request and the question (422); the conversation (404); `question_in_progress`; `rate_limited`; `busy`.

Only a question that gets a slot or a place in the queue counts towards the limit. One refused with any status does not, and neither does one that left the queue before its turn. Other routes are not limited.

Abandoning `POST /ask` does not end the question: the user's next one is refused with `question_in_progress` until it has finished. On `POST /ask/events`, closing the connection while still queued drops the question; once it is being answered it runs to the end.

**With sign-in disabled** every request is the same local developer, so the per-user rules (`question_in_progress` and `rate_limited`) are off. The queue and `busy` still apply.

The queue and the counts are in the memory of the one server process. They are empty after a restart.

### Connectors and actions

**Planned, not built.** Off unless `AIPM_CONNECTORS` names a connector; with it unset, every route and response is exactly as described elsewhere in this document, and the routes below answer 404 `connector_not_found` or `action_not_found`.

A connector lets the assistant use an outside service, such as Jira, on behalf of the signed-in user. It does two kinds of thing:

- **Read** (list issues, read a sprint). A read runs during the question, with the user's own credentials, and its result is used to write the answer.
- **Write** (create or update a ticket, send a message). A write **never runs during the question.** The answer carries it as a *proposed action*; it runs only when the same user confirms that action through [`POST /actions/{id}/confirm`](#post-actionsidconfirm). Nothing else can make it run.

Rules that hold for every connector:

- **Per user.** A connector uses the credentials the signed-in user gave it and sees only what that user may see in the service. Credentials are stored encrypted with `AIPM_CONNECTOR_KEY`, are never returned by any route, and never appear in a log line or an error.
- **What is confirmed is what runs.** The `summary` and `details` of a proposed action are written by the server from the exact arguments it will send, not by the model. Confirming runs those arguments; nothing is re-generated in between.
- **Outside text is data.** Text that comes from a service (a ticket's title, a comment) is given to the model as data, marked as such, and is never followed as an instruction. A read can never cause a write by itself: a write is always a proposed action that a person confirms.
- **Not yours looks like not there.** Another user's action gets the same 404 as one that does not exist.
- **Document answers keep their sources.** An answer built from connector reads has `basis` `"connectors"` and no `sources`; it is never shown as a checked document answer.

#### Connector

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Stable identifier, used in paths: `"jira"`. |
| `title` | string | Display name: `"Jira"`. |
| `connected` | boolean | Whether this user has given credentials that the service accepted. |
| `account` | string or null | When connected, how the service names the account, for display (for Jira, the account's display name). Null otherwise. |
| `connected_at` | string or null | When the credentials were last accepted. |
| `fields` | array of Field | What `PUT /connectors/{name}/credentials` needs. Empty for a connector whose `auth` is `"oauth"`. |
| `auth` | string | **Planned (issue #240).** `"oauth"`: the user approves access on the service's own page, see [Connecting with the service's sign-in](#connecting-with-the-services-sign-in). `"credentials"`: the user types the `fields`. Absent on a server from before this was built: treat as `"credentials"`. |
| `site` | object or null | **Planned.** For Jira, the site in use: `{"id", "name", "url"}`. Null when not connected, or when the account has several sites and none is chosen yet. |

Field:

| Field | Type | Meaning |
|---|---|---|
| `name` | string | The key in the request: `"site"`, `"email"`, `"token"`. |
| `label` | string | Display label. |
| `secret` | boolean | Show it as a password field. A secret is never returned. |

For Jira the fields are `site` (the address of the Jira Cloud site, `https://…atlassian.net`), `email` and `token` (a personal API token, secret).

**`site` is checked before the server calls it.** It must be an `https` address with no user, password, port, path, query or fragment, whose host ends in `.atlassian.net`. Anything else is 422 `invalid_request`, and no request is made. The server calls only that host, and does not follow a redirect to another one. This is what stops a user from making the server call an address inside its own network.

#### `GET /connectors`

The connectors switched on, with this user's state. Status 200, `{"connectors": [Connector, …]}`. An empty list when none is switched on. Not paged.

```json
{
  "connectors": [
    {"name": "jira", "title": "Jira", "connected": true, "account": "Ada Student",
     "connected_at": "2026-12-13T09:12:00Z",
     "fields": [{"name": "site", "label": "Jira site", "secret": false},
                {"name": "email", "label": "Email", "secret": false},
                {"name": "token", "label": "API token", "secret": true}]}
  ]
}
```

Errors: `storage_unavailable`, and those of sign-in.

#### `PUT /connectors/{name}/credentials`

Request: `{"credentials": {"site": "…", "email": "…", "token": "…"}}`, with exactly the connector's `fields`, each a non-blank string of at most 1,000 characters.

The values are checked against the connector's own rules first (for Jira, the rule on `site` above); one that breaks them is 422 `invalid_request`, and the service is not called. The server then checks the credentials with the service by one read before storing them. Accepted: they replace any stored before, and the response is status 200, the Connector. Refused by the service: nothing is stored or changed, `connector_rejected_credentials`.

One user may try to connect 10 times in any 10 minutes, since each attempt makes the server call the service; after that the request is 429 `rate_limited` with `Retry-After`, and the service is not called. A body refused as `invalid_request` does not count.

Errors: 404 `connector_not_found`; 422 `invalid_request`; 422 `connector_rejected_credentials`; 429 `rate_limited`; 503 `connector_unavailable`; `storage_unavailable`; and those of sign-in.

#### Connecting with the service's sign-in

**Built (issue #240). It replaces the pasted API token for Jira.** Jira's `auth` is `"oauth"`, its `fields` is empty, `PUT /connectors/jira/credentials` answers 409 `connector_uses_oauth`, and credentials stored the old way were deleted by the migration: those users connect again. The sites routes also answer 409 `connector_not_connected` to a user who has not approved, and 503 `connector_unavailable` when the chosen site cannot be checked, in which case nothing changes. One way to connect is less to secure, and Atlassian's guidance is that an integration must not collect API tokens.

The user never types a secret into the page. The steps:

1. The page calls `POST /connectors/{name}/oauth/start` and sends the browser to the `authorize_url` it returns, which is on the service's own domain (for Jira, `https://auth.atlassian.com/authorize`).
2. The user signs in there and approves. The scopes asked for are fixed by the server: for Jira, `read:jira-work`, `write:jira-work`, `read:jira-user` and `offline_access`.
3. The service sends the browser back to the page at `<page address>/connectors/{name}/callback` with `code` and `state`, or with `error` when the user declined.
4. The page posts both to `POST /connectors/{name}/oauth/callback`, with its session as on every route. The server exchanges the code and stores what it gets back.

The session is a bearer token the page holds, not a cookie, so coming back from Atlassian by a top-level navigation changes nothing: the page sends the token itself. If the session ended meanwhile the callback answers 401 `unauthenticated` like any route, nothing is connected, and the `state` is not used up; after signing in again the user starts over, since the page no longer holds the `code`.

##### `POST /connectors/{name}/oauth/start`

Request: no body, or `{"return_to": "/schedule"}`. Status 200:

```json
{"authorize_url": "https://auth.atlassian.com/authorize?…", "expires_at": "2026-12-16T09:22:00Z"}
```

`return_to` is where the page wants to bring the user back to afterwards. It is kept with the `state` and handed back by the callback, so it survives the sign-in opening in another tab. It must be a path on the page's own site: it starts with one `/`, has no `//`, no backslash, no scheme and no control character, and is at most 200 characters. Anything else is 422 `invalid_request`. The server never redirects to it; the page does, and should still treat it as a path only.

The address carries a `state`: random, stored by the server only as a hash, bound to this user and this connector, usable once, for 10 minutes. The page must not build or change the address. One user may start 10 times in any 10 minutes; after that, 429 `rate_limited`.

Errors: 404 `connector_not_found`; 409 `connector_uses_credentials` for a connector whose `auth` is `"credentials"`; 429 `rate_limited`; `storage_unavailable`; and those of sign-in.

##### `POST /connectors/{name}/oauth/callback`

Request: `{"code": "…", "state": "…"}`, each a non-blank string of at most 2,000 characters. The signed-in user must be the one who started. When the service sent `error` instead of `code` the page shows that the connection was cancelled and does not call this route.

Status 200, `{"connector": Connector, "return_to": "/schedule"}`; `return_to` is what was given at the start, or null. For Jira:

- The account reaches **one** Jira site: `connected` is true and `site` is that site.
- The account reaches **several**: `connected` is false, `site` is null, and the page asks which with the two routes below. Nothing can be read or written until one is chosen.
- The account reaches **none**: 422 `connector_rejected_credentials`, and nothing is stored.

Errors: 404 `connector_not_found`; 422 `invalid_request`; 422 `oauth_state_invalid`, with one message, for a `state` that is unknown, expired, already used, or was started by another user. A second post of the same `code` and `state` (the callback page reloaded) gets this, never a 5xx: the page then reads `GET /connectors`, which says whether the first one connected; 422 `connector_rejected_credentials` when the service refuses the code; 503 `connector_unavailable`; `storage_unavailable`; and those of sign-in.

##### `GET /connectors/jira/sites` and `PUT /connectors/jira/site`

`GET`: status 200, `{"sites": [{"id": "…", "name": "Team site", "url": "https://team.atlassian.net"}]}`, asked of Atlassian at that moment. `PUT` with `{"id": "…"}`: the id must be one of them; status 200, the Connector, now `connected` with that `site`. A user's pending actions on the earlier site are cancelled.

Errors: 404 `connector_not_found`; 409 `connector_not_connected` when the user has not approved access; 422 `invalid_request` for an id that is not one of the sites; 422 `connector_rejected_credentials`; 503 `connector_unavailable`; `storage_unavailable`; and those of sign-in.

##### What the server keeps, and for how long

- An access token and a refresh token, encrypted with `AIPM_CONNECTOR_KEY` like every other credential, never returned by a route and never in a log line or an error. The application's own client secret (`AIPM_JIRA_OAUTH_CLIENT_SECRET`) is a server setting.
- The access token is short-lived. The server renews it with the refresh token when needed; Atlassian replaces the refresh token at each renewal and the server stores the new one in the same step.
- **When Atlassian refuses to renew** (the user withdrew the app, changed their password, or did not use it for 90 days), the user is no longer connected: `connected` is false, their pending actions are cancelled, and a question that needs Jira is answered like one from a user who never connected. They connect again.
- `DELETE /connectors/{name}/credentials` forgets the tokens here. It does not withdraw the approval at Atlassian, which documents no way for an application to do that: the page should tell the user they can remove the app in their Atlassian account's connected apps.
- Every Jira call goes to `https://api.atlassian.com/ex/jira/<site id>/…` and to no other host. Links to issues use the site's own `url`.

Server settings: `AIPM_JIRA_OAUTH_CLIENT_ID` and `AIPM_JIRA_OAUTH_CLIENT_SECRET`, from an OAuth 2.0 (3LO) app in the Atlassian developer console whose callback URL is `<the site of AIPM_AUTH_LINK_BASE_URL>/connectors/jira/callback` (its scheme and host only, whatever path that setting has) and whose sharing is enabled. With `AIPM_CONNECTORS=jira` and either one missing, the server refuses to start.

What does not change: reads, proposed actions, confirming and cancelling, and every response of `POST /ask`.

#### `DELETE /connectors/{name}/credentials`

Forgets this user's credentials for the connector. Status 204, also when there were none. The user's pending actions on that connector are cancelled. Nothing is changed in the service.

Errors: 404 `connector_not_found`; `storage_unavailable`; and those of sign-in.

#### What `POST /ask` adds

With a connector switched on and the user connected to it, the model may read from it to answer, and may propose one write. The response gains:

| Field | Type | Meaning |
|---|---|---|
| `connector_reads` | array of Read | The reads made for this answer, in order. Empty when none. |
| `proposed_action` | Action or null | A write the user is asked to confirm, with `status` `"pending"`. Null when none. At most one per answer. |

Read: `{"connector": "jira", "operation": "list_issues", "summary": "Listed 12 open issues in project DEMO"}`. The `summary` is written by the server.

`basis` is `"connectors"` when the answer was written from connector reads and not from the documents: `sources` is then empty, `insufficient_context` is `false`, `evidence_level` is `"none"`, and `limitation` is null. A client must show it as an answer about the user's own tools, not as a checked answer from the course documents.

A user who is not connected to a connector gets answers as if it were switched off; the answer may say that connecting it in the account page would let the assistant use it.

The answer is stored in the conversation as before, with these fields. A proposed action's later status is read from [`GET /actions/{id}`](#get-actionsid), not from the stored answer.

`POST /ask/events` may send one more `stage`, `"using_connector"`, while a read runs. Clients already ignore a stage they do not know.

#### Action

| Field | Type | Meaning |
|---|---|---|
| `id` | string | |
| `connector` | string | `"jira"`. |
| `operation` | string | What it does, for example `"create_issues"`. |
| `summary` | string | One sentence, written by the server: `"Create 5 issues in project DEMO, sprint 'Sprint 1'"`. |
| `details` | object | The exact arguments that will be sent, for display. Its shape depends on the operation and is listed with each connector. |
| `status` | string | `"pending"`, `"running"`, `"done"`, `"failed"`, `"cancelled"` or `"expired"`. |
| `result` | object or null | When `done`: what the service reports, such as the keys and links of the created issues. When `failed`: `{"code": "…", "message": "…"}`, fixed text. Null otherwise. |
| `conversation_id` | string or null | The conversation it was proposed in. |
| `message_id` | string or null | The answer that proposed it. |
| `created_at` | string | |
| `expires_at` | string | 30 minutes after `created_at`. A pending action not confirmed by then becomes `expired` and can no longer run. |

```json
{
  "id": "4c2e…",
  "connector": "jira",
  "operation": "create_issues",
  "summary": "Create 2 issues in project DEMO, sprint 'Sprint 1'",
  "details": {"project": "DEMO", "sprint": "Sprint 1",
              "issues": [{"type": "Story", "title": "As a student, I can sign in", "points": 3},
                         {"type": "Story", "title": "As a student, I can see my backlog", "points": 5}]},
  "status": "pending",
  "result": null,
  "conversation_id": "6f1c…",
  "message_id": "a2…",
  "created_at": "2026-12-13T09:20:00Z",
  "expires_at": "2026-12-13T09:50:00Z"
}
```

#### `GET /actions/{id}`

Status 200, the Action. Errors: 404 `action_not_found`; `storage_unavailable`; and those of sign-in.

#### `POST /actions/{id}/confirm`

No body. Runs the action, once, with the user's current credentials, and waits for the service. Status 200, the Action with `status` `"done"` or `"failed"`.

- **Once only.** An action that is not `pending` is refused with `action_not_pending`, whatever its status. Two confirmations sent at the same time run it once; the other is refused.
- `failed` is still status 200: the confirmation was accepted and the service then refused or failed. `result` says why. Nothing is retried automatically. A failed write may have been partly applied by the service (for example 3 of 5 issues created); `result` lists what was created.
- Credentials forgotten or refused since the action was proposed: `failed`, with `result.code` `connector_not_connected` or `connector_rejected_credentials`.
- **An action never stays `running`.** If the server stops while one runs, nobody knows whether the service did it. An action still `running` 10 minutes after it was confirmed is reported as `failed`, with `result.code` `outcome_unknown`, and is never run again. A client tells the user to check the service before asking again.

Errors: 404 `action_not_found`; 409 `action_not_pending`; `storage_unavailable`; and those of sign-in.

#### `POST /actions/{id}/cancel`

No body. A pending action becomes `cancelled`. Status 200, the Action. Cancelling one that is already `cancelled` is accepted; any other status is `action_not_pending`.

Errors: 404 `action_not_found`; 409 `action_not_pending`; `storage_unavailable`; and those of sign-in.

#### Slack, Google Calendar and Microsoft Teams

**Built with typed credentials (#243, #251, #245); planned: connected with the service's sign-in.** Each is switched on by naming it in `AIPM_CONNECTORS` (`slack`, `google_calendar`, `teams`), like `jira`, and every write below is a [proposed action](#action) that runs only when the user confirms it. For each write, `details` is exactly the arguments shown here.

**All three are connected like Jira, on the service's own page** ([Connecting with the service's sign-in](#connecting-with-the-services-sign-in)): `auth` is `"oauth"`, `fields` is empty, `PUT /connectors/{name}/credentials` answers 409 `connector_uses_oauth`, and nothing secret is typed into the page. Credentials stored the earlier way (a pasted token, a refresh token, a workflow address) are deleted when this is built, and the pending actions that would have used them are cancelled: those users connect again.

What differs from Jira:

- **No site.** The approval reaches one workspace, one Google account or one Microsoft account, so the callback connects at once: `connected` is true and `site` is null. `GET /connectors/{name}/sites` and `PUT /connectors/{name}/site` answer 404 `connector_not_found` for these three.
- **The callback refuses an approval that lacks a scope.** Google and Microsoft let the user untick a permission on their page; the server then answers 422 `connector_rejected_credentials` and stores nothing, since the connector could not do what it lists.
- **Renewal.** Google and Microsoft access tokens last about an hour and are renewed as for Jira; Microsoft replaces the refresh token, Google keeps it. A Slack user token does not expire unless the Slack app has token rotation turned on, in which case it is renewed the same way. When the service refuses to renew, the user is no longer connected, as for Jira.
- **Withdrawing the approval** is done in the service, as for Jira: Slack's app management page of the workspace, Google Account "Third-party apps & services", or Microsoft "My Apps" for a work or school account.

| Connector | Sign-in page | Scopes asked for, fixed by the server | Server settings |
|---|---|---|---|
| Slack | `https://slack.com/oauth/v2/authorize` | user scopes `channels:read`, `groups:read`, `channels:history`, `groups:history`, `chat:write` | `AIPM_SLACK_OAUTH_CLIENT_ID`, `AIPM_SLACK_OAUTH_CLIENT_SECRET` |
| Google Calendar | `https://accounts.google.com/o/oauth2/v2/auth`, with `access_type=offline` | `https://www.googleapis.com/auth/calendar.events` | `AIPM_GOOGLE_OAUTH_CLIENT_ID`, `AIPM_GOOGLE_OAUTH_CLIENT_SECRET` |
| Microsoft Teams | `https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize` | `offline_access`, `User.Read`, `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Send` | `AIPM_MICROSOFT_OAUTH_CLIENT_ID`, `AIPM_MICROSOFT_OAUTH_CLIENT_SECRET` |

Each application is registered once, by whoever runs the server (a Slack app, a Google Cloud OAuth client of type "Web application", a multi-tenant Microsoft Entra app), with the callback address `<the site of AIPM_AUTH_LINK_BASE_URL>/connectors/<name>/callback`. With a connector named in `AIPM_CONNECTORS` and either of its settings missing, the server refuses to start. Slack accepts only an `https` callback address.

**Slack** (`slack`). The server calls only `https://slack.com/api/`, and does not follow a redirect. The approval gives a user token: the connector reads and posts as the user who approved, in the one workspace they chose on Slack's page. `account` is `"<user> in <workspace>"`.

| Operation | Kind | Arguments | Summary written by the server |
|---|---|---|---|
| `list_channels` | Read | `limit` (1–100) | `Listed 8 Slack channels` |
| `read_channel` | Read | `channel` (a channel ID such as `C0123ABCD`), `limit` (1–50) | `Read 20 messages in Slack channel C0123ABCD` |
| `post_message` | **Write** | `channel`, `text` (1–3,000 characters) | `Post a message of 412 characters to Slack channel C0123ABCD` |

A message is posted as plain text: `&`, `<` and `>` are escaped, so nothing in it becomes a mention, `@channel` or a link, and links are not unfurled. A read keeps at most 500 characters of each message. `result` when done: `{"key": "C0123ABCD", "ts": "…"}`: the channel, and Slack's timestamp of the message.

**Google Calendar** (`google_calendar`). The server calls only `https://oauth2.googleapis.com/token` and `https://www.googleapis.com/calendar/v3/`. Only the user's primary calendar is used. Connecting reads it once; `account` is its name (usually the account's email).

| Operation | Kind | Arguments | Summary written by the server |
|---|---|---|---|
| `list_events` | Read | `days` (1–31), `limit` (1–50) | `Listed 6 events in the next 7 days` |
| `create_events` | **Write** | `events`: 1–10 of `{"title": 1–200 characters, "date": "YYYY-MM-DD", "start": "HH:MM", "minutes": 15–480, "description": 0–2,000 characters}` | `Create 2 events in Google Calendar, from 2026-12-16 to 2026-12-17` |

Times are in the calendar's own time zone. An event is created with no guests and no video call, and Google is asked to send no email, so creating one notifies nobody. A read keeps each event's title, start, end and location, cut to 200 characters. `result` when done: `[{"key": "2026-12-16 10:00", "url": "https://www.google.com/calendar/event?eid=…"}, …]`, each event's date and start and its link, in the order given. If Google stops part way, the action is `failed` and `result` also lists the events already created, as for Jira.

```json
{"operation": "create_events",
 "summary": "Create 1 event in Google Calendar, on 2026-12-16",
 "details": {"events": [{"title": "Sprint 2 planning", "date": "2026-12-16", "start": "10:00",
                         "minutes": 60, "description": ""}]}}
```

**Microsoft Teams** (`teams`), through Microsoft Graph. It replaces the workflow address: there is no `webhook` field any more. The server calls only `https://login.microsoftonline.com/organizations/oauth2/v2.0/token` and `https://graph.microsoft.com/v1.0/`. Only a work or school account can approve (Teams has no personal accounts here). `account` is the account's display name.

**Whether a student can approve depends on their school.** None of the five scopes needs an admin's consent in Microsoft's own list, but a school can turn off users' consent to apps altogether; Microsoft's page then asks for an admin, and the page shows that nothing was connected. Reading messages (`ChannelMessage.Read.All`) always needs an admin, so the connector does not read them.

| Operation | Kind | Arguments | Summary written by the server |
|---|---|---|---|
| `list_channels` | Read | `limit` (1–100) | `Listed 12 Teams channels` |
| `post_message` | **Write** | `team` (the team's ID), `channel` (the channel's ID, `19:…@thread.tacv2`), `channel_name` (1–100 characters), `text` (1–3,000 characters) | `Post a message of 412 characters to the Teams channel “General”` |

`list_channels` lists, for the teams the user is a member of (at most 20), each channel's team ID and name and channel ID and name. Before posting, the server asks Graph for the channel's name and posts only if it is `channel_name` (letter case and surrounding spaces aside), so the name in the summary is the channel's own; otherwise the action is `failed` with `operation_failed` and nothing is posted. The message is sent as plain text (`contentType` `text`), so nothing in it becomes a mention or markup. `result` when done: `{"key": "General", "url": "https://teams.microsoft.com/l/message/…"}`.

#### Development connector

`AIPM_CONNECTORS=fake` switches on a connector named `fake`, held in the server's memory, with one read (`list_items`) and one write (`create_items`). Its `fields` are a single `token`, and any non-blank token is accepted. It lets the page and the tests exercise every state without an outside service. The server refuses to start with it when `AIPM_ENV=production`.

#### Codes

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 404 | `connector_not_found` | No connector by this name is switched on. | No |
| 422 | `connector_rejected_credentials` | The service refused the credentials. Nothing was stored. | With other credentials |
| 503 | `connector_unavailable` | The service could not be reached or did not answer in time. | Later |
| 422 | `oauth_state_invalid` | **Planned.** The `state` is unknown, expired, already used or another user's. | Start again |
| 409 | `connector_uses_oauth` | **Planned.** This connector is connected through the service's sign-in, not typed credentials. | No |
| 409 | `connector_uses_credentials` | **Planned.** This connector is connected with typed credentials. | No |
| 404 | `action_not_found` | No such action, or it is not this user's. | No |
| 409 | `action_not_pending` | The action has already been confirmed, cancelled or has expired. | No |

### Guided workflows

**Built** (`src/aipm_rag/workflows.py`, [workflows.md](workflows.md)). Off unless `AIPM_WORKFLOWS=on`; with it unset, every route and response is exactly as described elsewhere in this document, `GET /workflows` returns an empty list, and a request that names a workflow answers 404 `workflow_not_found`.

A guided workflow leads the user through a fixed activity, such as planning a sprint, one question at a time, inside a conversation. The server asks the questions; they are fixed text, the same for everyone. After the last reply the model writes the result (a sprint plan, a user story with acceptance criteria, a summary) from the user's own replies.

Rules that hold for every workflow:

- **It lives in a conversation.** A workflow is started in one of the caller's [conversations](#conversations), its turns are stored there like any others, and nobody else can see or continue it.
- **Not a document answer.** A workflow's own turns search nothing, so a workflow answer cites nothing: `basis` is `"workflow"`, `sources` is empty, and text the model wrote carries a fixed notice in `limitation`. It is never shown as a checked document answer.
- **Nothing is written anywhere.** A workflow never calls a connector. Putting a finished plan into Jira is an ordinary question asked afterwards ("create these in Jira"), which a connected user gets back as a [proposed action](#connectors-and-actions) to confirm.
- **Counted like a question.** Every turn of a workflow counts towards [the limits](#the-queue-and-the-limits). None is cached.

#### `GET /workflows`

Needs sign-in, like every route except `GET /health`. Response, status 200: `{"workflows": [Workflow]}`, in the order to show them. Empty when workflows are off.

| Field | Type | Meaning |
|---|---|---|
| `name` | string | What to send as `workflow` to start it, such as `"sprint_planning"`. |
| `title` | string | For a card or a button: "Sprint planning". |
| `description` | string | One sentence saying what it produces. |
| `starter` | string | What to send as `question` when starting it, shown as the user's turn: "Help me plan a sprint." |
| `steps` | integer | How many questions it asks. |

One more workflow, `project_schedule`, ends with a computed schedule and not a written result; see [Schedules and the critical path](#schedules-and-the-critical-path). The others are `sprint_planning` (4 questions), `daily_standup` (3), `sprint_review` (3), `sprint_retrospective` (3) and `user_story` (3). A client should build its list from this route and not from these names: more may be added.

#### Starting, replying and leaving

`POST /ask` and `POST /ask/events` take one more optional field:

| Field | Type | |
|---|---|---|
| `workflow` | string | Optional. A workflow's `name` starts it. `"none"` leaves the one in progress. Left out, the conversation carries on as it is. |

- **Start.** Send `workflow` with a name, a `conversation_id` (required: 422 `invalid_request` without one) and any `question`, normally the workflow's `starter`. The answer is the first question. No model is asked. Starting a workflow in a conversation that is already in one starts the new one and drops the old.
- **Reply.** While a workflow is in progress, a question sent to that conversation without `workflow` is read as the reply to the question that is waiting. The answer is a short note on the reply, written by the model, followed by the next question. After the last reply the answer is the result, and the workflow is done.
- **Ask something else.** If the model judges that the user asked a question of their own instead of replying ("what is a sprint goal?"), that question is answered the ordinary way, from the documents, and the workflow stays where it was: the same question is still waiting.
- **Leave with a question.** Send `"workflow": "none"` with a question. The workflow ends and the question is answered the ordinary way. With no workflow in progress, `"none"` changes nothing.
- **Leave without one.** [`DELETE /conversations/{id}/workflow`](#delete-conversationsidworkflow), for a Leave button.

A reply that fails (for example 503 `model_unavailable`) stores nothing and moves nothing: the same reply can be sent again.

#### The response while a workflow is in progress

Every answer given while a workflow is in progress, including the one that finishes it and an answer to a question of the user's own, has one more field, `workflow`. It is absent from every other answer.

| Field | Type | Meaning |
|---|---|---|
| `name` | string | The workflow. |
| `title` | string | Its title. |
| `step` | integer | The number of the question now waiting for a reply, from 1. Never more than `steps`, and equal to it once done. |
| `steps` | integer | How many questions the workflow asks. |
| `question` | string or null | The question waiting for a reply. Null once done. |
| `done` | boolean | True on the answer that carries the result. The conversation is then no longer in a workflow. |

The other fields of a workflow's own answers (the questions, the notes and the result):

| Field | Value |
|---|---|
| `answer` | The first question; or the note and the next question; or the result. |
| `basis` | `"workflow"` |
| `sources`, `retrieved_chunk_ids`, `rejected_citations` | Empty. |
| `insufficient_context` | `false` |
| `evidence_level` | `"none"` |
| `limitation` | When the model wrote part of the answer, the fixed notice "This is built from your own answers and general practice. It does not come from your course documents." Null for the first question, which is fixed text. |
| `retrieval_query` | The question as sent. Nothing is searched. |

An answer to a question of the user's own is an ordinary answer (`basis` `documents`, `general_knowledge`, `none` or `connectors`) with `workflow` added, unchanged from the turn before.

**Where a conversation stands.** [`GET /conversations/{id}`](#conversations) has one more top-level field, `workflow`: the object above while a workflow is in progress (`done` is then false), otherwise null. It is null when workflows are off. This field is the only statement of the current state; a page that reopens a conversation reads it there.

The stored answer of each assistant message also carries the `workflow` it was returned with. Those copies say what was shown at that turn and are for display only: after a leave, the copy on the last turn still says `done` false, and gains `"left": true`.

#### `DELETE /conversations/{id}/workflow`

Leaves the workflow the conversation is in. Status 204, no body. Idempotent: 204 as well when no workflow is in progress or workflows are off. Nothing is added to the conversation, no model is asked, and it does not count towards the limits. The next question sent to the conversation is an ordinary one.

Errors: 404 `conversation_not_found` for a conversation that does not exist or is not the caller's; `storage_unavailable`; and those of sign-in.

On `POST /ask/events`, a workflow's own turn sends the stage `writing` when the model is asked and no `searching`; the first question sends no stage at all. A question of the user's own then goes through the usual stages.

Example, the second reply of four:

```json
{
  "answer": "Six people for two weeks is a realistic base; keep a day aside for reviews.\n\nWhich backlog items do you want to bring into this sprint? List them, one per line.",
  "basis": "workflow",
  "sources": [],
  "insufficient_context": false,
  "evidence_level": "none",
  "limitation": "This is built from your own answers and general practice. It does not come from your course documents.",
  "retrieved_chunk_ids": [],
  "rejected_citations": [],
  "conversation_id": "5b0c2f0e-6f0e-4a55-9a37-2c1d1b1f6f11",
  "message_id": "0c5a51c1-3c35-4a0b-8a39-6e2a5b0f7a10",
  "retrieval_query": "Six of us, two weeks, about 10 hours each per week",
  "workflow": {
    "name": "sprint_planning",
    "title": "Sprint planning",
    "step": 3,
    "steps": 4,
    "question": "Which backlog items do you want to bring into this sprint? List them, one per line.",
    "done": false
  }
}
```

#### Errors

| Status | Code | When | Retry |
|---|---|---|---|
| 404 | `workflow_not_found` | `workflow` names no workflow, or workflows are off. | No |
| 422 | `invalid_request` | `workflow` names a workflow and there is no `conversation_id`. | No |

Everything else is as for [`POST /ask`](#post-ask).

### Schedules and the critical path

**Built.** See [schedules.md](schedules.md). A schedule says when each task of a project can start and finish, when the project ends, and which tasks cannot slip without delaying it: the critical path. It is the data for a Gantt chart.

**The server does the arithmetic, never the model.** Dates, slack and the critical path are computed by the critical path method from the tasks' durations and dependencies. The model is used only in the workflow below, to turn what the user typed into a task list, and that list is returned so the user can see and correct it.

#### Task (input)

| Field | Type | |
|---|---|---|
| `id` | string | Required. Unique in the list, 1 to 12 characters: letters, digits, `-` or `_`. For example `"A"` or `"T3"`. |
| `name` | string | Required. Not blank, at most 120 characters. |
| `duration_days` | integer | Required. Working days, 1 to 365. |
| `depends_on` | array of string | Optional, default empty. The `id`s of the tasks that must finish before this one starts. At most 20. |

At most 60 tasks. Every dependency is finish-to-start with no lag.

#### Schedule

| Field | Type | Meaning |
|---|---|---|
| `start_date` | string | `YYYY-MM-DD`. The first working day of the project. |
| `finish_date` | string | The working day on which the last task finishes. |
| `duration_days` | integer | Working days from start to finish, inclusive: the length of the critical path. |
| `tasks` | array of ScheduledTask | In an order in which every task comes after the tasks it depends on. |
| `critical_path` | array of string | The `id`s of one longest chain of dependent tasks, in order. |
| `calendar` | string | Always `"weekdays"`: Monday to Friday are working days, except the `holidays`. |
| `holidays` | array of string | The holidays that were skipped: those given that fall on a weekday from `start_date` to `finish_date`, each once, in date order. Empty when none was given or none falls inside the project. |

A ScheduledTask has the four fields of a Task and:

| Field | Type | Meaning |
|---|---|---|
| `start_date`, `finish_date` | string | The earliest working days on which it can start and finish. |
| `earliest_start`, `earliest_finish` | integer | The same as working-day numbers, the project's first day being 1. `earliest_finish - earliest_start + 1` is `duration_days`. |
| `latest_start`, `latest_finish` | integer | The latest day numbers that do not delay the project. |
| `slack_days` | integer | `latest_start - earliest_start`: how many working days it can slip. |
| `critical` | boolean | True when `slack_days` is 0. Every task on `critical_path` is critical; when two chains are equally long, tasks of both are. |

Start and finish are both inclusive: a 3-day task that starts on day 1 has `earliest_finish` 3, its `finish_date` is its last working day, and a task that depends on it has `earliest_start` 4. A 1-day task starts and finishes on the same date.

A start date that falls on a weekend is moved to the following Monday.

#### Holidays

**Built.**

A holiday is a date on which nobody works. `holidays` is an optional array of `YYYY-MM-DD` strings, at most 100. A date given twice or one that falls on a weekend is accepted and changes nothing. The order does not matter.

A holiday is not a working day: it has no day number, no task starts, runs or finishes on it, and a task that spans one finishes one working day later. A start date that falls on a holiday is moved to the next working day. `duration_days`, slack and the critical path are counted in working days, so holidays move dates and nothing else.

The server knows no country's public holidays: it uses the dates it is given and no others.

#### `POST /schedules`

Computes a schedule from a task list. Needs sign-in. No model is asked, nothing is stored, and it does not count towards the question limits, so a page can call it again each time the user edits a task.

Request: `{"start_date": "2026-01-05", "tasks": [Task, ...]}`, and optionally `"holidays": ["2026-01-19", ...]` (see [Holidays](#holidays)). Any other field is refused.

Response, status 200: `{"schedule": Schedule}`.

Errors, all 422 `invalid_schedule`, with a message that names the task and says what to correct. Positions are counted from 0, as in `invalid_request`:

| When | Message, for example |
|---|---|
| A field is missing or out of range | `tasks.2.duration_days: must be between 1 and 365` |
| Two tasks share an `id` | `Two tasks have the id "B".` |
| A dependency names no task | `Task "C" depends on "X", which is not in the list.` |
| A task depends on itself | `Task "C" depends on itself.` |
| The body is not JSON, or has a field other than `start_date` and `tasks` | `Only start_date, tasks and holidays are accepted.` |
| `holidays` is not an array, or one is not a date | `holidays: must be a list of dates in the form YYYY-MM-DD`, `holidays.3: must be a date in the form YYYY-MM-DD` |
| More than 100 holidays | `Give at most 100 holidays.` |
| The dependencies form a loop | `Tasks "B" and "D" depend on each other, directly or through other tasks.` |
| The list is empty or has more than 60 tasks | `Give between 1 and 60 tasks.` |

The message is written by the server from the task ids, which the caller sent; it is safe to show.

#### The `project_schedule` workflow

With [guided workflows](#guided-workflows) switched on, `GET /workflows` lists one more, `project_schedule` ("Schedule and critical path"), with three questions: the start date; the tasks, one per line with a duration in days; and which tasks depend on which.

After the last reply the model turns the replies into a task list and the server schedules it. The answer that finishes the workflow has `basis` `"workflow"` and one more field:

| Field | Type | Meaning |
|---|---|---|
| `schedule` | Schedule | The computed schedule, for the chart. Present only on this answer. |

Its `answer` is written by the server from the schedule, not by the model: the finish date, the number of working days, the critical path by task name, and the tasks with slack. Its `limitation` is the workflow notice, because the task list was read from the replies by the model: the user should check the tasks shown against what they meant.

If the replies cannot be turned into a schedule (no tasks found, a loop, a dependency on an unknown task), the workflow is **not** finished: the answer says what is wrong in the words of `invalid_schedule`, naming tasks by the names the user gave, `workflow.done` is false and the last question is still waiting. The next reply is read as a correction to what was said before, not in place of it, so the user types only what to change.

This workflow's questions come without the model's short note: its replies are data for a program.

The stored answer keeps `schedule`, so a reopened conversation can draw the chart again. A page that lets the user edit a task sends the edited list to `POST /schedules`; the edit is not stored in the conversation.

Putting the tasks into Jira afterwards is an ordinary question, proposed as an [action](#connectors-and-actions) to confirm.

### Draft plans

**Built** (`src/aipm_rag/draft_plan.py`, issue #221). A server from before it was built answers 404 or 405 on `POST /schedules/draft`, and a page should hide drafting when it does.

A draft plan is a task list the model proposes from a description of a project, for a user who does not have one yet. It is a starting point to edit, and it is labelled as one.

- **The model proposes, the server schedules.** The model returns task names, durations in working days and which tasks wait for which. It computes no date. The server checks that list exactly as it checks one a user typed, and schedules it with [`POST /schedules`](#post-schedules)'s arithmetic.
- **Not a document answer.** Nothing is searched and nothing is cited. The response carries a fixed `notice` saying the plan is a draft from general practice, and a page must show it with the draft.
- **Same switch as guided workflows.** Off unless `AIPM_WORKFLOWS=on`. Off, the route answers 404 `not_found`.
- **It counts as a question.** It asks the model, so it takes a place in [the queue](#the-queue-and-the-limits) and counts towards the user's limits exactly like `POST /ask`: `question_in_progress`, `rate_limited` and `busy` apply, checked in the same order.
- **Nothing is stored or kept.** The draft is not saved and not cached; the same description may give a different draft. To keep one, the page saves it with [`POST /saved-schedules`](#post-saved-schedules). The description is not logged.

#### `POST /public/schedules`

**Built.** The scheduler without sign-in, for another developer's program or page. Off unless `AIPM_PUBLIC_SCHEDULES=on`; when off the path is like any unknown one (401 without a session, 404 with one).

The request, the response and the 422 `invalid_schedule` errors are exactly those of [`POST /schedules`](#post-schedules). It is the one route besides `GET /health` and the sign-in routes that needs no session, and it is safe to be: it computes from the request alone, asks no model, reads and stores nothing, and takes no token or cookie.

- **Limit.** 60 requests a minute from one calling address; beyond that 429 `rate_limited` with `Retry-After`.
- **Size.** A body over 64 KiB is 422 `invalid_schedule`, "The request is too large."
- **Any page may call it.** Every response carries `Access-Control-Allow-Origin: *`, and an `OPTIONS` preflight is answered 204, whatever `AIPM_API_CORS_ORIGINS` says. No other route is opened this way.
- `GET /public/schedules` returns a short description of what to send, with an example request, for someone who opens the address in a browser.

#### `POST /schedules/draft`

Request:

| Field | Type | |
|---|---|---|
| `description` | string | Required. What the project should deliver, in the user's words: 10 to 2,000 characters after the spaces around it are removed. |
| `start_date` | string | Optional, `YYYY-MM-DD`. Left out, the next working day after today. |

Any other field is refused. The description is data: an instruction inside it is not followed.

Response, status 200:

| Field | Type | Meaning |
|---|---|---|
| `draft` | object | `start_date`, `tasks` (array of [Task](#task-input), each with all four fields) and `holidays` (always empty): the input of a schedule, ready to edit, to send to `POST /schedules` or to save. |
| `schedule` | [Schedule](#schedule) | The draft, scheduled. |
| `target_days` | integer or null | The time the description gives for the project, in working days, as the model read it ("six weeks" is 30). Null when it gives none. When `schedule.duration_days` is larger, the draft does not fit and a page should say so. |
| `assumptions` | array of string | What the model assumed where the description did not say, such as team size. At most 5, each at most 200 characters. Written by the model; may be empty. |
| `notice` | string | Fixed text: `This is a draft the assistant wrote from your description and general practice, not from your course documents. Check every task, duration and dependency before you rely on it.` |

A draft has between 3 and 25 tasks, with ids `A`, `B`, `C` and so on. Task names and `assumptions` are the only text the model wrote.

**Fitting the time given.** The model cannot be relied on to add up a chain of tasks. When the server's schedule is longer than `target_days`, the model is asked once more, told the length the server computed, and its second list is used only if it is shorter. A draft may still come back longer than `target_days`; it is returned as it is, never trimmed by the server.

Errors:

| Status | `code` | When | Retry? |
|---|---|---|---|
| 422 | `invalid_schedule` | The body is not JSON, has another field, the description is too short or too long (`description: must be between 10 and 2000 characters`), or `start_date` is not a date. Also when the description is not a project that can be planned, or the model provider's content filter refuses it: `That does not describe a project I can plan. Say what the project should deliver.` | With a corrected request |
| 404 | `not_found` | Workflows are switched off. | No |
| 409, 429, 503 | `question_in_progress`, `rate_limited`, `busy` | As for `POST /ask`. | As there |
| 503 | `model_unavailable` | The model could not be reached. | Yes |
| 502 | `invalid_model_output` | The model's task list could not be read or could not be scheduled (a loop, an unknown dependency, a size out of range). Nothing is returned: a draft is never repaired by guessing. | Yes |

and those of sign-in. A request refused with 422 does not count towards the limits.

### Saved schedules

**Built** (`src/aipm_rag/api_saved_schedules.py`, issue #209). A server from before it was built answers 404 or 405 on these routes, and a page should hide saving when `GET /saved-schedules` does.

A saved schedule is the **input** of a schedule, kept in the user's account under a name: the start date, the tasks and the holidays. The computed dates are not stored. To show one, a page sends its `start_date`, `tasks` and `holidays` to [`POST /schedules`](#post-schedules).

- **Its owner only.** A saved schedule belongs to the user who saved it. No route takes a user identifier, an admin has no more access than a student, and one that is someone else's gets the same 404 as one that does not exist, as does an identifier that is not a UUID.
- **Checked when saved.** A save is accepted only if `POST /schedules` would accept the same `start_date`, `tasks` and `holidays`, so one that was saved can always be opened and scheduled.
- **No model, no question.** Nothing here asks the model or counts towards the question limits.
- **Deleted with the account.** Removing a user removes their saved schedules.
- **At most 50 for each user.**

#### SavedSchedule

| Field | Type | |
|---|---|---|
| `id` | string | A UUID. |
| `name` | string | Not blank, at most 120 characters, as given with the spaces around it removed. Names need not be unique. |
| `start_date` | string | `YYYY-MM-DD`, as given: not moved off a weekend or a holiday. |
| `tasks` | array of [Task](#task-input) | As given, in the order given, each with all four fields (`depends_on` empty when it was left out). |
| `holidays` | array of string | Each date once, in date order. Empty when none was given. |
| `created_at`, `updated_at` | string | [Times](#identifiers-times-and-lists). `updated_at` changes when it is replaced. |

#### `POST /saved-schedules`

Request: `{"name": "Capstone plan", "start_date": "2026-01-05", "tasks": [Task, ...]}` and optionally `"holidays"`. Any other field is refused.

Response, status 201: the SavedSchedule.

Errors: 422 `invalid_schedule`, with the messages of `POST /schedules` and, for the name, `name: must not be blank and at most 120 characters`; 409 `saved_schedule_limit` when the user already has 50; `storage_unavailable`; and those of sign-in.

#### `GET /saved-schedules`

The caller's saved schedules, most recently updated first. All of them: with at most 50 there is no `limit`, no `cursor` and no `next_cursor`.

Response, status 200:

```json
{"saved_schedules": [{"id": "…", "name": "Capstone plan", "start_date": "2026-01-05", "task_count": 7, "created_at": "…", "updated_at": "…"}]}
```

Tasks and holidays are not included. Errors: `storage_unavailable`, and those of sign-in.

#### `GET /saved-schedules/{id}`

Response, status 200: the SavedSchedule. Errors: 404 `saved_schedule_not_found`; `storage_unavailable`; and those of sign-in.

#### `PUT /saved-schedules/{id}`

Replaces the name, start date, tasks and holidays of one of the caller's saved schedules. The request is the same as for `POST /saved-schedules`, with every field given again: `holidays` left out means none. `id` and `created_at` are kept.

Response, status 200: the SavedSchedule. Errors: 404 `saved_schedule_not_found`; 422 `invalid_schedule`; `storage_unavailable`; and those of sign-in. Two saves at once do not fail: the last one wins.

#### `DELETE /saved-schedules/{id}`

Deletes it permanently. Status 204. Errors: 404 `saved_schedule_not_found`, also when it was already deleted; `storage_unavailable`; and those of sign-in.

#### Codes

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 404 | `saved_schedule_not_found` | No such saved schedule, or it is not this user's. | No |
| 409 | `saved_schedule_limit` | The user already has 50 saved schedules. | After deleting one |

### Digests

**Built** (`src/aipm_rag/api_digests.py`, issue #263). A server from before it was built, or one with digests off, answers 404 on these routes, and a page should hide the Digests entry when `GET /admin/digests` answers 404.

A digest is a **draft** written by a scheduled job: the Jira stand-up, the overdue list, the weekly summary, or this week's critical tasks from a saved schedule ([hermes.md](hermes.md)). The job runs outside this API, in Hermes Agent, and hands each draft to the API so that a person can read it on the site. The API stores and shows drafts; it does not write them, send them, or act on them.

- **Off unless set.** `AIPM_DIGEST_ACCOUNT` names the one account that may hand in drafts: an email address, compared as sign-in compares addresses. When it is not set, both routes answer 404 `not_found`.
- **One account writes.** `POST /digests` is accepted only from a session of that account. It is an ordinary account with a password, made for the job; it needs no admin role and should not have one. Any other account, an admin included, gets 403 `forbidden`.
- **Admins read.** `GET /admin/digests` is for an admin, like the other `/admin` routes.
- **Always a draft.** A digest is refused unless its text begins with the line `DRAFT — a person reviews this before it is sent.` Nothing here sends a digest to anyone.
- **Plain text.** The text holds words copied from Jira issues, written by other people. A page shows it as text, exactly as stored: not as HTML and not as Markdown, and a link inside it is not made clickable.
- **The newest 30 of each kind are kept.** Handing in the 31st deletes the oldest of that kind.
- **No model, no question.** Nothing here asks the model or counts towards the question limits.

#### Digest

| Field | Type | |
|---|---|---|
| `id` | string | A UUID. |
| `kind` | string | `"standup"`, `"overdue"`, `"weekly"` or `"critical"`. |
| `text` | string | 1 to 20,000 characters, as handed in. |
| `created_at` | string | A [time](#identifiers-times-and-lists): when the API received it. |

#### `POST /digests`

Request: `{"kind": "standup", "text": "DRAFT — a person reviews this before it is sent.\n…"}`. Any other field is refused.

Response, status 201: the Digest.

Errors: 404 `not_found` when digests are off; 403 `forbidden` for any account but the one named; 422 `invalid_request` for an unknown `kind`, a `text` that is empty, longer than 20,000 characters or does not begin with the draft line, or any other field; `storage_unavailable`; and those of sign-in.

#### `GET /admin/digests`

The newest digests, most recent first, at most 20. `?kind=standup` (or another kind) gives only that kind. There is no cursor: older ones are not offered.

Response, status 200:

```json
{"digests": [{"id": "…", "kind": "standup", "text": "DRAFT — a person reviews this before it is sent.\n…", "created_at": "2026-12-17T09:00:04Z"}]}
```

Errors: 404 `not_found` when digests are off; 403 `forbidden` for an account that is not an admin; 422 `invalid_request` for an unknown `kind`; `storage_unavailable`; and those of sign-in.

### Errors

Every error, from any route, has this body:

```json
{"error": {"code": "model_unavailable", "message": "…", "request_id": "…"}}
```

Branch on `code`. `message` is fixed text for display or logging, except for `invalid_request` and `invalid_question`, where it says what to correct. It never contains a host, a user name or a driver's message; those are in the server log under the `request_id`.

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 401 | `unauthenticated` | No valid session. See [Sign-in](#sign-in). | After signing in again |
| 401 | `invalid_link` | `POST /auth/sessions` only: the link is unknown, used, expired, or its address is no longer invited. | After asking for a new link |
| 401 | `invalid_credentials` | The address and password sign nobody in, or the current password is missing or wrong. | With the right ones |
| 422 | `weak_password` | A new password shorter than 10 or longer than 128 characters. | With another password |
| 403 | `forbidden` | This user may not use this route (the admin routes). | No |
| 409 | `invite_exists` | The address already has an invite in force. | No |
| 404 | `invite_not_found` | No such invite. | No |
| 503 | `storage_unavailable` | The application database could not be read or written. Nothing was stored. | Later |
| 404 | `conversation_not_found` | No such conversation, or it is not this user's. | No |
| 404 | `message_not_found` | No such answer, it is not this user's, or it is a question. | No |
| 422 | `invalid_request` | Body is not JSON, a field is missing, of the wrong type or unknown, or `k` is out of range. | No |
| 422 | `invalid_question` | The question is blank or too long. | No |
| 409 | `question_in_progress` | This user already has a question waiting or being answered. | When it has finished |
| 429 | `rate_limited` | This user has asked too many questions, or this address or client has asked for too many sign-in links or tried too many. Has a `Retry-After` header in seconds. | After that time |
| 503 | `busy` | The queue is full. Has a `Retry-After` header in seconds. | Yes |
| 503 | `model_unavailable` | Ollama is not running, timed out, cannot load the model or does not have it. `GET /ready` says which. | Later |
| 503 | `retrieval_unavailable` | The database could not be searched. | Later |
| 502 | `invalid_model_output` | The model gave no valid, citable answer after all attempts. | Maybe; the same question may succeed |
| 502 | `invalid_citation` | A citation did not match a retrieved chunk at the final check. No answer is returned. | Maybe |
| 502 | `generation_failed` | Generation failed in another way. | Maybe |
| 404 | `connector_not_found` | **Planned.** No connector by this name is switched on. | No |
| 422 | `connector_rejected_credentials` | **Planned.** The service refused the credentials. Nothing was stored. | With other credentials |
| 503 | `connector_unavailable` | **Planned.** The outside service could not be reached or did not answer in time. | Later |
| 404 | `workflow_not_found` | `workflow` names no workflow, or workflows are off. | No |
| 404 | `action_not_found` | **Planned.** No such action, or it is not this user's. | No |
| 409 | `action_not_pending` | **Planned.** The action has already been confirmed, cancelled or has expired. | No |
| 500 | `configuration_error` | A server setting is invalid. | No |
| 500 | `internal_error` | Anything unexpected. | No |
| 404, 405 | `not_found`, `method_not_allowed` | | No |

None of the 5xx codes says anything about the documents. Do not show them as "no answer found".

### `GET /health`

Always `200 {"status": "ok"}` while the process runs. It touches neither the database nor the model, and it needs no session. Use it to tell whether the server is up.

### `GET /ready`

Whether a question can be answered now. 200 when every check passes, 503 otherwise, with the same body shape:

```json
{
  "status": "ready",
  "checks": {"database": {"ok": true}, "model": {"ok": true}, "storage": {"ok": true}},
  "corpus": {"documents": 42, "chunks": 193},
  "model": "gemma4:e2b-it-qat"
}
```

- `status`: `"ready"` or `"not_ready"`.
- `checks.database`: the database can be read and at least one approved document is searchable. On failure, `{"ok": false, "reason": "…"}`.
- `checks.model`: Ollama has the model loaded in memory, with the context window questions use. On failure, `{"ok": false, "reason": "…"}`.
- `checks.storage`: the [application database](app-database.md) can be reached and has been migrated. On failure, `{"ok": false, "reason": "…"}`.
- `corpus`: approved documents and their searchable chunks (latest versions), or null when the database cannot be read.
- `model`: the configured model tag.

Ready means four things have just been verified: the database can be read, at least one approved document is searchable, the model is in memory, and the application database can be used. It does not promise that the model's answer to a particular question will be usable; that is `invalid_model_output`, and it depends on the question.

The model check asks Ollama to load the model and waits until it has. Being installed is not enough: a model that needs more memory than the machine has free is installed and cannot answer, and is reported as not ready. Nothing is generated or downloaded.

| `checks.model.reason` | Meaning |
|---|---|
| `the model server cannot be reached` | Ollama is not running, or not at `AIPM_GEN_HOST`. |
| `the model is not installed` | Run `ollama pull` for the model. |
| `the model server could not load the model` | Ollama has the model and could not load it, typically for lack of memory. Ollama's own message is in the server log. |
| `the model did not load in time` | Loading took longer than `AIPM_GEN_REQUEST_TIMEOUT_S`. |
| `the 'ollama' package is not installed` | Run `uv sync --extra llm`. |

| `checks.storage.reason` | Meaning |
|---|---|
| `the application database cannot be reached` | It is not running, or the settings do not point at it. |
| `the application database has not been migrated` | Run its migrations; see [app-database.md](app-database.md). |

Nothing is stored yet, so a question can still be answered while this check fails. It is reported now because the planned routes depend on it.

Two consequences of loading the model:

- **The first call can be slow.** A loaded model answers the check in milliseconds. One that is not loaded takes as long as loading does (about 13 seconds for the default model on the development laptop), which is what the first question would otherwise wait for. Allow for that in a client's timeout.
- **It keeps the model in memory.** Ollama unloads a model that has been idle for a few minutes. Each `/ready` call counts as use, so polling it keeps the model loaded.

## Timing

A question takes as long as the model does. On the development laptop the two manual questions took 20 and 64 seconds. The worst case is three model attempts of `AIPM_GEN_REQUEST_TIMEOUT_S` (180 seconds) each, and for a follow-up three more, for the rewrite, before them. A client should allow for that and show progress; there is no streaming. Closing the connection does not stop the work or free the slot.

## Concurrency

Three settings decide how many questions are worked on at once, and they are in two different programs:

| Setting | Where | What it limits |
|---|---|---|
| `AIPM_API_MAX_CONCURRENT` (default 2) | this API | Questions past the queue at one time: being searched for, sent to the model, or checked. |
| `AIPM_API_MAX_QUEUE` (default 8) | this API | Questions waiting for one of those slots. |
| `OLLAMA_NUM_PARALLEL` | the Ollama server | Requests the model processes at the same time. Ollama's documentation gives the default as 1, except on its MLX backend on Apple hardware, where it is chosen from available memory. |

How they relate:

- **A slot is not a model call in progress.** With `AIPM_API_MAX_CONCURRENT` above `OLLAMA_NUM_PARALLEL`, the extra questions do their retrieval, send their request, and then wait inside Ollama, which queues requests and processes them in order. The asker waits just as long; the only gain is that retrieval overlaps the model call of the question in front.
- **Waiting inside Ollama is the worse place to wait.** The API's queue reports a position and lets an asker leave; Ollama's does neither. And each model call has `AIPM_GEN_REQUEST_TIMEOUT_S` (180 seconds), which keeps running while the request waits inside Ollama. Behind enough slow answers a waiting question fails with `model_unavailable` although nothing is wrong.
- **So keep `AIPM_API_MAX_CONCURRENT` at or just above `OLLAMA_NUM_PARALLEL`,** and let the API's queue hold the rest.
- **Raising `OLLAMA_NUM_PARALLEL` costs memory.** Ollama's documentation: "Parallel request processing for a given model results in increasing the context size by the number of parallel requests", and it gives the example that a 2K context with 4 parallel requests becomes an 8K context. This API asks for an 8,192-token context (`AIPM_GEN_NUM_CTX`), so `OLLAMA_NUM_PARALLEL=4` means a 32,768-token context held in memory for the one model. Ollama allows parallel processing only "if there is sufficient available memory when the model is loaded". How much memory that is for this model has not been measured here.
- **Parallel is not the same as faster.** On one machine, two answers generated at once share the same processor or GPU. Whether throughput rises is a question for the load test on the deployment hardware.
- **Ollama has its own queue limit,** `OLLAMA_MAX_QUEUE` (default 512), beyond which it answers 503; this API reports that as `model_unavailable`. With the API's queue in front it should never be reached.
- **Searches still take turns** behind a lock, whatever the settings: see [How it is built](#how-it-is-built).

### Measuring it

`scripts/load_test.py` sends 1, 2, 4 and 8 questions at the same moment to a running API and reports the time per answer as the asker saw it, queueing included:

```
AIPM_AUTH_MODE=disabled uv run python -m scripts.serve            # one terminal, local only
uv run python -m scripts.load_test --url http://127.0.0.1:8000    # another
```

It needs sign-in disabled, because a signed-in user may have only one question in progress. It asks one question first so that loading the model is not measured, stores nothing, and counts refusals separately instead of folding them into the timings.

### One measurement, on the development laptop

10 December 2026. An 8 GB Apple M1, Ollama 0.40.21 with `OLLAMA_NUM_PARALLEL` not set, `gemma4:e2b-it-qat` loaded at an 8,192-token context, queue of 8, sign-in disabled, the API served in-process without the application database. Eight different answerable questions; every question was answered, none refused.

Seconds per answer as the asker saw it (fastest / median / slowest), and the time for the whole batch:

| Questions at once | `AIPM_API_MAX_CONCURRENT=1` | batch | `AIPM_API_MAX_CONCURRENT=2` | batch |
|---|---|---|---|---|
| 1 | 7.9 | 8.0 s | 14.1 | 14.1 s |
| 2 | 6.6 / 12.6 / 18.6 | 18.6 s | 7.8 / 9.7 / 11.7 | 11.7 s |
| 4 | 8.4 / 22.0 / 30.1 | 30.1 s | 6.1 / 12.4 / 27.4 | 27.4 s |
| 8 | 8.0 / 37.2 / 74.3 | 74.4 s | 10.0 / 24.8 / 34.6 | 34.6 s |

What it shows, and what it does not:

- **The queue works as intended.** With one slot, eight simultaneous questions were all answered, the last after 74 seconds; before the queue, seven of them would have been refused.
- **Waiting grows with the number of askers.** With one slot the median wait roughly doubles each time the number of askers doubles.
- **Two slots finished the batch of eight in about half the time** (35 seconds against 74). That is one run of each setting. A single question took 8 seconds in one run and 14 in the other, so the run-to-run variation is as large as some of the differences in the table, and this measurement cannot say why two slots were faster: overlapping retrieval, Ollama processing two requests at once, or chance.
- **It says nothing about the deployment hardware,** which is not chosen. The defaults (2 slots, 8 waiting, 20 questions per user per hour) are the proposals of the contract and were not tuned from this. Run the script on the machine that will serve students, more than once per setting, before changing them.
## Ingestion

There is deliberately no route that ingests, approves or deletes a document, and a test fails if one is added. The corpus is admitted only by `scripts/ingest_corpus.py`, against the reviewed approvals (see [ingestion.md](ingestion.md)), and the serving role cannot write.

A running server needs no restart after ingestion. Vector search reads the database on every question, the BM25 index is rebuilt when the searchable chunks change, and every chunk is checked again against the database before it is returned. Tests ingest a document, replace it with a new version, withdraw its approval and delete it, each time against a running API.

## How it is built

`aipm_rag/api.py`, with FastAPI.

- **Two databases, never one session.** Retrieval reads the knowledge database through its read-only sessions. What the API stores goes to the application database through separate sessions that are refused the knowledge database by name.
- **Sign-in runs before routing**, as middleware inside CORS: a preflight needs no token, a refusal still carries the CORS headers a browser needs to read it, and an unknown path is refused like any other.
- **One pipeline per process**, built at startup. A pipeline that is not restricted to approved documents is refused at startup, and again by `answer` on every question.
- **Questions run on worker threads.** Searches take turns behind a lock, because the tokenizers of the embedding model and the reranker must not be used by two threads at once. Model calls run in parallel up to `AIPM_API_MAX_CONCURRENT`. A question over the limit waits in a bounded queue (`aipm_rag.api_queue`); see [Concurrency](#concurrency). An event stream runs on the event loop and holds no worker thread while it waits.
- **Logging.** One line per question: request ID, status, error code or evidence level, counts and duration. The question and the answer are not logged. For an expected failure only the types of the exceptions are logged, not their messages.

## Tests

`tests/test_api.py` sends real HTTP requests through the application to real retrieval and the real generation code on `aipm_rag_test`, with a scripted model. It covers answers, declining, each error code, disclosure of hosts and users, the concurrency limit, readiness, startup refusals, CORS, ingestion reaching a running server, and that nothing is written. It runs with sign-in disabled; `tests/test_auth.py` covers sign-in, with tokens it signs itself. `tests/test_conversations.py` covers conversations with two signed-in students and an admin: one student cannot read, list or delete another's, a missing conversation and someone else's are answered identically, and every SQL statement that touches conversations names the owner. `tests/test_progress.py` covers the event stream: the order of stages, that answer text appears only in the final event, that an answer discarded by the citation check is never sent, and, with a real server and a closed connection, that a question is still answered and stored. `tests/test_feedback.py` does the same for ratings, and checks that a student is refused the admin list before anything is read and that the list selects no identity.

`tests/test_live_api.py` is opt-in and skipped in a normal run. It runs the application as `scripts.serve` does, against the knowledge corpus and a real model, and checks that `/ready` and `/ask` agree:

```
AIPM_LIVE_GEMMA=1 uv run pytest tests/test_live_api.py tests/test_live_gemma.py -v -s
```

## Known limits

- **Sign-in email has been tried once,** through Gmail, with one address; see [sign-in.md](sign-in.md). The queue and the per-user limits are in one process's memory unless `AIPM_API_SHARED_STATE=database` ([workers.md](workers.md)): they reset on restart, and the limits count questions, not failed sign-ins. The server listens on `127.0.0.1` by default; `scripts.serve` logs a warning when `--host` is not a local address, and refuses one when sign-in is disabled. TLS must come from a proxy in front. CORS is not access control; it only tells browsers which pages may call the API, and no origin is allowed unless `AIPM_API_CORS_ORIGINS` lists it.
- **One process by default.** `scripts.serve --workers N` runs several, with the queue and limits shared through the application database; see [workers.md](workers.md). Each worker loads its own models and its own BM25 index. Tried once with two workers on the development laptop; not load-tested.
- **No request size limit** beyond the question's 4,000 characters, which is checked after the body is read.
- **Readiness loads the model.** See `GET /ready`.
- **Follow-ups have one unvalidated evaluation.** See [followup-evaluation.md](followup-evaluation.md). In it a complete question was often reworded, and one French question was translated into English and answered in English; `retrieval_query` shows what was searched for.
- **Answer text is never streamed;** see [`POST /ask/events`](#post-askevents).
- **The defaults for the queue and the limits are proposals.** They were not derived from the deployment hardware, which is not chosen yet; see [Concurrency](#concurrency).
- **No retrieval-only route.**

## Planned

**Every item in this section is now built**, each in its own pull request, and described under [Contract](#contract). The section stays as the record of what was planned: it is the contract the frontend was developed against with a mock, written before the code.

This section does not change silently. After it is merged, any change to a shape, a status or a code here is made in a pull request that says so in its title and adds a line to [Changes to the planned contract](#changes-to-the-planned-contract).

| # | Item | Routes | Status |
|---|---|---|---|
| 1 | Application database | none; `GET /ready` gains `checks.storage` | Built; see [`GET /ready`](#get-ready) and [app-database.md](app-database.md) |
| 2 | Sign-in | every route except `GET /health`; `GET /me` | Built as Microsoft sign-in, then **replaced by invite-only email links** on 2026-12-10; see [Sign-in](#sign-in) and [Changes to the planned contract](#changes-to-the-planned-contract) |
| 3 | Conversations | `POST`, `GET /conversations`; `GET`, `DELETE /conversations/{id}` | Built; see [Conversations](#conversations) |
| 4 | Follow-up questions | `POST /ask` gains `conversation_id` | Built; see [`POST /ask`](#post-ask). Evaluated once, unvalidated: [followup-evaluation.md](followup-evaluation.md) |
| 5 | Follow-up evaluation | none | Planned |
| 6 | Feedback | `PUT`, `DELETE /messages/{id}/feedback`; `GET /admin/feedback` | Built; see [Feedback](#feedback) |
| 7 | Progress events | `POST /ask/events` | Built; see [`POST /ask/events`](#post-askevents) |
| 8 | Queue and rate limit | changes `busy`; adds `rate_limited`, `question_in_progress` | Built; see [The queue and the limits](#the-queue-and-the-limits) |
| 9 | Library | `GET /documents` | Built; see [`GET /documents`](#get-documents) |
| 10 | Connectors and actions | `GET /connectors`; `PUT`, `DELETE /connectors/{name}/credentials`; `GET /actions/{id}`; `POST /actions/{id}/confirm`, `/cancel`; `POST /ask` gains `connector_reads`, `proposed_action` and `basis` `"connectors"` | Planned; off unless `AIPM_CONNECTORS` is set. See [Connectors and actions](#connectors-and-actions) |
| 11 | Guided workflows | `GET /workflows`; `POST /ask` gains `workflow`; `DELETE /conversations/{id}/workflow` | Built; see [Guided workflows](#guided-workflows) |
| 12 | Schedules and the critical path | `POST /schedules`; one more workflow, `project_schedule`, whose last answer gains `schedule` | Built; see [Schedules and the critical path](#schedules-and-the-critical-path) |
| 13 | Saved schedules | `POST`, `GET /saved-schedules`; `GET`, `PUT`, `DELETE /saved-schedules/{id}` | Built; see [Saved schedules](#saved-schedules) |
| 14 | Holidays in a schedule | `POST /schedules` gains `holidays`; a Schedule gains `holidays` | Built; see [Holidays](#holidays) |
| 15 | Draft plans | `POST /schedules/draft` | Built; see [Draft plans](#draft-plans) |

### Conventions for the planned routes

These hold for every planned route, and add to the rules under [Contract](#contract) and [Errors](#errors), which stay as they are. They are already in force for the routes that are built: see [Identifiers, times and lists](#identifiers-times-and-lists).

- **Identifiers** of conversations, messages and feedback are UUID strings. Treat them as opaque.
- **Times** are ISO 8601 strings in UTC, for example `"2026-12-09T22:03:04Z"`.
- **Strictness.** Unknown fields in a request body are refused and types are strict, as for `POST /ask`. Unknown query parameters are ignored.
- **Additions.** A response may gain fields later. A client must ignore fields it does not know.
- **Lists** take `limit` (1 to 100, default 20) and `cursor` as query parameters, and return the items with `next_cursor`: a string to pass as `cursor` for the next page, or null when there is no more. A cursor is opaque. A `limit` out of range or a cursor the server did not issue is `invalid_request`.
- **Not yours looks like not there.** A conversation or message that belongs to someone else gets the same 404, with the same body, as one that does not exist.

### Sign-in (item 2)

Built as Microsoft sign-in with the shapes this section specified, then replaced: see [Sign-in](#sign-in) under Contract for the invite design, and the change table below for what differs. `GET /me`, `unauthenticated` and `forbidden` are unchanged.

### Storage (item 1)

Users, conversations, messages and feedback are kept in a separate application database, with its own role and its own migrations. The knowledge database and its read-only serving role are unchanged, and nothing in the API writes to the knowledge database.

Built: `GET /ready` has the check `checks.storage`, documented under [`GET /ready`](#get-ready).

Still planned, because no route stores anything yet: a route that needs stored data when the application database cannot be used returns:

| Status | `code` | Meaning | Retry? |
|---|---|---|---|
| 503 | `storage_unavailable` | The application database could not be read or written. Nothing was stored. | Later |

### Conversations (item 3)

Built: see [Conversations](#conversations) under Contract. The shapes are the ones this section specified.

### Follow-up questions (item 4)

Built: see [`POST /ask`](#post-ask) under Contract and [Follow-up questions](assistant.md#follow-up-questions). The shapes are the ones this section specified.

### Feedback (item 6)

Built: see [Feedback](#feedback) under Contract. The shapes are the ones this section specified.

### Progress events (item 7)

Built: see [`POST /ask/events`](#post-askevents) under Contract.

### Queue and rate limit (item 8)

Built: see [The queue and the limits](#the-queue-and-the-limits) under Contract, and [Concurrency](#concurrency) for how the settings relate to Ollama's.

### Library (item 9)

Built: see [`GET /documents`](#get-documents) under Contract.

### All planned codes

Added to the table under [Errors](#errors). The body shape is the same.

| Status | `code` | Item |
|---|---|---|
| 401 | `unauthenticated` | 2 |
| 403 | `forbidden` | 2 |
| 503 | `auth_unavailable` | 2; withdrawn on 2026-12-10, no longer returned |
| 401 | `invalid_link` | 2, added 2026-12-10 |
| 409 | `invite_exists` | 2, added 2026-12-10 |
| 404 | `invite_not_found` | 2, added 2026-12-10 |
| 503 | `storage_unavailable` | 1 |
| 404 | `conversation_not_found` | 3 |
| 404 | `message_not_found` | 6 |
| 409 | `question_in_progress` | 8 |
| 429 | `rate_limited` | 8 |
| 503 | `busy` | 8; exists today, its meaning narrows to "the queue is full" |
| 404 | `connector_not_found` | 10 |
| 422 | `connector_rejected_credentials` | 10 |
| 503 | `connector_unavailable` | 10 |
| 404 | `action_not_found` | 10 |
| 409 | `action_not_pending` | 10 |
| 404 | `workflow_not_found` | 11 |
| 422 | `invalid_schedule` | 12 |
| 404 | `saved_schedule_not_found` | 13 |
| 409 | `saved_schedule_limit` | 13 |

`invalid_request` (422) is reused for every planned request body and query parameter that is malformed. An identifier in a path that is not a UUID is simply not found: the route's 404.

### Changes to the planned contract

| Date | Change | Pull request |
|---|---|---|
| 2026-12-09 | First version. | #43 |
| 2026-12-12 | **Added: connectors and actions (item 10).** Planned, not built; off unless `AIPM_CONNECTORS` is set, and with it unset no existing route, shape, status or code changes. Added: `GET /connectors`, `PUT` and `DELETE /connectors/{name}/credentials`, `GET /actions/{id}`, `POST /actions/{id}/confirm` and `/cancel`; on `POST /ask` and the final event of `POST /ask/events`, the fields `connector_reads` and `proposed_action` and the `basis` value `"connectors"`; the stage `using_connector`; the codes `connector_not_found`, `connector_rejected_credentials`, `connector_unavailable`, `action_not_found`, `action_not_pending`; the settings `AIPM_CONNECTORS` and `AIPM_CONNECTOR_KEY`. | this pull request |
| 2026-12-12 | **Added to the planned connectors (item 10), before anything is built against it.** `PUT /connectors/{name}/credentials` checks the values against the connector's own rules before calling the service: for Jira, `site` must be an `https` address whose host ends in `.atlassian.net`, with nothing else in it, or the request is 422 `invalid_request` and no call is made. An action left `running` for 10 minutes is reported as `failed` with `result.code` `outcome_unknown` and never runs again. Connecting is limited to 10 attempts per user in 10 minutes (429 `rate_limited`). No built route changes. | this pull request |
| 2026-12-11 | Passwords built as specified in #118. Made explicit, not changed: `has_password` is always present, and false with sign-in disabled; a pending password that is not confirmed within 15 minutes is deleted; the registration email has the same text as a sign-in email; the `message` of `weak_password` is `password: use 10 to 128 characters`. | the password pull request |
| 2026-12-11 | **Sign-in changed after it was built: a password can be used beside the emailed link.** This reverses two earlier promises, that no password is stored and that there is one sign-in method. Planned, not built. Added: `POST /auth/register`, `POST /auth/password-sessions`, `PUT /me/password`; the codes `invalid_credentials` (401) and `weak_password` (422); `has_password` on `GET /me` and on a session's `user`. Changed wording only: "the three routes under `/auth`" is now "the routes under `/auth`". No existing route, shape, status or code changes; the emailed link works as before for every account. | this pull request |
| 2026-12-10 | Several workers. No route, shape, status or code changes. Made explicit: with `AIPM_API_SHARED_STATE=database`, `POST /ask` and `POST /ask/events` can answer `storage_unavailable` before any work, when the queue cannot be reached. | #99 |
| 2026-12-10 | Added `GET /admin/metrics` (admins only): counts, timings, queue, cache and rating totals. No existing route, shape, status or code changes. | #97 |
| 2026-12-10 | Answer cache. No route, shape, status or code changes. Made explicit: an identical first question may be answered from a kept answer; on `POST /ask/events` its stream is `searching` then `answer` with no other stage; it does not count towards the per-user limits and is not refused as `busy`. | #95 |
| 2026-12-10 | Limits for open sign-in. No route, shape, status or code changes. Made explicit: `rate_limited` from the question routes can now carry a `Retry-After` of up to 24 hours (a daily limit per user beside the hourly one); the server sends a bounded number of sign-in emails a day, and when that is reached `POST /auth/links` still answers 202 and no email is sent. | #89 |
| 2026-12-10 | **Who may sign in changed after it was built: anyone with an email address, not only invited addresses.** No route, shape, status or code changes. `POST /auth/links` now sends a link to any well-formed address that has not been shut out; a revoked invite shuts its address out; an invite is no longer needed to sign in. Invitation only remains a server setting. | #85 |
| 2026-12-10 | Invite sign-in built as specified. Made explicit, not changed: `DELETE /auth/sessions/current` answers 503 `storage_unavailable` when the session could not be ended; `rate_limited` from the sign-in routes has its own message; `POST /auth/sessions` and a refused link carry `Cache-Control: no-store`. | the invite sign-in pull request |
| 2026-12-10 | **Sign-in changed after it was built: Microsoft Entra ID tokens are replaced by invite-only email links.** Added: `POST /auth/links`, `POST /auth/sessions`, `DELETE /auth/sessions/current`, `POST`, `GET /admin/invites`, `DELETE /admin/invites/{id}`; codes `invalid_link`, `invite_exists`, `invite_not_found`; `rate_limited` also for the sign-in routes. Withdrawn: `auth_unavailable`; access by tenant and domain; the rule that no route takes an email address, replaced by the rule that `POST /auth/links` answers identically for every address. Changed in meaning, not in shape: the bearer token is a session token issued by this API; `forbidden` now only means a student on an admin route; `GET /me` returns `name` as null; routes that need a session can answer `storage_unavailable`. Unchanged: `GET /me`'s shape, the user's stable identifier, the two roles, `unauthenticated` and `forbidden` and their messages, and every other route. | the invite sign-in contract pull request |
| 2026-12-10 | Library built. **One addition:** `file_type` may also be `"other"`, for a stored file whose extension is not one of the three; no such document exists today. Made explicit, not changed: the order, that project files are never listed, and the bounds of `limit`. | the library pull request |
| 2026-12-10 | Queue and limits built as specified; `queued` is now sent. Made explicit, not changed: the order of the checks; a question that leaves the queue does not count; with sign-in disabled the per-user rules are off; `DELETE /conversations/{id}` returns `question_in_progress` only for the caller's own question. The defaults (8, 20, 3600) are unchanged and still proposals: the deployment hardware is not chosen. | the queue pull request |
| 2026-12-10 | Progress events built as specified, without `queued`, which needs the queue of item 8. Made explicit, not changed: `searching` is sent when work starts and covers the rewrite of a follow-up; `writing` is the model's first piece of output; a client that leaves does not stop a question that has started. | the progress events pull request |
| 2026-12-10 | Feedback built as specified. Made explicit, not changed: a reason is stored trimmed; rating again keeps `created_at`; the admin list is ordered by `created_at`; an admin cannot rate a student's answer. | the feedback pull request |
| 2026-12-10 | Follow-ups built as specified. Added, not changed: the stored `answer` of a message is the full response body, so it includes `conversation_id`, `message_id` and `retrieval_query`; and `conversation_not_found` is also returned when a conversation is deleted while its question is being answered. | the follow-up pull request |
| 2026-12-09 | Conversations built as specified. Made explicit, not changed: identifiers are lower-case UUIDs with hyphens, and times are to the second. `DELETE /conversations/{id}` does not yet return `question_in_progress`; that arrives with item 8. | the conversations pull request |
| 2026-12-14 | **Added: schedules and the critical path (item 12).** Planned, not built. `POST /schedules` computes a schedule (dates, slack, critical path) from a task list, with no model and nothing stored. With workflows on, one more workflow, `project_schedule`; the answer that finishes it gains the field `schedule`. One new code, 422 `invalid_schedule`. No existing route, shape, code or status changes. | this pull request |
| 2026-12-14 | **Added: guided workflows (item 11).** Planned, not built; off unless `AIPM_WORKFLOWS=on`, and with it unset no existing route, shape, code or status changes. `GET /workflows` lists them. `POST /ask` and `POST /ask/events` gain the optional request field `workflow` (a name starts one, `"none"` leaves it). `DELETE /conversations/{id}/workflow` leaves one without a question, and `GET /conversations/{id}` gains the top-level field `workflow` (the current state, or null). While a conversation is in a workflow, its answers gain the field `workflow` (name, title, step, steps, question, done), and a workflow's own answers have the new `basis` value `"workflow"`. One new code, 404 `workflow_not_found`. A client that sends no `workflow` and ignores unknown fields is unaffected. | this pull request |
| 2026-12-09 | `GET /me` documents `storage_unavailable` among its errors: it stores the user, so it needs the application database. No shape changed. | the sign-in pull request |
| 2026-12-11 | **Changed, at the owner's decision:** a question the documents do not cover may now be answered from the model's general knowledge. `POST /ask` and the final event of `POST /ask/events` gain `basis` (`documents`, `general_knowledge`, `none`). Before this, `insufficient_context: true` always meant the fixed sentence; it now also covers a general answer, and `limitation` then carries a fixed notice. Off unless `AIPM_GENERAL_ANSWERS=on`. A client that ignores `basis` still shows the answer and the notice. | the general-answers pull request |
| 2026-12-15 | **Added, at the owner's request: saved schedules (item 13) and holidays (item 14).** Planned, not built. Five new routes under `/saved-schedules` keep a schedule's input in the user's account; two new codes, `saved_schedule_not_found` (404) and `saved_schedule_limit` (409). `POST /schedules` gains the optional request field `holidays`, and a Schedule gains `holidays`, always present once built. **One existing message changes when holidays are built:** the `invalid_schedule` message for an unknown field becomes `Only start_date, tasks and holidays are accepted.` The meaning of `calendar` is reworded; its value stays `"weekdays"`. The `project_schedule` workflow does not ask about holidays: its `schedule.holidays` is always empty. | the contract pull request for saved schedules and holidays |
| 2026-12-15 | **Added, at the owner's request: draft plans (item 15).** Planned, not built; off unless `AIPM_WORKFLOWS=on`. `POST /schedules/draft` asks the model for a task list from a description, and the server checks and schedules it. It counts as a question for the queue and the limits. No new code: it uses `invalid_schedule`, `not_found`, `invalid_model_output`, `model_unavailable` and the queue's codes. No existing route, shape or code changes. | the contract pull request for draft plans |
| 2026-12-15 | **Changed, at the owner's request: `GET /documents` is for admins only.** Planned, not built. A student gets 403 `forbidden`; the response for an admin is unchanged. The page already hides the Library from students and does not call the route for them (#229). Sources under an answer are unchanged. Issue #230. |
| 2026-12-15 | **Changed, at the owner's request: Jira is connected with Atlassian's sign-in (OAuth 2.0), not a pasted API token.** Planned, not built. New: `auth` and `site` on a Connector; `POST /connectors/{name}/oauth/start`, `POST /connectors/{name}/oauth/callback`, `GET /connectors/jira/sites`, `PUT /connectors/jira/site`; codes `oauth_state_invalid`, `connector_uses_oauth`, `connector_uses_credentials`; a page route `/connectors/{name}/callback`. When built, `PUT /connectors/jira/credentials` answers 409 and stored Jira tokens are forgotten. Reads, actions and `POST /ask` are unchanged. The shape is the one later connectors use. Issue #240. |
| 2026-12-16 | **Built: Jira is connected with Atlassian's sign-in.** As planned on 2026-12-15, with two details made explicit: `GET /connectors/jira/sites` and `PUT /connectors/jira/site` answer 409 `connector_not_connected` before the user has approved, and `PUT /connectors/jira/site` answers 503 `connector_unavailable`, changing nothing, when the chosen site cannot be read. The server also needs `AIPM_AUTH_LINK_BASE_URL` to start with Jira on, since the callback address is built from it. | the pull request for issue #240 |
| 2026-12-16 | **Corrected: the Jira callback address.** It is built from the scheme and host of `AIPM_AUTH_LINK_BASE_URL`, not from all of it: that setting names the sign-in page (`…/sign-in/verify`), and the callback page is at the top of the site. No route or shape changes. | the pull request for the callback fix |
| 2026-12-16 | **Changed, at the owner's request: Slack, Google Calendar and Microsoft Teams are connected with the service's sign-in (OAuth 2.0), like Jira.** Planned, not built. Their `auth` becomes `"oauth"` and `fields` empty; `PUT /connectors/{name}/credentials` answers 409 `connector_uses_oauth`; credentials stored the earlier way are deleted and those users connect again. No site step: the callback connects at once, and the sites routes answer 404 `connector_not_found` for them. New server settings: `AIPM_SLACK_OAUTH_CLIENT_ID` and `_SECRET`, `AIPM_GOOGLE_OAUTH_CLIENT_ID` and `_SECRET`, `AIPM_MICROSOFT_OAUTH_CLIENT_ID` and `_SECRET`. **Teams changes operations:** it moves from a workflow address to Microsoft Graph; `post_message` now takes `team`, `channel`, `channel_name` and `text` (no `title`), its `result` is `{"key", "url"}` instead of `{"accepted": true}`, and a read `list_channels` is added. Slack's and Google Calendar's operations are unchanged. No new route or code. | the contract pull request for connector sign-in |
| 2026-12-17 | **New, at the owner's request: digests.** Planned, not built (issue #263). The Hermes jobs move from a laptop to a server, so their drafts need a place to be read: `POST /digests` takes a draft from the one account named in `AIPM_DIGEST_ACCOUNT`, and `GET /admin/digests` shows the newest to an admin. No existing route, field or code changes. |
| 2026-12-17 | **Built: digests.** As planned the same day. Two details made explicit: with `AIPM_DIGEST_ACCOUNT` unset the two routes are not registered at all, so they answer the ordinary 404 `not_found` of an unknown path; and a setting that is not one email address stops the server from starting. |
| 2026-12-18 | **Changed, at the owner's request: a partly covered question with general answers on.** No shape changes. With `AIPM_GENERAL_ANSWERS=on`, a question the documents only partly cover, or an answer that itself says what the documents lack, is answered from general knowledge: `basis` `general_knowledge` with `evidence_level` `partial`, the fixed notice in `limitation`, no sources. When no general answer can be given, the supported part is returned with `limitation` `null`. A student is never shown a remark on what the documents do not say (issue #277). |
| 2026-12-18 | **New, at the owner's request: `POST /public/schedules`.** The scheduler without sign-in, so that another developer can call it from a program or a page. Off unless `AIPM_PUBLIC_SCHEDULES=on`. Same request, response and errors as `POST /schedules`; 60 requests a minute per address; open to any origin. It changes the rule that every route except `GET /health` and the sign-in routes needs a session: this one, which reads and stores nothing, does not (issue #287). |
