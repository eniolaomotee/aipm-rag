# Continuous integration

Two GitHub Actions workflows check every pull request and every push to `main`. Neither publishes or deploys anything.

## `CI` (`.github/workflows/ci.yml`)

| Job | What it runs |
|---|---|
| Secret scan | gitleaks over the pull request's commits. |
| Backend tests | `uv run pytest` against a throwaway PostgreSQL with pgvector, started for the job. It creates the four databases the tests name (`aipm_rag_knowledge`, `aipm_rag_test`, `aipm_rag_app`, `aipm_rag_app_test`). |
| Frontend checks | In `frontend/`: `npm ci`, typecheck, tests and a production build. |

The tests that need a real model, the real serving role or the real application role stay skipped, as they are on a development machine without their opt-in settings.

## `Images` (`.github/workflows/images.yml`)

Builds `deploy/Dockerfile.api` and `deploy/Dockerfile.web` without pushing them. It runs on `main` and on pull requests that change the deployment files, the dependencies or the workflow itself.

## Conventions

- Third-party actions are pinned to a commit, with the release in a comment. To update one, change both.
- Workflows get read-only access to the repository. A job that needs more says so and why.
- No secret is stored for these workflows. The test database exists only inside the job and asks for no password.

## Requiring the checks

Checks only block a merge when the branch is protected. In the repository's settings, under Branches, add a rule for `main` that requires `Secret scan`, `Backend tests` and `Frontend checks`.

## Deployment

Nothing deploys automatically yet: that depends on where the project is hosted. Most platforms that build from a repository can be told to deploy `main` only after these checks pass.
