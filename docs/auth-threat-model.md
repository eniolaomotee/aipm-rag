# Threat model: sign-in, stored conversations and the public API

Status: written before the code, with the planned contract in [api.md](api.md#planned). Built so far: the application database and its role check (threats 10 and 11; [app-database.md](app-database.md)) sign-in (threats 1 to 6, 8, 16, 18 and 20; [sign-in.md](sign-in.md)) conversations (threats 7 and 12 for the conversation routes), follow-up questions (threat 13), feedback (threats 7 and 9), progress events (threat 17), the queue and limits (threat 14) and the library (threat 22). The role and sign-in have not yet been exercised against a real role or a real tenant. The rest is planned. Each pull request that builds a part updates this page if what it built differs.

## What is being protected

| Asset | Where | Why it matters |
|---|---|---|
| The knowledge corpus | `aipm_rag_knowledge` | Course material with owners and usage conditions. It must stay as admitted: approved documents only, never written by serving. |
| Students' questions, answers and feedback | The application database | Personal: they show what a named student asked and did not understand. |
| Identities: address, name, Microsoft object ID | The application database, tokens in transit | Personal data. |
| The model's time | Ollama on one machine | One answer takes from seconds to minutes and a few run at once. It is easy to exhaust. |
| Configuration: tenant, audience, allow-lists, database passwords | Environment only | Would help an attacker aim, or give direct access. |

## Who is trusted with what

- **Microsoft Entra ID** is trusted to authenticate people and to sign tokens. The API never sees a password.
- **A student** is trusted with their own conversations and feedback and the list of approved documents. Nothing else.
- **An admin** is trusted with feedback, without the identity of who gave it. Not with other people's conversations, and not with ingestion, which has no route.
- **The page** is not trusted. Everything it sends is checked by the API; hiding a button is not a control.
- **The model** is not trusted. Its output is checked against retrieved chunks before anything is returned, as today.
- **The operator** of the server and its databases can read everything. That is outside what the API can prevent.

## Threats and what answers them

| # | Threat | Answer |
|---|---|---|
| 1 | Someone without an account uses the service. | Every route except `GET /health` requires a valid token. A missing or bad token is 401 before the route is even looked up. |
| 2 | A forged or altered token. | The signature is verified against Microsoft's published keys. Only asymmetric algorithms that Entra uses are accepted, named by the server and not taken from the token; `none` and symmetric algorithms are refused. Keys are fetched over HTTPS from the address derived from the configured tenant, never from an address in the token. |
| 3 | A real Microsoft token meant for another application, or from another tenant. | Audience and issuer must equal the configured values. A personal Microsoft account or another organisation's account fails the issuer or the tenant check. |
| 4 | An expired or replayed token. | Expiry and not-before are enforced with a small allowance for clock difference. A token stolen within its lifetime can be used until it expires; see residual risks. |
| 5 | A Microsoft account of the right tenant that is not a student of the course. | Access needs the allow-list or the tenant and domain rule, both from configuration. With neither set the server does not start, so there is no accidental "everyone" mode. |
| 6 | Finding out whether an address is on the allow-list. | No route takes an address. `forbidden` is one fixed message, the same for "not allowed" and "not an admin", and names no address or list. A caller only ever learns about the account whose token they hold. |
| 7 | A student reads, changes or deletes another student's conversation, message or feedback. | Every query for stored data is filtered by the owner taken from the verified token, never by anything in the request. Someone else's item gives the same 404 as a missing one. Tested explicitly with two users, on every route that takes an identifier; a test also records the SQL and fails if a statement on conversations lacks the owner. The store has no function that finds a conversation by its ID alone. Feedback is the same: rating or un-rating first checks, with the owner in the query, that the message is an answer in one of the caller's conversations, and the same SQL-recording test exists for it. An admin is no exception. |
| 8 | A student makes themselves admin. | The role comes from configuration at each request. It is not in the request, not in the token and not stored. |
| 9 | An admin identifies who gave feedback. | Built: the admin list's query selects no column of `users` and neither the user's nor the conversation's identifier, and a test fails if it does. A student is refused with 403 before anything is read. The question and the reason are the student's own words and can identify them, and so can the time of a rating beside other knowledge; see residual risks. |
| 10 | The API is used to write to the knowledge corpus. | Unchanged: serving connects to the knowledge database with a role that can only `SELECT`, there is no ingestion route, and tests fail if either changes. The application database is a different database with a different role, and that role has no rights on the knowledge database. |
| 11 | A fault in the new code reaches the corpus through the application database's credentials, or the reverse. | Two roles, each granted rights on one database only. The serving role cannot connect usefully to the application database, and the application role cannot read or write the knowledge database. |
| 12 | SQL injection through a title, question, reason, cursor or identifier. | Parameterised queries only. Identifiers are parsed as UUIDs, cursors are validated, and lengths are capped before anything is stored. |
| 13 | Earlier turns of a conversation are used to make the model state something the documents do not say, or to override its instructions. | Built: history is shown only to a separate step that rewrites the follow-up into a self-contained question. The step that writes the answer never receives it, so it cannot be used as evidence; the answer must still cite chunks retrieved for this question, and the citation check and the declining rule still run last. History can still shape the question, so the question searched for is returned and stored as `retrieval_query`. The rewrite's input is delimited and its delimiters are neutralised in conversation text. This limits the damage; it does not make prompt injection impossible. A user can only poison their own conversation. See [assistant.md](assistant.md#follow-up-questions). |
| 14 | One user occupies the model: many questions, or many at once. | Built: one question per user waiting or being answered (409), a per-user limit per period (429, with the time to wait), a bounded queue, and `busy` when it is full. The user is the verified account, never anything in the request. A refused question costs no model call and no place. |
| 15 | Many accounts, or one stolen token, used to flood the queue. | The queue is bounded and the allow-list bounds who can enter it. Eight accounts asking at once still fill the default queue. Beyond that, see residual risks. |
| 16 | Errors or logs leak hosts, user names, driver messages, tokens or what a student asked. | The existing rule holds for every new route: fixed messages, details only in the server log under the request ID. Tokens, questions, answers and feedback text are never logged. Users are logged by the API's own identifier, not by address. |
| 17 | Partial answer text shown, then withdrawn by the citation check. | Built: progress events carry a stage name and an attempt number, nothing else. The model's reply is read as a stream only to time the `writing` stage; its pieces are joined on the server and never forwarded. Answer text is sent once, in the final event, after every check and after it is stored. Tests fail if the text appears earlier or if a discarded answer appears at all. |
| 18 | A malicious page in the student's browser calls the API. | Authentication is a bearer token in a header, not a cookie, so a foreign page has nothing to send and there is no cross-site request forgery. CORS allows only listed origins. |
| 19 | Secrets or tenant details committed to the repository. | All of it is environment configuration with no defaults. CI runs a secret scan. Examples in the docs use `example.edu`. |
| 20 | Sign-in switched off in a deployment. | `AIPM_AUTH_MODE=disabled` refuses to start when listening beyond the local machine or when `AIPM_ENV=production`, and logs a warning at every start. A misspelt mode is refused, and so is a tenant alias such as `common`, which would accept every tenant. |
| 21 | Tokens with invented key IDs make the server call Microsoft on every request. | Keys are cached, and an unknown key ID triggers at most one fetch a minute. |
| 22 | The library route is used to read documents, or to learn where files are stored or what a user uploaded. | `GET /documents` returns titles, types, attribution and terms only: no chunk text, no path, no version identifier, no download. The file type is derived inside the database and anything unrecognised is `other`. Files belonging to a user's project are never listed. It reads through the read-only serving connection. |

## Residual risks, accepted for now

- **A stolen token works until it expires**, typically about an hour. The API holds no session it could revoke. Removing an address from the allow-list takes effect at the next request, because the list is checked every time.
- **The page holds the token in the browser.** Script injected into the page could use it. The page has to prevent that; the API cannot.
- **Feedback text can identify its author.** An admin sees the question and the reason. Students should be told.
- **The operator can read every conversation.** Nothing is encrypted beyond what the database and its disk provide.
- **Deleting a conversation** removes it from the database. It does not remove it from database backups.
- **No protection against a flood from the network** below the application: that needs a reverse proxy, and TLS is also the proxy's job. The API must not be exposed without one.
- **Rate limits and the queue are kept in the memory of one process.** They reset on restart and do not work across several processes; the API runs as one.
- **Microsoft being unreachable** when signing keys must be fetched makes the service unavailable (`auth_unavailable`). Keys are cached, so this bites at start and when keys rotate.
- **Prompt injection through a document** in the corpus is not addressed here. The corpus is admitted by review.

## Open decisions

These need the owner's account or judgement. Nothing in the code or the docs assumes an answer, and no value will be committed.

1. **The Entra app registration**: who creates it, in which tenant, and its redirect addresses.
2. **The tenant ID** and the allowed domain or domains.
3. **Which token the page sends.** Proposed: an access token for a scope this application exposes, so that the audience is this API and not Microsoft Graph. The alternative is the page's ID token. The choice fixes `AIPM_AUTH_AUDIENCE` and the page's configuration, not the API's shapes.
4. **The allow-list**: named addresses, the whole tenant and domain, or both; and who the admins are.
5. **Deployment hardware and the proxy in front of it**, which decide concurrency, queue length and where TLS ends.
6. **Retention**: how long conversations and feedback are kept. Nothing is deleted automatically in the planned design.
