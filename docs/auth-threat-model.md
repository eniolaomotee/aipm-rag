# Threat model: sign-in, stored conversations and the public API

Status: rewritten on 2026-12-10 for invite-only email links, which replace Microsoft sign-in. The sign-in design below (threats 1 to 15) is built, with the contract in [api.md](api.md#sign-in) and the details in [sign-in.md](sign-in.md); it has sent a real sign-in link once, through Gmail, on 2026-12-10. The rest is built too: the application database and its role check, conversations, follow-up questions, feedback, progress events, the queue and limits, and the library. Each pull request that builds a part updates this page if what it built differs.

Added on 2026-12-11: **passwords, beside the emailed link** (built on the same day, tested automatically only; see [Passwords](#passwords-added-2026-12-11) below). This reverses the earlier statements here that the API stores no password and that there is one sign-in method; where a row below still says so, the Passwords section is what holds.

## What is being protected

| Asset | Where | Why it matters |
|---|---|---|
| The knowledge corpus | `aipm_rag_knowledge` | Course material with owners and usage conditions. It must stay as admitted: approved documents only, never written by serving. |
| Students' questions, answers and feedback | The application database | Personal: they show what a named student asked and did not understand. |
| Identities: email addresses, and the list of who is invited | The application database, email in transit | Personal data. The invite list says who is on the course. |
| Passwords | As salted scrypt hashes in the application database | People reuse passwords: a leaked one may open their other accounts, not only this one. |
| Sign-in links and session tokens | Email, the browser, and as hashes in the application database | Each is, for its lifetime, the user. |
| The model's time | Ollama on one machine | One answer takes from seconds to minutes and a few run at once. It is easy to exhaust. |
| The ability to send email as the service | The SMTP account | Could be used to send mail to arbitrary addresses, or exhausted. |
| Configuration: admin list, SMTP credentials, database passwords | Environment only | Would give direct access, or help an attacker aim. |

## Who is trusted with what

- **The user's mailbox** is the proof of identity. Whoever can read mail sent to an invited address can sign in as it. Where a person has chosen a password, knowing it is a second way to prove the same identity; the mailbox stays the stronger one, because a link can always replace the password.
- **The email provider** carries the link and can read it. It is trusted for the 15 minutes a link lasts.
- **A student** is trusted with their own conversations and feedback and the list of approved documents. Nothing else.
- **An admin** is trusted with the invite list (addresses) and with feedback, without the identity of who gave it. Not with other people's conversations, and not with ingestion, which has no route.
- **The page** is not trusted. Everything it sends is checked by the API; hiding a button is not a control.
- **The model** is not trusted. Its output is checked against retrieved chunks before anything is returned, as before.
- **The operator** of the server and its databases can read everything, and can read a development log that contains links. That is outside what the API can prevent.

## Why a bearer token and not a cookie

The session is a random token the page sends in the `Authorization` header. The alternative considered was an `HttpOnly`, `SameSite` cookie.

- **Cross-site request forgery.** A browser attaches a cookie by itself to requests made by other sites' pages; it never attaches an `Authorization` header by itself. With a header there is nothing a foreign page can cause the browser to send, so there is no forgery to defend against and no anti-forgery token to get wrong. A cookie would have needed `SameSite=Strict` or `Lax`, plus an origin check or a second token for every state-changing route, including the streaming one.
- **The page and the API may be on different sites.** Where the page is served from is not decided. A `SameSite=Lax` or `Strict` cookie is not sent on cross-site requests at all, and the workaround, `SameSite=None`, removes exactly the protection the attribute exists for and requires CORS with credentials. A header works the same wherever the page lives, and CORS stays without credentials.
- **What the cookie would have bought.** `HttpOnly` keeps script from reading the token, so script injected into the page could not carry the token away. It could still use the session from inside the page for as long as the page is open. With a header, injected script can also copy the token and use it elsewhere until it expires or is ended. That is the cost of this choice, and it is why sessions can be ended from the server and are checked against the invite on every request; see residual risks.
- **Continuity.** The API already took a bearer token on every route, so nothing changes for clients except where the token comes from.

## Threats and what answers them

### Sign-in

| # | Threat | Answer |
|---|---|---|
| 1 | Someone who is not invited uses the service. | Every route except `GET /health` and the three `/auth` routes requires a valid session, checked before the route is looked up. A session can only come from a link, and a link is only created for an invited address. With no admin address configured the server does not start, so there is no accidental "nobody can ever sign in" or "everyone" mode. |
| 2 | Finding out whether an address is invited, by asking for a link. | `POST /auth/links` answers 202 with the same body and headers for every well-formed address. The lookup, the creation of the link and the sending all happen after the response, so the time to answer does not depend on them. The shape check on the address and both rate limits are applied to the text alone, identically for invited and uninvited addresses. Failure to send is not reported to the caller. |
| 3 | Guessing a link or a session token. | Each is 256 random bits from the operating system's generator. Attempts to exchange a link are limited per client. |
| 4 | The application database, or a backup of it, is read. | Only SHA-256 hashes of links and session tokens are stored, so a copy of the database signs nobody in. The tokens are long and random, so the hash needs no salt and cannot be searched. Addresses and conversations are readable to whoever has the database; see residual risks. |
| 5 | A link is used twice: by a mail scanner and then the user, from a forwarded email, or from browser history. | A link is consumed by one atomic update; a second exchange finds nothing. A successful sign-in cancels the address's other unused links. A link that a scanner opened is not consumed by opening it: the token is in the URL fragment, which is not sent to any server, and only the page's script exchanges it. |
| 6 | An old link is found later. | A link expires 15 minutes after it was created, and the expiry is checked in the same statement that consumes it. |
| 7 | The link leaks through logs, `Referer` headers or proxies. | The token travels in the fragment of the link, which browsers do not send, and then in a request body, never in a URL the server sees. Tokens, links and session tokens are never logged in production. In development the link is written to the server log on purpose, and that mode is refused when `AIPM_ENV=production`. |
| 8 | The link in the email points somewhere else. | The link is built from one configured address (`AIPM_AUTH_LINK_BASE_URL`), never from the request's `Host` or `Origin`. It must be HTTPS unless it is the local machine. |
| 9 | The link route is used to send mail to strangers, or to bury an invited user in mail. | No email is ever sent to an address that is not invited. For invited addresses the per-address limit (3 in 15 minutes) bounds it, and the per-client limit (10 in 15 minutes) bounds one sender across addresses. The email's content is fixed text plus the link; nothing from the request is put in it. |
| 10 | A stolen session token. | It works until the session expires (7 days by default), the user signs out, or an admin revokes the invite, which ends every session of that address at once. Sessions are not extended by use. |
| 11 | A person who should no longer have access. | Revoking the invite deletes the address's sessions and unused links. Independently, every request checks that the session's address is still invited, so a session that somehow survived is refused as well. |
| 12 | A student makes themselves admin, or an admin is made through the API. | The role comes from the server's admin list at each request. It is not in the request, not in the session and not stored. No route changes the list. Admin routes refuse a student with 403 before reading anything. |
| 13 | Sign-in switched off in a deployment. | `AIPM_AUTH_MODE=disabled` refuses to start when listening beyond the local machine or when `AIPM_ENV=production`, and logs a warning at every start. A misspelt mode is refused. There is one sign-in method and no switch between methods. |
| 14 | A malicious page in the student's browser calls the API. | The session is a header, not a cookie; see above. CORS allows only listed origins and does not allow credentials. |
| 15 | SMTP credentials leak through an error, the log or the repository. | They are read from the environment, held by the sender only, never logged, and no error or log line contains them or the server's reply text: only the type of failure. The connection to the mail server must be encrypted unless it is the local machine. No value is committed. |

### Stored data and the assistant

| # | Threat | Answer |
|---|---|---|
| 16 | A student reads, changes or deletes another student's conversation, message or feedback. | Every query for stored data is filtered by the owner taken from the verified session, never by anything in the request. Someone else's item gives the same 404 as a missing one. Tested explicitly with two users, on every route that takes an identifier; a test also records the SQL and fails if a statement on conversations lacks the owner. The store has no function that finds a conversation by its ID alone. Feedback is the same: rating or un-rating first checks, with the owner in the query, that the message is an answer in one of the caller's conversations, and the same SQL-recording test exists for it. An admin is no exception. |
| 17 | An admin identifies who gave feedback. | Built: the admin list's query selects no column of `users` and neither the user's nor the conversation's identifier, and a test fails if it does. A student is refused with 403 before anything is read. The question and the reason are the student's own words and can identify them, and so can the time of a rating beside other knowledge; see residual risks. |
| 18 | The API is used to write to the knowledge corpus. | Unchanged: serving connects to the knowledge database with a role that can only `SELECT`, there is no ingestion route, and tests fail if either changes. The application database is a different database with a different role, and that role has no rights on the knowledge database. |
| 19 | A fault in the new code reaches the corpus through the application database's credentials, or the reverse. | Two roles, each granted rights on one database only. The serving role cannot connect usefully to the application database, and the application role cannot read or write the knowledge database. |
| 20 | SQL injection through a title, question, reason, cursor, identifier or email address. | Parameterised queries only. Identifiers are parsed as UUIDs, cursors are validated, and lengths are capped before anything is stored. |
| 21 | Earlier turns of a conversation are used to make the model state something the documents do not say, or to override its instructions. | Built: history is shown only to a separate step that rewrites the follow-up into a self-contained question. The step that writes the answer never receives it, so it cannot be used as evidence; the answer must still cite chunks retrieved for this question, and the citation check and the declining rule still run last. History can still shape the question, so the question searched for is returned and stored as `retrieval_query`. The rewrite's input is delimited and its delimiters are neutralised in conversation text. This limits the damage; it does not make prompt injection impossible. A user can only poison their own conversation. See [assistant.md](assistant.md#follow-up-questions). |
| 22 | One user occupies the model: many questions, or many at once. | Built: one question per user waiting or being answered (409), a per-user limit per period (429, with the time to wait), a bounded queue, and `busy` when it is full. The user is the verified account, never anything in the request. A refused question costs no model call and no place. |
| 23 | Many accounts, or one stolen session, used to flood the queue. | The queue is bounded and the invite list bounds who can enter it. Eight users asking at once still fill the default queue. Beyond that, see residual risks. |
| 24 | Errors or logs leak hosts, user names, driver messages, tokens, addresses or what a student asked. | Fixed messages, details only in the server log under the request ID. Session tokens, link tokens, questions, answers and feedback text are never logged. Users are logged by the API's own identifier, not by address; the one exception is the development log line that carries the link. |
| 25 | Partial answer text shown, then withdrawn by the citation check. | Built: progress events carry a stage name and an attempt number, nothing else. The model's reply is read as a stream only to time the `writing` stage; its pieces are joined on the server and never forwarded. Answer text is sent once, in the final event, after every check and after it is stored. Tests fail if the text appears earlier or if a discarded answer appears at all. |
| 26 | Secrets committed to the repository. | Admin addresses, the link address and SMTP settings are environment configuration with no defaults. Examples in the docs use `example.edu`. |
| 27 | The library route is used to read documents, or to learn where files are stored or what a user uploaded. | Admins only: a student gets 403 before anything is read. `GET /documents` returns titles, types, attribution and terms only: no chunk text, no path, no version identifier, no download. The file type is derived inside the database and anything unrecognised is `other`. Files belonging to a user's project are never listed. It reads through the read-only serving connection. |

## Open sign-in

On 2026-12-10 the owner decided that anyone with an email address may use the assistant, without an invite (`AIPM_AUTH_MODE=open`, now the default; `invite` restores the design above). The mechanism is unchanged: links, sessions, hashes, limits, roles and the per-user isolation of data all work as described. What changes is who gets through, and so some answers above no longer hold in that mode:

| # | With open sign-in |
|---|---|
| 1 | "Someone who is not invited uses the service" is no longer a threat but the intent. A session still requires control of a mailbox, so every user is an address that can be shut out, limited and counted. |
| 2 | There is no invite list to find out about. The response is still the same for every address, so whether an address has been shut out cannot be learned from it. |
| 9 | **Weaker, and bounded.** The server now emails any well-formed address. The limits per address and per client (3 and 10 per 15 minutes) bound one client; daily caps bound everyone together: `AIPM_AUTH_MAX_LINKS_PER_DAY` in total and `AIPM_AUTH_MAX_NEW_ADDRESS_LINKS_PER_DAY` to addresses that have never signed in. Made-up addresses can only spend the second, so returning users and admins still get their links, and the mail provider's allowance is never exceeded. |
| 11 | A person is shut out by a revoked invite, which ends their sessions and links at once and is checked at every request. It shuts out an address, not a person: they can return with another address. |
| 12 | Unchanged, and it matters more: signing in never makes anyone an admin. The role comes from the server's admin list only. |
| 23 | **Weaker, and bounded.** "The invite list bounds who can enter the queue" no longer holds. Each user is limited per hour and per day (`AIPM_API_DAILY_LIMIT`), and new users per day are limited by the email cap for new addresses, so the most questions outsiders can cause in a day is the product of the two. The bounded queue and `AIPM_API_MAX_CONCURRENT` still protect the model from moment to moment. |

Additional residual risks in this mode, accepted by the owner's decision:

- **Anyone who can reach the server can use the model's time**, and the corpus's answers, at no cost to them but a mailbox.
- **The link route can be used to send a bounded number of unwanted emails, and to use up the day's budget for new addresses**, which stops new sign-ups, and only those, until it frees. There is no CAPTCHA (the owner chose not to add one yet). The caps are in one process's memory and reset on restart.
- **The `users` table grows with every address that signs in**, and nothing removes users.
- **No restriction to a school's addresses exists.** If that is wanted later it is a new setting, not a use of this one.

If the assistant is exposed to the internet in this mode, a rate limit at the proxy in front of it and a mail provider with its own sending limits and reputation handling are the first things to add.

## Passwords (added 2026-12-11)

The owner chose to let a person set a password, because signing in from the inbox every week is a burden for students and depends on mail arriving. The emailed link stays for every account. What this adds to the attack surface, and what answers it:

| # | Threat | Answer |
|---|---|---|
| P1 | The application database, or a backup, is read and the passwords are recovered. | Only a salted scrypt hash is stored (N=2^15, r=8, p=3; a random 16-byte salt per password), with its parameters, so they can be raised later. A weak password can still be guessed offline from its hash, slowly; see residual risks. The password is never logged and never returned. |
| P2 | Guessing a password online. | At most 10 attempts per address and 20 per client in any 15 minutes, counted whether or not they succeed. The length rule (10 to 128 characters) removes the shortest passwords. There is no lockout of the account: the limit slows guessing and then lets the owner back in. |
| P3 | Trying one leaked password against many addresses, or leaked pairs from other sites. | The per-client limit bounds one source across addresses. It does not stop a distributed attempt; see residual risks. |
| P4 | Finding out whether an address has an account. | `POST /auth/register` answers 202 with the same body for every well-formed request and does its work after the response, like `POST /auth/links`. `POST /auth/password-sessions` answers `invalid_credentials` with one message for every failure, and computes one password hash on every attempt, also when there is no account, so the time to answer does not show which case it was. |
| P5 | Registering someone else's address with a password the attacker knows, and waiting for the owner to sign in. | A password is pending until the link emailed for that registration is exchanged. Any other link, including one the owner asks for themselves, does not confirm it. A pending password never signs anyone in. |
| P6 | Registering over an existing account to replace its password. | Registering an address that already has an account changes nothing; the owner receives an ordinary sign-in link. |
| P7 | Someone at an unlocked, signed-in computer changes the password. | Changing a password needs the current one. The exception is a session started by an emailed link, which is how a forgotten password is replaced: that person has just shown they read the mailbox, which could replace the password anyway. |
| P8 | A stolen session outlives a password change. | Changing the password ends every other session of the account. |
| P9 | Password hashing is used to exhaust the server. | A hash costs about 32 MB and a noticeable fraction of a second. Both password routes are rate-limited per client before any hashing, and the server computes only a few hashes at once, so a burst waits instead of taking the memory. |
| P10 | The registration route is used to send mail to strangers. | It is counted with `POST /auth/links`: the same per-address and per-client limits and the same daily caps on emails. |
| P11 | A password travels or rests in the clear. | It is sent in a request body over TLS (the proxy's job, as for tokens) and compared in memory. Request bodies are not logged. |

What passwords do not change: who may sign in (a shut-out address is refused with a right password too), roles, and what a session can do.

## Connecting Jira with Atlassian's sign-in (added 2026-12-16)

Before this, a user pasted a Jira API token into the page. Such a token does everything the user can do in every Atlassian product, never expires by itself, and passed through our page, our server and our database. Now the user approves this application on Atlassian's page, and the server holds tokens limited to three Jira scopes that the user can withdraw at Atlassian at any time. Details are in `docs/connectors.md`.

| Threat | What stops it |
|---|---|
| An attacker makes a victim's browser finish a connection the attacker started, so the victim's assistant writes to the attacker's Jira (login CSRF) | `state` is 256 random bits, stored only as a hash, bound to the user who started and to the connector, valid 10 minutes, and used up in one database statement. The callback needs that same user's session. Another user's state, a made-up one and a used one get the same 422. |
| A code or state is replayed | The state is used up before Atlassian is called, so the second post stops there and Atlassian is not asked again. Atlassian itself accepts a code once. |
| A stolen authorization code is exchanged elsewhere | The exchange needs the client secret, which only the server holds. The page never sees it. (Atlassian documents no PKCE for these apps.) |
| The page is tricked into sending the user to another site afterwards | `return_to` must be a path on our own site: one leading `/`, no `//`, no backslash, no whitespace or control character, at most 200 characters. The server never redirects; it only hands the path back. |
| The database is read | Access and refresh tokens are sealed with AES-GCM under `AIPM_CONNECTOR_KEY`, bound to the user and connector. States are hashes. The client secret is not in the database. |
| A token, code or the client secret leaks through a response or a log | None is ever returned or logged. Failures are fixed text chosen from the status code; Atlassian's reply is never repeated. Tests search responses, logs and the stored rows for each of them. |
| The server is made to call an address of the attacker's choosing | The three addresses are constants. The only variable part is the site id, which must look like a cloud id and must be in Atlassian's own list for that user. Redirects are not followed. |
| A user reaches another user's Jira | Tokens are stored and looked up by the owner's user ID only; sites are listed with the asker's own token. |
| Two requests renew at once and one stores a dead refresh token | The credentials row is locked while Atlassian is asked, and the new pair is written in the same transaction. |
| A write runs on a site other than the one it was proposed for | Choosing another site cancels the user's pending actions. |
| Someone floods the start route | 10 starts or connection attempts per user per 10 minutes, then 429. Expired states are deleted as new ones are made. |

Accepted for now: disconnecting forgets our tokens but does not revoke the approval at Atlassian (no revocation call is documented); the user removes it under their Atlassian account's connected apps. The three scopes cover every Jira site the user picks at approval, not one project. The app is shared without Atlassian's review, so users see Atlassian's notice saying so.

## Residual risks, accepted for now

- **A password can be guessed, reused or phished; a link cannot be reused.** Passwords make the account as strong as the password its owner picked. There is no check against lists of leaked passwords, no second factor and no notice by email when a password is set or changed. A distributed guessing attempt is slowed per address only.
- **A copy of the database lets weak passwords be guessed offline.** scrypt makes each guess expensive, not impossible.
- **A session started by a link can set a password without the old one.** So whoever can read the mailbox, or holds such a session, can take the account over. The mailbox could already do that.

- **Email is the weakest link.** Whoever controls an invited mailbox, or can read its mail in transit or at the provider, can sign in as that address. There is no second factor.
- **Mail scanners that run scripts.** A security product that opens the link in a real browser and runs the page would exchange the link before the user does. The user then asks for another. Plain link-fetching scanners do not do this, because the token is in the fragment.
- **A stolen session token works until it ends**, up to 7 days by default. The page holds it in the browser, and script injected into the page could copy it. The page has to prevent that; the API's part is that an admin can end it and that it expires.
- **Locking someone out of asking for links.** Anyone who knows an address can use up its three requests per 15 minutes. That delays a sign-in; it does not grant or reveal anything, and it cannot be told apart from the outside for invited and uninvited addresses.
- **The per-client limit sees the connection's address.** Behind a proxy that is the proxy, unless the server is told to trust the proxy's forwarding header. Misconfigured, the limit is either shared by everyone or set by the caller.
- **Timing is equalised, not proven equal.** The response does not wait for the lookup or the email. Load on the server caused by sending could in principle still be observed from outside.
- **An admin can read the invite list.** That is their job; it is a list of who is on the course.
- **An address that changes hands takes its conversations with it.** The user is the address. Revoking an invite ends access and deletes nothing; before an address is reused for another person the operator has to remove its data.
- **Admins by configuration cannot be revoked through the API.** Removing one is a change of `AIPM_AUTH_ADMIN_EMAILS` and a restart.
- **Feedback text can identify its author.** An admin sees the question and the reason. Students should be told.
- **The operator can read every conversation and every address.** Nothing is encrypted beyond what the database and its disk provide.
- **Deleting a conversation** removes it from the database. It does not remove it from database backups.
- **No protection against a flood from the network** below the application: that needs a reverse proxy, and TLS is also the proxy's job. The API must not be exposed without one, or links and session tokens travel in the clear.
- **Rate limits and the queue are kept in the memory of one process by default.** They then reset on restart and do not work across several processes. With `AIPM_API_SHARED_STATE=database` they are kept in the application database, shared by every worker, and survive a restart; keys are stored as hashes. See [workers.md](workers.md).
- **Prompt injection through a document** in the corpus is not addressed here. The corpus is admitted by review.

## Open decisions

These need the owner's account or judgement. Nothing in the code or the docs assumes an answer, and no value will be committed.

1. **The email provider**, its SMTP host, port and credentials, and **the sender address**. Whether mail from that address reaches students' inboxes (SPF, DKIM) is the provider's and the domain owner's setup.
2. **Where the page is served from**, which fixes `AIPM_AUTH_LINK_BASE_URL` and the CORS origin.
3. **The admin addresses**, and who is invited.
4. **How long a session lasts.** 7 days is a proposal.
5. **Deployment hardware and the proxy in front of it**, which decide concurrency, queue length, where TLS ends and what the per-client limit sees.
6. **Retention**: how long conversations, feedback and revoked invites are kept. Nothing is deleted automatically, except expired links and sessions.
