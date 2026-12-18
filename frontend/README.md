# PM Assistant frontend

A single-page interface for the PM Assistant: ask a project-management question, read the answer, and see the documents it rests on.

Built with Vite, React and TypeScript. It has no backend code and changes none.

**Status:** the interface is complete and runs against a mock adapter by default. The HTTP adapter follows the backend's contract in [`docs/api.md`](../docs/api.md) as extended on the `feat/backend-integration` branch and is covered by tests, but has not been run against a live server. See [Connecting the real backend](#connecting-the-real-backend) and [Open points with the backend](#open-points-with-the-backend).

## Setup

Requires Node 20 or newer.

```
cd frontend
npm install
```

## First run

```
npm run dev
```

Open the address Vite prints. The page shows a "Mock data" notice: answers and sources are invented, and nothing is sent anywhere. The "Next answer" menu in that notice chooses what the mock returns next (full answer, partial answer, not enough evidence, each kind of error, slow model, backend unreachable, model that cannot load, slow readiness check), so every state of the interface can be seen without a backend.

Other commands:

| Command | Does |
|---|---|
| `npm run check` | Type-checks, runs the tests and builds: everything a change must pass |
| `npm run smoke` | Calls a running backend and checks the replies the page depends on; see [Smoke test](#smoke-test) |
| `npm test` | Runs the tests once |
| `npm run typecheck` | Type-checks without building |
| `npm run build` | Type-checks and builds to `dist/` |
| `npm run dev:http` | Runs against a real backend through the HTTP adapter |
| `npm run preview` | Serves the built page, with the same `/api` forwarding as `npm run dev` |

## What the interface does

- **Asking.** One question at a time, up to 4,000 characters (the backend's limit). Enter asks, Shift+Enter starts a new line.
- **Speaking a question.** A microphone button beside "Ask" turns speech into text in the question box, using the browser's own speech recognition (the Web Speech API). Press it to start and again to stop. What was said is added after anything already typed; typing stops the listening. Nothing is ever sent by speaking: the student reads the text, edits it and presses Ask. The audio goes from the browser to its vendor's speech service, not to this app's backend, and the page says so while it listens. The button is absent where the browser has no speech recognition (Firefox), and a blocked or missing microphone is explained in words.
- **Stop waiting.** A question in flight can be abandoned. This stops the page waiting; it does not stop the backend, which finishes the answer in the background and keeps one of its two slots until it has. The page does not say so; only a question waiting in line is told that stopping gives up its place.
- **Answer.** The answer text only. How well the documents covered the question is not shown to the student; the Admin page still shows it.
- **What an answer is based on.** The backend's `basis` decides how an answer is shown. `documents`: the answer with its sources. `general_knowledge`: the model's own answer, shown as a normal answer with no sources and no notice (the owner chose to drop the notice; the backend's `limitation` text for it is ignored). `none`: the backend's fixed sentence, shown as plain text. An answer without `basis` (older backends and stored answers) is read as `none` if it declined, else `documents`.
- **Sources.** A row of small chips under the answer, one per cited document, showing its title only (file extensions and underscores tidied). A document cited for several passages appears once. Pressing a chip opens that document's attribution and terms of use, because some documents may only be used if their reference is kept. Pages, chunk IDs, versions and collections are not shown.
- **Loading.** Says the model can take minutes once ten seconds have passed.
- **Errors.** A separate message for each kind of failure, with "Ask again" where repeating can help. A failure is never shown as "the documents do not cover this": only a 2xx response is ever read as an answer.
- **Busy.** When the backend refuses a question because it is at its limit, "Ask again" is disabled for as long as the backend's `Retry-After` header says (10 seconds if the header is missing or unreadable, never more than 120).
- **Getting ready.** While the backend is up and loading its language model, the page says nothing: the readiness check waits in the background and questions can be asked meanwhile. Only a check that ends in a failure is shown.
- **Backend unavailable.** A banner that names the cause: not running, database unreadable, no approved documents, model server down, model not installed, model cannot load, model too slow to load. A cause the page has no wording for is shown in the backend's own words.
- **Follow-up questions.** With a backend that offers conversations, the questions of a visit are the turns of one conversation, created when the first is asked. A follow-up such as "explain that more simply" is read together with the earlier turns. "New conversation" starts another.
- **Progress.** While a question is answered the page shows its place in the queue, then the stage reached: searching, reading, writing, checking the sources. It says so when the model is asked a second time. No part of the answer is shown before it is complete, because the backend may still discard it.
- **Rating an answer.** "Helpful" or "Not helpful", with an optional reason for the second. Once "Helpful" is saved, or a reason is, the page thanks the student briefly and the rating leaves the page. "Not helpful" without a reason stays, and pressing it again removes it. Only an answer stored in a conversation can be rated.
- **Copy with sources.** Copies the question, the answer and its sources as plain text, with each source's attribution and terms of use.
- **Limits per person.** When the backend says an asker has reached their limit, "Ask again" stays disabled for the wait it gives, shown in minutes.
- **Earlier questions.** Every turn of the current conversation stays on the page as a thread. After a reload the Ask page starts empty; the conversation is in the side panel and on the History page.

## Guided activities

The Ask page offers the guided workflows the backend lists (`GET /workflows`), such as sprint planning or writing a user story. It follows docs/api.md, "Guided workflows". There is no build flag: a backend that lists none, or has no such route, shows none. They need conversations, so a backend without those shows none either.

- **Starting.** One press on a card. A conversation is created first if there is none, and the workflow's starter is sent as the user's turn with `workflow` set to its name. The answer is the first question.
- **While one is in progress.** The reply box carries a strip with the activity's title, "Step 2 of 4", the question waiting, and **Leave**. The field is labelled "Your reply". A message is sent without `workflow`, so the backend reads it as the reply. A question of the user's own is answered as usual and the step does not move.
- **The result.** The last reply is answered with the result. Text a workflow wrote carries the backend's notice that it is built from the user's own answers and not from the course documents; no sources are shown. The first question is fixed text and carries no notice.
- **Leaving.** `DELETE /conversations/{id}/workflow`. Nothing is added to the thread. If it fails, the strip stays and says so, because the next message would still be read as a reply.
- **Reopening.** A conversation opened from History shows where it stands from the conversation's own `workflow` field, not from its messages.
- **Afterwards.** With no activity in progress, the foot of the conversation offers the activities again as a row of chips.

In mock mode `src/api/mock/scrum.ts` plays the same five workflows in the same shapes, with fixed wording where the backend has a model write. It takes a message ending in a question mark as a question of the user's own. It creates nothing in Jira.

### Schedule and critical path

One activity, "Schedule and critical path", ends with a schedule the server computes (`docs/api.md`, "Schedules and the critical path"). The page draws it under that answer as a Gantt chart (`src/components/Gantt.tsx`):

- the start, the finish and the length in working days, and the critical path as a chain of task names;
- one row per task with its dates, how far it can slip, what it waits for, and a bar on an axis of working days labelled by week;
- critical tasks in violet **and** tagged "Critical" in words; the others in blue with a hatched tail for the room they have to slip.

- an arrow from the end of each task to the task that waits for it, in violet along the critical path. The arrows are decoration: each row says "after ..." in words. Their positions are measured from the drawn bars, and again when the chart changes size;
- a **Dark chart** switch that puts the chart alone on a dark surface, for a projector or a slide. The choice is remembered in this browser. The rest of the page stays light: the interface has no dark theme. The dark bar colours were checked for colour-blind separation and contrast against that surface, as the light ones were.

The chart is a table, so it reads the same without the bars, and it scrolls sideways inside its own frame on a narrow screen. A schedule whose figures do not hold together is not drawn; the answer's text, which says the same in words, is still shown. A reopened conversation draws the chart again from the stored answer.

### The Schedule page

`/schedule`, in the side panel, is the same chart without the conversation (`src/pages/SchedulePage.tsx`). The user sets a start date and lists tasks: a name, a length in working days, and the letters of the tasks each one comes after. **Draw the schedule** sends the list to `POST /schedules`; the server does the arithmetic, no language model is asked, and nothing is stored.

The page is laid out as labelled steps: "Start from a description" (optional, where the server drafts plans), "Dates" (the start and the days off side by side), then "Tasks" with "Add a task" directly under the rows. From 72rem wide, the saved schedules sit in a column beside the fields and stay in view; the chart spans both. Below that they follow the chart.

- Each task gets a letter (A to Z, then T27 onwards). Removing a task takes its letter out of what the others come after.
- What the server would refuse for a single field (no name, a length outside 1 to 365, a letter that is not in the list) is said by the page first, naming the task, and the field is marked. What only the server can tell, such as tasks that depend on each other in a loop, is shown in the server's own words (`invalid_schedule`).
- After an edit the chart stays, with a note that it is behind the fields, until it is drawn again.
- **Fill in an example** loads a seven-task project. **Start over** clears the list.
- The list is kept in the tab's session storage, so a look at another page does not lose it. It is removed at sign-out and when the tab closes. It is not saved to the account.

**Send these tasks to Jira** appears under a drawn chart when the server offers Jira (`GET /connectors`). With Jira connected, the user gives a project key and the page opens a new conversation on the Ask page with a question it has written: one numbered line per task, with its length, dates, what it follows and whether it is critical (`src/lib/jiraQuestion.ts`). The backend answers with a proposed action, and nothing is created until that is confirmed there (see "Actions that need confirming"). The page itself calls no Jira route. Without Jira connected it links to the Account page. The block is withdrawn while the chart is behind the fields, so only what is drawn is sent. A list too long for one question (4,000 characters) is refused with a message.

How the model turns the question into issues is the backend's work: the page does not control the titles or descriptions it proposes, only what it asks for.

**Days off.** Above the tasks, the user can add dates nobody works (public holidays, a closure), up to 100. They are sent as `holidays` with the task list, and only when there are some, so a server from before holidays is still asked what it knows; if such a server refuses the field, the page says days off are not available yet. The server skips those days when it puts dates on the tasks: day numbers, slack and the critical path do not change, only dates move. The chart's note names the days off that fell inside the project, as the server returns them. A weekend date is accepted and said to change nothing. The "Schedule and critical path" activity in a conversation does not ask about days off.

**Saving.** When the server keeps schedules (`GET /saved-schedules` answers; a 404 or 405 hides all of this), the page shows a **Save as** name and a **Saved schedules** list (`docs/api.md`, "Saved schedules").

- What is saved is the input: the name, the start date, the tasks and the days off. Opening one fills the fields and draws it again with `POST /schedules`.
- **Save** makes a new one. Once one is open, **Save changes** replaces it and **Save as new** makes a copy. Names need not be unique.
- The page does not send tasks it can see are wrong. What only the server can refuse, such as a loop, is shown in its words: a save is taken only if it could be scheduled.
- **Delete** asks for a second press. Deleting the one that is open leaves the fields as they are.
- If the one being changed was deleted elsewhere, the page says so and the next save makes a new one. At 50 saved schedules the server refuses another, and the page says to delete one.
- Which saved schedule the fields came from is remembered for the tab, like the draft, and forgotten at sign-out.

The mock schedules what it can read from replies such as "Design, 4 days" and "Build after Design", and a sample project otherwise (`src/api/mock/schedule.ts`).

#### A plan from a description

Where the server drafts plans (`POST /schedules/draft`), the page has a "Start from a description" box above the task fields. The assistant proposes the tasks, their lengths and their order; the server checks and schedules them; the page puts them in the fields and draws the chart.

- **Marked as a draft.** The server's fixed notice (a draft from general practice, not from the course documents) and the model's assumptions are shown in a panel labelled "Draft" above the tasks. The panel stays across a reload and goes on "Start over" or when a saved schedule is opened.
- **Nothing typed is lost without asking.** If the fields already hold tasks, the page asks before a draft replaces them.
- **Longer than asked for.** When the description gave a time (the server's `target_days`) and the drawn plan is longer, the page says so above the chart, with both numbers, until the plan fits.
- **Saving** a draft is the ordinary "Save as".
- **Speaking.** The box has the same microphone as the question box.
- **Refusals.** A description under 10 characters is not sent. The server's sentence is shown when it says the description is not a project. When the model's plan could not be used, nothing is filled in and the page says to try again. It counts as a question, so the busy and limit messages are the ones for asking.
- **Whether it is offered.** No route says so, so the page sends the route an empty request when it opens: 404 or 405 means not offered (also when guided workflows are off) and the box is not shown; a refusal such as 422 means it is. The server does not count a 422 as a question.

## Actions that need confirming

When the signed-in user has connected a service such as Jira, the backend may answer a request like "create these backlog items in Jira project DEMO" with a *proposed action* (`docs/api.md`, "Connectors and actions"). The page shows it as a card under the answer:

- **Before:** the server's one-sentence summary, every argument it will send (the project, and each issue with its type, title and description), **Confirm** and **Cancel**. The time the offer ends is not shown; once it has passed the card says the offer ended. Nothing runs until Confirm is pressed.
- **After Confirm:** what the service reports, with a link to each thing it created. A failure says so; if part of it was applied, the card lists what already exists so it is not asked for twice; if the outcome is unknown, it says to check the service first.
- **Cancelled or expired:** the card says so and offers nothing to press.

The answer carries the action as it was proposed, so the card always asks `GET /actions/{id}` where it stands now; a conversation reopened from History therefore shows the result, not the buttons again. If a Confirm or Cancel request fails on the way, the card asks the same route before reporting a problem, because the server may have acted on it. A line above the card says what was read from the service to write the answer. Links are made only from `https` addresses.

The mock proposes an action for any question that asks to create something in Jira (`src/api/mock/actions.ts`); nothing leaves the browser.

### Digests

An admin on a server that keeps digests gets a **Digests** page (`/digests`, `DigestsPage`): the drafts written by the scheduled jobs (`GET /admin/digests`), for a person to review.

- The page is offered only when an admin is signed in and `GET /admin/digests` answers. A 404 (digests off, or an older server) or a failure hides it; a student is never asked about.
- One kind at a time: Stand-up, Overdue and due soon, Weekly summary, This week's critical tasks. The newest of the kind is open; earlier ones are listed by time.
- The text is shown as stored, in a `pre` with line breaks kept. It is never read as HTML or Markdown and nothing in it becomes a link: it holds words copied from Jira issues written by other people.
- Nothing on the page sends or changes anything, and the page never calls `POST /digests`.

In the mock, an admin (`admin@example.edu`) sees drafts of all four kinds; `createMockClient({ digests: false })` is a server without them and `digests: 'empty'` one where no job has run.

### Connecting a tool

The Account page has a **Connected tools** section, listing what `GET /connectors` returns; it is absent when the server lists none. Each tool shows whether it is connected and as whom, with **Connect** (or **Change details**) and **Disconnect**.

- The form is built from the fields the server lists; a field marked secret is a password box. Browser autofill is off for all of them, since they are not a sign-in to this site.
- What is typed is trimmed, sent once to `PUT /connectors/{name}/credentials`, and dropped as soon as the form closes. The page never stores it and the backend never returns it.
- A refusal says which kind it was: details the service refused, a value in the wrong form, too many tries (with the wait), or a service that could not be reached. Nothing is saved in any of them.
- Disconnecting cancels that tool's pending actions and changes nothing in the tool itself.

**Signing in to the tool instead.** A tool whose `auth` is `"oauth"` (Jira, once the server has it) has no form:

- **Connect** calls `POST /connectors/{name}/oauth/start` with the current path as `return_to`, and sends the browser to the `authorize_url` it gets, unchanged. It only goes to an `https` address, or to a path on this site.
- The service sends the browser back to `/connectors/{name}/callback`, a page of this interface (`ConnectorCallbackPage`). With `code` and `state` it posts them once to `POST /connectors/{name}/oauth/callback`; with `error`, or with neither, it says the connection was cancelled and calls nothing.
- When the account reaches several sites, that page lists `GET /connectors/jira/sites` and sends the choice with `PUT /connectors/jira/site`.
- Afterwards it returns to the `return_to` the server hands back, only if that is a path on this site; otherwise to Account.
- A reload of the return page is refused by the server (`oauth_state_invalid`); the page then reads `GET /connectors` and carries on if the first load connected.
- Disconnecting says that this site has forgotten its access, and that the approval itself is withdrawn in the Atlassian account's connected apps.
- A server from before this sends no `auth`: the form above is used.

Whatever serves the built page must answer `/connectors/jira/callback` with `index.html`, like every other path.

**Slack, Google Calendar and Microsoft Teams** connect the same way, with no site step: the return page connects them at once. A refused approval (a permission left unticked on Google's or Microsoft's page) says so and connects nothing.

On an action card (`ActionCard`), whatever the tool:

- a `text` argument is shown as the message, word for word, with its line breaks, and never as markup;
- `channel_name` is shown as **Channel**, before `team` and `channel`, which are labelled as IDs;
- an entry with `date`, `start` and `minutes` in the documented form reads as one line with the end worked out, such as "Mon, 21 Dec 2026, 10:00 to 11:00 (1 hour)". No time zone is applied. In any other form the three are listed as given.

In the mock only Jira is offered, as on the live server. `VITE_MOCK_TOOLS=slack,google_calendar,teams` (or `createMockClient({ tools: [...] })`) adds the others; then "Post the sprint plan to Slack", "Send the sprint plan to Teams" and "Add the sprint ceremonies to my calendar" each get a proposed action once that tool is connected.

In the mock, Jira is connected by sign-in: Connect comes straight back approved. `createMockClient({ jiraAuth: 'credentials' })` gives the form, where Jira accepts any address of the form `https://<name>.atlassian.net`, any email and any token except `rejected`; `jiraSites: 2` gives a choice of sites.

## Structure

```
src/
  api/
    types.ts         The answer shape, error codes and the AssistantClient interface
    parse.ts         Checks a response body before the interface uses it
    httpClient.ts    Adapter for the real backend: routes, error codes, readiness
    sse.ts           Reads the event stream of POST /ask/events
    mock/            Mock adapter and its invented answers
    index.ts         Chooses the adapter; the only place that reads VITE_API_MODE
  pages/             SignInPage, HistoryPage, LibraryPage, AdminPage
  hooks/             useAssistant (asking, follow-ups, rating, cancelling), useSession, usePaged, useBackendHealth
  components/        Composer, AnswerView, AnswerActions, Citation, ProgressSteps, States, History, MockNotice
  lib/format.ts      Wording for codes the backend sends
proxy.config.ts      How /api/... reaches the backend in `vite` and `vite preview`
```

Components never call `fetch`. They receive an `AssistantClient` and know nothing about URLs, status codes or which adapter is behind it. Replacing the mock with the real backend changes files in `src/api/` only.

## The backend contract

The reference is [`docs/api.md`](../docs/api.md), as extended on the `feat/backend-integration` branch. Everything specific to it is in `src/api/httpClient.ts`.

| | Backend | This frontend |
|---|---|---|
| Ask | `POST /ask` with `{"question", "k"}`; `k` is 1 to 20, default 5; unknown fields are refused | `ROUTES.ask`; `k` is sent only when set |
| Success | The fields of `AssistantAnswer`, status 200, also when declining | Checked by `parse.ts` before anything is shown |
| Errors | `{"error": {"code", "message", "request_id"}}` with 422, 500, 502 or 503 | `BACKEND_CODES`; the request ID is shown under "Technical detail" |
| Liveness | `GET /health`: 200 while the process runs | `ROUTES.health`, 5 s limit |
| Readiness | `GET /ready`: 200 when the documents can be searched and the model is in memory, 503 with the failing check otherwise. Loads the model, so it can take from milliseconds to 180 s | `ROUTES.ready`, 190 s limit; `READY_REASONS` |
| Origin | No CORS unless `AIPM_API_CORS_ORIGINS` is set | The page calls `/api/...` on its own origin |

### Error codes

A structured error from the backend is always shown as what it says. Nothing with a 5xx status is treated as a connection failure because of its status alone.

| Backend code | Shown as | "Ask again" |
|---|---|---|
| `invalid_question` | That question can't be sent, with the backend's message | No |
| `invalid_request` | This page sent a request the service refused (a fault in the page; the backend's message is under "Technical detail") | No |
| `busy` | The assistant is busy | After the `Retry-After` wait |
| `retrieval_unavailable` | The documents couldn't be searched | Yes |
| `model_unavailable` | The language model isn't available | Yes |
| `invalid_citation`, `invalid_model_output`, `generation_failed` | The model didn't produce a usable answer | Yes |
| `configuration_error` | The assistant is set up incorrectly | No |
| `internal_error` | The service failed unexpectedly | No |
| Any other code or body | Something went wrong | Yes |

Decided in the browser, not sent by the backend:

| Situation | Shown as |
|---|---|
| No reply at all | The assistant can't be reached |
| The proxy's `backend_unreachable` body (see below) | The assistant can't be reached |
| A 5xx with an empty body | No reply came from the assistant. The backend never sends an empty error, so this came from a proxy in front of it |
| No reply within `VITE_API_TIMEOUT_MS` (10 minutes) | The answer took too long |
| A 200 whose body is not a valid answer | The assistant sent back something unexpected |

### Checking whether the backend can answer

1. `GET /health` first, with a 5-second limit. A backend that is not running is known within seconds, and `/ready` is not called.
2. Then `GET /ready`, with a 190-second limit, a little more than the backend's own 180 seconds, so its verdict arrives first.

Only one check runs at a time. A request for another while one is in flight joins it. While the backend is unavailable the next check starts 15 seconds after the previous one has finished, never on a fixed beat, so a check that takes minutes is never overtaken by another. A check also runs after a question fails.

Each check asks the backend to load its model if it is not loaded. Opening the page therefore warms the model. The page does not poll while the backend is available, so it does not keep the model in memory.

### The proxy

`proxy.config.ts` is used by both `vite` and `vite preview`:

```
/api/ask     ->  http://127.0.0.1:8000/ask
/api/health  ->  http://127.0.0.1:8000/health
/api/ready   ->  http://127.0.0.1:8000/ready
```

Only paths under `/api/` are forwarded. The proxy sets no time limit of its own. When nothing listens at the backend's address it answers 502 with `{"error": {"code": "backend_unreachable", ...}}` in place of Vite's bare 500, so the page can tell "not running" from a failure inside the backend. Set `VITE_DEV_PROXY_TARGET` for another address.

### What the answer shape cannot support

- **Page or sheet.** `page` is a page number for a PDF and a sheet position for a workbook, and nothing says which. The interface shows "Page/sheet 4".
- **The cited passage's text.** Sources carry no text, so the interface can name a passage but not quote it.

## The planned routes

The backend's `docs/api.md` has a "Planned" section: sign-in, conversations, follow-up questions, feedback, progress events, the queue and the library. The backend has not built them. The API layer here already speaks them, so the interface can be built against the mock while the backend is written. The page uses sign-in, conversations, follow-ups, progress and feedback; every planned route now has a screen.

| Planned | In this frontend |
|---|---|
| `Authorization: Bearer` on every route except `GET /health` | `getToken` option of `createHttpClient`; asked for before each request |
| `GET /me` | `client.me()` |
| `POST`, `GET /conversations`; `GET`, `DELETE /conversations/{id}` | `createConversation`, `listConversations`, `getConversation`, `deleteConversation` |
| `conversation_id` on `POST /ask`; `conversation_id`, `message_id`, `retrieval_query` in the answer | `ask(question, { conversationId })`; the three fields are kept when sent |
| `POST /ask/events` | `ask(question, { onProgress })`; the stream is read by `sse.ts` |
| `PUT`, `DELETE /messages/{id}/feedback`; `GET /admin/feedback` | `setFeedback`, `clearFeedback`, `listAdminFeedback` |
| `GET /documents` | `listDocuments` |
| `checks.storage` in `GET /ready` | The `storage` health problem |

These methods are on `WorkspaceClient`, which extends `AssistantClient`. Both adapters implement it. The mock keeps conversations and feedback in memory, and its "Next answer" scenarios include waiting in the queue, the model being asked twice, the per-person limit, an earlier question still running, storage being down and an ended sign-in.

Behaviour worth knowing:

- **Progress never carries answer text.** Only the queue position and the stage are reported; the answer arrives whole, after the backend's citation check.
- **A stream that ends without an answer or an error is a failure,** shown as a connection problem, never as an answer.
- **A backend without `POST /ask/events` still works.** The first 404 or 405 from that route sends the question to `POST /ask` instead, and later questions go there directly. A 404 that says `conversation_not_found` is not mistaken for this.
- **`rate_limited` waits are believed up to a day,** `busy` waits up to 120 seconds.
- **A 401 or 403 with no structured body** is read as "sign in again" or "not allowed", since something in front of the backend may enforce sign-in.

An entry of `GET /admin/feedback` carries no conversation or message identifier, also inside its `answer`. The backend currently sends them there (its issue #71); the mock leaves them out, and nothing in the page reads them.

## Signing in

Sign-in is by a link sent by email, or by a password (see [Passwords](#passwords), which waits on the backend). There is no Microsoft sign-in. Whether any address may sign in or only invited ones is a server setting (backend PR #86); the page reads the same either way. The contract is the "Sign-in" section of `docs/api.md` (backend PR #72).

1. The sign-in page takes an email address and calls `POST /auth/links`. The reply, and what the page then says, is the same for every address: whether one is invited is learned from the inbox, not from this page.
2. The emailed link opens `/sign-in/verify#token=…`. The token is in the fragment, so it is not sent to any server by the browser. The page exchanges it with `POST /auth/sessions`, stores the session, and replaces the address so the token is in neither the address bar nor the history. The same fragment on `/sign-in` works too.
3. The session token is sent as `Authorization: Bearer` on every route except `GET /health` and the two sign-in routes.
4. "Sign out" calls `DELETE /auth/sessions/current` and forgets the session, also when the backend cannot be reached.

What decides whether someone is signed in is the backend's answer to `GET /me` when the page opens, not what the browser has stored:

| `GET /me` | The page shows |
|---|---|
| 200 | The assistant, with the address and "Sign out" in the masthead |
| 401 `unauthenticated` | The sign-in page; "your sign-in has ended" if this browser held a session |
| 403 `forbidden` | The sign-in page, saying the account is no longer allowed |
| 404 or 405 | The assistant, naming nobody: a backend with no sign-in |
| Anything else | "Can't be reached", with "Try again". Never the sign-in page: a failure is not a sign-out |

An `unauthenticated` reply from any later request returns the user to the sign-in page. The session also ends in the page when its `expires_at` passes, which the backend does not extend.

**Where the token is kept.** In the browser's local storage (`src/session.ts`), so that closing the tab does not sign the user out; a link works once, so a new email on every visit would be the alternative. A script running on this page could read it. The page loads no third-party script.

**With the mock,** no email is sent. Two addresses are invited, `student@example.edu` and `admin@example.edu`, and after asking for a link the page offers the link itself. The mock keeps its unused links and who is signed in in the tab's session storage, so opening the link (which reloads the page) and later reloads work; conversations are still lost on reload.

**In development against the real backend,** run it with `AIPM_AUTH_MODE=disabled` to skip sign-in (the sign-in routes then answer 404 and everyone is a local admin), or with `AIPM_EMAIL_MODE=log` and take the link from the server log.

### Passwords

**Not yet in the backend.** The contract is "Passwords (planned)" in `docs/api.md` (backend PR #118); the routes are not built, and the page has been tested against the mock only. Until a backend has them, the page notices the first "no such route" reply, says "This server signs in by emailed link only", and offers links alone.

| Route | The page uses it to |
|---|---|
| `POST /auth/register` `{email, password}` → 202 | Create an account. A confirmation link is emailed; the password counts once the link is opened. The reply is the same whether or not the address has an account, and an existing account's password is left alone. |
| `POST /auth/password-sessions` `{email, password}` → the same session as a link | Sign in. Every refusal is 401 `invalid_credentials`, with one message. |
| `PUT /me/password` `{password, current_password?}` → 204 | Set or change a password, from the Account page. |
| `has_password` on `GET /me` and the session's user | Decide whether the Account page says "set" or "change". Absent means a link-only backend: no Account page. |

- **The sign-in page** opens on email and password, with "Email me a link instead", "Forgot password?" and "Create an account" beneath.
- **Forgot password** asks for an ordinary sign-in link and notes in local storage (`aipm.reset-password`) that a reset was asked for. When a link then signs the person in on that browser, they land on `/account` and choose a new password without the old one. On another browser the link just signs in, and the Account page will ask for the current password; the backend is expected to waive it for a session begun by link.
- **Changing a password** ends the account's other sessions; the one that made the change stays signed in.
- **The rule for a password** is 10 to 128 characters, counted as characters and used exactly as typed, checked in the page before the backend is asked; a 422 `weak_password` from the backend is shown too.
- **The password is never stored** by the page: it is held in the form while typed and sent once.
- **With the mock,** any address not on the invite list can create an account, and passwords are kept, as typed, in the tab's session storage with the rest of the mock's state.

### Pages and addresses

| Path | Page |
|---|---|
| `/` | Ask |
| `/history` | The user's stored conversations: open one again, or delete it |
| `/library` | The approved documents the assistant answers from (admins only) |
| `/admin` | Admins only: who can sign in, and what people said about answers |
| `/account` | Set or change a password; only on a backend that has passwords |
| `/sign-in`, `/sign-in/verify` | Sign in; where an emailed link lands |

Paths are handled in the browser (`src/router.tsx`, no library). `vite` and `vite preview` answer any path with the page. **Whatever serves the built page must do the same:** answer every path that is not a file with `index.html`, or a reload on `/sign-in/verify` is a 404 and emailed links do not work. The backend's `AIPM_AUTH_LINK_BASE_URL` must be this page's address followed by `/sign-in/verify`.

The Ask page stays in memory while another page is shown, so a conversation and a question in flight survive a look elsewhere.

History is offered only when the backend names the signed-in user, since it needs what the backend stores. On a backend without sign-in routes or `GET /me` its address shows "no page at this address". Library and Admin are offered to admins only.

### History

Lists `GET /conversations`, most recently used first, 20 at a time with "Show more", under the day each was last used ("Today", "Yesterday", "Earlier this week", then the month). A search box filters the conversations already loaded by their title; it does not ask the backend. Pressing anywhere on a row fetches the conversation and shows it on the Ask page: its turns, the newest in view, each with the rating it was given; the next question is a follow-up in it. A stored answer is shown as it was given at the time, so a source it cites may since have been replaced. The bin button on a row (shown on hover or focus, always on a touch screen) asks once more before calling `DELETE /conversations/{id}`; if the deleted conversation is the one open on the Ask page, that page starts afresh. A conversation that cannot be deleted because a question in it is still being answered says so.

### Library

Offered only when `GET /me` says the user is an admin: a student has no link to it and its address shows "no page at this address". Which documents the assistant answers from is the owner's business, not a student's. This hides the page; it is the backend that has to refuse a student on `GET /documents`, and until it does, a student who calls that route directly still gets the list. Sources under an answer are unchanged: a student still sees the titles of the documents an answer cites.

Lists `GET /documents` with a filter by collection, and shows each document's kind, version, attribution and terms of use, or "None recorded". Documents cannot be opened or downloaded: the backend offers no route for it.

### Admin

Offered only when `GET /me` says the user is an admin; for anyone else the address shows "no page at this address". This is a convenience, not the protection: the backend refuses a student on every admin route.

- **Who can sign in.** Lists `GET /admin/invites`, newest first, revoked ones included. Inviting an address (`POST /admin/invites`) sends no email, and the page says so: the person asks for their own link on the sign-in page. Revoking (`DELETE /admin/invites/{id}`) asks once more first, since it signs the person out. Admins named only in the server's configuration have no invite and are not listed.
- **How the assistant is doing.** `GET /admin/metrics`, fetched when the page opens and again with "Refresh": answers given and declined, the queue at this moment, students turned away, rating totals, the share of answers from the cache, how long each stage of an answer takes (typical, slow and slowest), and what went wrong by error code. It is a snapshot with no history: the counts start again when the server restarts, and with several workers each look shows one worker's counts. A part the server does not report is shown as "Not reported", never as zero, and keys the page does not know are ignored. If a refresh fails the figures already shown stay, marked with their time.
- **What people said about answers.** Lists `GET /admin/feedback`, newest first, with a filter by rating. Each entry shows the rating, the question, what was searched for when that differs, the reason if one was given, and the rated answer with its sources. It does not say who gave the rating; the backend does not send it.

A list that cannot be fetched is shown as a failure with "Try again", never as an empty list.

## Open points with the backend

These are not decided. The frontend's current behaviour is stated for each; none of it assumes an answer.

1. **Concurrent `/ready` calls.** Not known to be safe or cheap while a model load is in progress. The page never sends two at once. Several open pages, or React's development mode remounting, can still do so between them.
2. **A non-blocking readiness.** `/ready` cannot say "loading": it blocks until the model is loaded or has failed. The page infers "loading" from a passed liveness check and a readiness check still in flight.
3. **Freeing the slot on disconnect.** Closing the connection does not stop the work or free the slot. The page tells the asker so. If the backend later frees the slot, the wording next to "Stop waiting" and in the busy message should change.
4. **The 540-second worst case.** Three model attempts of 180 seconds. The page allows 600 seconds. Whether browsers and anything between page and backend keep an idle connection open that long has not been tested.
5. **Stability of readiness reasons.** The page matches the reason strings in `docs/api.md` word for word. A changed or new string is shown as it is, under a general sentence, so nothing breaks; the specific wording is lost until `READY_REASONS` is updated.
6. **Context window of the readiness load.** Whether `/ready` always loads the model at the size `/ask` uses, so the first question does not reload it. Nothing in the page depends on it; it affects how long the first answer takes.

## Connecting the real backend

Not started. Do this once the backend has stopped changing.

1. Compare `src/api/httpClient.ts` and its test with the backend's `docs/api.md` once more, and correct them if the contract moved.
2. Start the backend (`uv run python -m scripts.serve`, port 8000) and run `npm run dev:http`.
3. Check by hand what the tests cannot: see [Known limits](#known-limits).
4. Make `http` the default in `src/api/index.ts`.
5. Delete `src/api/mock/` and `src/components/MockNotice.tsx`, or keep them for demonstrations.

For a deployed build, whatever serves the page must forward `/api/*` to the backend with the prefix removed, as `proxy.config.ts` does, and must not cut off a request that takes minutes. Otherwise set `VITE_API_BASE_URL` to the backend's address and list the page's origin in the backend's `AIPM_API_CORS_ORIGINS`.

Settings, all optional, are listed in `.env.example`.

## Look and feel

The design direction is in [`.impeccable.md`](../.impeccable.md): a professional assistant workspace. All of it is in `src/styles.css`; the last section of that file ("The workspace") decides the look.

- **Side panel** on every page: "New conversation", the pages, the eight most recently used conversations (click one to reopen it on the Ask page), and who is signed in. On a narrow screen it becomes a bar across the top and the recent list is left to the History page. If the recent list cannot be fetched the panel simply has none.
- **Ask**: a greeting, the question box and suggested questions, centred. The greeting's ending changes every few seconds ("with their sources", "from the course documents", "ready for you to check"); a screen reader hears the first once, and it holds still under `prefers-reduced-motion`. The suggestions are a short row of plain buttons, and the guided activities a list of rows under hairlines; neither is a grid of cards, and nothing glows behind them. Once something has been asked the page is a thread: every turn of the conversation in the order asked, each question as the asker's side, each answer with its evidence level and its sources as cards beside it. The question box stays at the foot of the window, and a new question scrolls into view. The latest turn carries the tools for rating, copying and seeing how the answer was found; an earlier turn has a quiet "Rate or copy this answer" that moves the tools to it.
- **Sign-in** has its own two-panel layout: what the assistant is (a headline and one sentence, on a flat panel), beside the form.
- Pressing `/` anywhere on a page moves to the question field.
- One typeface, Hanken Grotesk. Motion is entrances and hover or press feedback only, and is switched off for a browser set to reduce motion.
- The pages were checked by screenshot in headless Chrome at 1440 and 390 pixels wide, with mock data.

## Smoke test

`npm run smoke` calls a running backend the way the page would and checks the parts of each reply the page reads. It needs Node only, not a browser.

```
npm run smoke                                   # http://127.0.0.1:8000
npm run smoke -- --base http://127.0.0.1:8080
AIPM_TOKEN=<session token> npm run smoke        # as a signed-in user
npm run smoke -- --ask                          # also ask, rate and delete one question (calls the model)
```

Without a token it checks liveness, that `GET /me` is refused, and the two sign-in routes (with an address nothing can be sent to and a made-up link). With a token, or against a backend with sign-in disabled, it also checks the library and the conversation list. It exits with status 1 if anything failed. On 10 December 2026 it was run against the backend's invite sign-in branch (PR #80) with a test application database: all seven checks passed, signed in as a student and including `--ask` with the local model. That checks the routes and reply shapes, not the pages: the interface itself has not been opened in a browser against the backend.

## Tests

`npm test` runs 136 tests with Vitest and Testing Library. No backend or network is needed.

| File | Covers |
|---|---|
| `src/App.test.tsx` | The whole interface against a controlled client: empty state, input limits, loading, full, partial and declined answers, stopping a wait and what the page says about it, history, every error kind, the busy wait, the "getting ready" notice, every readiness reason, one readiness check at a time, the mock notice |
| `src/components/Citation.test.tsx` | Citations with all, some and none of the optional fields; refusing malformed sources |
| `src/api/httpClient.test.ts` | Request format, the documented example response, every backend error code, `Retry-After`, empty-bodied proxy failures, a 5xx carrying a declined-looking body, network failure, timeout, cancellation, malformed responses, liveness then readiness, every readiness reason and unknown ones |
| `src/api/mock/mockClient.test.ts` | That the mock's answers pass the same validation as real responses |
| `src/api/index.test.ts` | That the mock is the default adapter |
| `proxy.config.test.ts` | The `/api/ask`, `/api/health` and `/api/ready` mappings, what is not forwarded, use by both servers, the reply when the backend is not running |

## Known limits

- **Never run against a live backend.** The HTTP adapter's tests use the response shapes in the backend's `docs/api.md`. Not verified: that the proxy forwards as its tests say when Vite actually runs, that a request of several minutes survives the browser and the proxy, how a cold model load looks in practice, that `Retry-After` reaches the page, and the real wording of errors.
- **"Stop waiting" does not stop the backend.** See the open points.
- **Follow-ups, progress and rating have only run against the mock.** The backend has not built those routes. Against today's backend the page finds no conversation route, answers each question on its own, shows the plain waiting text and offers no rating.
- **The new parts have not been looked at in a browser.** Progress steps, the rating control and the source marking are covered by tests of behaviour, not of appearance.
- **The pages have only run against the mock.** The backend's routes answer as the pages expect (see [Smoke test](#smoke-test)), but nobody has yet signed in through the page itself against the backend.
- No answer text is streamed: the answer appears whole, by design.
- Answers are shown as plain text. Markdown in an answer is not rendered.
- History is kept in memory only.
- **Speaking has never been heard.** The microphone button was tested with a stand-in for the browser's speech recognition and looked at in headless Chrome; nobody has spoken into it. Transcription quality, the language used (the browser's own) and behaviour in Safari are the browser's and are unchecked.
- **No real draft has been seen on the page.** Against the backend's draft-plan branch the availability check (422 to the empty request) and a 503 `model_unavailable` were seen in a browser; no language model was reachable from that machine, so no draft was produced there. A real response from the hosted model, supplied by the backend session, is kept as a fixture (`src/fixtures/planDraft.ts`) and the page is tested with it.
- Interface text is English only.
- Checked by eye in Chrome at desktop and phone widths; not tested in other browsers or with a screen reader.
