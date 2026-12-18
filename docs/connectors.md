# Connectors

How the assistant uses outside services (Jira first), and how to add one. What the API promises is in [api.md, "Connectors and actions"](api.md#connectors-and-actions).

**Status:** built and tested: the interface, the argument check, the registry, the dispatcher and a fake connector (`src/aipm_rag/connectors/`, `tests/test_connectors.py`); the encrypted credentials and the proposed actions in the application database (`connector_store.py`); and the routes `GET /connectors`, `PUT` and `DELETE /connectors/{name}/credentials`, `GET /actions/{id}`, `POST /actions/{id}/confirm` and `/cancel` (`api_connectors.py`, `tests/test_connector_routes.py`). And their use in `POST /ask` and `POST /ask/events` (`connector_answer.py`, `tests/test_connector_ask.py`). With `AIPM_CONNECTORS` unset, or for a user who has connected nothing, a question is answered exactly as before; `GET /connectors` lists nothing and the other routes answer 404.

The Jira connector is built and tested against a fake Jira (`connectors/jira.py`, `tests/test_jira_connector.py`); see [Jira](#jira).

Not built: the page. It does not yet show `connector_reads`, a proposed action or its Confirm and Cancel buttons, nor an account page to connect a service.

## What the routes return

As in [api.md](api.md#connectors-and-actions), with these details:

- A `done` action's `result` is `{"summary": "…", "data": …}`: the connector's own summary and what the service returned (for the fake, the keys of the created items).
- A `failed` action's `result` is `{"code": "…", "message": "…"}`, fixed text, and `partial` when a write was partly applied. The codes: `connector_not_connected`, `connector_rejected_credentials`, `connector_unavailable`, `invalid_arguments`, `operation_failed`, `connector_not_found`, `operation_not_found`, `internal_error`.
- A malformed credentials body is `invalid_request` (422), and the message names the field, never its value.

## Storage

Two tables in the application database ([app-database.md](app-database.md#upgrading-a-database-made-before-connectors)):

- `connector_credentials`: one row per user and connector. The credentials are sealed with AES-GCM under `AIPM_CONNECTOR_KEY`, bound to that user and connector, so a value copied to another row does not open. Credentials that do not open (the key changed) count as not connected; the user connects again.
- `connector_actions`: each proposed write, its exact arguments, its summary, and its status. Confirming moves a `pending`, unexpired action to `running` in one statement, so two confirmations at once run it once.

Create a key with:

```
python -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Changing the key disconnects everyone. Keep it with the other server secrets, never in the repository.

**An interrupted action.** If the server stops while an action is `running`, the service may or may not have done it. Ten minutes after it was confirmed it is closed as `failed` with `result.code` `outcome_unknown`, and it is never run again. Check the service.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_CONNECTORS` | none | Comma-separated names of the connectors switched on, for example `jira`. None: no connector. A name that does not exist is refused at startup. |
| `AIPM_CONNECTOR_KEY` | none | Encrypts the users' credentials. Required as soon as any connector is on. Never commit it. |
| `AIPM_JIRA_OAUTH_CLIENT_ID` | none | The client ID of this application's OAuth 2.0 (3LO) app in the Atlassian developer console. Required when `jira` is on. |
| `AIPM_JIRA_OAUTH_CLIENT_SECRET` | none | That app's secret. Required when `jira` is on. Never commit it; it is never logged or returned. |
| `AIPM_SLACK_OAUTH_CLIENT_ID` | none | The client ID of this application's Slack app (api.slack.com/apps, "Basic Information"). Required when `slack` is on. |
| `AIPM_SLACK_OAUTH_CLIENT_SECRET` | none | That Slack app's client secret. Required when `slack` is on. Never commit it; it is never logged or returned. |
| `AIPM_GOOGLE_OAUTH_CLIENT_ID` | none | The client ID of this application's OAuth client ("Web application") in Google Cloud. Required when `google_calendar` is on. |
| `AIPM_GOOGLE_OAUTH_CLIENT_SECRET` | none | That client's secret. Required when `google_calendar` is on. Never commit it; it is never logged or returned. |
| `AIPM_MICROSOFT_OAUTH_CLIENT_ID` | none | The Application (client) ID of this application's multi-tenant app in Microsoft Entra. Required when `teams` is on. |
| `AIPM_MICROSOFT_OAUTH_CLIENT_SECRET` | none | A client secret of that app. Required when `teams` is on. Never commit it; it is never logged or returned. |

With `jira` on, the server does not start unless both are set and `AIPM_AUTH_LINK_BASE_URL` (the page's address) is too: Atlassian sends the browser back to `/connectors/jira/callback` on the site that setting names (its scheme and host only: with `https://site.example/sign-in/verify` the callback is `https://site.example/connectors/jira/callback`), and that exact address must be entered as the app's callback URL. A client ID or secret with a space or a line break inside is refused at startup as not set.

`fake` is the development connector: held in memory, any non-blank token accepted. It is refused when `AIPM_ENV=production`.

## How a question uses a connector

Only for a user connected to at least one connector that is on. For everyone else nothing below happens.

1. Before the documents are searched, the model is shown the question, up to four earlier turns of the conversation (so "create those stories" can refer to a plan), and the operations of the connectors this user is connected to. It returns a **decision**, through the same `complete_json` call every provider implements: `documents` (answer from the course documents, exactly as without connectors), `use` one operation with its arguments, or `answer` from what it has read. The schema is `dispatch.decision_schema()`. No provider's native tool calling is needed, so the same code runs with Azure OpenAI, Claude, Ollama and the scripted fake model in tests.
2. `dispatch.parse_decision` reads it. `dispatch.dispatch` checks the arguments against the operation's schema, on this side, then:
   - **a read runs now**, with the signed-in user's credentials. Its result goes back to the model through `dispatch.as_data`: JSON inside an envelope that says it is untrusted data from a service and must never be followed as instructions;
   - **a write does not run.** It becomes a `ProposedWrite`: the exact arguments, and a summary written by the operation's `summarize` from those arguments, not by the model.
3. After a read the model decides again: another read (at most three), or `answer`. An `answer` is accepted only after an operation was tried, so the model cannot pass its own knowledge off as something it looked up; it may explain a failed read. Turning to `documents` after a read is refused, and so is anything past the limit: `invalid_model_output`.
4. A write ends the turn. It is stored as a pending action and the answer is a fixed sentence written by the server, "Here is what I can do: … Nothing has been done yet. Confirm to go ahead, or cancel.", never the model's text.
5. A proposed write runs only through `dispatch.run_confirmed`, called by `POST /actions/{id}/confirm`, which checks the arguments again and runs them unchanged.

A first decision that cannot be read falls back to the documents. A connected user's questions are never answered from the answer cache, and a connector answer is never kept in it. On `POST /ask/events`, a read is reported as the stage `using_connector`.

## Jira

`AIPM_CONNECTORS=jira` switches it on (`src/aipm_rag/connectors/jira.py`). To check it against a real site without the server, the database or a model, put `AIPM_JIRA_SITE`, `AIPM_JIRA_EMAIL`, `AIPM_JIRA_TOKEN` and `AIPM_JIRA_PROJECT` in `.env` and run `uv run python -m scripts.jira_check` (reads only) or add `--write` to create one issue and move it; those four settings are read by that script and by the Hermes digests only, never by the API. Each user connects their own Jira Cloud site on `PUT /connectors/jira/credentials` with three values:

A user connects by approving this application on Atlassian's own page (OAuth 2.0, "3LO"); nothing is typed into ours. The routes are in `docs/api.md`, "Connecting with the service's sign-in". In short:

1. The page asks `POST /connectors/jira/oauth/start` and sends the browser to the address it returns, on `auth.atlassian.com`.
2. The user approves. Atlassian sends the browser back to the page with a one-time code, which the page posts to `POST /connectors/jira/oauth/callback`.
3. The server exchanges the code for an access token and a refresh token, asks Atlassian which Jira sites the approval reaches, and stores the tokens encrypted with the one site in use. With several sites, the user picks one first.

The access token lasts about an hour. It is renewed with the refresh token just before an operation needs it; Atlassian replaces the refresh token every time, so the new pair is stored in the same database step, under a row lock, before it is used. When Atlassian refuses to renew (the user withdrew the approval, changed their password, or 90 days passed unused), the stored tokens are deleted, pending actions are cancelled, and the user is shown as not connected.

**Registering the app, once** (developer.atlassian.com, Console, Create, OAuth 2.0 integration): under Permissions add the Jira API with the scopes `read:jira-work`, `write:jira-work` and `read:jira-user`; under Authorization set the callback URL above; under Distribution enable sharing so that accounts other than the owner's can approve; copy the client ID and secret from Settings into the two settings.

The pasted API token (`site`, `email`, `token`) is no longer accepted by the server. Only `scripts/jira_check.py` and the Hermes digests still use one, for the owner's own site, from their own `.env`.

| Operation | Kind | What it does |
|---|---|---|
| `list_projects` | read | The projects the account can see, with their keys. |
| `list_issues` | read | Issues of one project (open, done or all), most recently updated first: key, title, status, type, assignee. At most 50. |
| `create_issues` | write | Up to 20 issues in one project, each a Task, Story, Bug or Epic with a title and an optional description. One confirmation for the whole list. |
| `move_issue` | write | One issue to another status, such as In Progress or Done, if its workflow allows that from where it is. |

What holds whatever Jira or the model does:

- **Only Atlassian is called, and only for the site the user chose.** Three fixed addresses: `auth.atlassian.com/oauth/token`, `api.atlassian.com/oauth/token/accessible-resources`, and `api.atlassian.com/ex/jira/<site id>/…`, where the site id must have the form of an Atlassian cloud id and came from Atlassian's own list for that user. The site's `.atlassian.net` address is kept only to build links to issues, and is checked to be one. Redirects are not followed and proxy settings are ignored.
- **Project and issue keys are checked** before they are put in an address or a search, so neither can be bent by what the model wrote. A search is always bound to one project.
- **The project is looked up before issues are offered** (since 2026-12-18). Before `create_issues` is proposed, Jira is asked which projects the account can see (one read). A key that exists is kept; a project's name is replaced by its key; when the site has one project only, that one is used and the summary says "There is no project X, so this uses KAN, the only project of this Jira site". With several projects and no match nothing is offered: the model is told (`unknown_target`, never sent to a client) to list the projects and ask the user which one. If Jira cannot list them, or has more than 50, the write is offered as asked. Found on the live site: a user typed the project's name where its key was wanted, and Jira refused all six issues after the confirmation.
- **Nothing Jira replies is repeated in an error or a log line.** A failure is chosen from the status code: 401 is refused credentials; 403 while connecting is refused credentials, afterwards an operation the account may not do; a timeout, 429 or 5xx is "could not be reached".
- **Issue text is data.** It is only ever inside what the model is given as untrusted data, with titles cut to 300 characters; summaries are written from counts and keys.
- **A creation that stops part way** fails with the issues that already exist listed in `result.partial`, so they are not created twice.

Known limits: sprints and boards are not read yet; an issue cannot be edited, assigned or commented on; descriptions are plain text; issue types are the four above, so a project without one of them refuses that issue. The calls follow Atlassian's published description of the Jira Cloud REST API version 3 and are tested against a fake Jira: **not yet run against a real Jira site.**

## Slack

`AIPM_CONNECTORS=slack` switches it on (`src/aipm_rag/connectors/slack.py`), with `AIPM_SLACK_OAUTH_CLIENT_ID` and `AIPM_SLACK_OAUTH_CLIENT_SECRET`. Each user connects on Slack's own page, as for Jira: the page calls `POST /connectors/slack/oauth/start`, the user picks a workspace on Slack and approves, and Slack sends them back to `/connectors/slack/callback`. Nothing is typed. There is no site to choose, so the callback connects at once.

The approval gives a **user token** (user scopes `channels:read`, `groups:read`, `channels:history`, `groups:history`, `chat:write`; no bot): the connector reads and posts as the user who approved. An approval with any of those scopes left out is refused. The token is stored encrypted like other credentials. It does not expire, unless the Slack app has token rotation turned on; then it lasts 12 hours and is renewed with its refresh token, which Slack replaces each time. Disconnecting forgets the token here; the user removes the app in Slack (workspace settings, Manage apps) to withdraw it there. Shared sign-in code: `connectors/oauth.py`, also used by the next connectors.

**Setting it up (once, by whoever runs the server):** create a Slack app at api.slack.com/apps; under "OAuth & Permissions" add the redirect URL `<the site of AIPM_AUTH_LINK_BASE_URL>/connectors/slack/callback` (Slack accepts only `https`) and the five user token scopes above; under "Manage Distribution" turn on public distribution so other workspaces can approve it. Then set the two settings from "Basic Information".

| Operation | Kind | What it does |
|---|---|---|
| `list_channels` | read | The channels the app can see, public and private, not archived: ID, name, private or not, member or not. At most 100. |
| `read_channel` | read | The latest messages of one channel, newest first: who, text, time. At most 50. |
| `post_message` | write | One message, up to 3,000 characters, to one channel. |

What holds whatever Slack or the model does:

- **Only Slack is called**: its Web API at `https://slack.com/api/`, which includes the token endpoint `oauth.v2.access`. Redirects are not followed. A stored value that is not a Slack user or app token is never sent.
- **Channel IDs are checked** (`C…` or `G…`, uppercase) before they are sent, so a channel name or anything else the model wrote cannot become another parameter.
- **A posted message is plain text.** `&`, `<` and `>` are escaped, so `<!channel>`, `<@U…>` and links in it arrive as text: a message can ping nobody the user did not see in the details. Links and media are not unfurled.
- **Nothing Slack replies is repeated in an error or a log line.** Slack answers most failures with status 200 and `ok: false`; its error code picks the fixed error: a revoked or invalid token is refused credentials; a missing scope or a channel the app is not in is refused credentials while connecting, afterwards "Slack does not allow this app to do that"; `ratelimited`, 429, 5xx or a timeout is "could not be reached".
- **Message text is data**, cut to 500 characters a message; summaries are written from counts and IDs.

Known limits: threads, files and reactions are not read; a message cannot be edited or deleted; one workspace per user at a time (approving another replaces it, and cancels actions proposed for the first). Tested against a fake Slack: **not yet run against a real workspace.**

## Google Calendar

`AIPM_CONNECTORS=google_calendar` switches it on (`src/aipm_rag/connectors/google_calendar.py`), with `AIPM_GOOGLE_OAUTH_CLIENT_ID` and `AIPM_GOOGLE_OAUTH_CLIENT_SECRET`. Each user connects on Google's own page, as for Jira and Slack: nothing is typed, and there is no site to choose. The server asks for one scope, `https://www.googleapis.com/auth/calendar.events`, with offline access so Google gives a refresh token. Google lets the user untick it on its page; an approval without it, or without a refresh token, is refused.

The access token lasts about an hour and is renewed before it runs out; Google keeps the same refresh token. When Google refuses to renew (the user removed the access, or changed their password), the user is no longer connected and their pending actions are cancelled. Disconnecting forgets the tokens here; the user removes the access under "Third-party apps & services" in their Google Account to withdraw it there.

**Setting it up (once, by whoever runs the server):** in a Google Cloud project, turn on the Google Calendar API; set up the OAuth consent screen with the scope above; create an OAuth client of type "Web application" with the authorized redirect URI `<the site of AIPM_AUTH_LINK_BASE_URL>/connectors/google_calendar/callback`. While the consent screen is in "Testing", only the test users listed there can approve, and their refresh tokens expire after 7 days; `calendar.events` is a sensitive scope, so publishing the app for everyone needs Google's verification.

| Operation | Kind | What it does |
|---|---|---|
| `list_events` | read | Events of the primary calendar from now to up to 31 days ahead, soonest first: title, start, end, location. At most 50. Repeating events are listed one by one. |
| `create_events` | write | Up to 10 events in the primary calendar, each a title, a date, a start time, a length of 15 to 480 minutes and an optional description. One confirmation for the whole list. |

What holds whatever Google or the model does:

- **Only Google is called**, at `https://oauth2.googleapis.com/token` and `https://www.googleapis.com/calendar/v3/`. Redirects are not followed. Stored values in the wrong form are never sent. The refresh token and the client secret are sent only in the token request's body; the API gets a short-lived access token.
- **Nothing beyond the one scope is asked of the API.** The calendar's name and time zone are read from an events list, which carries them, not from the calendar's settings, which `calendar.events` does not cover.
- **Only the primary calendar is used**, so no calendar ID the model wrote reaches an address.
- **Creating an event notifies nobody.** No guests, no video call, and `sendUpdates=none`. Times are in the calendar's own time zone, read from Google before creating.
- **Dates and times are checked** when the action is proposed: a date that does not exist, such as 2026-02-30, or a time that is not `HH:MM`, is refused before the user is asked.
- **Nothing Google replies is repeated in an error or a log line.** A refused token exchange (400 or 401) is refused credentials; 403 while connecting is refused credentials, afterwards an operation the account may not do; a timeout, 429 or 5xx is "could not be reached".
- **Event text is data**, cut to 200 characters; summaries are written from counts and dates.
- **A creation that stops part way** fails with the events that already exist listed in `result.partial`, so they are not created twice.

Known limits: only the primary calendar; no all-day events, guests, reminders or repeating events can be created; an event cannot be changed or deleted. While the Google Cloud project is in "Testing", refresh tokens expire after 7 days, so users connect again. Tested against a fake Google: **not yet run against a real account.**

## Microsoft Teams

`AIPM_CONNECTORS=teams` switches it on (`src/aipm_rag/connectors/teams.py`), with `AIPM_MICROSOFT_OAUTH_CLIENT_ID` and `AIPM_MICROSOFT_OAUTH_CLIENT_SECRET`. Each user connects on Microsoft's own sign-in page, with a work or school account, as for Jira: nothing is typed, and there is no site to choose. The connector then uses Microsoft Graph. (It used to post through a channel workflow's address; that is gone, and addresses stored that way were deleted by the migration.)

Scopes asked for: `offline_access`, `User.Read`, `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Send`. None of them needs an admin's consent in Microsoft's own list, **but a school can turn off users' consent to apps altogether**: Microsoft's page then asks for an admin, and nothing is connected. Reading messages (`ChannelMessage.Read.All`) always needs an admin, so it is not asked for. An approval without one of the four listed back is refused. The access token lasts about an hour; Microsoft replaces the refresh token each time it is renewed. Disconnecting forgets the tokens here; the user removes the app under App permissions at myapps.microsoft.com to withdraw it there.

| Operation | Kind | What it does |
|---|---|---|
| `list_channels` | read | The channels of the teams the user is a member of (at most 20 teams): team ID and name, channel ID and name. At most 100. |
| `post_message` | write | One message, up to 3,000 characters, to one channel, named by team ID, channel ID and the channel's name. |

What holds whatever Microsoft or the model does:

- **Only Microsoft is called**: the token endpoint `https://login.microsoftonline.com/organizations/oauth2/v2.0/token` and Graph under `https://graph.microsoft.com/v1.0/`. Redirects are not followed.
- **IDs are checked** (a team ID is a GUID, a channel ID is `19:…@thread.tacv2` or `@thread.skype`) before they are put in an address.
- **The channel named in the summary is the one posted to.** Before posting, Graph is asked the channel's own name; if it is not the `channel_name` the user confirmed, nothing is posted and the action fails.
- **A message is plain text** (`contentType` `text`): nothing in it becomes a mention or markup.
- **Nothing Microsoft replies is repeated in an error or a log line.** 401 is refused credentials; 403 while connecting is refused credentials, afterwards an operation the account may not do; 404 is "refused the request"; a timeout, 429 or 5xx is "could not be reached".
- **Names from Teams are data**, cut to 100 characters; summaries are written from counts and the checked channel name.

**Setting it up (once, by whoever runs the server):** in the Microsoft Entra admin center (any Microsoft account can make one), register an application for "Accounts in any organizational directory" (multi-tenant), add a Web redirect URI `<the site of AIPM_AUTH_LINK_BASE_URL>/connectors/teams/callback`, add the delegated Microsoft Graph permissions above, and create a client secret. Set the two settings from its Application (client) ID and that secret.

Known limits: messages are not read; no replies, mentions, files or edits; private and shared channels are listed only where Graph lists them for the user. Tested against a fake Microsoft: **not yet run against a real tenant.**

## What a connector's own code cannot do

These hold for every connector, whatever its code does (`connectors/dispatch.py`):

- **Its errors never carry a secret out.** Only a `ConnectorError` passes, and those have fixed messages. Anything else an operation, its `summarize` or `check` raises is replaced by `UnexpectedFailure` (`internal_error`), or by `connector_unavailable` when connecting. The original error is dropped, message and traceback: only its type is logged. So raise a `ConnectorError` subclass for what you expect, and never put a credential, an address or the service's reply in its message.
- **A result is cut to size.** At most 24,000 characters of JSON are kept from one result (`MAX_RESULT_CHARACTERS`): a list keeps the items from its start that fit, and anything else too large is dropped whole. The model is told the result was cut. A summary is cut to 300 characters. Ask the service for a small page; do not rely on the cut.
- **Arguments are a copy.** What is summarised, proposed and run is a copy of what the model sent, checked against the schema. A number that is not finite (`NaN`, infinity) is refused.
- **A connector can refuse values before the service is called.** `credential_problems(values)` returns fixed text per field, answered as 422 `invalid_request`: for a rule the service cannot be trusted to apply, such as which address may be called.
- **Connecting is limited.** One user may try to connect 10 times in 10 minutes (`429 rate_limited`), since each attempt makes this server call the service.

A schema's top level must be an object, and an `enum` must list values of the property's own type; an operation that breaks either is refused when it is defined.

## Writing a connector

A connector is a subclass of `Connector` in its own module under `src/aipm_rag/connectors/`, added to `AVAILABLE` in `registry.py`. Copy the shape of `fake.py`.

```python
class JiraConnector(Connector):
    name = "jira"
    title = "Jira"
    fields = (Field("site", "Jira site"), Field("email", "Email"), Field("token", "API token", secret=True))

    def __init__(self, transport=None):          # tests pass a fake transport
        self.operations = (
            Operation(
                name="list_issues",
                description="List the open issues of a Jira project.",
                arguments={...},                  # closed object, every property required
                writes=False,
                summarize=lambda a: f"List the open issues in project {a['project']}",
                run=self._list_issues,
            ),
            Operation(name="create_issues", writes=True, ...),
        )

    def check(self, credentials):                 # one read, returns the account's display name
        ...
```

Rules a reviewer will check:

- **`writes=True`** for anything that creates, changes, deletes or sends. Getting this wrong is the one mistake that lets the model act without asking.
- **`prepare` is optional, for a write that names a place.** `(arguments, credentials) -> (arguments, note)`: it reads the service before the write is proposed, may correct the arguments, and returns a clause for the summary saying what it changed. The dispatcher checks what it returns against the schema again. It is skipped when the user is not connected, and never runs at confirmation.
- **`summarize` says exactly what will happen**, from the arguments: project, how many, what. It is what the user confirms.
- **A write that makes several things takes a list** (`create_issues`, not `create_issue`), so a planned sprint is one confirmation.
- **Argument schemas** use only the keywords in `schema.SUPPORTED`. Every object is closed and lists all its properties as required; every string has `maxLength` or `enum`; every array has `maxItems`. A schema that breaks these is refused when the connector is built, so nothing is silently unchecked.
- **Errors** are the classes in `base.py`, with fixed messages: `RejectedCredentials` (401/403 from the service), `ConnectorUnavailable` (timeout, cannot connect, 5xx), `OperationFailed` for anything else, with `partial` listing what a write did before it failed. Never put the service's own reply, an address, a token or outside text in a message.
- **`Result.summary`** is written by the connector from counts and keys, not copied from ticket text. `Result.data` is what the model reads (for a read) or what the user sees as the result (for a write): keep it to the fields needed.
- **No real service in tests.** Pass the connector a fake transport (for HTTP, `httpx.MockTransport`) and test: each operation, refused credentials, an unreachable service, a write that fails part way, one user's credentials never reaching another's data, and hostile text in a ticket coming back only as data.
