# Sign-in by emailed link, with an optional password

Every route of the API except `GET /health` and the sign-in routes requires a session. A session is obtained with a link sent by email, or, for someone who has chosen one, with a password ([Passwords](#passwords) below; added on 2026-12-11 by the owner's decision). The link works for every account and is the way back in when a password is forgotten.

**Who may sign in** is one setting, `AIPM_AUTH_MODE`:

- `open`, the default since 2026-12-10 by the owner's decision: anyone who can read an email address can sign in with it. No invite is needed. An admin keeps a particular address out by revoking its invite (`python -m scripts.invite block <address>`, or invite and revoke on the admin page).
- `invite`: only addresses an admin has invited.

In both, the addresses in `AIPM_AUTH_ADMIN_EMAILS` are admins and can always sign in. Below, "invited" means "allowed to sign in" under the mode in force.

The contract (routes, shapes, status codes) is in [api.md](api.md#sign-in). The reasoning, including why the session is a bearer token and not a cookie, is in [auth-threat-model.md](auth-threat-model.md).

Status: built, and tested end to end against the application test database with the email replaced by an outbox. On 2026-12-10 the owner also ran `scripts.sign_in_check` on the real application database with a link sent through Gmail's SMTP server (port 587, STARTTLS, an app password): the email arrived and every check passed. That is one address on one machine; the pages have not been opened in a browser against the backend. Microsoft Entra sign-in, which this replaced on 2026-12-10, is removed: its code, its settings and its dependency.

## How it works

1. With `invite` only: an admin invites the address, by `POST /admin/invites` or `python -m scripts.invite add`. With `open` this step does not exist.
2. The person enters their address on the sign-in page, which calls `POST /auth/links`. The answer is always 202 with an empty body.
3. If the address is invited, an email arrives with a link: `<AIPM_AUTH_LINK_BASE_URL>#token=<link token>`.
4. The page reads the token from the fragment and calls `POST /auth/sessions`, which returns a session token, when it expires, and the user.
5. The page sends `Authorization: Bearer <session token>` on every request, until the session expires, the user signs out (`DELETE /auth/sessions/current`) or the invite is revoked.

## Settings

No value for any of these is committed, and none has a default that lets anyone in.

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_AUTH_MODE` | `open` | `open` (anyone with an email address), `invite` (invited addresses only) or `disabled`. Any other value is refused. There is no other sign-in method. |
| `AIPM_AUTH_ADMIN_EMAILS` | none, required | Comma-separated addresses that are admins. They count as invited, which is how the first admin signs in on a fresh install. |
| `AIPM_AUTH_LINK_BASE_URL` | none, required | The address of the page that handles the link, for example `https://assistant.example.edu/sign-in/verify`. Must be `https`, or `http` for `localhost`; no query, fragment or account in it. |
| `AIPM_AUTH_SESSION_HOURS` | `168` | How long a session lasts, 1 to 720. Fixed from sign-in; not extended by use. |
| `AIPM_AUTH_MAX_LINKS_PER_DAY` | `300` | Sign-in emails the server sends in any 24 hours, to everyone but the admins. `0` is no cap. Keep it below what the mail provider allows in a day. |
| `AIPM_AUTH_MAX_NEW_ADDRESS_LINKS_PER_DAY` | `100` | Of those, how many may go to addresses that have never signed in. Applies with `open` only. `0` is no cap. |
| `AIPM_EMAIL_MODE` | `smtp` | `smtp` sends the link through a mail server. `brevo` sends it through Brevo's API over HTTPS, for a host that does not allow SMTP. `log` writes it to the server log instead: development only, refused when `AIPM_ENV=production`. |
| `AIPM_EMAIL_FROM` | none, required for `smtp` and `brevo` | The sender address. With `brevo` it must be a sender verified in the Brevo account. |
| `AIPM_BREVO_API_KEY` | none, required for `brevo` | The Brevo API key. Environment only; never logged and never in an error. |
| `AIPM_SMTP_HOST` | none, required for `smtp` | The mail server. |
| `AIPM_SMTP_PORT` | `587`, or `465` with `tls` | Its port. |
| `AIPM_SMTP_SECURITY` | `starttls` | `starttls`, or `tls` for TLS from the first byte. `none` is accepted only for a mail server on this machine, and never with an account. |
| `AIPM_SMTP_USER`, `AIPM_SMTP_PASSWORD` | none | The account, if the server needs one. Both or neither. |

With `invite`, the server does not start unless the admin list and the link address are set and the email settings are complete. A wrong SMTP host or password does not stop startup: it shows in the log when the first link is sent, as the type of the failure only.

`AIPM_AUTH_TENANT_ID`, `AIPM_AUTH_AUDIENCE`, `AIPM_AUTH_ALLOWED_EMAILS` and `AIPM_AUTH_ALLOWED_DOMAINS` belonged to Microsoft sign-in. They do nothing now and let nobody in; the server logs a warning naming any that are still set.

Addresses are compared in lower case, exactly. There is no domain rule and no wildcard: with `invite`, to let a class in, invite each address; with `open`, there is no way to admit only one school's addresses.

### Development

Without email, with real sign-in:

```
AIPM_AUTH_ADMIN_EMAILS=you@example.edu \
AIPM_AUTH_LINK_BASE_URL=http://localhost:5173/sign-in/verify \
AIPM_EMAIL_MODE=log uv run python -m scripts.serve
```

Asking for a link then writes one line to the server log, at warning level, from the logger `aipm_rag.sign_in_email`:

```
DEVELOPMENT ONLY sign-in link for you@example.edu: http://localhost:5173/sign-in/verify#token=…
```

Whoever can read that log can sign in, which is why the mode is refused in production.

Without sign-in at all:

```
AIPM_AUTH_MODE=disabled uv run python -m scripts.serve
```

Every request then acts as one fixed local user, `developer@localhost`, with the role `admin`; `/docs` and `/openapi.json` are served; the three `/auth` routes answer 404; and no email setting is needed. `scripts.serve` logs a warning at every start, refuses any `--host` other than this machine, and refuses to start at all when `AIPM_ENV=production`.

### If no email arrives

Asking for a link always answers 202, so the place to look is the server log.

- **A line with `not delivered`**: the email could not be sent. The line before it names the type of the failure. `SMTPAuthenticationError` is a wrong account or password. `SMTPServerDisconnected` or a timeout, some 15 seconds after the request, usually means the network blocks outgoing mail: many campus, hotel and mobile networks filter ports 25, 465 and 587. This was seen on 2026-12-10: the same settings failed on one network and worked on another. Use a network that allows the port, or a provider that offers another one (some accept mail on 2525, set with `AIPM_SMTP_PORT`).
- **A line with `not sent: the daily limit`**: a daily cap on emails was reached; see [How many emails go out in a day](#how-many-emails-go-out-in-a-day).
- **No such line**: the address may not sign in (not invited, or blocked), so nothing was sent, by design.
- **Neither, and still no email**: it was accepted by the mail server. Look in the spam folder.

For Brevo: `AIPM_EMAIL_MODE=brevo`, an API key from the Brevo account as `AIPM_BREVO_API_KEY`, and a sender that is verified there as `AIPM_EMAIL_FROM`. A refusal is logged as `could not be sent (status 401, unauthorized)`: the status and Brevo's short code, never its message. `unauthorized` is a wrong key; a code about the sender means the address is not verified in the account.

For Gmail: `AIPM_SMTP_HOST=smtp.gmail.com`, the account as `AIPM_SMTP_USER` and `AIPM_EMAIL_FROM`, and an app password (which needs 2-Step Verification) as `AIPM_SMTP_PASSWORD`. An app password gives access to that account's mail, so use an account made for the assistant.

## Passwords

A person may have a password as well as their address. Nothing about who may sign in changes: the same rule is asked whichever way they come in.

1. **Creating an account.** The page calls `POST /auth/register` with the address and a password of 10 to 128 characters. The answer is always 202 with an empty body, and the work happens afterwards, as for a link. The password is stored as pending and one email goes out. Opening its link confirms the address, makes the password count, and signs the person in.
2. **Signing in.** `POST /auth/password-sessions` with the address and password returns the same session as a link does. Every failure is 401 `invalid_credentials` with one message.
3. **Setting or changing one.** `PUT /me/password`, signed in. The current password is required when there is one, unless the session was started by an emailed link. Changing it ends the account's other sessions.
4. **Forgetting one.** The person asks for a sign-in link as always, and sets a new password from that session.

What makes this safe to offer beside the link:

- **Only the link emailed for a registration confirms its password.** If someone registers another person's address, the owner's own sign-in links do not turn that pending password into a real one.
- **Registering an address that already has an account changes nothing.** The owner is sent an ordinary sign-in link, and the caller is told the same 202.
- **A pending password that is not confirmed in 15 minutes is deleted** the next time anyone registers.
- **Stored as a salted scrypt hash** (`aipm_rag.passwords`: N=2^15, r=8, p=3, from Python's standard library), never the password. The parameters are stored with each hash, so they can be raised later without breaking old ones. Passwords are not logged.
- **Guessing is limited**: 10 attempts per address and 20 per client in 15 minutes for signing in, 10 per user for the current password, counted whether or not they succeed. There is no lockout beyond that.
- **Every attempt costs one hash, whether or not the address has an account**, so the time to answer does not say which. A hash needs about 32 MB, and a process computes two at a time; others wait.
- **Registering counts as asking for a link**: the same per-address and per-client limits and the same daily caps on emails.

The email a registration sends is the ordinary sign-in email, with the same text: the link signs the person in either way.

## Scripts

```
python -m scripts.invite add student1@example.edu student2@example.edu
python -m scripts.invite list
python -m scripts.invite revoke student1@example.edu
python -m scripts.invite block someone@example.com
python -m scripts.invite purge
python -m scripts.sign_in_check --url http://127.0.0.1:8000 --email you@example.edu
python -m scripts.password_check --url http://127.0.0.1:8000 --email you@example.edu
```

`scripts.invite` does what the admin routes do, directly in the application database. `scripts.sign_in_check` runs the whole exchange against a running server: it asks for a link, waits for you to paste it (from the email or the log), and checks that the link gives a session, works once only, and that signing out ends the session. It prints neither the link nor the session token. `scripts.password_check` does the same for an account that already has a password: it asks for the password without showing it, checks that a made-up one is refused and the real one gives a session, and signs out again. It changes nothing about the account, and its made-up guess counts as one of the ten allowed in 15 minutes.

## What is checked

On every request, before the route is looked up, except for `GET /health` and the exact paths `/auth/links`, `/auth/sessions`, `/auth/sessions/current`, `/auth/register` and `/auth/password-sessions`:

1. The `Authorization` header is `Bearer <token>`. A token anywhere else (query string, cookie) is not read, and the API sets no cookie.
2. The SHA-256 hash of the token is the hash of a stored session that has not expired.
3. The session's address may still sign in: it is on the admin list; or, with `invite`, it has an invite in force; or, with `open`, it has not been shut out by a revoked invite.

Any failure of 1 to 3 gives the same 401 with the same message. Then, from configuration:

4. The role is `admin` if the address is on the admin list, otherwise `student`. Nothing in a request can ask for a role, and it is not stored.

Steps 3 and 4 are evaluated on every request, so revoking an invite or taking an address off the admin list takes effect at once, also for a session whose row still exists. Checking a session reads the application database; if that cannot be used, the answer is 503 `storage_unavailable`.

### Asking for a link

`POST /auth/links` must not reveal who is invited. Before it answers it does only what depends on the text of the address: the shape check (422) and the two rate limits (429), 3 requests per address and 10 per client in 15 minutes, counted the same for every address. Then it answers 202. Looking the address up, storing the link and sending the email run after the response has been sent. If the address is not invited nothing is stored and nothing is sent; if storing or sending fails, the type of the failure is logged under the request ID and the caller is not told.

### How many emails go out in a day

With open sign-in anyone can type any address, so the number of emails is capped, after the response and without changing it:

- **In total**, `AIPM_AUTH_MAX_LINKS_PER_DAY` in any 24 hours. This keeps the server inside the mail provider's daily allowance whatever happens.
- **To addresses that have never signed in**, `AIPM_AUTH_MAX_NEW_ADDRESS_LINKS_PER_DAY`. A flood of made-up addresses uses up this smaller budget only, so people who have signed in before still get their links. It is also the most new accounts that can be made in a day.
- **Admins are never capped**, so an admin can always get in to see what is happening.

When a cap is reached the request still answers 202 and no email is sent; the server log has a line `not sent: the daily limit for new addresses is reached` (or `for all addresses`), with the request ID and no address. An address that is blocked uses none of the budget. The counts are in one process's memory and start again when the server restarts.

What one signed-in user can cost is bounded separately: `AIPM_API_RATE_LIMIT` questions an hour and `AIPM_API_DAILY_LIMIT` a day ([api.md](api.md)).

### The link and the session

Both are 256 random bits. The database holds their SHA-256 hashes, never the tokens ([app-database.md](app-database.md#tables)). A link expires 15 minutes after it was made and is consumed by the one statement that checks it, so it works once even if exchanged twice at the same moment; a successful sign-in also cancels the address's other unused links. Exchanging is limited to 20 attempts per client in 15 minutes.

### Users

One address is one user. The user is stored at the first sign-in, and the same row and identifier are used at every later one, including after an invite was revoked and given again. No name is known, so `GET /me` returns `name` as null.

### Behind a proxy

The per-client limits use the address the request came from. Behind a reverse proxy that is the proxy's address, unless the server trusts the proxy's `X-Forwarded-For` header. `scripts.serve` runs uvicorn, which trusts that header only from `127.0.0.1` by default; set `FORWARDED_ALLOW_IPS` to the proxy's address if it runs elsewhere. Do not set it to `*`: callers could then choose their own address and escape the limit.

## Tests

- `tests/test_sign_in_api.py`: the routes, with real invites, links and sessions. A link works once only; an expired link fails; every way a link can be wrong gets the same answer; an uninvited address gets no link, no email and a response equal to an invited one's in status, body and headers; over a real connection, the response arrives while the email is still being sent; a revoked invite ends its sessions at once and nobody else's; one user's session cannot read another's conversations or rate their answers; an admin route refuses a student before anything is read; the limits; sign-out; and that no token or address is logged.
- `tests/test_passwords.py`: hashing (a hash checks only its own password, differs each time, never contains it, and a malformed or absurd stored hash matches nothing); registering, confirming and signing in; that the answer to registering is the same for a new, an existing and a shut-out address; that someone else's registration is not confirmed by the owner's own link and that registering an existing account does not touch its password; that every failed sign-in looks the same and hashes once; the limits; that a shut-out address is refused with the right password; setting, changing and replacing a forgotten password, and that a change ends the other sessions; that no password reaches the log or the database. `tests/test_password_check.py`: the script.
- `tests/test_auth.py`: the settings and what they refuse; that every route except `/health` and the sign-in paths refuses a request without a session, before the route is looked up; `GET /me`; CORS; and the `scripts.serve` rules.
- `tests/test_sign_in_store.py`, `tests/test_sign_in_email.py`, `tests/test_invite_script.py`, `tests/test_sign_in_check.py`: the store, the email sender and the two scripts.

The tests of conversations, feedback and the other features sign their users in with a stand-in (`stand_in_sessions` in `tests/test_auth.py`) instead of the whole exchange.

## Known limits

- **Passwords have only been tested automatically.** No account with a password has been made on a real server, and the page for it has not been used against this backend.
- **A password is as strong as the one its owner picked.** Only its length is checked: there is no check against leaked-password lists, no second factor, and no email when a password is set or changed. Guessing from many addresses at once is slowed per address only.
- **A registration email says the same as a sign-in email.** It does not say that a password was registered.
- **One real email has been sent, to one inbox.** The automated tests use a stand-in for `smtplib`. Whether mail reaches every student's inbox, and not the spam folder, depends on the provider and, for a sender on one's own domain, its SPF and DKIM setup. The server must run on a network that allows outgoing mail; see [If no email arrives](#if-no-email-arrives).
- **Email is the proof of identity.** Whoever can read a mailbox can sign in as it. There is no second factor.
- **With open sign-in, anyone on the internet who reaches the server can use the model**, with as many addresses as they can read. What bounds them is the per-user limits and the queue, not who they are. Shutting an address out does not stop the same person using another address.
- **With open sign-in, the server will email any address it is given**, up to 3 links per address and 10 per client in 15 minutes, and up to the daily caps above. Someone can still use that to send a bounded number of unwanted sign-in emails to other people, and to use up the day's budget for new addresses, after which nobody new can sign up until it frees; people who have signed in before, and admins, are not affected. There is no CAPTCHA.
- **An address that changes hands takes its conversations with it.** The user is the address. Before an address is given to another person, its data has to be removed by the operator; revoking the invite ends access but deletes nothing.
- **A stolen session token works until it ends**, up to the session length. An admin can end it by revoking the invite; a user by signing out.
- **Limits are in one process's memory** and reset on restart, unless `AIPM_API_SHARED_STATE=database` ([workers.md](workers.md)).
- **TLS is not the API's job.** Links and session tokens sent over plain HTTP can be read on the way. The API must sit behind a proxy that terminates TLS before it is reachable from another machine.
- **Admins by configuration cannot be removed through the API.** That is a change of `AIPM_AUTH_ADMIN_EMAILS` and a restart.
