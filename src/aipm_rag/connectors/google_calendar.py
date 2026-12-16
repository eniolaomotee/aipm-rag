"""Google Calendar, as the user who approved this application on Google's
own page.

Read: `list_events`. Write, which runs only after the user has confirmed it:
`create_events`.

In the application the user connects on Google's sign-in page
(`GoogleSignIn`), with the one scope `calendar.events`, and nothing is
typed. Without it the connector takes the user's own OAuth client and
refresh token: only the tests build it that way.

What this module guarantees, whatever Google or the model does:

- **Only Google is called**, at two fixed addresses: the token endpoint
  `https://oauth2.googleapis.com/token` and the Calendar API under
  `https://www.googleapis.com/calendar/v3/`. Redirects are not followed.
- **Only the user's primary calendar is used**, so no calendar ID from the
  model ever reaches an address.
- **Creating an event notifies nobody.** Events have no guests and no video
  call, and Google is asked to send no email (`sendUpdates=none`).
- **Nothing Google says is repeated in an error.** A failure is one of the
  fixed `ConnectorError`s, chosen from the status code alone.
- **Dates and times are checked** before they are proposed, so what is
  confirmed is a real date and time.
- **Text from Google is data.** Event text is only ever inside
  `Result.data`, cut to length; summaries are written here from counts and
  dates.

The calls follow Google's published description of the OAuth 2.0 token
endpoint and the Calendar API v3. Tested against a fake Google
(`httpx.MockTransport`), not yet against a real account.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

import httpx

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
)
from aipm_rag.connectors.oauth import ServiceSignIn

TOKEN_URL = "https://oauth2.googleapis.com/token"
# Read and write events; it does not cover the calendar's own settings, so
# its name and time zone are read from an events list, which carries them.
EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
API_URL = "https://www.googleapis.com/calendar/v3/"
TIMEOUT_S = 10.0

MAX_DAYS = 31
MAX_EVENTS = 50
MAX_NEW_EVENTS = 10
MAX_TITLE = 200
MAX_DESCRIPTION = 2000
MIN_MINUTES = 15
MAX_MINUTES = 480
# How much of an event's own text a read keeps.
SHOWN_TEXT = 200

_CLIENT_ID = re.compile(r"[A-Za-z0-9-]{1,100}\.apps\.googleusercontent\.com")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_ZONE = re.compile(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}|UTC")

CLIENT_ID_PROBLEM = "must be the client ID of your OAuth client, ending in .apps.googleusercontent.com"
SECRET_PROBLEM = "must be copied as Google shows it, with no spaces"


class GoogleSignIn(ServiceSignIn):
    """Google's OAuth 2.0 for web server applications, asking for offline
    access so a refresh token comes back. Google keeps the same refresh
    token when it renews. Checked against developers.google.com, "Using
    OAuth 2.0 for Web Server Applications", on 16 December 2026."""

    SERVICE = "Google"
    AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_URL = TOKEN_URL
    SCOPES = (EVENTS_SCOPE,)
    REQUIRED = frozenset(SCOPES)
    CLIENT_ID_SETTING = "AIPM_GOOGLE_OAUTH_CLIENT_ID"
    CLIENT_SECRET_SETTING = "AIPM_GOOGLE_OAUTH_CLIENT_SECRET"

    def authorize_params(self, state: str) -> dict[str, str]:
        # `prompt=consent`: Google sends a refresh token only when it asks.
        return {**super().authorize_params(state), "access_type": "offline", "prompt": "consent"}


def _plural(count: int, word: str) -> str:
    return f"1 {word}" if count == 1 else f"{count} {word}s"


def _text(value: object, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _plain(value: str) -> bool:
    return bool(value) and not any(character.isspace() or not character.isprintable() for character in value)


def _event(item: dict, position: int) -> tuple[str, datetime]:
    """An event's checked title and start. Raises InvalidArguments, which
    names the event by position, never by what the model wrote."""

    where = f"arguments.events[{position}]"
    title = item["title"].strip()

    if not title:
        raise InvalidArguments(f"{where}.title: must not be blank")

    if not _DATE.fullmatch(item["date"]) or not _TIME.fullmatch(item["start"]):
        raise InvalidArguments(f"{where}: date must be YYYY-MM-DD and start HH:MM")

    try:
        day = date.fromisoformat(item["date"])
    except ValueError:
        raise InvalidArguments(f"{where}.date: must be a real date") from None

    hour, minute = (int(part) for part in item["start"].split(":"))

    return title, datetime(day.year, day.month, day.day, hour, minute)


def _when(value: object) -> str | None:
    """`dateTime` or, for an all-day event, `date` of Google's start or end."""

    if not isinstance(value, dict):
        return None

    return _text(value.get("dateTime") or value.get("date"), 40)


class GoogleCalendarConnector(Connector):
    name = "google_calendar"
    title = "Google Calendar"
    fields = (
        Field("client_id", "OAuth client ID"),
        Field("client_secret", "OAuth client secret", secret=True),
        Field("refresh_token", "Refresh token", secret=True),
    )

    def __init__(self, transport: httpx.BaseTransport | None = None, now: Callable[[], datetime] | None = None,
                 oauth: GoogleSignIn | None = None):
        # Tests pass a fake Google and a fixed clock here; nothing else is ever given.
        self._transport = transport
        self._now = now or (lambda: datetime.now(timezone.utc))

        # In the application the user approves access on Google's page
        # (`oauth`), and nothing is typed (`registry.from_env`).
        if oauth is not None:
            self.oauth = oauth
            self.auth = "oauth"
            self.fields = ()
        self.operations = (
            Operation(
                name="list_events",
                description=(
                    "List the events of the user's primary Google Calendar from now, soonest first, "
                    "with title, start, end and location. `days` is how far ahead to look."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer", "minimum": 1, "maximum": MAX_DAYS},
                        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_EVENTS},
                    },
                    "required": ["days", "limit"],
                    "additionalProperties": False,
                },
                writes=False,
                summarize=lambda a: f"List up to {_plural(a['limit'], 'event')} in the next {_plural(a['days'], 'day')}",
                run=self._list_events,
            ),
            Operation(
                name="create_events",
                description=(
                    "Create events in the user's primary Google Calendar, such as sprint meetings. Put every event "
                    "of a plan in one call. `date` is YYYY-MM-DD, `start` is HH:MM in the calendar's own time zone, "
                    "`minutes` is the length. `description` may be empty. No one is invited."
                ),
                arguments={
                    "type": "object",
                    "properties": {
                        "events": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": MAX_NEW_EVENTS,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE},
                                    "date": {"type": "string", "minLength": 10, "maxLength": 10},
                                    "start": {"type": "string", "minLength": 5, "maxLength": 5},
                                    "minutes": {"type": "integer", "minimum": MIN_MINUTES, "maximum": MAX_MINUTES},
                                    "description": {"type": "string", "maxLength": MAX_DESCRIPTION},
                                },
                                "required": ["title", "date", "start", "minutes", "description"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["events"],
                    "additionalProperties": False,
                },
                writes=True,
                summarize=self._summarize_create,
                run=self._create_events,
            ),
        )

    # --- Connecting ------------------------------------------------------------

    def credential_problems(self, values: dict[str, str]) -> dict[str, str]:
        found = {}

        if not _CLIENT_ID.fullmatch(values.get("client_id", "")):
            found["client_id"] = CLIENT_ID_PROBLEM

        for field in ("client_secret", "refresh_token"):
            if not _plain(values.get(field, "")):
                found[field] = SECRET_PROBLEM

        return found

    def check(self, credentials: Credentials) -> str:
        calendar = self._calendar(self._access_token(credentials), refused=RejectedCredentials)

        return _text(calendar.get("summary"), 100) or "Google Calendar"

    def _calendar(self, token: str, refused: type[Exception] = OperationFailed) -> dict:
        """The primary calendar's name (`summary`) and `timeZone`, as an
        events list gives them: the one scope asked for covers that."""

        return self._call(token, "GET", "calendars/primary/events", params={"maxResults": 1}, refused=refused)

    # --- Read -------------------------------------------------------------------

    def _list_events(self, arguments: dict, credentials: Credentials) -> Result:
        token = self._access_token(credentials)
        start = self._now().astimezone(timezone.utc).replace(microsecond=0)
        end = start + timedelta(days=arguments["days"])
        page = self._call(
            token, "GET", "calendars/primary/events",
            params={
                "timeMin": start.isoformat().replace("+00:00", "Z"),
                "timeMax": end.isoformat().replace("+00:00", "Z"),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": arguments["limit"],
            },
        )
        listed = page.get("items")
        events = [
            {
                "title": _text(event.get("summary"), SHOWN_TEXT),
                "start": _when(event.get("start")),
                "end": _when(event.get("end")),
                "location": _text(event.get("location"), SHOWN_TEXT),
            }
            for event in (listed if isinstance(listed, list) else [])[: arguments["limit"]]
            if isinstance(event, dict)
        ]

        return Result(f"Listed {_plural(len(events), 'event')} in the next {_plural(arguments['days'], 'day')}", events)

    # --- Write ------------------------------------------------------------------

    def _summarize_create(self, arguments: dict) -> str:
        days = sorted({_event(item, n)[1].date().isoformat() for n, item in enumerate(arguments["events"])})
        when = f"on {days[0]}" if len(days) == 1 else f"from {days[0]} to {days[-1]}"

        return f"Create {_plural(len(arguments['events']), 'event')} in Google Calendar, {when}"

    def _create_events(self, arguments: dict, credentials: Credentials) -> Result:
        checked = [_event(item, n) for n, item in enumerate(arguments["events"])]
        token = self._access_token(credentials)
        zone = self._calendar(token).get("timeZone")

        if not isinstance(zone, str) or not _ZONE.fullmatch(zone):
            raise OperationFailed("Google did not say which time zone the calendar uses.")

        created: list[dict] = []

        for item, (title, start) in zip(arguments["events"], checked):
            end = start + timedelta(minutes=item["minutes"])
            body = {
                "summary": title,
                "start": {"dateTime": start.isoformat(timespec="seconds"), "timeZone": zone},
                "end": {"dateTime": end.isoformat(timespec="seconds"), "timeZone": zone},
            }

            if item["description"].strip():
                body["description"] = item["description"].strip()

            try:
                made = self._call(
                    token, "POST", "calendars/primary/events", params={"sendUpdates": "none"}, json=body
                )
            except (OperationFailed, ConnectorUnavailable, RejectedCredentials) as error:
                if not created:
                    raise

                # Some exist already: say which, so they are not made twice.
                raise OperationFailed("Google stopped part way.", partial=created) from error

            if not isinstance(made.get("id"), str):
                raise OperationFailed("Google did not say which event it created.", partial=created or None)

            link = made.get("htmlLink")
            created.append({
                # `key` is what the page lists as made, like a Jira issue key.
                "key": start.strftime("%Y-%m-%d %H:%M"),
                "url": link if isinstance(link, str) and link.startswith("https://") else None,
            })

        return Result(f"Created {_plural(len(created), 'event')} in Google Calendar", created)

    # --- The one place Google is called ------------------------------------------

    def _client(self) -> httpx.Client:
        return httpx.Client(
            headers={"Accept": "application/json"},
            timeout=TIMEOUT_S,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        )

    def _access_token(self, credentials: Credentials) -> str:
        """A short-lived access token. Approved on Google's page: the one
        stored, which `connector_store` renews before it runs out. Typed
        (tests only): one exchanged now for the stored refresh token; a
        refused exchange is always refused credentials."""

        if self.oauth is not None:
            token = credentials.get("access_token", "")

            if not _plain(token):
                raise RejectedCredentials("The stored Google approval is not in the right form.")

            return token

        values = {field: credentials.get(field, "") for field in ("client_id", "client_secret", "refresh_token")}

        # Stored before the rule existed, or changed in storage: never sent.
        if self.credential_problems(values):
            raise RejectedCredentials("The stored Google credentials are not in the right form.")

        body = self._send("POST", TOKEN_URL, data={"grant_type": "refresh_token", **values}, refused=RejectedCredentials,
                          bad_request=RejectedCredentials)
        token = body.get("access_token")

        if not isinstance(token, str) or not _plain(token):
            raise ConnectorUnavailable("Google did not answer as expected.")

        return token

    def _call(self, token: str, method: str, path: str, *, params=None, json=None,
              refused: type[Exception] = OperationFailed) -> dict:
        return self._send(method, API_URL + path, token=token, params=params, json=json, refused=refused)

    def _send(self, method: str, url: str, *, token: str | None = None, params=None, json=None, data=None,
              refused: type[Exception] = OperationFailed,
              bad_request: type[Exception] = OperationFailed) -> dict:
        """One request to Google. Returns the JSON body. Raises only
        ConnectorErrors with fixed messages: nothing of Google's reply or the
        credentials is in them.

        `refused` is what a 403 means: bad credentials while connecting, an
        operation the account may not do afterwards.
        """

        headers = {"Authorization": f"Bearer {token}"} if token else {}

        try:
            with self._client() as client:
                response = client.request(method, url, headers=headers, params=params, json=json, data=data)
        except httpx.HTTPError:
            status = None
        else:
            status = response.status_code

        if status is None or status == 429 or status >= 500 or 300 <= status < 400:
            raise ConnectorUnavailable("Google could not be reached.")

        if status == 401:
            raise RejectedCredentials("Google refused the credentials.")

        if status == 403:
            raise refused("Google does not allow this account to do that.")

        if status == 400:
            raise bad_request(
                "Google refused the credentials." if bad_request is RejectedCredentials else "Google refused the request."
            )

        if status >= 400:
            raise OperationFailed("Google refused the request.")

        try:
            body = response.json()
        except ValueError:
            raise ConnectorUnavailable("Google did not answer as expected.") from None

        if not isinstance(body, dict):
            raise ConnectorUnavailable("Google did not answer as expected.")

        return body
