# The application database

The API stores users, conversations, messages and feedback, and what sign-in keeps: invites, sign-in links and sessions. None of that goes into the knowledge database. It goes into a second database, reached with a second role:

| | Knowledge database | Application database |
|---|---|---|
| Name | `aipm_rag_knowledge` | `aipm_rag_app`, or `APP_DB_NAME` |
| Holds | Documents, chunks, embeddings | Users, conversations, messages, feedback, invites, sign-in links, sessions, password hashes |
| Written by | `scripts/ingest_corpus.py` only | The API |
| The API connects as | The serving role: `SELECT` only ([serving-role.md](serving-role.md)) | The application role: rows of its seven tables only |
| Migrations | `alembic/`, `alembic.ini` | `alembic_app/`, `alembic_app.ini` |
| Models | `aipm_rag.db_models` (`Base`) | `aipm_rag.app_models` (`AppBase`) |
| Opened by | `aipm_rag.serving` | `aipm_rag.app_database` |

Status: the database, its migrations, the role check and the readiness check are built. Users, conversations, messages and feedback are stored. The dedicated role has been checked against descriptions of roles and against the project's own user, which it refuses; it has not been run against a real restricted role, because creating one is an administrative step (below).

## What keeps the two apart

- **Different sessions.** Retrieval keeps the read-only sessions it had. The application's sessions are created separately and are never handed to retrieval. There is no session that can reach both databases.
- **Refused by name.** `aipm_rag_knowledge`, `aipm_rag`, `aipm_rag_test` and whatever `DB_NAME` names cannot be the application database. `APP_DB_NAME` set to one of them is refused before any connection is made, for the API and for the migrations alike.
- **Different roles.** The serving role can only read the corpus. The application role is refused at startup if it holds any privilege, reading included, on any table of the knowledge database.
- **No shared table.** A test fails if the two sets of models ever share a table name or a metadata object, and another records every statement sent through the application's sessions and fails if one names a knowledge table.

The serving role, its grants and `aipm_rag.serving` are unchanged by any of this.

## Tables

| Table | Holds |
|---|---|
| `users` | One row per person who has signed in: address, and the identity derived from it (`tenant_id` is `invite`, `object_id` the address's SHA-256). No role; `name` is null. A password, if the person chose one, is in `passwords`, not here. |
| `conversations` | Belongs to a user. Title and times. |
| `messages` | A question or an answer, ordered within a conversation. An answer keeps the response that was returned for it. |
| `feedback` | At most one rating (`up` or `down`) per answer, with an optional reason. |
| `invites` | An address that may sign in. Revoking sets a time and keeps the row; at most one invite per address is in force. |
| `sign_in_links` | A link that was emailed and not yet used: the address, the SHA-256 hash of the link's token, and when it expires. Using a link deletes its row. |
| `passwords` | The password of an address, for someone who chose one: the address, a salted scrypt hash with its parameters, when it was confirmed, and, while it is pending, the SHA-256 hash of the one link that confirms it. Never the password. |
| `sessions` | A signed-in browser: the user, the SHA-256 hash of the session token, when it expires, and whether it was started by a link or a password. Signing out or revoking the invite deletes it. |
| `answer_cache` | An answer to a first question, kept to be given again: a SHA-256 key, the answer, when it expires and how often it was given. No question text and no user. See [answer-cache.md](answer-cache.md). |
| `queue_tickets` | One row per question waiting or being answered, when workers share the queue. Users and conversations as SHA-256 hashes only. See [workers.md](workers.md). |
| `limit_events` | One row per counted attempt behind a limit (a question, a sign-in link). The scope of the limit and a SHA-256 hash of who is counted; rows older than a day are removed. |

No token is stored in any of these, only its hash, so a copy of the database signs nobody in. The last three tables are written by `aipm_rag.sign_in_store`; see [sign-in.md](sign-in.md).

Deleting a conversation deletes its messages and their feedback; deleting a user deletes all of it, and their sessions. The database enforces that, and also refuses a second rating of an answer, an answer without its stored response and a role other than `user` or `assistant`.

## Setting it up

### 1. Create the database and migrate it

As the project's own database user, which will own it:

```
createdb aipm_rag_app
uv run alembic -c alembic_app.ini upgrade head
```

The tests need a second, empty one. They drop and recreate its tables on every run:

```
createdb aipm_rag_app_test
```

No extension is needed in either.

In development that is all. With `APP_DB_USER` and `APP_DB_PASSWORD` unset, the API connects as the project's user and logs a warning that the role's privileges are not verified.

### 2. Create the application role (required for production)

> **This SQL is an administrative operation. Nothing in this repository runs it.** A person with administrative access to the PostgreSQL server reviews it and runs it by hand.

As a superuser, or a role with `CREATEROLE`:

```sql
CREATE ROLE aipm_app
    LOGIN
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    NOINHERIT
    CONNECTION LIMIT 20;
```

Set the password with psql's `\password aipm_app`, which prompts for it and sends only a hash.

Then, connected to `aipm_rag_app` as its owner:

```sql
REVOKE ALL ON DATABASE aipm_rag_app FROM PUBLIC;
GRANT CONNECT ON DATABASE aipm_rag_app TO aipm_app;
GRANT USAGE ON SCHEMA public TO aipm_app;

GRANT SELECT, INSERT, UPDATE, DELETE
    ON users, conversations, messages, feedback,
       invites, sign_in_links, sessions, passwords, answer_cache,
       queue_tickets, limit_events,
       connector_credentials, connector_actions, saved_schedules,
       connector_oauth_states, digests TO aipm_app;

-- Read only: the API checks that the database has been migrated.
GRANT SELECT ON alembic_version TO aipm_app;
```

Grant nothing in `aipm_rag_knowledge`. Repeat the table grants after a migration that adds a table; there are no default privileges, on purpose, so a new table is unusable until someone grants it.

The role cannot create, alter or drop anything, so it cannot run migrations. Those stay with the owner.

### Upgrading a database made before sign-in by invitation

A database created with the first migration has four tables. Migrate it, as its owner, and then give the application role the three new ones; until both are done the role is refused at startup, which names the tables it lacks:

```
uv run alembic -c alembic_app.ini upgrade head
```

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON invites, sign_in_links, sessions TO aipm_app;
```

### Upgrading a database made before the answer cache

The migration adds the table `answer_cache` and a column `messages.cache_key`. As the owner of the database, not as `aipm_app`:

```
uv run alembic -c alembic_app.ini upgrade head
```

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON answer_cache TO aipm_app;
```

The server checks at startup that the role holds these rights and does not start in production without them.

### Upgrading a database made before passwords

The migration adds the table `passwords` and the column `sessions.started_by`. As the owner of the database:

```
uv run alembic -c alembic_app.ini upgrade head
```

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON passwords TO aipm_app;
```

The server does not start in production until both are done.

### Upgrading a database made before shared queues and limits

The migration adds `queue_tickets` and `limit_events`. As the owner of the database:

```
uv run alembic -c alembic_app.ini upgrade head
```

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON queue_tickets, limit_events TO aipm_app;
```

The grant is needed whether or not several workers are run: the startup check covers every table.

### Upgrading a database made before saved schedules

The migration adds `saved_schedules`: the input of a schedule (name, start date, tasks, holidays) that a user saved, deleted with the user. Migrate, then grant the application role its rows:

```
uv run alembic -c alembic_app.ini upgrade head
```

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON saved_schedules TO aipm_app;
```

The server does not start in production until both are done.

### Upgrading a database made before connectors

The migration adds `connector_credentials` (each user's credentials for a connector, encrypted with `AIPM_CONNECTOR_KEY`) and `connector_actions` (the writes the assistant proposed and what became of them). They exist whether or not any connector is switched on. A later migration (`b3e5f7a9c1d2`) adds `connector_oauth_states` (grant it to the application role: `GRANT SELECT, INSERT, UPDATE, DELETE ON connector_oauth_states TO aipm_app;`), the hashed one-time values of connections being made on a service's own sign-in page, and deletes Jira credentials stored as a pasted API token, cancelling the pending actions that would have used them. As the owner of the database:

```
uv run alembic -c alembic_app.ini upgrade head
```

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON connector_credentials, connector_actions TO aipm_app;
```

The server does not start in production until both are done.

### 3. Configure the API

| Variable | Default | Meaning |
|---|---|---|
| `APP_DB_NAME` | `aipm_rag_app` | The application database. |
| `APP_DB_USER` | none | The application role, for example `aipm_app`. |
| `APP_DB_PASSWORD` | none | Its password. |

Host and port are `DB_HOST` and `DB_PORT`, as for everything else. Set both of `APP_DB_USER` and `APP_DB_PASSWORD` or neither; one without the other is refused. With `AIPM_ENV=production` the role is compulsory.

## What is checked at startup

`scripts.serve` opens the application database before it loads anything else. It prints the reason and exits with status 5, listening on nothing, when:

- the name is one of the refused databases;
- one credential is set without the other, or production has no dedicated role;
- the database cannot be reached;
- a dedicated role is configured and is not acceptable.

An acceptable role:

| Must | Must not |
|---|---|
| Have `USAGE` on the schema | Be a superuser, or able to create databases or roles, replicate or bypass row security |
| Have `SELECT`, `INSERT`, `UPDATE` and `DELETE` on the seven tables | Be a member of any other role |
| Have `SELECT` on `alembic_version` | Own the database, the schema or any table, or be able to create anything |
| | Have `TRUNCATE`, `REFERENCES` or `TRIGGER` on a table, any privilege on any other table, or any use of a sequence |
| | Have any privilege on any table or sequence of `aipm_rag_knowledge`, or be able to create anything there |

The questions are put to PostgreSQL's own privilege functions, so grants to `PUBLIC` and ownership count as well as direct grants. For the last row the role's credentials are used to open a read-only connection to the knowledge database and ask the same questions there. Not being able to connect at all passes. On this project's shared server every role can connect to every database through `PUBLIC` ([serving-role.md](serving-role.md)); that alone gives no access to a table and is accepted.

The project's own user is not checked, as for serving. It owns both databases and would fail most of the table, which is why production does not allow it.

A database that is reachable and not migrated does not stop startup. `GET /ready` reports it, and reports an outage that happens later:

| `checks.storage.reason` | Meaning |
|---|---|
| `the application database cannot be reached` | Not running, or the settings do not point at it. Also given when the role cannot read `alembic_version`. |
| `the application database has not been migrated` | Run `uv run alembic -c alembic_app.ini upgrade head`. |

## Tests

`tests/test_app_database.py`, on `aipm_rag_app_test`: the migration matches the models and can be undone; what the tables refuse; cascades; the refused database names; credentials; that errors name no host, user or password; the role rules, one case per rule; readiness; and that storing touches no knowledge table.

`tests/test_sign_in_store.py`, on the same database: invites, links and sessions. A link works once, also when six callers exchange it at the same moment; an expired link fails; an uninvited address gets no link and nothing is stored; revoking an invite ends its sessions and links and nobody else's; only hashes are stored. `tests/test_sign_in_email.py` covers the email sender and `tests/test_invite_script.py` the command-line script.

`tests/test_app_role.py` is opt-in and skipped in a normal run. It needs the real role and a migrated database, and only reads:

```
AIPM_APP_ROLE_TEST=1 uv run pytest tests/test_app_role.py -v
```

## Known limits

- **The dedicated role has not been exercised for real.** See the status above.
- **No retention.** Nothing is deleted automatically, except expired sign-in links and sessions, which are removed as new ones are made and by `python -m scripts.invite purge`.
- **No encryption** beyond what PostgreSQL and its disk provide. Whoever operates the server can read every conversation.
- **Backups** are the operator's. A conversation deleted through the API stays in any backup taken before.
