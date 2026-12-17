"""Write a draft digest of one Jira project: stand-up, overdue or weekly.

    python -m scripts.jira_digest standup
    python -m scripts.jira_digest overdue
    python -m scripts.jira_digest weekly

Reads the project's issues from Jira Cloud (read-only: one search, nothing
is created, moved or commented on) and writes a draft a person reviews.
Nothing is sent. No model is involved: the text of a ticket is printed as
text and can never act as an instruction.

Settings, in `~/.hermes/.env` (values already in the environment win):

    AIPM_JIRA_SITE=https://your-team.atlassian.net
    AIPM_JIRA_EMAIL=the-atlassian-account
    AIPM_JIRA_TOKEN=its-api-token
    AIPM_JIRA_PROJECT=DEMO

The token is never printed and is sent only to that site, which must be a
Jira Cloud address (`https://<name>.atlassian.net`). `AIPM_DIGEST_DIR` is
a folder the draft is also written to, as `standup.md`, `reminders.md` or
`weekly.md`; the draft always goes to stdout. `AIPM_DIGEST_TIMEZONE` names
the zone "today" is taken in (default Europe/Lisbon).

Which digest: the first argument, or `AIPM_DIGEST_KIND`, or the name the
script was started under (`jira_standup.py`, `jira_overdue.py`,
`jira_weekly.py`), so a scheduler that cannot pass arguments can use three
links to this one file.

`AIPM_DIGEST_HAND_IN=on` also hands the draft to the API (`POST /digests`),
signing in with `AIPM_API_URL`, `AIPM_API_EMAIL` and `AIPM_API_PASSWORD`, so
an admin can read it on the site. It is for a run on a server, where nobody
can open a file. Only the draft goes to the API: the Jira token never does.

Exit codes: 0 the draft was written, 2 a setting is missing or wrong, 1
Jira could not be read or the draft could not be handed in.
"""

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

try:  # as `python -m scripts.jira_digest`
    from scripts.weekly_critical_digest import (
        DRAFT_LINE, hand_in, hand_in_wanted, load_hermes_env, setting, week_containing, zone,
    )
except ModuleNotFoundError:  # started as a file, through a link
    from weekly_critical_digest import (
        DRAFT_LINE, hand_in, hand_in_wanted, load_hermes_env, setting, week_containing, zone,
    )

SETTINGS = ("AIPM_JIRA_SITE", "AIPM_JIRA_EMAIL", "AIPM_JIRA_TOKEN", "AIPM_JIRA_PROJECT")
KINDS = {"standup": "standup.md", "overdue": "reminders.md", "weekly": "weekly.md"}
FIELDS = ["summary", "status", "assignee", "duedate", "created", "updated", "resolutiondate"]
PAGE = 100
MAX_ISSUES = 500
SHOWN_SUMMARY = 120
SOON_DAYS = 3
TIMEOUT_S = 30
NOBODY = "Unassigned"

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.atlassian\.net")
_PROJECT = re.compile(r"[A-Z][A-Z0-9_]{1,9}")
_ISSUE = re.compile(r"[A-Z][A-Z0-9_]{1,9}-[0-9]{1,9}")


class JiraUnreadable(Exception):
    """Jira could not be read. The message is fixed: nothing of Jira's
    reply, the address or the credentials is in it."""


def site_host(site: str) -> str | None:
    """The host of a Jira Cloud address, or None: https, one name under
    `.atlassian.net`, and no user, port, path, query or fragment. The same
    rule as the app's Jira connector, so a token is never sent elsewhere."""

    try:
        parts = urllib.parse.urlsplit(site.strip())
        port = parts.port
    except ValueError:
        return None

    host = (parts.hostname or "").lower()

    if (
        parts.scheme != "https" or parts.username is not None or parts.password is not None
        or port is not None or parts.path not in ("", "/") or parts.query or parts.fragment
        or "?" in site or "#" in site or not _HOST.fullmatch(host)
    ):
        return None

    return host


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the credentials go to the one host that was checked


def search(host: str, email: str, token: str, body: dict) -> dict:
    """One page of `POST /rest/api/3/search/jql`. No proxy from the
    environment and no redirect."""

    request = urllib.request.Request(
        f"https://{host}/rest/api/3/search/jql",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode(),
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    try:
        with opener.open(request, timeout=TIMEOUT_S) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise JiraUnreadable("Jira refused the credentials, or this account may not read the project.") from None

        if error.code in (400, 404):
            raise JiraUnreadable("Jira refused the request. Check AIPM_JIRA_PROJECT.") from None

        raise JiraUnreadable("Jira could not be reached.") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise JiraUnreadable("Jira could not be reached.") from None


def _line(value: object, limit: int) -> str:
    """One line of plain text: a ticket's words are data to print."""

    text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())

    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def read_issue(raw: object) -> dict | None:
    """What a digest uses of one issue, or None if it is not one."""

    if not isinstance(raw, dict) or not isinstance(raw.get("key"), str) or not _ISSUE.fullmatch(raw["key"]):
        return None

    fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
    status = fields.get("status") if isinstance(fields.get("status"), dict) else {}
    category = status.get("statusCategory") if isinstance(status.get("statusCategory"), dict) else {}
    assignee = fields.get("assignee") if isinstance(fields.get("assignee"), dict) else {}
    state = {"new": "todo", "indeterminate": "doing", "done": "done"}.get(category.get("key"), "todo")

    return {
        "key": raw["key"],
        "summary": _line(fields.get("summary") or "(no summary)", SHOWN_SUMMARY),
        "status": _line(status.get("name") or "Unknown", 40),
        "state": state,
        "assignee": _line(assignee.get("displayName") or NOBODY, 60),
        "due": _day(fields.get("duedate")),
        "created": _day(fields.get("created")),
        "updated": _day(fields.get("updated")),
        "resolved": _day(fields.get("resolutiondate")),
    }


def fetch_issues(host: str, email: str, token: str, project: str, call=search) -> tuple[list[dict], bool]:
    """The project's issues, most recently updated first, and whether the
    list was cut at MAX_ISSUES."""

    issues, page_token = [], None

    while len(issues) < MAX_ISSUES:
        body = {
            # The key is checked against a pattern before it is put in the query.
            "jql": f'project = "{project}" ORDER BY updated DESC',
            "maxResults": PAGE,
            "fields": FIELDS,
        }

        if page_token:
            body["nextPageToken"] = page_token

        reply = call(host, email, token, body)

        if not isinstance(reply, dict) or not isinstance(reply.get("issues"), list):
            raise JiraUnreadable("Jira did not answer as expected.")

        issues.extend(issue for issue in map(read_issue, reply["issues"]) if issue)
        page_token = reply.get("nextPageToken")

        if not isinstance(page_token, str) or not page_token or reply.get("isLast") is True or not reply["issues"]:
            return issues[:MAX_ISSUES], False

    return issues[:MAX_ISSUES], True


def previous_working_day(day: date) -> date:
    day -= timedelta(days=1)

    while day.weekday() >= 5:
        day -= timedelta(days=1)

    return day


def _by_person(issues: list[dict]) -> list[tuple[str, list[dict]]]:
    people: dict[str, list[dict]] = {}

    for issue in issues:
        people.setdefault(issue["assignee"], []).append(issue)

    # Named people in order, the unassigned last.
    return sorted(people.items(), key=lambda item: (item[0] == NOBODY, item[0].lower()))


def _late(issue: dict, today: date) -> bool:
    return issue["state"] != "done" and issue["due"] is not None and issue["due"] < today


def _days(count: int) -> str:
    return f"{count} day" if count == 1 else f"{count} days"


def _finished(issue: dict) -> date | None:
    """The day a done issue was finished: Jira's own date, or the last change."""

    return (issue["resolved"] or issue["updated"]) if issue["state"] == "done" else None


def standup(project: str, issues: list[dict], today: date) -> list[str]:
    since = previous_working_day(today)
    done = [i for i in issues if (_finished(i) or date.min) >= since]
    doing = [i for i in issues if i["state"] == "doing"]
    late = [i for i in issues if _late(i, today)]
    lines = [f"Stand-up for {project}, {today.isoformat()}", ""]

    lines.append(f"Done since {since.isoformat()}:")
    lines += [f"- {i['key']} {i['summary']} ({i['assignee']})" for i in done] or ["- Nothing."]
    lines += ["", "In progress:"]

    if not doing:
        lines.append("- Nothing.")

    for person, theirs in _by_person(doing):
        lines.append(f"- {person}:")
        lines += [f"  - {i['key']} {i['summary']} [{i['status']}]" for i in theirs]

    lines += ["", f"Not started: {sum(1 for i in issues if i['state'] == 'todo')}"]
    lines.append(f"Overdue: {len(late)}" + (" (" + ", ".join(i["key"] for i in late[:10]) + ("…" if len(late) > 10 else "") + ")" if late else ""))

    return lines


def overdue(project: str, issues: list[dict], today: date) -> list[str]:
    late = sorted((i for i in issues if _late(i, today)), key=lambda i: i["due"])
    soon = sorted(
        (i for i in issues if i["state"] != "done" and i["due"] and today <= i["due"] <= today + timedelta(days=SOON_DAYS)),
        key=lambda i: i["due"],
    )
    lines = [f"Overdue in {project}, {today.isoformat()}", ""]

    if not late:
        lines.append("Nothing is overdue.")

    for person, theirs in _by_person(late):
        lines.append(f"{person}:")
        lines += [
            f"- {i['key']} {i['summary']}, due {i['due'].isoformat()} ({_days((today - i['due']).days)} late)"
            for i in theirs
        ]
        lines.append("")

    lines += ["" if lines[-1] else None, f"Due in the next {_days(SOON_DAYS)}:"]
    lines += [f"- {i['key']} {i['summary']}, due {i['due'].isoformat()} ({i['assignee']})" for i in soon] or ["- Nothing."]

    return [line for line in lines if line is not None]


def weekly(project: str, issues: list[dict], today: date) -> list[str]:
    monday, sunday = week_containing(today)
    done = [i for i in issues if monday <= (_finished(i) or date.min) <= sunday]
    created = [i for i in issues if i["created"] and monday <= i["created"] <= sunday]
    late = [i for i in issues if _late(i, today)]
    count = {state: sum(1 for i in issues if i["state"] == state) for state in ("todo", "doing", "done")}
    lines = [f"Weekly report for {project}", f"Week of {monday.isoformat()} to {sunday.isoformat()}", ""]

    lines.append(f"Finished this week: {len(done)}")
    lines += [f"- {i['key']} {i['summary']} ({i['assignee']})" for i in done]
    lines += ["", f"Created this week: {len(created)}"]
    lines.append(f"Now: {count['todo']} not started, {count['doing']} in progress, {count['done']} done")
    lines += ["", f"Overdue: {len(late)}"]
    lines += [f"- {i['key']} {i['summary']}, due {i['due'].isoformat()} ({i['assignee']})" for i in late]

    return lines


DIGESTS = {"standup": standup, "overdue": overdue, "weekly": weekly}


def draft(kind: str, project: str, issues: list[dict], today: date, cut: bool = False) -> str:
    lines = [DRAFT_LINE, "", *DIGESTS[kind](project, issues, today)]

    if cut:
        lines += ["", f"Only the {MAX_ISSUES} most recently updated issues were read."]

    return "\n".join(lines).rstrip("\n") + "\n"


def kind_of(argv: list[str], started_as: str) -> str | None:
    named = (argv[0] if argv else "") or setting("AIPM_DIGEST_KIND")

    if not named:
        named = Path(started_as).stem.removeprefix("jira_")

    return named.lower() if named.lower() in KINDS else None


def main(argv: list[str] | None = None, call=search, today: date | None = None, started_as: str | None = None,
         fetch=None) -> int:
    load_hermes_env()
    kind = kind_of(sys.argv[1:] if argv is None else argv, sys.argv[0] if started_as is None else started_as)

    if kind is None:
        print("Say which digest: standup, overdue or weekly.", file=sys.stderr)
        return 2

    missing = [name for name in SETTINGS if not setting(name)]

    if missing:
        print("Set " + ", ".join(missing) + " in ~/.hermes/.env", file=sys.stderr)
        return 2

    host = site_host(setting("AIPM_JIRA_SITE"))
    project = setting("AIPM_JIRA_PROJECT").upper()

    if host is None:
        print("AIPM_JIRA_SITE must be a Jira Cloud address: https://<name>.atlassian.net", file=sys.stderr)
        return 2

    if not _PROJECT.fullmatch(project):
        print("AIPM_JIRA_PROJECT must be a project key, for example DEMO.", file=sys.stderr)
        return 2

    try:
        day = today or datetime.now(zone()).date()
        issues, cut = fetch_issues(host, setting("AIPM_JIRA_EMAIL"), setting("AIPM_JIRA_TOKEN"), project, call)
    except (JiraUnreadable, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1

    text = draft(kind, project, issues, day, cut)
    sys.stdout.write(text)
    folder = setting("AIPM_DIGEST_DIR")

    if folder:
        path = Path(folder).expanduser() / KINDS[kind]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    if hand_in_wanted() and not hand_in(kind, text, fetch):
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
