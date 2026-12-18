"""Jira Cloud, with each user's own site, email address and API token.

Reads: `list_projects`, `list_issues`. Writes, which run only after the user
has confirmed them: `create_issues`, `move_issue`.

What this module guarantees, whatever Jira or the model does:

- **Only the user's own Jira site is called.** `site` must be an `https`
  address whose host is one name under `.atlassian.net`, checked when the
  user connects and again before every call. Redirects are not followed.
- **Nothing Jira says is repeated in an error.** A failure is one of the
  fixed `ConnectorError`s, chosen from the status code alone.
- **Text from Jira is data.** Summaries are written here from counts and
  keys; issue text is only ever inside `Result.data`, cut to length.
- **Keys are checked before they are put in an address or in JQL**, so
  neither can be bent by what the model wrote.

The calls follow Atlassian's published description of the Jira Cloud REST
API, version 3. Tested against a fake Jira (`httpx.MockTransport`), not yet
against a real site.
"""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

import httpx

from aipm_rag.connectors.atlassian_oauth import API_HOST, AtlassianOAuth, is_site_id

from aipm_rag.connectors.base import (
    Connector,
    ConnectorUnavailable,
    Credentials,
    Field,
    InvalidArguments,
    Operation,
    OperationFailed,
    RejectedCredentials,
    Result,
    UnknownTarget,
)

SITE_SUFFIX = ".atlassian.net"
TIMEOUT_S = 10.0

MAX_ISSUES = 50
MAX_PROJECTS = 50
MAX_NEW_ISSUES = 20
MAX_SUMMARY = 255
MAX_DESCRIPTION = 2000
MAX_STATUS = 60
# How much of an issue's own title a read keeps.
SHOWN_SUMMARY = 300

ISSUE_TYPES = ("Task", "Story", "Bug", "Epic")
STATUS_FILTERS = {
    "open": ("open", " AND statusCategory != Done"),
    "done": ("done", " AND statusCategory = Done"),
    "all": ("", ""),
}

_HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?" + re.escape(SITE_SUFFIX))
_PROJECT = re.compile(r"[A-Z][A-Z0-9_]{1,19}")
# A project as a user may name it, safe to repeat in a summary.
_NAMED = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{1,39}")
MAX_PROJECT_NAME = 80
_ISSUE = re.compile(r"[A-Z][A-Z0-9_]{1,19}-[0-9]{1,9}")
_EMAIL = re.compile(r"[^\s:@]+@[^\s:@]+\.[^\s:@]+")

SITE_PROBLEM = "must be your Jira Cloud address, like https://your-team.atlassian.net"
EMAIL_PROBLEM = "must be the email address of your Atlassian account"
TOKEN_PROBLEM = "must be an API token, with no spaces"


def site_host(site: str) -> str | None:
    """The host of a Jira Cloud site address, or None if it is not one.

    `https`, one name under `.atlassian.net`, and nothing else: no user,
    password, port, path, query or fragment. A single trailing `/` is
    accepted, since that is how a browser shows the address.
    """

    try:
        parts = urlsplit(site.strip())
        port = parts.port
    except ValueError:
        return None

    host = (parts.hostname or "").lower()

    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or port is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or "?" in site
        or "#" in site
        or not _HOST.fullmatch(host)
    ):
        return None

    return host


def _plural(count: int, word: str) -> str:
    if count == 1:
        return f"1 {word}"

    return f"{count} {word[:-1]}ies" if word.endswith("y") else f"{count} {word}s"


def _project(arguments: dict) -> str:
    key = arguments["project"].strip().upper()

    if not _PROJECT.fullmatch(key):
        raise InvalidArguments("arguments.project: must be a Jira project key, such as DEMO")

    return key


def _issue(arguments: dict) -> str:
    key = arguments["issue"].strip().upper()

    if not _ISSUE.fullmatch(key):
        raise InvalidArguments("arguments.issue: must be a Jira issue key, such as DEMO-12")

    return key


def _document(text: str) -> dict:
    """Plain text as the document format Jira's version 3 API takes: one
    paragraph per line."""

    return {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": line}]}
            for line in (part.strip() for part in text.splitlines())
            if line
        ],
    }


def _text(value: object, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _named(value: object) -> str | None:
    """`name` (or `displayName`) of one of Jira's nested objects."""

    if not isinstance(value, dict):
        return None

    return _text(value.get("displayName") or value.get("name"), 100)


class JiraConnector(Connector):
    name = "jira"
    title = "Jira"
    fields = (
        Field("site", "Jira site"),
        Field("email", "Email"),
        Field("token", "API token", secret=True),
    )

    def __init__(self, transport: httpx.BaseTransport | None = None, oauth: AtlassianOAuth | None = None):
        # Tests pass a fake Jira here; nothing else is ever given.
        self._transport = transport

        # In the application the user approves access on Atlassian's page
        # (`oauth`), and nothing is typed. Without it the connector takes a
        # site, an email and an API token: only `scripts/jira_check.py` and
        # the tests build it that way, never the server (`registry.from_env`).
        if oauth is not None:
            self.oauth = oauth
            self.auth = "oauth"
            self.fields = ()

        self.operations = (
            Operation(
                name="list_projects",
                description="List the Jira projects the user can see, with their keys.",
                arguments={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_PROJECTS}},
                    "required": ["limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda a: f"List up to {_plural(a['limit'], 'Jira project')}",
                run=self._list_projects,
            ),
            Operation(
                name="list_issues",
                description=(
                    "List issues of one Jira project, most recently updated first, with key, title, "
                    "status, type and assignee. `project` is the project key, such as DEMO. "
                    "`status` is open (not done), done, or all."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "project": {"type": "string", "minLength": 2, "maxLength": 20},
                        "status": {"type": "string", "enum": list(STATUS_FILTERS)},
                        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ISSUES},
                    },
                    "required": ["project", "status", "limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda a: f"List up to {_plural(a['limit'], 'issue')} in Jira project {_project(a)}",
                run=self._list_issues,
            ),
            Operation(
                name="create_issues",
                description=(
                    "Create issues in one Jira project. Put every issue of a plan in one call. "
                    "`project` is the project's key, such as DEMO, or its name as the user gave it. "
                    "`type` is Task, Story, Bug or Epic. `description` may be empty."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "project": {"type": "string", "minLength": 2, "maxLength": MAX_PROJECT_NAME},
                        "items": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": MAX_NEW_ISSUES,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "summary": {"type": "string", "minLength": 1, "maxLength": MAX_SUMMARY},
                                    "description": {"type": "string", "maxLength": MAX_DESCRIPTION},
                                    "type": {"type": "string", "enum": list(ISSUE_TYPES)},
                                },
                                "required": ["summary", "description", "type"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["project", "items"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=self._summarize_create,
                run=self._create_issues,
                prepare=self._prepare_create,
            ),
            Operation(
                name="move_issue",
                description=(
                    "Move one Jira issue to another status, such as In Progress or Done. "
                    "`issue` is the issue key, such as DEMO-12."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "issue": {"type": "string", "minLength": 3, "maxLength": 30},
                        "status": {"type": "string", "minLength": 1, "maxLength": MAX_STATUS},
                    },
                    "required": ["issue", "status"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=lambda a: f"Move Jira issue {_issue(a)} to the status “{a['status'].strip()}”",
                run=self._move_issue,
            ),
        )

    # --- Connecting ------------------------------------------------------------

    def credential_problems(self, values: dict[str, str]) -> dict[str, str]:
        found = {}

        if site_host(values.get("site", "")) is None:
            found["site"] = SITE_PROBLEM

        if not _EMAIL.fullmatch(values.get("email", "")):
            found["email"] = EMAIL_PROBLEM

        token = values.get("token", "")

        if not token or any(character.isspace() or not character.isprintable() for character in token):
            found["token"] = TOKEN_PROBLEM

        return found

    def check(self, credentials: Credentials) -> str:
        user = self._call(credentials, "GET", "/rest/api/3/myself", refused=RejectedCredentials)
        name = user.get("displayName") if isinstance(user, dict) else None

        return name if isinstance(name, str) and name.strip() else "Jira account"

    # --- Reads ------------------------------------------------------------------

    def _list_projects(self, arguments: dict, credentials: Credentials) -> Result:
        page = self._call(
            credentials, "GET", "/rest/api/3/project/search",
            params={"maxResults": arguments["limit"], "orderBy": "key"},
        )
        values = page.get("values") if isinstance(page, dict) else None
        projects = [
            {"key": project["key"], "name": _text(project.get("name"), 200)}
            for project in (values if isinstance(values, list) else [])[: arguments["limit"]]
            if isinstance(project, dict) and isinstance(project.get("key"), str) and _PROJECT.fullmatch(project["key"])
        ]

        return Result(f"Listed {_plural(len(projects), 'Jira project')}", projects)

    def _list_issues(self, arguments: dict, credentials: Credentials) -> Result:
        project = _project(arguments)
        word, clause = STATUS_FILTERS[arguments["status"]]
        found = self._call(
            credentials, "POST", "/rest/api/3/search/jql",
            json={
                # The key is checked above; nothing else of the model's is in the query.
                "jql": f'project = "{project}"{clause} ORDER BY updated DESC',
                "maxResults": arguments["limit"],
                "fields": ["summary", "status", "issuetype", "assignee"],
            },
        )
        listed = found.get("issues") if isinstance(found, dict) else None
        issues = []

        for issue in (listed if isinstance(listed, list) else [])[: arguments["limit"]]:
            if not isinstance(issue, dict) or not isinstance(issue.get("key"), str) or not _ISSUE.fullmatch(issue["key"]):
                continue

            fields = issue.get("fields") if isinstance(issue.get("fields"), dict) else {}
            issues.append(
                {
                    "key": issue["key"],
                    "summary": _text(fields.get("summary"), SHOWN_SUMMARY),
                    "status": _named(fields.get("status")),
                    "type": _named(fields.get("issuetype")),
                    "assignee": _named(fields.get("assignee")),
                }
            )

        kind = f"{word} issue" if word else "issue"

        return Result(f"Listed {_plural(len(issues), kind)} in Jira project {project}", issues)

    # --- Writes -----------------------------------------------------------------

    def _summarize_create(self, arguments: dict) -> str:
        counts = Counter(item["type"] for item in arguments["items"])
        kinds = ", ".join(_plural(counts[kind], kind.lower()) for kind in ISSUE_TYPES if counts[kind])
        total = len(arguments["items"])

        return f"Create {_plural(total, 'issue')} in Jira project {_project(arguments)} ({kinds})"

    def _prepare_create(self, arguments: dict, credentials: Credentials) -> tuple[dict, str]:
        """The project the issues will really go to, looked up before the
        write is offered. A key that exists is kept. A project's name is
        replaced by its key. With one project only, that one is used and the
        summary says so. Otherwise nothing is offered: UnknownTarget."""

        asked = " ".join(arguments["project"].split())

        try:
            page = self._call(
                credentials, "GET", "/rest/api/3/project/search",
                params={"maxResults": MAX_PROJECTS, "orderBy": "key"},
            )
        except (ConnectorUnavailable, OperationFailed):
            # Jira cannot say: offer it as asked, and confirming will tell.
            return arguments, ""

        values = page.get("values") if isinstance(page, dict) else None
        projects = [
            (project["key"], project["name"].strip() if isinstance(project.get("name"), str) else "")
            for project in (values if isinstance(values, list) else [])
            if isinstance(project, dict) and isinstance(project.get("key"), str) and _PROJECT.fullmatch(project["key"])
        ]
        complete = isinstance(page, dict) and page.get("isLast") is not False

        if asked.upper() in {key for key, _name in projects}:
            return {**arguments, "project": asked.upper()}, ""

        named = [key for key, name in projects if name and name.casefold() == asked.casefold()]

        if len(named) == 1:
            return {**arguments, "project": named[0]}, ""

        if not complete or not projects:
            # More projects than one page, or none listed: not enough to judge.
            return arguments, ""

        if len(projects) == 1:
            key = projects[0][0]
            missing = f"no project {asked}" if _NAMED.fullmatch(asked) else "no such project"

            return {**arguments, "project": key}, f"There is {missing}, so this uses {key}, the only project of this Jira site"

        raise UnknownTarget("Jira has no such project.")

    def _create_issues(self, arguments: dict, credentials: Credentials) -> Result:
        project = _project(arguments)
        host = self._host(credentials)
        created: list[dict] = []

        for item in arguments["items"]:
            fields = {
                "project": {"key": project},
                "summary": item["summary"].strip(),
                "issuetype": {"name": item["type"]},
            }

            if item["description"].strip():
                fields["description"] = _document(item["description"])

            try:
                made = self._call(credentials, "POST", "/rest/api/3/issue", json={"fields": fields})
            except (OperationFailed, ConnectorUnavailable, RejectedCredentials) as error:
                if not created:
                    raise

                # Some exist already: say which, so they are not made twice.
                raise OperationFailed("Jira stopped part way.", partial=created) from error

            key = made.get("key") if isinstance(made, dict) else None

            if not isinstance(key, str) or not _ISSUE.fullmatch(key):
                raise OperationFailed("Jira did not say which issue it created.", partial=created or None)

            created.append({"key": key, "url": f"https://{host}/browse/{key}"})

        return Result(f"Created {_plural(len(created), 'issue')} in Jira project {project}", created)

    def _move_issue(self, arguments: dict, credentials: Credentials) -> Result:
        issue = _issue(arguments)
        wanted = arguments["status"].strip().casefold()
        offered = self._call(credentials, "GET", f"/rest/api/3/issue/{issue}/transitions")
        transitions = offered.get("transitions") if isinstance(offered, dict) else None
        chosen = None

        for transition in transitions if isinstance(transitions, list) else []:
            if not isinstance(transition, dict) or not isinstance(transition.get("id"), str):
                continue

            to = transition.get("to") if isinstance(transition.get("to"), dict) else {}
            names = [to.get("name"), transition.get("name")]

            if any(isinstance(name, str) and name.strip().casefold() == wanted for name in names):
                chosen = transition["id"]
                break

        if chosen is None:
            raise OperationFailed("This issue cannot be moved to that status from where it is.")

        self._call(
            credentials, "POST", f"/rest/api/3/issue/{issue}/transitions",
            json={"transition": {"id": chosen}},
        )

        return Result(f"Moved Jira issue {issue}", {"key": issue, "url": f"https://{self._host(credentials)}/browse/{issue}"})

    # --- The one place Jira is called ------------------------------------------

    def _host(self, credentials: Credentials) -> str:
        """The user's own site, for links to issues and, with an API token, for the calls."""

        host = site_host(credentials.get("site_url" if "access_token" in credentials else "site", ""))

        # Stored before the rule existed, or changed in storage: never called.
        if host is None:
            raise RejectedCredentials("The stored Jira site is not a Jira Cloud address.")

        return host

    def _call(self, credentials: Credentials, method: str, path: str, *, params=None, json=None,
              refused: type[Exception] = OperationFailed):
        """One request to the user's own site. Returns the JSON body, or None
        when there is none. Raises only ConnectorErrors with fixed messages:
        nothing of Jira's reply, the address or the credentials is in them.

        `refused` is what a 403 means: bad credentials while connecting, an
        operation the account may not do afterwards.
        """

        if "access_token" in credentials:
            # Approved on Atlassian's page: the gateway, and the one site chosen.
            site = credentials.get("site_id", "")

            if not is_site_id(site):
                raise RejectedCredentials("No Jira site is chosen.")

            base, auth = f"https://{API_HOST}/ex/jira/{site}", None
            headers = {"Accept": "application/json", "Authorization": f"Bearer {credentials['access_token']}"}
        elif self.oauth is not None:
            # Stored before Atlassian sign-in replaced the API token: never sent.
            raise RejectedCredentials("Jira must be connected again.")
        else:
            base = f"https://{self._host(credentials)}"
            auth = (credentials.get("email", ""), credentials.get("token", ""))
            headers = {"Accept": "application/json"}

        try:
            with httpx.Client(
                base_url=base,
                auth=auth,
                headers=headers,
                timeout=TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.request(method, path, params=params, json=json)
        except httpx.HTTPError:
            status = None
        else:
            status = response.status_code

        if status is None or status == 429 or status >= 500 or 300 <= status < 400:
            raise ConnectorUnavailable("Jira could not be reached.")

        if status == 401:
            raise RejectedCredentials("Jira refused the credentials.")

        if status == 403:
            raise refused("Jira does not allow this account to do that.")

        if status >= 400:
            raise OperationFailed("Jira refused the request.")

        if status == 204 or not response.content:
            return None

        try:
            return response.json()
        except ValueError:
            raise ConnectorUnavailable("Jira did not answer as expected.") from None
