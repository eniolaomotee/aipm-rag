# Project overview: what exists and what we are building

The one document the whole team works from. If something here is wrong or a decision changes, change it here in a pull request, so everyone sees it. Last updated 2026-12-11. Demo: **18 December 2026**.

## In one sentence

Today it is an assistant that answers project-management questions from the school's own documents and shows its sources. For the demo it becomes a **project co-pilot**: it also plans a Scrum sprint in the chat, creates the tickets in Jira after the user confirms, and sends the team a digest.

## There is one codebase

Everything is built in this repository (`eniolaomotee/aipm-rag`): a Python API and a React page, deployed on Railway.

The team task board mentions `PM_Assistant.py`, Streamlit and a local Ollama model (`gemma4:e4b`). **Those are not what we build on.** Wherever the board says:

| The board says | Read it as |
|---|---|
| `PM_Assistant.py` | the API in `src/aipm_rag/` |
| a Streamlit view | a page in `frontend/` (React) |
| Ollama tool calling with `gemma4:e4b` | tool calling through the model provider in `src/aipm_rag/model_provider.py`, served by Azure OpenAI (see Decisions made) |
| "the existing Google Calendar tool" | does not exist here; it would be a new connector |

## What exists today

Live at https://web-production-10226a38.up.railway.app. Merging to `main` redeploys it.

| Area | What works | Read more |
|---|---|---|
| Answers | A question is searched in the library, the model answers only from the passages found, and every citation is checked before the answer is shown. If the documents do not cover it, a labelled general answer or a fixed sentence. | `docs/assistant.md` |
| Library | 44 approved documents (231 passages) on the live site: the course's project-management material and templates, plus the Scrum Guide and the Kanban Guide (added 14 December 2026). The development machine's copy holds the first 42; see `docs/ingestion.md`. A read-only list in the page. | `docs/ingestion.md` |
| Search | Vector search, keyword search, a fusion of both and a reranker, measured on a test set. | `docs/retrieval.md`, `docs/knowledge-evaluation.md` |
| Conversations | History per user; follow-up questions ("explain that more simply") are understood from earlier turns. | `docs/assistant.md` |
| Sign-in | Email link or password. Two roles: student and admin. One user can never read another user's data. | `docs/sign-in.md`, `docs/auth-threat-model.md` |
| Feedback and admin | Thumbs up or down per answer; an admin page with feedback and usage numbers. | `docs/monitoring.md` |
| Limits | A queue, a rate limit and a daily quota per user, an answer cache. | `docs/workers.md`, `docs/answer-cache.md` |
| Model | Replaceable by setting: Ollama, any OpenAI-style API, or Claude. | `docs/model-provider.md` |
| Quality | About 2,000 backend tests, frontend tests, CI on every pull request, a secret scan. | `docs/ci.md` |
| The contract | Every route, request, response and error. The page is built against it. | `docs/api.md` |

**State on 2026-12-11:** the site is up, but **no model is connected** (the owner switched it off after the first demo to stop spending). Sign-in, history and the library work; new questions answer "the language model cannot be reached".

**What it does not do yet:** it cannot act. It has no tools, no connection to Jira or any outside service, no projects or tasks, no scheduled work.

## What we are building for 18 December

The demo is one story, and every task serves it:

> A student signs in and describes a project → plans a Scrum sprint in the chat, using the course's templates → confirms, and the tickets appear in Jira → the next morning's stand-up digest arrives.

| # | Piece | What "done" means | Owner |
|---|---|---|---|
| 1 | Connector layer | One interface every connector plugs into: the model can call a tool, reads run directly, and anything that writes waits for the user's confirmation. Tokens are stored per user by the server. | Nicolas |
| 2 | Jira connector | From the chat: list issues and sprints, summarise a backlog, create or update tickets after confirmation. Tested against a fake Jira. | Eniola |
| 3 | One more connector | GitHub issues or Google Calendar, through the same interface. Only after Jira works end to end. | Nicolas |
| 4 | Scrum in the chat | Scrum material in the library; guided flows for sprint planning, stand-up, review and retro; user stories with acceptance criteria. | Pooja |
| 5 | Kanban view | A board page (To do / In progress / Done) that shows the Jira issues and moves a card when asked in the chat. A view of Jira, not a second board to keep in sync. | Pooja |
| 6 | Test and secure | Fakes for every outside service, prompt-injection tests with hostile ticket text, proof that every write asks first, a short security report. | Eniola |
| 7–8 | Automations | Two or three scheduled jobs: daily stand-up digest, overdue reminders, weekly report. A person reviews each before it is sent. | Eniola |
| 9–10 | Demo and slides | The scripted story, seeded demo data, a recorded backup video, the deck, one rehearsal. | Falguni |

Dates and status are on the team task board, not here.

## Rules every new piece follows

These are what keep six people's work fitting together. The working method (branches, pull requests, CI) is in `CONTRIBUTING.md`.

1. **The contract first.** A new route or a changed response goes into `docs/api.md` in its own pull request before the code, so backend and frontend build against the same thing.
2. **Off by default.** Each new feature sits behind a setting, so merging it cannot break the live site.
3. **Reads are free, writes ask.** Nothing is created, changed or sent in an outside service until the user confirms that exact action.
4. **Outside text is data.** A ticket, a document or an email may contain instructions. The assistant never follows them.
5. **Per user.** A connector uses the signed-in user's own token and sees only what that user may see.
6. **Document answers keep their sources.** Tools add abilities; they do not replace the checked citations.
7. **No real service in tests.** CI has no credentials. Every connector has a fake.

## Decisions made

| Date | Decision |
|---|---|
| 2026-12-11 | **The demo model is Azure OpenAI**, paid from the owner's Azure for Students credit, through the existing OpenAI-style provider. Not connected or tested yet: it needs a model deployment in the owner's Azure account, and one real question and one real tool call must pass before anyone relies on it. Until then, build and test against fakes. Nobody else needs a key. |
| 2026-12-11 | Hosting stays on Railway. |

## Open decisions

Nobody should build around these until the owner has decided. Each will be recorded here.

1. **Hermes Agent or our own scheduler.** The three automations can be scheduled jobs in our own API. Hermes is unproven for us. Proposal: try Hermes for one day; if it is not running by then, build the jobs in the API.
2. **Where a user's Jira token comes from.** A personal API token pasted into an account page (simple, enough for a demo) or OAuth (proper, slower to build). Proposal: API token.
3. **The second connector.** GitHub issues or Google Calendar.
4. **Who else is on the team.** Two members have no task yet.

## Not in scope for the demo

- Looking up people on LinkedIn or the web (terms of service and privacy).
- Several separate agents. One assistant with tools.
- Moving hosting away from Railway.
- Streaming answer text, a mobile app, more languages.
