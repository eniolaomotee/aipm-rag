# Contributing

This is the team guide for the AI Project Management Assistant. Read it before your first change.

**Merging to `main` deploys to the live site within minutes.** Both the API and the page redeploy from `main` automatically. That is why nobody pushes to `main`, and why every change goes through a pull request that passes CI and is approved by the owner.

## The rules in short

1. Nobody pushes to `main`. It is protected and the push is refused.
2. Every change is a pull request from a branch.
3. A pull request is merged only by the owner (@eniolaomotee), after all three CI checks pass and the owner has approved it.
4. Tests and docs go in the same pull request as the code.
5. No secret, token, password or personal email address is ever committed.

## Setting up

Follow **Setup** and **First run** in the [README](README.md). The frontend has its own steps in [frontend/README.md](frontend/README.md).

You do not need access to the production server, its database or any API key to contribute. Tests use fakes for the model, email and outside services.

## How to make a change

1. **Open an issue** that states the problem or goal in one or two sentences. If one exists (each task on the team board should have one), use it.
2. **Branch from an up-to-date `main`.** Name the branch by type and topic:

   ```
   git checkout main && git pull
   git checkout -b feat/jira-connector
   ```

   Types: `feat`, `fix`, `docs`, `test`, `ci`, `chore`, `refactor`. One concern per branch; if you find a second problem, open a second issue and branch.
3. **Commit in small steps** with [conventional commit](https://www.conventionalcommits.org) subjects that say what the change does, under about 72 characters:

   ```
   feat(connectors): list the open issues of a Jira project
   fix(api): refuse a connector call without a signed-in user
   ```

4. **Run the checks locally** before pushing (see below).
5. **Open a pull request to `main`.** Give it the same title format as a commit, fill in the template (what changed, why, how it was tested), and write `Closes #<issue>` in the body.
6. **Wait for CI and review.** Fix what fails or what the reviewer asks for with a new commit on the same branch; do not force-push over a review. Keep your branch up to date with `main` (GitHub offers an "Update branch" button).
7. The owner merges. Do not merge your own pull request, even if GitHub lets you.

Keep pull requests small enough to review in a few minutes. A large feature is a stack of small pull requests, not one big one. Open a draft pull request early if you want feedback.

## Checks that must pass

CI runs these on every pull request. Run them yourself first:

| Check | What it runs | Locally |
|---|---|---|
| Backend tests | the full Python test suite | `uv run pytest` |
| Frontend checks | type check, tests and build | in `frontend/`: `npm run typecheck`, `npm test`, `npm run build` |
| Secret scan | a scan of the commits for credentials | nothing to run; do not commit secrets |

Never run two `pytest` runs at once on one machine; they share the test databases.

## What a good change looks like

- **A new feature is off by default** behind a setting (an environment variable), like `AIPM_GENERAL_ANSWERS`. Then merging it cannot break what is live, and the owner switches it on when it is ready.
- **Tests come with it.** A bug fix adds a test that fails without the fix.
- **Docs come with it.** If behaviour changes, update the README or the page under `docs/` in the same pull request.
- **A change to the API contract** ([docs/api.md](docs/api.md)) is its own pull request first, says so in its title, and adds a line to "Changes to the planned contract". The frontend is built against that document.
- **Errors never expose** hosts, users, email addresses or driver messages. Follow the existing error shapes in `src/aipm_rag/api.py`.

## Connectors and anything that acts for a user

Extra rules for the hackathon work (Jira and other connectors, automations):

- **Tokens** for outside services come from the environment or are stored per user by the server. Never in the repository, a test, a log line or an error message.
- **Text from outside is untrusted.** A ticket, a document or an email can contain instructions; the assistant must treat it as data and never act on it.
- **Anything that writes or sends** (creates a ticket, sends an email, posts a message) waits for the user to confirm it.
- **Tests use a fake** of the outside service. CI has no network credentials and must not need any.
- **One user never sees another user's data.** Test that explicitly, as the conversation tests do.

## Do not touch

- `data/evaluation/retrieval_questions.json`, `retrieval_questions_v2.json`, `knowledge_questions_v1.json`, `generation_questions_v1.json`: frozen evaluation sets. A change is a new version in a new file.
- `data/evaluation/generation_runs/`: recorded evaluation runs.
- An existing migration under `alembic/` or `alembic_app/`. A schema change is a new migration.
- `.env` files. They are never committed. `deploy/.env.example` and `frontend/.env.example` show the names of settings, with no real values.
- The system prompt in `src/aipm_generation/prompt.py`, unless the pull request says so in its description: changing it invalidates the recorded evaluation.

## Secrets

If you commit a secret by mistake, tell the owner straight away. The secret has to be revoked; deleting the commit is not enough. Test values that look like credentials are generated at run time (see `tests/test_sign_in_email.py`), because the secret scan flags fixed ones.

## Where things are

| Path | What |
|---|---|
| `src/aipm_rag/` | the API, sign-in, conversations, retrieval, the assistant |
| `src/aipm_generation/` | the answer prompt, schema, citation check |
| `frontend/` | the React page |
| `tests/` | backend tests |
| `docs/` | the API contract, threat model, deployment and design notes |
| `deploy/` | Docker and server files |

## Questions

Ask in the team chat or open a draft pull request. Asking early is cheaper than a pull request that has to be redone.
