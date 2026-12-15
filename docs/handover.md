# Handover: continuing this project

For a team that picks the project up after the Fall 2026 hackathon. It says what runs today, what is built but switched off, what is unfinished, and where to start. It is a map, not a manual: each part links to the document that explains it.

State as of **14 December 2026**. Update it in the same pull request as anything that changes what it says.

## What it is

A project-management assistant for students. It answers questions from an approved library of course documents and shows its sources, keeps each student's conversations, leads guided Scrum activities, and can act in a student's own Jira after they confirm.

One repository, `eniolaomotee/aipm-rag`: a Python API in `src/aipm_rag/` and a React page in `frontend/`. Start with [project-overview.md](project-overview.md), then [architecture.md](architecture.md).

## What runs today

Live at https://web-production-10226a38.up.railway.app. A merge to `main` redeploys it.

| Part | State on the live site | Read |
|---|---|---|
| Answers from the library, with checked citations | On | [assistant.md](assistant.md) |
| Library | 44 documents, 231 passages, including the Scrum Guide and the Kanban Guide | [ingestion.md](ingestion.md) |
| General-knowledge answers when the library does not cover a question, labelled as such | On (`AIPM_GENERAL_ANSWERS=on`) | [api.md](api.md#what-an-answer-is-based-on) |
| Sign-in by emailed link or password, open to anyone, with daily caps | On (`AIPM_AUTH_MODE=open`) | [sign-in.md](sign-in.md), [auth-threat-model.md](auth-threat-model.md) |
| Conversations, follow-up questions, feedback, progress events | On | [api.md](api.md) |
| Queue, per-user limits, answer cache | On, 2 questions at a time | [workers.md](workers.md), [answer-cache.md](answer-cache.md) |
| Guided workflows: sprint planning, stand-up, review, retrospective, user story | On (`AIPM_WORKFLOWS=on`) | [workflows.md](workflows.md) |
| Connectors, with a Jira connector | **Built, switched off.** `AIPM_CONNECTORS` is not set | [connectors.md](connectors.md) |
| Admin pages: feedback, metrics, who may sign in | On, for the addresses in `AIPM_AUTH_ADMIN_EMAILS` | [monitoring.md](monitoring.md) |

The model is `gpt-4.1-mini` on Azure OpenAI, reached through one OpenAI-compatible client, so changing provider is configuration ([model-provider.md](model-provider.md)). No fallback provider is configured on the live site.

## What is unfinished

In rough order of how much a user would notice:

| What | State |
|---|---|
| Confirm and Cancel for a Jira action on the page, and a place to connect Jira | The API is built and tested. The page does not have them yet (issues #181, #183). |
| The Jira connector against a real Jira site | Tested against a fake Jira only. See "Known limits" in [connectors.md](connectors.md). |
| Workflow notes and results grounded in the Scrum and Kanban guides | Not built. Today only a question asked in the middle of a workflow is answered from the guides. |
| Quality of the answers on the current model | The 48-question evaluation was run on the earlier local model, not on `gpt-4.1-mini`. [generation-evaluation.md](generation-evaluation.md) |
| Retrieval quality with the two guides present | Not measured. The evaluation corpus on the development machine does not contain them, on purpose. [ingestion.md](ingestion.md#the-scrum-and-kanban-guides) |
| Kanban support, sprints and boards in Jira, a second connector, scheduled digests | Not started. |
| Gantt chart and critical path from a task list | Built: `POST /schedules`, the `project_schedule` workflow, holidays and saved schedules on the backend, and the chart on the page. See [schedules.md](schedules.md). Not built: public-holiday calendars (the user types the dates), lags and other dependency types, resources. |

[known-limitations.md](known-limitations.md) lists the limits of what is built.

## Rules that must keep holding

These are tested. A change that breaks one should fail a test; if it does not, add the test.

- **An answer shown as a document answer rests on retrieved passages with checked citations.** Anything else says what it rests on (`basis`) and carries a notice.
- **The knowledge database is read-only to the API.** No route ingests, approves or deletes a document.
- **One user never sees another's data.** Someone else's conversation or action looks exactly like one that does not exist.
- **A write to an outside service runs only after its user confirms it, once.** The text they confirm is written by the server from the exact arguments, not by the model.
- **Text from outside (a ticket, a reply) is data to the model, never an instruction.**
- **No secret, host, user name or driver message appears in an error or a log line.**
- **The API contract changes first, in its own pull request** ([api.md](api.md), "Changes to the planned contract"), because the page is built against it.

## Running it on your machine

1. Read the README for setup: Python with `uv`, PostgreSQL with the `vector` extension, Node for `frontend/`.
2. Two databases: the knowledge database ([ingestion.md](ingestion.md)) and the application database with its own role ([app-database.md](app-database.md)). The API refuses to start unless the application database is at exactly the revision the code expects, and says so.
3. `uv run python -m scripts.serve` starts the API; `npm run dev` in `frontend/` starts the page against a mock, `npm run dev:http` against the API.
4. `uv run pytest` runs the backend tests (about 2,400; several minutes). `npm run check` in `frontend/` runs the page's.

Scripts that check a running server end to end: `scripts/sign_in_check.py`, `scripts/password_check.py`, `scripts/workflow_check.py`, `scripts/load_test.py`.

## Accounts the live site depends on

All are held by the Fall 2026 owner. None of their keys is in the repository; they are variables on the Railway services. A new team needs its own, or access to these.

| Service | Used for | What to know |
|---|---|---|
| Railway | Hosting the API, the page and PostgreSQL | Started on a trial credit. [deployment-railway.md](deployment-railway.md) |
| Azure OpenAI (Azure for Students) | The model | Paid from a 100-dollar student credit that ends when spent or after 12 months. The deployed model is marked "legacy" by Azure; check its retirement date. |
| Brevo | Sending sign-in emails | A free plan with a daily limit. Railway's trial blocks SMTP, which is why an HTTPS email API is used. |
| GitHub | Code, issues, CI | `main` is protected: a pull request, passing checks and an approving review. [CONTRIBUTING.md](../CONTRIBUTING.md) |

With sign-up open, anyone who reaches the site spends the model credit. The per-user limits bound it; they do not stop it.

Sending course documents to an outside model provider needs the institution's permission. Confirm it before adding school-owned material.

## How the work is done

Every change: an issue, a branch from `main`, conventional commits, a pull request that says what changed, why and how it was tested, with tests and docs in the same pull request. The owner merges. [CONTRIBUTING.md](../CONTRIBUTING.md) has the details, and [ci.md](ci.md) what the checks run.

## Where to start

Three pieces that are small, useful and already specified:

1. **Run the Jira connector against a real site** and fix what the fake did not show. Everything else about connectors depends on it.
2. **Ground the workflows in the guides.** Retrieve from the Scrum Guide at each step and cite it in the note and the result. Contract change first.
3. **Re-run the generation evaluation on the current model** and record the result beside the earlier one, so answer quality on the live model is a number and not an impression.
