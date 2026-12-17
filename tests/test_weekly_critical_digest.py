"""The weekly critical-task draft. No API and no token: the calls are stood in."""

import secrets
from datetime import date

import pytest

from scripts.weekly_critical_digest import (
    CUT_NOTE,
    HAND_IN_MAX,
    critical_this_week,
    draft,
    fitted,
    hand_in,
    main,
    schedule_body,
    week_containing,
)

@pytest.fixture(autouse=True)
def no_settings_of_this_machine(monkeypatch, tmp_path):
    """A home with no ~/.hermes/.env, so a developer's own settings are not read."""

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AIPM_DIGEST_HAND_IN", raising=False)
    for name in ("AIPM_API_URL", "AIPM_API_TOKEN", "AIPM_API_EMAIL", "AIPM_API_PASSWORD", "AIPM_SAVED_SCHEDULE_ID",
                 "AIPM_DIGEST_OUT", "AIPM_DIGEST_WEEK", "AIPM_DIGEST_TIMEZONE"):
        monkeypatch.delenv(name, raising=False)


MONDAY = date(2026, 12, 14)
SUNDAY = date(2026, 12, 20)

SAVED = {
    "id": "saved-1",
    "name": "Capstone plan",
    "start_date": "2026-12-01",
    "tasks": [
        {"id": "A", "name": "Finish the sign-in form", "duration_days": 3, "depends_on": []},
        {"id": "B", "name": "Write the test plan", "duration_days": 2, "depends_on": ["A"]},
    ],
    "holidays": ["2026-12-25"],
}

TASKS = [
    {"id": "A", "name": "Finish the sign-in form", "critical": True,
     "start_date": "2026-12-15", "finish_date": "2026-12-17"},
    {"id": "B", "name": "Write the test plan", "critical": False,
     "start_date": "2026-12-18", "finish_date": "2026-12-19"},
    {"id": "C", "name": "Sketch the columns", "critical": True,
     "start_date": "2026-12-21", "finish_date": "2026-12-22"},
    {"id": "D", "name": "Draft the sprint goal", "critical": True,
     "start_date": "2026-12-08", "finish_date": "2026-12-11"},
]


def test_the_week_runs_monday_to_sunday():
    assert week_containing(date(2026, 12, 15)) == (MONDAY, SUNDAY)
    assert week_containing(MONDAY) == (MONDAY, SUNDAY)
    assert week_containing(SUNDAY) == (MONDAY, SUNDAY)


def test_only_critical_tasks_open_this_week_are_kept():
    chosen = critical_this_week(TASKS, MONDAY, SUNDAY)

    assert [task["id"] for task in chosen] == ["A"]


def test_the_draft_names_the_schedule_and_the_task_and_is_not_sent():
    text = draft("Capstone plan", critical_this_week(TASKS, MONDAY, SUNDAY), MONDAY, SUNDAY)

    assert text.startswith("DRAFT — a person reviews this before it is sent.")
    assert "This week's critical tasks" in text
    assert "Capstone plan" in text
    assert "Finish the sign-in form (A), 2026-12-15 to 2026-12-17" in text
    assert "Write the test plan" not in text
    assert "Sketch the columns" not in text


def test_an_empty_week_still_writes_the_draft():
    text = draft("Capstone plan", [], MONDAY, SUNDAY)

    assert "No critical task is open this week." in text


def test_the_request_is_the_saved_input():
    assert schedule_body(SAVED) == {
        "start_date": "2026-12-01",
        "tasks": SAVED["tasks"],
        "holidays": ["2026-12-25"],
    }


def test_the_script_loads_the_saved_schedule_and_posts_it(monkeypatch, capsys, tmp_path):
    seen = []

    def fetch(url, token, method, body=None):
        seen.append((url, token, method, body))
        if method == "GET":
            return SAVED
        return {"schedule": {"tasks": TASKS}}

    monkeypatch.setenv("AIPM_API_URL", "https://api.example")
    monkeypatch.setenv("AIPM_API_TOKEN", "secret-token")
    monkeypatch.setenv("AIPM_SAVED_SCHEDULE_ID", "saved-1")
    monkeypatch.setenv("AIPM_DIGEST_OUT", str(tmp_path / "weekly-critical.md"))

    assert main(fetch=fetch, today=date(2026, 12, 15)) == 0

    assert seen[0][0] == "https://api.example/saved-schedules/saved-1"
    assert seen[0][2] == "GET"
    assert seen[1][0] == "https://api.example/schedules"
    assert seen[1][1] == "secret-token"
    assert seen[1][3]["start_date"] == "2026-12-01"
    text = (tmp_path / "weekly-critical.md").read_text()
    assert text == capsys.readouterr().out
    assert "secret-token" not in text


def test_a_missing_setting_is_refused_before_any_call(monkeypatch, capsys):
    monkeypatch.delenv("AIPM_API_URL", raising=False)
    monkeypatch.delenv("AIPM_API_TOKEN", raising=False)
    monkeypatch.delenv("AIPM_SAVED_SCHEDULE_ID", raising=False)

    def fetch(*_args, **_kwargs):
        raise AssertionError("no call")

    assert main(fetch=fetch, today=date(2026, 12, 15)) == 2
    assert "AIPM_API_TOKEN" in capsys.readouterr().err


# --- Signing in on each run ---------------------------------------------------------------

def signed_in_run(monkeypatch, fail_on=None, **env):
    """Run with an address and a password. Returns the exit code, the calls and the password."""

    password = secrets.token_urlsafe(12)
    session = secrets.token_urlsafe(24)
    seen = []

    def fetch(url, token, method, body=None):
        seen.append((url.removeprefix("https://api.example"), token, method, body))
        if fail_on and fail_on in url:
            raise RuntimeError(f"{method} {url} answered 500.")
        if url.endswith("/auth/password-sessions"):
            return {"token": session, "expires_at": "2026-12-22T00:00:00Z"}
        if method == "GET":
            return SAVED
        return {} if method == "DELETE" else {"schedule": {"tasks": TASKS}}

    values = {"AIPM_API_URL": "https://api.example/", "AIPM_API_EMAIL": "robot@example.edu",
              "AIPM_API_PASSWORD": password, "AIPM_SAVED_SCHEDULE_ID": "saved-1", **env}
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    return main(fetch=fetch, today=date(2026, 12, 15)), seen, password, session


def test_with_a_password_the_script_signs_in_uses_that_session_and_signs_out(monkeypatch, capsys):
    code, seen, password, session = signed_in_run(monkeypatch)

    assert code == 0
    assert [(path, method) for path, _, method, _ in seen] == [
        ("/auth/password-sessions", "POST"), ("/saved-schedules/saved-1", "GET"),
        ("/schedules", "POST"), ("/auth/sessions/current", "DELETE"),
    ]
    # Signing in carries no token; everything after carries the new one.
    assert seen[0][1] == "" and seen[0][3] == {"email": "robot@example.edu", "password": password}
    assert {token for _, token, _, _ in seen[1:]} == {session}
    out = capsys.readouterr()
    assert password not in out.out + out.err and session not in out.out + out.err


def test_the_session_is_ended_even_when_the_run_fails(monkeypatch, capsys):
    code, seen, password, session = signed_in_run(monkeypatch, fail_on="/schedules")

    assert code == 1
    assert seen[-1][0::2] == ("/auth/sessions/current", "DELETE")
    assert password not in capsys.readouterr().err


def test_a_refused_sign_in_makes_no_other_call(monkeypatch, capsys):
    code, seen, password, _ = signed_in_run(monkeypatch, fail_on="/auth/password-sessions")

    assert code == 1 and len(seen) == 1
    assert password not in capsys.readouterr().err


def test_a_pasted_token_is_still_accepted_and_is_not_signed_out(monkeypatch):
    code, seen, _, _ = signed_in_run(monkeypatch, AIPM_API_TOKEN="pasted")

    assert code == 0
    assert [(path, token) for path, token, _, _ in seen] == [("/saved-schedules/saved-1", "pasted"), ("/schedules", "pasted")]


def test_next_week_can_be_asked_for(monkeypatch, capsys):
    code, _, _, _ = signed_in_run(monkeypatch, AIPM_DIGEST_WEEK="next")

    out = capsys.readouterr().out
    assert code == 0
    assert "Week of 2026-12-21 to 2026-12-27" in out
    assert "Sketch the columns (C)" in out and "Finish the sign-in form" not in out


@pytest.mark.parametrize(("env", "says"), [
    ({"AIPM_API_URL": "http://api.example"}, "must start with https://"),
    ({"AIPM_DIGEST_WEEK": "last"}, "this or next"),
    ({"AIPM_API_PASSWORD": ""}, "AIPM_API_EMAIL with AIPM_API_PASSWORD"),
])
def test_a_wrong_setting_is_refused_before_any_call(monkeypatch, capsys, env, says):
    code, seen, _, _ = signed_in_run(monkeypatch, **env)

    assert code == 2 and seen == []
    assert says in capsys.readouterr().err


def test_an_address_on_this_machine_may_be_http(monkeypatch):
    from scripts.weekly_critical_digest import safe_address

    assert safe_address("http://127.0.0.1:8000") and safe_address("http://localhost:8000") and safe_address("https://x.example")
    assert not safe_address("http://x.example") and not safe_address("ftp://localhost") and not safe_address("x.example")


def test_an_unknown_time_zone_is_a_setting_to_correct(monkeypatch, capsys):
    monkeypatch.setenv("AIPM_DIGEST_TIMEZONE", "Mars/Olympus")
    monkeypatch.setenv("AIPM_API_URL", "https://api.example")
    monkeypatch.setenv("AIPM_API_TOKEN", "pasted")
    monkeypatch.setenv("AIPM_SAVED_SCHEDULE_ID", "saved-1")

    assert main(fetch=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call"))) == 1
    assert "AIPM_DIGEST_TIMEZONE is not a time zone" in capsys.readouterr().err


def test_the_real_request_sends_no_authorization_to_sign_in_and_reads_an_empty_reply():
    """`fetch_json` against a server on this machine: the header is absent
    without a token, present with one, and a 204 is read as nothing."""

    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from scripts.weekly_critical_digest import fetch_json

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            size = int(self.headers.get("Content-Length") or 0)
            seen.append((self.command, self.path, self.headers.get("Authorization"), self.rfile.read(size)))
            if self.command == "DELETE":
                self.send_response(204)
                self.end_headers()
            elif self.path == "/refused":
                body = json.dumps({"error": {"code": "invalid_credentials", "message": "Wrong address or password."}}).encode()
                self.send_response(401)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                body = b'{"token": "t"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        do_POST = do_DELETE = do_GET = reply

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    word = secrets.token_urlsafe(8)

    try:
        assert fetch_json(f"{base}/auth/password-sessions", "", "POST", {"email": "a", "password": word}) == {"token": "t"}
        assert fetch_json(f"{base}/auth/sessions/current", "t", "DELETE") == {}

        with pytest.raises(RuntimeError) as refused:
            fetch_json(f"{base}/refused", "", "POST", {"email": "a", "password": word})
    finally:
        server.shutdown()
        server.server_close()

    assert [(method, auth) for method, _, auth, _ in seen] == [("POST", None), ("DELETE", "Bearer t"), ("POST", None)]
    assert "answered 401. Wrong address or password." in str(refused.value)
    assert word not in str(refused.value)


# --- Handing the draft to the API ---------------------------------------------------------

def test_the_draft_is_not_handed_in_unless_asked(monkeypatch):
    _, seen, _, _ = signed_in_run(monkeypatch)

    assert not any(path == "/digests" for path, _, _, _ in seen)


def test_when_asked_the_draft_is_handed_in_in_a_session_that_is_ended(monkeypatch, capsys):
    code, seen, password, session = signed_in_run(monkeypatch, AIPM_DIGEST_HAND_IN="on")

    assert code == 0
    assert [(path, method) for path, _, method, _ in seen[-3:]] == [
        ("/auth/password-sessions", "POST"), ("/digests", "POST"), ("/auth/sessions/current", "DELETE"),
    ]
    out = capsys.readouterr()
    # Exactly what was written here, and it says which kind it is.
    assert seen[-2][3] == {"kind": "critical", "text": out.out}
    assert seen[-2][1] == session
    assert password not in out.out + out.err and session not in out.out + out.err


def test_a_refused_hand_in_fails_the_run_after_the_draft_was_written(monkeypatch, capsys):
    code, seen, password, _ = signed_in_run(monkeypatch, fail_on="/digests", AIPM_DIGEST_HAND_IN="on")

    out = capsys.readouterr()
    assert code == 1
    assert out.out.startswith("DRAFT — a person reviews this before it is sent.")
    # Fixed words: nothing of the address, the reply or the password.
    assert out.err.strip() == "The draft could not be handed to the API."
    # The session it opened is still ended.
    assert seen[-1][0] == "/auth/sessions/current" and seen[-1][2] == "DELETE"


def test_handing_in_needs_an_https_address_and_an_account(monkeypatch, capsys):
    def no_call(*_args, **_kwargs):
        raise AssertionError("no call")

    monkeypatch.setenv("AIPM_API_URL", "http://api.example")
    monkeypatch.setenv("AIPM_API_EMAIL", "robot@example.edu")
    monkeypatch.setenv("AIPM_API_PASSWORD", secrets.token_urlsafe(12))
    assert hand_in("standup", "DRAFT", no_call) is False
    assert "https://" in capsys.readouterr().err

    monkeypatch.setenv("AIPM_API_URL", "https://api.example")
    monkeypatch.delenv("AIPM_API_PASSWORD")
    monkeypatch.delenv("AIPM_API_TOKEN", raising=False)
    assert hand_in("standup", "DRAFT", no_call) is False
    assert "AIPM_API_PASSWORD" in capsys.readouterr().err


def test_a_draft_too_long_for_the_api_is_cut_at_a_line_and_says_so():
    short = "DRAFT\n- one\n"
    assert fitted(short) == short

    long = "DRAFT\n" + "- a line of the draft\n" * 2000
    cut = fitted(long)

    assert len(long) > HAND_IN_MAX >= len(cut)
    assert cut.endswith(CUT_NOTE)
    # Whole lines only before the note.
    assert cut.removesuffix(CUT_NOTE).endswith("- a line of the draft\n")
