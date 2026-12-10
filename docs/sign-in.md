# Sign-in with Microsoft

> **Being replaced.** The owner decided on 2026-12-10 to drop Microsoft sign-in for invite-only email links. The new contract is in [api.md](api.md#sign-in) and the new threat model in [auth-threat-model.md](auth-threat-model.md). This page describes the code on `main` until the implementing pull request rewrites it.

Every route of the API except `GET /health` requires a token from Microsoft Entra ID. The page signs the user in with Microsoft and sends the token on each request; the API verifies it and decides access from its claims. The API stores no password and never sees one.

The contract (header, status codes, `GET /me`) is in [api.md](api.md#sign-in). The reasoning is in [auth-threat-model.md](auth-threat-model.md).

Status: built, and tested with tokens the tests sign themselves and keys they supply in place of Microsoft's. **It has not been run against a real Entra tenant**: there is no app registration yet. That, the tenant and the lists are the owner's to decide; see [Open decisions](auth-threat-model.md#open-decisions).

## Settings

No value for any of these is committed, and none has a default that lets anyone in.

| Variable | Meaning |
|---|---|
| `AIPM_AUTH_MODE` | `entra` (the default, also when unset) or `disabled`. Any other value is refused. |
| `AIPM_AUTH_TENANT_ID` | The Entra tenant whose tokens are accepted: its ID, a GUID. `common`, `organizations`, `consumers` and domain names are refused, because they would accept other tenants. |
| `AIPM_AUTH_AUDIENCE` | The audience a token must carry. Comma-separated if the registration can issue more than one form, for example the application ID and `api://<application ID>`. Compared exactly. |
| `AIPM_AUTH_ALLOWED_EMAILS` | Comma-separated addresses that may sign in. |
| `AIPM_AUTH_ALLOWED_DOMAINS` | Comma-separated domains, for example `example.edu`. An account whose address is in one of them may sign in. Exact match: `sub.example.edu` is another domain. No wildcards. |
| `AIPM_AUTH_ADMIN_EMAILS` | Comma-separated addresses that are admins. An admin must also be allowed in by one of the two settings above. |

Addresses and domains are compared in lower case.

With `entra`, the server does not start unless the tenant, the audience and at least one of the two allow settings are set. Only tokens of the configured tenant are accepted at all, so an address on the allow-list must be an account of that tenant, which includes its guests.

### Development without Microsoft

```
AIPM_AUTH_MODE=disabled uv run python -m scripts.serve
```

Every request then acts as one fixed local user, `developer@localhost`, with the role `admin`, and `/docs` and `/openapi.json` are served. `scripts.serve` logs a warning at every start, refuses any `--host` other than this machine, and refuses to start at all when `AIPM_ENV=production`.

## What is checked

On every request, before the route is looked up:

1. The `Authorization` header is `Bearer <token>`. A token anywhere else (query string, cookie) is not read.
2. The token's algorithm is RS256. This is fixed in the code and never taken from the token, so an unsigned token or one signed with a shared secret is refused.
3. The signature verifies against the key Microsoft publishes under the token's key ID, for the configured tenant. The keys are fetched from `https://login.microsoftonline.com/<tenant>/discovery/v2.0/keys`, an address built from `AIPM_AUTH_TENANT_ID`. A key or key address inside the token is ignored.
4. The issuer is the configured tenant, in either form Entra uses (`https://login.microsoftonline.com/<tenant>/v2.0` or `https://sts.windows.net/<tenant>/`), and the `tid` claim names the same tenant.
5. The audience is one of `AIPM_AUTH_AUDIENCE`.
6. The token has an expiry and an issue time, has not expired and is already valid, with 60 seconds allowed for clock difference.
7. It names an account (`oid`) and an address: `preferred_username`, else `upn`, else `email`.

Then, from configuration:

8. The address is on the allow-list, or its domain is allowed. Otherwise 403.
9. The role is `admin` if the address is on the admin list, otherwise `student`. Nothing in the token can ask for a role.

Steps 8 and 9 are evaluated on every request and never stored, so removing an address takes effect immediately, including for a token that is still valid.

Any failure of steps 1 to 7 gives the same 401 with the same message. Which step failed is written to the server log, without the token and without the address.

### Microsoft's keys

Fetched on the first token, kept in memory, and fetched again when a token names a key that is not known, but at most once a minute. A flood of tokens with invented key IDs therefore causes one fetch a minute, not one each. If the keys cannot be fetched and none are held, the answer is `503 auth_unavailable`; keys already held keep working.

### Users

A user is the Microsoft account: tenant ID and object ID. The first `GET /me` stores it in the [application database](app-database.md) with its address and name, and later calls keep those current. An address that changes keeps its user. A refused account is never stored.

## Setting up the app registration

This is for the owner; nothing in the repository does it, and the values go in the environment only.

1. In the Entra admin centre, register an application for the API in the school's tenant, single tenant.
2. Under "Expose an API", set the application ID URI (for example `api://<application ID>`) and add a scope, for example `access`.
3. Register the page as a single-page application (the same registration or a second one) with its redirect address, and grant it the scope.
4. The page signs in with MSAL and requests a token for that scope. `AIPM_AUTH_AUDIENCE` is the `aud` such a token carries: with version 2 tokens the application ID, with version 1 the application ID URI. Listing both is safe.
5. Set `AIPM_AUTH_TENANT_ID` to the tenant's ID, and the allow settings.

Proposed, not decided: sending an access token for the API's own scope, as above. Sending the page's ID token also works with this code, with the page's application ID as the audience; it is the less conventional choice, because an ID token is meant for the page itself.

## Tests

`tests/test_auth.py`. No call is made to Microsoft. It covers: the settings and what they refuse; 25 kinds of token that must be refused (expired, other audience, other tenant, other key, unsigned, the public key used as a shared secret, a key supplied in the token's own header, an altered payload, and so on), each getting the same answer; key caching, rotation and outage; the allow rules, including near-miss domains; that every route except `/health` refuses a request without a token, before the route is looked up; that a refusal does not name the address, the list or the tenant; that neither token nor address is logged; `GET /me`; CORS with a token; and the `scripts.serve` rules.

## Known limits

- **Not run against a real tenant.** See the status above.
- **A stolen token works until it expires.** The API keeps no session it could end. Taking the address off the allow-list does end it.
- **No rate limit on failed attempts.** Questions are limited per signed-in user (see [api.md](api.md#the-queue-and-the-limits)); requests with bad tokens are not counted.
- **TLS is not the API's job.** A token sent over plain HTTP can be read on the way. The API must sit behind a proxy that terminates TLS before it is reachable from another machine.
- **The address is what Microsoft says it is.** Within one tenant the sign-in name is set by the tenant's administrators. The `email` claim is used only when a token has no sign-in name.
