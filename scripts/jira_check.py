"""Check the Jira connector against a real Jira Cloud site.

    uv run python -m scripts.jira_check              # reads only
    uv run python -m scripts.jira_check --write      # also creates one issue and moves it

Runs the same code the app runs for a connected user (`JiraConnector`),
without the server, the database or a model. Settings come from the
environment, or from `.env` in the current folder:

    AIPM_JIRA_SITE=https://your-team.atlassian.net
    AIPM_JIRA_EMAIL=the-atlassian-account
    AIPM_JIRA_TOKEN=its-api-token
    AIPM_JIRA_PROJECT=DEMO

The token is never printed. Without `--write` nothing in Jira changes. With
it, one issue named "AIPM connector check" is created in that project and
moved to `--status` (default "In Progress"); delete it in Jira afterwards.

Exit codes: 0 every check passed, 1 one failed, 2 a setting is missing or wrong.
"""

import argparse
import os
import sys
from datetime import UTC, datetime

from aipm_rag.connectors.base import ConnectorError, Credentials
from aipm_rag.connectors.jira import JiraConnector

SETTINGS = {"site": "AIPM_JIRA_SITE", "email": "AIPM_JIRA_EMAIL", "token": "AIPM_JIRA_TOKEN"}
PROJECT = "AIPM_JIRA_PROJECT"


def say(ok: bool, text: str) -> bool:
    print(("ok    " if ok else "FAIL  ") + text)
    return ok


def step(connector: JiraConnector, operation: str, arguments: dict, credentials: Credentials):
    """Run one operation. Returns its Result, or None after printing why not."""

    run = next(found.run for found in connector.operations if found.name == operation)

    try:
        return run(arguments, credentials)
    except ConnectorError as error:
        # Fixed text from the connector: no address, credential or reply of Jira's.
        say(False, f"{operation}: {error}")
        return None


def main(argv: list[str] | None = None, connector: JiraConnector | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the Jira connector against a real site.")
    parser.add_argument("--write", action="store_true", help="also create one issue and move it")
    parser.add_argument("--status", default="In Progress", help="the status to move the new issue to")
    options = parser.parse_args(argv)

    try:
        from dotenv import load_dotenv

        load_dotenv(".env")
    except ImportError:
        pass

    values = {field: os.environ.get(name, "").strip() for field, name in SETTINGS.items()}
    project = os.environ.get(PROJECT, "").strip()
    missing = [name for field, name in SETTINGS.items() if not values[field]] + ([] if project else [PROJECT])

    if missing:
        print("Set " + ", ".join(missing) + " in .env", file=sys.stderr)
        return 2

    connector = connector or JiraConnector()
    problems = connector.credential_problems(values)

    if problems:
        for field, problem in problems.items():
            print(f"{SETTINGS[field]}: {problem}", file=sys.stderr)
        return 2

    credentials = Credentials(values)

    try:
        say(True, f"Jira accepts the credentials: signed in as {connector.check(credentials)}")
    except ConnectorError as error:
        say(False, f"connecting: {error}")
        return 1

    passed = True
    projects = step(connector, "list_projects", {"limit": 50}, credentials)

    if projects is None:
        passed = False
    else:
        keys = [found["key"] for found in projects.data]
        say(True, f"{projects.summary}: {', '.join(keys) or 'none'}")
        passed &= say(project.upper() in keys, f"project {project.upper()} is one of them")

    issues = step(connector, "list_issues", {"project": project, "status": "all", "limit": 10}, credentials)

    if issues is None:
        passed = False
    else:
        say(True, issues.summary)
        for issue in issues.data:
            print(f"        {issue['key']} [{issue['status']}] {issue['summary']} ({issue['assignee'] or 'unassigned'})")

    if not options.write:
        print("      nothing in Jira was changed (run with --write to create and move one issue)")
        return 0 if passed else 1

    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    created = step(connector, "create_issues", {"project": project, "items": [{
        "summary": f"AIPM connector check {stamp}",
        "description": "Created by scripts/jira_check.py to check the connector. Safe to delete.",
        "type": "Task",
    }]}, credentials)

    if created is None:
        return 1

    key = created.data[0]["key"]
    say(True, f"{created.summary}: {key} {created.data[0]['url']}")
    moved = step(connector, "move_issue", {"issue": key, "status": options.status}, credentials)

    if moved is None:
        print(f"      {key} was created and not moved; check the status name with --status")
        return 1

    say(True, f"{moved.summary} to {options.status}")
    print(f"      delete {key} in Jira when you have looked at it")

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
