"""Connecting Google Calendar on Google's own sign-in page, against a fake
Google: no real service, no network.

`FakeGoogleSignIn` answers Google's token endpoint and passes Calendar API
calls to `FakeGoogle`, the same fake the connector's own tests use, for the
account the access token was given to.
"""

import base64
import logging
import os
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from aipm_rag.api import create_app
from aipm_rag.api_connectors import ConnectorSetup
from aipm_rag.connector_store import CredentialBox
from aipm_rag.connectors import ConnectorConfigurationError, Registry, from_env
from aipm_rag.connectors.google_calendar import EVENTS_SCOPE, GoogleCalendarConnector, GoogleSignIn
from aipm_rag.connectors.oauth import SignInApp
from generation_fakes import FakeClient
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE, BOB
from test_google_calendar_connector import ALICE_REFRESH, BOB_REFRESH, CREATE, NOW, SECRET_REPLY, FakeGoogle, decision

# Generated at run time: the secret scan flags fixed values that look like credentials.
CLIENT_ID = "9876-web.apps.googleusercontent.com"
CLIENT_SECRET = "secret-" + os.urandom(12).hex()
PAGE = "https://assistant.example"
CALLBACK = PAGE + "/connectors/google_calendar/callback"


class FakeGoogleSignIn:
    """Codes are handed out by `approve`, as Google's page would after the
    user agrees. Google keeps the refresh token when it renews."""

    def __init__(self, google: FakeGoogle):
        self.google = google
        self.requests: list[httpx.Request] = []
        self.codes: dict[str, str] = {}
        self.refresh: dict[str, str] = {}
        self.access: dict[str, str] = {}
        self.scope = EVENTS_SCOPE
        self.give_refresh = True
        self.fail: object = None
        self.withdrawn = False

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)

    def approve(self, account=ALICE_REFRESH) -> str:
        code = "4/" + os.urandom(8).hex()
        self.codes[code] = account
        return code

    def _access(self, account, refresh=None):
        access = "ya29." + os.urandom(8).hex()
        self.access[access] = account
        reply = {"access_token": access, "expires_in": 3599, "scope": self.scope, "token_type": "Bearer"}

        if refresh:
            reply["refresh_token"] = refresh

        return httpx.Response(200, json=reply)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)

        if isinstance(self.fail, Exception):
            raise self.fail

        if isinstance(self.fail, httpx.Response):
            return self.fail

        if (request.url.host, request.url.path) == ("oauth2.googleapis.com", "/token"):
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}

            if (form.get("client_id"), form.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
                return httpx.Response(401, json={"error": "invalid_client", "error_description": SECRET_REPLY})

            if form.get("grant_type") == "refresh_token":
                account = None if self.withdrawn else self.refresh.get(form.get("refresh_token"))
                return self._access(account) if account else \
                    httpx.Response(400, json={"error": "invalid_grant", "error_description": SECRET_REPLY})

            account = self.codes.pop(form.get("code"), None)

            if account is None or form.get("redirect_uri") != CALLBACK:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": SECRET_REPLY})

            refresh = None

            if self.give_refresh:
                refresh = "1//" + os.urandom(12).hex()
                self.refresh[refresh] = account

            return self._access(account, refresh)

        # The Calendar API, as the account this access token was given to.
        account = self.access.get(request.headers.get("authorization", "").removeprefix("Bearer "))
        inner = httpx.Request(
            request.method, request.url, content=request.content,
            headers={"authorization": f"Bearer at-{account}" if account else "Bearer unknown"},
        )

        return self.google.handle(inner)

    def calls(self):
        return [(r.method, r.url.host, r.url.path) for r in self.requests]


@pytest.fixture
def service():
    return FakeGoogle()


@pytest.fixture
def google(service):
    return FakeGoogleSignIn(service)


@pytest.fixture
def clock():
    return {"now": 1_800_000_000.0}


@pytest.fixture
def calendar(google, clock):
    oauth = GoogleSignIn(SignInApp(CLIENT_ID, CLIENT_SECRET, CALLBACK), transport=google.transport,
                         clock=lambda: clock["now"])

    return GoogleCalendarConnector(transport=google.transport, now=lambda: NOW, oauth=oauth)


@pytest.fixture
def serve(pipeline, app_sessions, calendar):  # noqa: F811
    def build(*script):
        app = create_app(
            pipeline=pipeline, client=FakeClient(*script), config=CONFIG, storage=app_sessions,
            auth=authenticator(), connectors=ConnectorSetup(Registry([calendar]), CredentialBox(os.urandom(32))),
        )
        return TestClient(app)

    return build


def start(http, who=ALICE):
    response = http.post("/connectors/google_calendar/oauth/start", headers=who)
    assert response.status_code == 200, response.text
    return parse_qs(urlsplit(response.json()["authorize_url"]).query)["state"][0]


def finish(http, code, state, who=ALICE):
    return http.post("/connectors/google_calendar/oauth/callback", json={"code": code, "state": state}, headers=who)


def connect(http, google, who=ALICE, account=ALICE_REFRESH):
    response = finish(http, google.approve(account), start(http, who), who)
    assert response.status_code == 200, response.text
    return response.json()


def calendar_of(http, who=ALICE):
    return http.get("/connectors", headers=who).json()["connectors"][0]


# --- Starting -------------------------------------------------------------------------


def test_google_calendar_is_offered_as_a_sign_in_with_no_fields(serve):
    body = calendar_of(serve())

    assert (body["auth"], body["fields"], body["connected"], body["site"]) == ("oauth", [], False, None)


def test_starting_gives_googles_own_address_asking_for_offline_access_to_events_only(serve):
    response = serve().post("/connectors/google_calendar/oauth/start", headers=ALICE)
    address = urlsplit(response.json()["authorize_url"])
    query = {k: v[0] for k, v in parse_qs(address.query).items()}

    assert (address.scheme, address.netloc, address.path) == ("https", "accounts.google.com", "/o/oauth2/v2/auth")
    assert (query["client_id"], query["redirect_uri"], query["response_type"]) == (CLIENT_ID, CALLBACK, "code")
    assert query["scope"] == "https://www.googleapis.com/auth/calendar.events"
    assert (query["access_type"], query["prompt"]) == ("offline", "consent")
    assert CLIENT_SECRET not in response.text


# --- Coming back ----------------------------------------------------------------------


def test_coming_back_connects_at_once_and_shows_no_token(serve, google, app_sessions, caplog):
    http = serve()

    with caplog.at_level(logging.DEBUG):
        state, code = start(http), google.approve()
        response = finish(http, code, state)

    body = response.json()

    assert response.status_code == 200
    assert (body["connector"]["connected"], body["connector"]["account"]) == (True, "alice@school.example")
    assert body["connector"]["site"] is None

    with app_sessions() as session:
        sealed = session.execute(text("SELECT sealed FROM connector_credentials")).scalars().all()

    for secret in [code, state, CLIENT_SECRET, *google.access, *google.refresh]:
        assert secret not in response.text + caplog.text + "".join(sealed)


def test_connecting_never_asks_for_more_than_the_events_scope_covers(serve, google):
    connect(serve(), google)

    assert ("GET", "www.googleapis.com", "/calendar/v3/calendars/primary") not in google.calls()


def test_an_approval_with_calendar_unticked_is_refused(serve, google):
    http = serve()
    google.scope = "openid email"

    response = finish(http, google.approve(), start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    assert calendar_of(http)["connected"] is False


def test_an_approval_without_a_refresh_token_is_refused(serve, google):
    http = serve()
    google.give_refresh = False

    response = finish(http, google.approve(), start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")


def test_a_code_google_does_not_know_is_refused_and_nothing_is_stored(serve, google, caplog):
    http = serve()

    with caplog.at_level(logging.DEBUG):
        response = finish(http, "4/unknown", start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    assert SECRET_REPLY not in response.text + caplog.text and CLIENT_SECRET not in response.text + caplog.text
    assert calendar_of(http)["connected"] is False


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("no route to oauth2.googleapis.com"), httpx.Response(503, text=SECRET_REPLY),
    httpx.Response(302, headers={"location": "https://evil.example"}), httpx.Response(200, text="not json"),
])
def test_a_google_that_cannot_be_reached_is_unavailable(serve, google, failure, caplog):
    http = serve()
    state = start(http)
    google.fail = failure

    with caplog.at_level(logging.DEBUG):
        response = finish(http, google.approve(), state)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "connector_unavailable")
    assert SECRET_REPLY not in response.text + caplog.text and "evil.example" not in response.text


def test_one_users_state_does_not_work_for_another(serve, google):
    http = serve()

    response = finish(http, google.approve(), start(http, ALICE), BOB)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "oauth_state_invalid")
    assert google.requests == []


def test_google_calendar_has_no_sites_routes(serve, google):
    http = serve()
    connect(http, google)

    assert http.get("/connectors/google_calendar/sites", headers=ALICE).status_code == 404


def test_typed_credentials_are_no_longer_accepted(serve, google):
    response = serve().put(
        "/connectors/google_calendar/credentials",
        json={"credentials": {"client_id": CLIENT_ID, "client_secret": "x", "refresh_token": "y"}}, headers=ALICE,
    )

    assert (response.status_code, response.json()["error"]["code"]) == (409, "connector_uses_oauth")
    assert google.requests == []


# --- Using it ----------------------------------------------------------------------------


def test_a_question_is_answered_from_the_approved_calendar(serve, google, service):
    service.seed(ALICE_REFRESH, "Client demo")
    service.seed(BOB_REFRESH, "Bob's own")
    http = serve(decision("use", operation="list_events", arguments={"days": 7, "limit": 10}),
                 decision("answer", answer="The client demo."))
    connect(http, google)

    body = http.post("/ask", json={"question": "What is on this week?"}, headers=ALICE).json()

    assert body["connector_reads"][0]["summary"] == "Listed 1 event in the next 7 days"
    # Only the approval's access token reached the API: no client secret, no refresh token.
    for request in google.requests:
        if request.url.host == "www.googleapis.com":
            assert request.headers["authorization"].removeprefix("Bearer ") in google.access


def test_events_are_created_only_after_confirmation_in_the_calendars_zone(serve, google, service):
    http = serve(decision("use", operation="create_events", arguments=CREATE))
    connect(http, google)
    action = http.post("/ask", json={"question": "Add the sprint meetings."}, headers=ALICE).json()["proposed_action"]

    assert service.created(ALICE_REFRESH) == []

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert done["status"] == "done"
    assert [event["start"]["timeZone"] for event in service.created(ALICE_REFRESH)] == ["Europe/Paris"] * 2


def test_access_about_to_run_out_is_renewed_and_google_keeps_the_refresh_token(serve, google, clock):
    http = serve(
        decision("use", operation="list_events", arguments={"days": 7, "limit": 5}), decision("answer", answer="None."),
        decision("use", operation="list_events", arguments={"days": 7, "limit": 5}), decision("answer", answer="None."),
    )
    connect(http, google)
    clock["now"] += 3600

    assert http.post("/ask", json={"question": "This week?"}, headers=ALICE).json()["connector_reads"]
    assert http.post("/ask", json={"question": "Again?"}, headers=ALICE).json()["connector_reads"]

    exchanges = [r for r in google.requests if r.url.path == "/token"]
    assert len(exchanges) == 2 and b"grant_type=refresh_token" in exchanges[1].content


def test_when_google_no_longer_renews_the_user_is_not_connected_and_actions_are_cancelled(serve, google, clock):
    http = serve(decision("use", operation="create_events", arguments=CREATE))
    connect(http, google)
    action = http.post("/ask", json={"question": "Add them."}, headers=ALICE).json()["proposed_action"]
    clock["now"] += 3600
    google.withdrawn = True

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert (done["status"], done["result"]["code"]) == ("failed", "connector_not_connected")
    assert calendar_of(http)["connected"] is False


def test_connecting_another_account_cancels_what_was_proposed_for_the_first(serve, google):
    http = serve(decision("use", operation="create_events", arguments=CREATE))
    connect(http, google)
    action = http.post("/ask", json={"question": "Add them."}, headers=ALICE).json()["proposed_action"]

    assert connect(http, google, account=BOB_REFRESH)["connector"]["account"] == "bob@school.example"
    assert http.get(f"/actions/{action['id']}", headers=ALICE).json()["status"] == "cancelled"


# --- Settings -----------------------------------------------------------------------------


def settings(**changes):
    return {
        "AIPM_CONNECTORS": "google_calendar", "AIPM_CONNECTOR_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
        "AIPM_GOOGLE_OAUTH_CLIENT_ID": CLIENT_ID, "AIPM_GOOGLE_OAUTH_CLIENT_SECRET": CLIENT_SECRET,
        "AIPM_AUTH_LINK_BASE_URL": PAGE + "/sign-in/verify", **changes,
    }


def test_the_settings_switch_google_calendar_on_with_googles_sign_in():
    connector = from_env(settings()).get("google_calendar")

    assert (connector.auth, connector.fields) == ("oauth", ())
    assert connector.oauth.client.redirect_uri == CALLBACK
    assert CLIENT_SECRET not in repr(connector.oauth.client)


@pytest.mark.parametrize("missing", ["AIPM_GOOGLE_OAUTH_CLIENT_ID", "AIPM_GOOGLE_OAUTH_CLIENT_SECRET", "AIPM_AUTH_LINK_BASE_URL"])
def test_google_calendar_without_its_registration_does_not_start(missing):
    with pytest.raises(ConnectorConfigurationError) as refused:
        from_env(settings(**{missing: " "}))

    assert missing in str(refused.value) and CLIENT_SECRET not in str(refused.value)
