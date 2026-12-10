"""Check sign-in by invitation against a running API, end to end.

    python -m scripts.sign_in_check --url http://127.0.0.1:8000 --email you@example.edu

It asks for a link for the address, waits for you to paste the link (from
the email, or from the server log when the server runs with
`AIPM_EMAIL_MODE=log`), and then checks, in order:

1. `GET /health` answers, and `GET /me` without a session is 401;
2. asking for a link answers 202 with an empty body;
3. the link gives a session and the user;
4. `GET /me` with the session is that user;
5. the same link does not work a second time;
6. signing out ends the session.

With `--token` the link or its token is taken from the command line instead
of being asked for. The address must be invited (`python -m scripts.invite
add ...`) or be one of `AIPM_AUTH_ADMIN_EMAILS`; for any other address step
2 still passes, which is the point of it, and no link ever arrives. The
same is true when the email cannot be sent: the server log says which.

Nothing is printed that would let someone else sign in: neither the link
nor the session token. The session made here is ended at step 6.

Exit status: 0 every check passed, 1 a check failed, 2 the API could not be
reached.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNREACHABLE = 2


NO_LINK = """No link given. If no email arrived, look at the server log:
  - a line with "not delivered": the email could not be sent. The cause is
    named in the line before it; a timeout or a dropped connection usually
    means this network blocks outgoing mail (see docs/sign-in.md).
  - no such line: the address is not allowed in, so nothing was sent. With
    sign-in by invitation it is not invited; with open sign-in it was
    blocked. Either way: python -m scripts.invite add <address>"""


class Unreachable(Exception):
    pass


def call(url: str, method: str, path: str, body: dict | None = None, session: str | None = None,
         timeout_s: float = 30.0) -> tuple[int, dict | None]:
    """One request. Returns the status and the JSON body, if there is one."""

    headers = {}
    data = None

    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()

    if session:
        headers["Authorization"] = f"Bearer {session}"

    request = urllib.request.Request(url.rstrip("/") + path, data=data, headers=headers, method=method)

    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise Unreachable(type(error).__name__) from None

    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


def code_of(body: dict | None) -> str | None:
    try:
        return body["error"]["code"]
    except (TypeError, KeyError):
        return None


def token_of(pasted: str) -> str:
    """The link token, from a whole link or from the token itself."""

    pasted = pasted.strip()

    return pasted.split("#token=", 1)[1] if "#token=" in pasted else pasted


class Checks:
    def __init__(self, out=sys.stdout):
        self.failed = 0
        self._out = out

    def check(self, passed: bool, what: str, detail: str = "") -> bool:
        if not passed:
            self.failed += 1

        print(f"{'ok  ' if passed else 'FAIL'}  {what}{'' if passed or not detail else ': ' + detail}",
              file=self._out)

        return passed


def run(url: str, email: str, read_link, out=sys.stdout) -> int:
    checks = Checks(out)

    status, body = call(url, "GET", "/health")
    checks.check(status == 200, "the API is up", f"GET /health gave {status}")

    status, body = call(url, "GET", "/me")
    if status == 200:
        print("Sign-in is disabled on this server (GET /me answered without a session). "
              "Nothing to check.", file=out)
        return EXIT_FAILED
    checks.check(status == 401 and code_of(body) == "unauthenticated",
                 "a request without a session is refused", f"GET /me gave {status} {code_of(body)}")

    status, body = call(url, "POST", "/auth/links", {"email": email})
    if not checks.check(status == 202 and body == {}, "asking for a link answers 202 with an empty body",
                        f"got {status} {code_of(body) or body}"):
        return EXIT_FAILED

    pasted = read_link()
    if not pasted:
        print(NO_LINK, file=out)
        return EXIT_FAILED
    link_token = token_of(pasted)

    status, body = call(url, "POST", "/auth/sessions", {"token": link_token})
    signed_in = status == 200 and isinstance(body, dict) and {"token", "expires_at", "user"} <= set(body)
    if not checks.check(signed_in, "the link gives a session", f"got {status} {code_of(body)}"):
        return EXIT_FAILED

    session, user = body["token"], body["user"]
    checks.check(user.get("email") == email.strip().lower(), "the session is for this address")
    print(f"      signed in as {user.get('role')}, until {body['expires_at']}", file=out)

    status, me = call(url, "GET", "/me", session=session)
    checks.check(status == 200 and me == user, "GET /me returns the same user", f"got {status}")

    status, body = call(url, "POST", "/auth/sessions", {"token": link_token})
    checks.check(status == 401 and code_of(body) == "invalid_link", "the link does not work a second time",
                 f"got {status} {code_of(body)}")

    status, _ = call(url, "DELETE", "/auth/sessions/current", session=session)
    checks.check(status == 204, "signing out answers 204", f"got {status}")

    status, body = call(url, "GET", "/me", session=session)
    checks.check(status == 401, "the session is ended after signing out", f"GET /me gave {status}")

    print("all checks passed" if not checks.failed else f"{checks.failed} check(s) failed", file=out)

    return EXIT_OK if not checks.failed else EXIT_FAILED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check sign-in by invitation against a running API.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="where the API is listening")
    parser.add_argument("--email", required=True, help="an invited address, or a configured admin")
    parser.add_argument("--token", help="the emailed link or its token, instead of being asked for it")
    arguments = parser.parse_args(argv)

    def read_link() -> str:
        if arguments.token:
            return arguments.token

        try:
            return input("Paste the sign-in link (from the email or the server log): ")
        except EOFError:
            return ""

    try:
        return run(arguments.url, arguments.email, read_link)
    except Unreachable as error:
        print(f"The API could not be reached at {arguments.url} ({error}).", file=sys.stderr)
        return EXIT_UNREACHABLE


if __name__ == "__main__":
    raise SystemExit(main())
