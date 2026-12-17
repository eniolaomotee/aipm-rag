# Deploying on Railway

Status: **deployed once, on 2026-12-11, without a model.** The three services run on Railway (PostgreSQL 18 with pgvector 0.8.7). Checked on the live address: the page and an emailed-link address are served; a request without a session is refused; a sign-in email was accepted by Brevo with no error in the log; and, with a throwaway account that was removed afterwards, sign-in by link, `GET /ready` (database and storage ok, model not reachable), the document list, an admin route refusing a student, setting a password, signing in with it, a wrong password being refused, and signing out. The API's log shows the caller's real address, so the per-client limits count callers and not the proxy. Asking a question answers `model_unavailable`, as intended until a provider is set. Not checked: that the email arrives and its link works from a mailbox, the page in a browser, a hosted model, backups, and automatic deployment from GitHub.

The single-server way, with Docker Compose, is in [deployment.md](deployment.md). The images are the same ones.

## What is different on Railway

| | One server (Compose) | Railway |
|---|---|---|
| HTTPS | Caddy obtains the certificate | Railway terminates HTTPS; Caddy serves plain HTTP on `PORT` |
| The API's address | `api:8000` | `api.railway.internal:8000`, on the project's private network |
| The caller's address | Caddy sees it | Railway's edge passes it in `X-Real-IP` |
| Sign-in email | SMTP | Brevo's HTTPS API: Railway allows SMTP only on its Pro plan |
| The database | The `db` service | Railway's Postgres, which includes pgvector |
| The model | `ollama` service or a provider | A hosted provider only |

`deploy/Caddyfile.railway` holds the proxy's part of that. The API image is unchanged.

## Plan and limits

The API needs about 560 MB of memory (measured), so a plan that allows at least 1 GB per service: the 30-day trial or Hobby. The permanent Free plan allows 0.5 GB and is too small. The API image is 2.9 GB; the trial and Free plans allow 4 GB.

## Services

One project with three services, and a fourth for the scheduled digests:

| Service | Built from | Public? |
|---|---|---|
| `Postgres` | Railway's database | No (a temporary public address while loading data) |
| `api` | `deploy/Dockerfile.api` | No |
| `web` | `deploy/Dockerfile.web` with `CADDYFILE=deploy/Caddyfile.railway` | Yes: the only public address |
| `hermes` | `deploy/Dockerfile.hermes` | No. Hermes Agent with the four digest jobs; it calls Jira and the site's public address. See [hermes.md](hermes.md#on-a-server). |

```
railway init --name aipm-rag
railway add --database postgres
railway add --service api
railway add --service web
```

## The database

Railway's Postgres has one database and one all-powerful user. As on a single server, the API is given two least-privileged roles instead of that user, and two databases.

1. Give the database a temporary public address: `railway tcp-proxy create --port 5432 --service Postgres` prints a host and a port. Connect with `psql` to that host and port, as the user and password in the service's `PGUSER` and `PGPASSWORD`.
2. Create `aipm_rag_knowledge` and `aipm_rag_app`, and run `CREATE EXTENSION vector;` in `aipm_rag_knowledge`.
3. Load the documents from a dump of the development machine's knowledge database, as in [deployment.md](deployment.md#3-load-the-documents): `pg_restore --no-owner -d <public address of aipm_rag_knowledge> knowledge.dump`.
4. Create the application tables from a development machine, pointing the owner settings at the public address: `DB_HOST=… DB_PORT=… DB_USER=… DB_PASSWORD=… uv run alembic -c alembic_app.ini upgrade head`.
5. Create the roles `aipm_serving` and `aipm_app` and their grants with the SQL of [deployment.md, step 5](deployment.md#5-create-the-apis-two-database-roles).
6. Remove the public address again: `railway tcp-proxy delete <id> --service Postgres --yes`.

## Variables

On `api`:

| Variable | Value |
|---|---|
| `RAILWAY_DOCKERFILE_PATH` | `deploy/Dockerfile.api` |
| `AIPM_ENV` | `production` |
| `DB_HOST`, `DB_PORT` | `${{Postgres.PGHOST}}`, `${{Postgres.PGPORT}}` |
| `DB_NAME` | `aipm_rag_knowledge` |
| `SERVING_DB_USER`, `SERVING_DB_PASSWORD` | the serving role |
| `APP_DB_USER`, `APP_DB_PASSWORD` | the application role |
| `AIPM_AUTH_MODE` | `open` or `invite` |
| `AIPM_AUTH_ADMIN_EMAILS` | the admins' addresses |
| `AIPM_AUTH_LINK_BASE_URL` | `https://<the web service's public address>/sign-in/verify` |
| `AIPM_EMAIL_MODE` | `brevo` |
| `AIPM_BREVO_API_KEY`, `AIPM_EMAIL_FROM` | the Brevo key, and a sender verified in Brevo |
| `AIPM_API_SHARED_STATE` | `database` |
| `PORT` | `8000`: where Railway's health check calls the API. The API listens on 8000 whatever this says |
| `FORWARDED_ALLOW_IPS` | `*`: the API has no public address, so only the `web` service can reach it |
| `AIPM_MODEL_PROVIDER`, `AIPM_MODEL_NAME`, `AIPM_MODEL_API_KEY`, `AIPM_MODEL_ALLOW_EXTERNAL` | the hosted provider ([model-provider.md](model-provider.md)), for example `anthropic`, `claude-haiku-5-5`, the key and `yes`. Until they are set, questions answer `model_unavailable` |

On `web`:

| Variable | Value |
|---|---|
| `RAILWAY_DOCKERFILE_PATH` | `deploy/Dockerfile.web` |
| `CADDYFILE` | `deploy/Caddyfile.railway` |
| `PORT` | `8080` |
| `API_UPSTREAM` | `${{api.RAILWAY_PRIVATE_DOMAIN}}:8000` |

Set secrets with `railway variable set NAME --stdin` so that they are not on the command line.

## Health check on the API

Set the `api` service's health check path to `/health` with a timeout of 300 seconds (service Settings, Deploy, Healthcheck Path). The API downloads its retrieval models at each start, which takes about a minute. Without the check Railway sends requests to the new copy before it listens, and every deployment gives about a minute of 502 answers; this was seen on 2026-12-11. With it, the old copy serves until the new one answers: a redeployment watched every two seconds showed no failed request.

`railway environment edit --service-config … deploy.healthcheckPath` reported "No changes to apply" with CLI 5.58.0; the dashboard, or the `serviceInstanceUpdate` mutation of Railway's API, sets it.

## Configuration as code

`.railway/railway.ts` describes the whole Railway project: the `web` and `aipm-rag` services and where they build from, the Postgres service and its volume, the health check on the API, the region and replica count, and the **name** of every variable each service has. It was imported from the live project with `railway config pull`.

- **Railway does not read it when it deploys.** A merge to `main` deploys exactly as before. The file changes Railway only when someone runs `railway config apply`.
- **No values of secrets are in it.** A variable written `preserve()` keeps whatever is set on Railway. Only three settings are written out, because they are not secret and a rebuild needs them: the two Dockerfile paths and the Caddyfile path. Never write a key, a password or an email address into this file, and never run `railway config pull --include-variables`.
- **Why not `railway.toml`:** Railway has deprecated it (Config as Code) and stops reading it on 2027-01-01. Do not add one.

### Checking that the file still matches Railway

Needs Node 22.6 or newer, the Railway CLI signed in and linked to the project, and the SDK the file imports:

```
cd .railway && npm ci --ignore-scripts && cd ..
railway config plan
```

`plan` only reads. "Your Railway configuration is already up to date." means the dashboard and the file agree. Anything else is drift: someone changed the dashboard, or the file. Run it after any change made in the dashboard, and bring the file up to date in a pull request (`railway config pull --force`, then review the diff).

### Changing Railway from the file

Change the file in a pull request, and after it is merged run `railway config plan`, read every line, then `railway config apply`.

**An apply deletes what the file leaves out**: a service, a variable, and the database volume with every document and account in it. Never apply a plan that shows a delete you did not intend, and never pass `--confirm-destructive` to get past one. Nothing applies automatically: there is no workflow that runs `apply`, on purpose.

### What is still by hand

- Variable values: set with `railway variable set NAME --stdin` or in the dashboard.
- The databases inside Postgres, their roles and grants, the corpus, and migrations: [The database](#the-database) and [app-database.md](app-database.md).
- The public address is one Railway generated; generated addresses are not part of the file.

## Deploying

```
railway up --service api --detach
railway up --service web --detach
railway domain --service web --port 8080
```

Then open the address, create an account or ask for a link, and check History, Library and Admin. `scripts.sign_in_check` and `scripts.password_check` run against it with `--url https://<address>/api`.

## Known limits

- **Deployed once, by hand.** See Status for what was and was not checked. In the first deployment the API service is named `aipm-rag`, not `api`; `API_UPSTREAM` names whichever it is.
- **Both services are connected to the repository and redeploy on every push to `main`**, the API included when only the page changed. Connect one with `railway service source connect --repo <owner>/<repo> --branch main --service <name>`.
- **A push to `main` redeploys a service that is connected to the repository.** `main` must contain the Brevo sender and these files before that happens, or the new deployment cannot start with `AIPM_EMAIL_MODE=brevo`.
- **The caller's address is believed from `X-Real-IP`.** That is right only while the `web` service is reachable through Railway's edge alone, and while the edge sets that header itself. If either changed, the per-client sign-in limits could be evaded or shared.
- **The retrieval models are downloaded at every start**, about a minute, because no volume is attached: a Railway volume is mounted for root and the API does not run as root.
- **No backups are set up.** `deploy/backup.sh` is written for the Compose stack.
- **One API process.** More need the shared state that is already switched on, and more memory.
