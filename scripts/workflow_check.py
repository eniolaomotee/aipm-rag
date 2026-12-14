"""Walk a guided workflow against a running API, end to end.

    python -m scripts.workflow_check --url http://127.0.0.1:8000 --workflow user_story

It checks, in order:

1. `GET /workflows` lists the workflow (the server needs `AIPM_WORKFLOWS=on`);
2. starting it in a new conversation returns its first question;
3. each example reply moves it one step, and the last one returns a result;
4. the conversation is then no longer in a workflow.

The conversation it makes is deleted at the end. Every reply is a real
question to the model, so one run costs a few small model calls and counts
towards the asker's limit.

When sign-in is enforced, pass a session token with `--session` or in
`AIPM_SESSION_TOKEN`. It is never printed.

Exit status: 0 every check passed, 1 a check failed, 2 the API could not be
reached.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNREACHABLE = 2

# One example reply per question, for each workflow.
REPLIES = {
    "sprint_planning": [
        "Let students sign in with an emailed link",
        "Four people, two weeks, about eight hours each per week",
        "Sign-in page\nEmail the link\nSign-out button",
        "none",
    ],
    "daily_standup": ["Finished the sign-in form", "Start the sign-out button", "none"],
    "sprint_review": [
        "Sign-in page and the emailed link",
        "Partly: the sign-out button is not finished, we ran out of time",
        "Our instructor asked for a clearer error message",
    ],
    "sprint_retrospective": [
        "Short daily check-ins kept us in step",
        "Two tasks were bigger than we estimated",
        "Split large tasks before the sprint starts",
    ],
    "user_story": ["a student", "export my notes as a PDF", "I can revise offline"],
    "project_schedule": [
        "5 January 2026",
        "Design, 5 days\nBuild, 10 days\nDocs, 3 days\nTest, 4 days",
        "Build and Docs wait for Design. Test waits for Build and Docs.",
    ],
}


class Unreachable(Exception):
    pass


def http_call(url: str, session: str | None, timeout_s: float = 120.0):
    """-> call(method, path, body) -> (status, JSON body or None), over HTTP."""

    def call(method: str, path: str, body: dict | None = None):
        headers = {"Authorization": f"Bearer {session}"} if session else {}
        data = None

        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(url.rstrip("/") + path, data=data, headers=headers, method=method)

        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        except (urllib.error.URLError, OSError) as error:
            raise Unreachable(type(error).__name__) from error

        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    return call


def walk(call, name: str, say=print) -> bool:
    """Run the checks with `call`. True when every one passed."""

    passed = True

    def check(ok: bool, what: str, detail: str = "") -> bool:
        nonlocal passed
        passed = passed and ok
        say(f"{'ok  ' if ok else 'FAIL'}  {what}{'' if ok or not detail else ' (' + detail + ')'}")

        return ok

    def code(body) -> str:
        return str(((body or {}).get("error") or {}).get("code", ""))

    status, body = call("GET", "/workflows")
    listed = {item["name"]: item for item in (body or {}).get("workflows", [])} if status == 200 else {}

    if not check(name in listed, f"the server offers {name}",
                 f"status {status} {code(body)}" if status != 200 else "is AIPM_WORKFLOWS=on, and is the name right?"):
        return False

    workflow, replies = listed[name], REPLIES.get(name)

    if not check(replies is not None and len(replies) == workflow["steps"], "this script has a reply for each question"):
        return False

    status, body = call("POST", "/conversations", {})

    if not check(status == 201, "a conversation is created", f"status {status} {code(body)}"):
        return False

    conversation = body["id"]

    try:
        status, body = call("POST", "/ask", {
            "question": workflow["starter"], "conversation_id": conversation, "workflow": name,
        })
        state = (body or {}).get("workflow") or {}

        if not check(status == 200 and state.get("step") == 1 and body.get("basis") == "workflow",
                     "starting it returns the first question", f"status {status} {code(body)}"):
            return False

        say(f"      {body['answer']}")

        for number, reply in enumerate(replies, start=1):
            status, body = call("POST", "/ask", {"question": reply, "conversation_id": conversation})
            state = (body or {}).get("workflow") or {}
            last = number == len(replies)
            moved = status == 200 and body.get("basis") == "workflow" and (
                state.get("done") is True if last else state.get("step") == number + 1
            )

            if not check(moved, "the last reply returns the result" if last else f"reply {number} moves to question {number + 1}",
                         f"status {status} {code(body)} basis {(body or {}).get('basis')}"):
                return False

            say("      " + body["answer"].replace("\n", "\n      "))

        status, body = call("GET", f"/conversations/{conversation}")
        check(status == 200 and body.get("workflow") is None, "the conversation is no longer in a workflow")
    finally:
        status, _ = call("DELETE", f"/conversations/{conversation}")
        check(status == 204, "the conversation made here is deleted")

    return passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Walk a guided workflow against a running API.")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--workflow", default="user_story", choices=sorted(REPLIES))
    parser.add_argument("--session", default=os.environ.get("AIPM_SESSION_TOKEN"),
                        help="a session token, when sign-in is enforced; never printed")
    arguments = parser.parse_args(argv)

    try:
        passed = walk(http_call(arguments.url, arguments.session), arguments.workflow)
    except Unreachable as error:
        print(f"The API at {arguments.url} could not be reached ({error}).")
        return EXIT_UNREACHABLE

    print("all checks passed" if passed else "a check failed")

    return EXIT_OK if passed else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
