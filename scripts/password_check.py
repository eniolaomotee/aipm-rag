"""Check password sign-in against a running API, for an account that
already has a password. It changes nothing about the account.

    python -m scripts.password_check --url http://127.0.0.1:8000 --email you@example.edu

It asks for the account's password without showing it, and then checks, in
order:

1. `GET /health` answers, and `GET /me` without a session is 401;
2. a made-up password is refused with `invalid_credentials`;
3. the real password gives a session, and its user has a password;
4. `GET /me` with the session is that user;
5. signing out ends the session.

To make an account with a password first, use the page ("Create an
account"), or sign in by link and set one on the Account page.

Step 2 counts as one wrong guess for the address (ten are allowed in 15
minutes). Nothing is printed that would let someone else sign in: neither
the password nor the session token. The session made here is ended at
step 5.

Exit status: 0 every check passed, 1 a check failed, 2 the API could not be
reached.
"""

import argparse
import getpass
import secrets
import sys

from scripts.sign_in_check import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_UNREACHABLE,
    Checks,
    Unreachable,
    call,
    code_of,
)

PATH = "/auth/password-sessions"


def run(url: str, email: str, read_password, out=sys.stdout) -> int:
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

    status, body = call(url, "POST", PATH, {"email": email, "password": secrets.token_urlsafe(16)})
    if status == 404:
        print("This server has no password sign-in (the route answered 404).", file=out)
        return EXIT_FAILED
    checks.check(status == 401 and code_of(body) == "invalid_credentials",
                 "a made-up password is refused", f"got {status} {code_of(body)}")

    password = read_password()
    if not password:
        print("No password given.", file=out)
        return EXIT_FAILED

    status, body = call(url, "POST", PATH, {"email": email, "password": password})
    signed_in = status == 200 and isinstance(body, dict) and {"token", "expires_at", "user"} <= set(body)
    if not checks.check(signed_in, "the password gives a session", f"got {status} {code_of(body)}"):
        return EXIT_FAILED

    session, user = body["token"], body["user"]
    checks.check(user.get("email") == email.strip().lower(), "the session is for this address")
    checks.check(user.get("has_password") is True, "the user is reported as having a password")
    print(f"      signed in as {user.get('role')}, until {body['expires_at']}", file=out)

    status, me = call(url, "GET", "/me", session=session)
    checks.check(status == 200 and me == user, "GET /me returns the same user", f"got {status}")

    status, _ = call(url, "DELETE", "/auth/sessions/current", session=session)
    checks.check(status == 204, "signing out answers 204", f"got {status}")

    status, body = call(url, "GET", "/me", session=session)
    checks.check(status == 401, "the session is ended after signing out", f"GET /me gave {status}")

    print("all checks passed" if not checks.failed else f"{checks.failed} check(s) failed", file=out)

    return EXIT_OK if not checks.failed else EXIT_FAILED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check password sign-in against a running API.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="where the API is listening")
    parser.add_argument("--email", required=True, help="the address of an account with a password")
    arguments = parser.parse_args(argv)

    def read_password() -> str:
        try:
            return getpass.getpass("Password (not shown): ")
        except EOFError:
            return ""

    try:
        return run(arguments.url, arguments.email, read_password)
    except Unreachable as error:
        print(f"The API could not be reached at {arguments.url} ({error}).", file=sys.stderr)
        return EXIT_UNREACHABLE


if __name__ == "__main__":
    sys.exit(main())
