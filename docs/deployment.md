# Deploying on one server

How to run the assistant for other people: one server with Docker, running the database, the API and the page behind HTTPS. The files are in `deploy/`.

Status: **run once as a trial on a development machine (10 December 2026), not yet on a server.** Both images build; the database, the two roles, the API and the proxy start as described below; sign-in, a question with progress events, a repeated question from the cache, the page and an emailed-link address all worked through the HTTPS proxy with a self-signed certificate on `localhost`. In that trial the model was an Ollama on the host, not the `ollama` service, and no email was sent. Not tried: a real name and certificate, real email, the `ollama` service, backups and restore, several workers, and any hosted model provider.

Measured in that trial: the API image is 2.9 GB; the API used about 500 MB of memory idle and 560 MB after answering; the database and the proxy about 60 MB each. The first start took about a minute, most of it downloading and loading the two retrieval models.

## What runs

| Service | What it is | Reachable from |
|---|---|---|
| `web` | Caddy: serves the page, obtains the HTTPS certificate, forwards `/api/...` to the API | the internet, ports 80 and 443 |
| `api` | The HTTP API (`scripts.serve`) | `web` only |
| `db` | PostgreSQL 17 with pgvector: the knowledge database and the application database | the other services only |
| `ollama` | Optional: the model, when it runs on this server | `api` only |
| `admin` | Not a running service: a container started by hand for migrations. The only one that holds the database owner's credentials | — |

An address that is not a file, such as `/sign-in/verify` from an emailed link, is answered with the page's `index.html`, so links open.

## Decisions that are yours

- **The server.** Any Linux machine with Docker and a public address. With the model on the same server it needs enough memory for the model plus the API; with a hosted model a small server is enough. Neither has been measured on a server.
- **The model.** On this server with Ollama (`AIPM_MODEL_PROVIDER=ollama`, start with `--profile ollama`), or a hosted provider (`AIPM_MODEL_PROVIDER=openai`). A hosted provider is sent the retrieved passages of school documents: get the institution's permission first, and run the evaluation on that model before students use it. See [model-provider.md](model-provider.md).
- **The name** (`SITE_ADDRESS`) and its DNS record.
- **The mail sender.** A personal Gmail account works for a small beta; a sender on your own domain is better before wider use.

## Before you start

- A DNS record for the name pointing at the server, and ports 80 and 443 open to it. Caddy cannot obtain a certificate otherwise.
- Outgoing mail allowed (port 587). Some networks and hosting providers block it; sign-in emails then fail with `SMTPServerDisconnected` in the API's log.
- Docker with the Compose plugin.

Every command below is run from the repository root on the server. To save typing:

```
alias dc='docker compose -f deploy/compose.yaml --env-file deploy/.env'
```

## First deployment

### 1. Settings

```
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
```

Fill it in. Generate each password with `openssl rand -base64 30`. `deploy/.env` is not committed and is not copied into any image.

### 2. Start the database and create the two databases

```
dc up -d --wait db                  # --wait: the database restarts once while it initialises
dc exec db sh -c 'createdb -U "$POSTGRES_USER" aipm_rag_knowledge && createdb -U "$POSTGRES_USER" aipm_rag_app'
```

### 3. Load the documents

The knowledge database is copied from the machine where the documents were ingested; nothing is re-ingested or re-embedded. On that machine:

```
pg_dump -Fc --no-owner --no-acl -d aipm_rag_knowledge -f knowledge.dump
```

Copy `knowledge.dump` to the server (it contains the text of the documents: treat it like them, and delete it afterwards), then:

```
dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" --no-owner -d aipm_rag_knowledge' < knowledge.dump
dc run --rm admin alembic current        # the knowledge database's revision; should say (head)
```

To ingest on the server instead, see [ingestion.md](ingestion.md); the documents and the manifest would have to be copied there.

### 4. Create the application tables

```
dc run --rm admin alembic -c alembic_app.ini upgrade head
```

### 5. Create the API's two database roles

This is administrative SQL and nothing in the repository runs it: read it, then run it by hand. The reasons for each line are in [serving-role.md](serving-role.md) and [app-database.md](app-database.md).

```
dc exec db sh -c 'psql -U "$POSTGRES_USER" -d postgres'
```

```sql
CREATE ROLE aipm_serving LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 10;
ALTER ROLE aipm_serving SET default_transaction_read_only = on;
CREATE ROLE aipm_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 20;
\password aipm_serving
\password aipm_app

\connect aipm_rag_knowledge
GRANT CONNECT ON DATABASE aipm_rag_knowledge TO aipm_serving;
GRANT USAGE ON SCHEMA public TO aipm_serving;
GRANT SELECT ON source_documents, document_versions, chunks, chunk_embeddings, embedding_models TO aipm_serving;

\connect aipm_rag_app
GRANT CONNECT ON DATABASE aipm_rag_app TO aipm_app;
GRANT USAGE ON SCHEMA public TO aipm_app;
GRANT SELECT, INSERT, UPDATE, DELETE
    ON users, conversations, messages, feedback,
       invites, sign_in_links, sessions, passwords, answer_cache,
       queue_tickets, limit_events,
       connector_credentials, connector_actions, saved_schedules,
       connector_oauth_states, digests TO aipm_app;
GRANT SELECT ON alembic_version TO aipm_app;
```

`\password` asks for each password; type the ones you put in `deploy/.env` as `SERVING_DB_PASSWORD` and `APP_DB_PASSWORD`. If a role's connection limit is too low for several workers, raise it.

The API checks both roles when it starts and refuses to start, naming what is wrong, if a role is missing a right or has too many.

### 6. The model

On this server:

```
dc --profile ollama up -d ollama
dc exec ollama ollama pull gemma4:e2b-it-qat
```

Or a hosted provider: set the four `AIPM_MODEL_*` lines and `AIPM_MODEL_ALLOW_EXTERNAL=yes` in `deploy/.env`, and do not start `ollama`.

### 7. Start everything

```
dc up -d --build                    # add --profile ollama if the model is local
dc logs -f api                      # the first start downloads the two retrieval models
```

Then check, from anywhere:

```
curl https://<name>/api/health      # {"status":"ok"}
```

`/api/ready` needs a signed-in user, so it cannot be checked with a bare `curl`. The page calls it after sign-in and says so if the assistant is not ready.

Open `https://<name>`, sign in with an admin address, ask a question, and open History, Library and Admin. `uv run python -m scripts.sign_in_check` from a development machine can run the sign-in checks against it.

### 8. Backups

```
sh deploy/backup.sh                       # the application database: users, conversations, feedback
sh deploy/backup.sh aipm_rag_knowledge    # after each change to the documents
```

Nightly, with cron on the server (`crontab -e`):

```
15 2 * * * cd /path/to/repository && sh deploy/backup.sh >> backups/backup.log 2>&1
```

Backups older than 14 days are deleted (`KEEP_DAYS`). They hold students' questions: keep them readable by administrators only, and copy them to another machine. A backup that has never been restored is not yet a backup: try the restore once.

## Restoring

Into an empty database, then the grants of step 5 for that database again:

```
dc stop api
dc exec db sh -c 'dropdb -U "$POSTGRES_USER" aipm_rag_app && createdb -U "$POSTGRES_USER" aipm_rag_app'
dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" --no-owner -d aipm_rag_app' < backups/aipm_rag_app-<time>.dump
dc start api
```

`dropdb` deletes everything in that database. Make sure the backup file is the one you mean first.

## Updating

```
git pull
dc build
dc run --rm admin alembic -c alembic_app.ini upgrade head
# If the release notes or docs/app-database.md name new tables: grant them to aipm_app (step 5).
dc up -d
```

Take a backup before a migration. The API refuses to start if the application database is not at the revision it expects, or if its role lacks a right on a new table, and says which.

## Several API workers

One worker is the default and is enough to begin with. The state is already shared (`AIPM_API_SHARED_STATE=database`), so to run two, add to the `api` service in a Compose override file:

```yaml
services:
  api:
    command: ["/app/.venv/bin/python", "-m", "scripts.serve", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
```

See [workers.md](workers.md) for when that helps and what it costs.

## What to watch

`GET /api/admin/metrics` as an admin, and `dc logs api`; see [monitoring.md](monitoring.md).

## Security notes

- The API and the database publish no ports; only Caddy is reachable.
- The API holds the two least-privileged roles only. The owner's password is in `deploy/.env` on the server and is given to the `db` and `admin` containers, never to `api`.
- The API trusts the forwarded client address from the proxy's fixed address only (`FORWARDED_ALLOW_IPS`), so the per-client sign-in limits see the real caller and a caller cannot choose their own address.
- The containers run the API as a user without privileges.
- `deploy/.env` holds every secret in plain text. Restrict who can log in to the server.
- Not included: a firewall, intrusion detection, log shipping, and the bot check on the sign-in form that was postponed until the server is public. See [auth-threat-model.md](auth-threat-model.md).

## Known limits

- **Not yet run on a server.** See Status above.
- **The API image installs PyTorch's CPU-only build on Linux.** The server runs its two retrieval models on CPU, so the GPU libraries are left out (`[tool.uv.sources]` in `pyproject.toml`). A server with a GPU would not use it for retrieval.
- **One server, no redundancy.** If it is down, the assistant is down.
- **Certificates need the name to resolve to the server.** For a trial without a name, set `SITE_ADDRESS=localhost`: Caddy then uses a certificate browsers will warn about, and emailed links point at `https://localhost`.
- **The retrieval models are downloaded from Hugging Face on first start** into the `models` volume, so the first start needs internet access and takes a few minutes.
