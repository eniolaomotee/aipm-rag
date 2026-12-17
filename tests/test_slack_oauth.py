"""Connecting Slack on Slack's own sign-in page, against a fake Slack: no
real service, no network.

`FakeSlackSignIn` answers Slack's token endpoint (`oauth.v2.access`) and
passes every other call to `FakeSlack`, the same fake the connector's own
tests use, with the user token it handed out.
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
from aipm_rag.connectors import ConnectorConfigurationError, Registry, RejectedCredentials, from_env
from aipm_rag.connectors.oauth import SignInApp
from aipm_rag.connectors.slack import SlackConnector, SlackSignIn
from generation_fakes import FakeClient
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE, BOB
from test_slack_connector import POST, SECRET_REPLY, FakeSlack, decision

# Generated at run time: the secret scan flags fixed values that look like credentials.
CLIENT_ID = "1234." + os.urandom(6).hex()
CLIENT_SECRET = "secret-" + os.urandom(12).hex()
PAGE = "https://assistant.example"
CALLBACK = PAGE + "/connectors/slack/callback"


class FakeSlackSignIn:
    """Codes are handed out by `approve`, as Slack's page would after the
    user agrees. Each approval gives a new user token for that workspace."""

    def __init__(self, slack: FakeSlack):
        self.slack = slack
        self.requests: list[httpx.Request] = []
        self.codes: dict[str, str] = {}
        self.refresh: dict[str, str] = {}
        self.scope = ",".join(SlackSignIn.SCOPES)
        # Set by a test: Slack's token rotation, which makes tokens run out.
        self.rotation = False
        self.fail: object = None
        self.withdrawn = False
        # The workspace each person's approval reaches, from FakeSlack.
        self.workspace = {name: dict(slack.workspaces[token]) for name, token in
                          (("alice", next(iter(slack.workspaces))), ("bob", list(slack.workspaces)[1]))}

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)

    def approve(self, who="alice") -> str:
        code = "code-" + os.urandom(8).hex()
        self.codes[code] = who
        return code

    def _issue(self, who, top_level=False):
        token = ("xoxe.xoxp-1-" if self.rotation else "xoxp-") + os.urandom(12).hex()
        self.slack.workspaces[token] = self.workspace[who]
        user = {"id": "U01", "scope": self.scope, "access_token": token, "token_type": "user"}

        if self.rotation:
            refresh = "xoxe-1-" + os.urandom(12).hex()
            self.refresh[refresh] = who
            user |= {"refresh_token": refresh, "expires_in": 43200}

        if top_level:
            return httpx.Response(200, json={"ok": True, **user})

        return httpx.Response(200, json={"ok": True, "app_id": "A01", "team": {"id": "T01", "name": "x"}, "authed_user": user})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)

        if isinstance(self.fail, Exception):
            raise self.fail

        if isinstance(self.fail, httpx.Response):
            return self.fail

        if request.url.path != "/api/oauth.v2.access":
            return self.slack.handle(request)

        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}

        if (form.get("client_id"), form.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
            return httpx.Response(200, json={"ok": False, "error": "invalid_client_id", "detail": SECRET_REPLY})

        if form.get("grant_type") == "refresh_token":
            who = None if self.withdrawn else self.refresh.pop(form.get("refresh_token"), None)
            return self._issue(who, top_level=True) if who else \
                httpx.Response(200, json={"ok": False, "error": "invalid_refresh_token"})

        who = self.codes.pop(form.get("code"), None)

        if who is None or form.get("redirect_uri") != CALLBACK:
            return httpx.Response(200, json={"ok": False, "error": "invalid_code", "detail": SECRET_REPLY})

        return self._issue(who)

    def calls(self):
        return [(r.method, r.url.host, r.url.path) for r in self.requests]

    def tokens(self):
        return [token for token in self.slack.workspaces if token.startswith(("xoxp-", "xoxe."))]


@pytest.fixture
def service():
    return FakeSlack()


@pytest.fixture
def slack_sign_in(service):
    return FakeSlackSignIn(service)


@pytest.fixture
def clock():
    return {"now": 1_800_000_000.0}


@pytest.fixture
def slack(slack_sign_in, clock):
    oauth = SlackSignIn(SignInApp(CLIENT_ID, CLIENT_SECRET, CALLBACK), transport=slack_sign_in.transport,
                        clock=lambda: clock["now"])

    return SlackConnector(transport=slack_sign_in.transport, oauth=oauth)


@pytest.fixture
def serve(pipeline, app_sessions, slack):  # noqa: F811
    def build(*script):
        app = create_app(
            pipeline=pipeline, client=FakeClient(*script), config=CONFIG, storage=app_sessions,
            auth=authenticator(), connectors=ConnectorSetup(Registry([slack]), CredentialBox(os.urandom(32))),
        )
        return TestClient(app)

    return build


def start(http, who=ALICE):
    response = http.post("/connectors/slack/oauth/start", headers=who)
    assert response.status_code == 200, response.text
    return parse_qs(urlsplit(response.json()["authorize_url"]).query)["state"][0]


def finish(http, code, state, who=ALICE):
    return http.post("/connectors/slack/oauth/callback", json={"code": code, "state": state}, headers=who)


def connect(http, slack_sign_in, who=ALICE, name="alice"):
    response = finish(http, slack_sign_in.approve(name), start(http, who), who)
    assert response.status_code == 200, response.text
    return response.json()


def slack_of(http, who=ALICE):
    return http.get("/connectors", headers=who).json()["connectors"][0]


# --- Starting -------------------------------------------------------------------------


def test_slack_is_offered_as_a_sign_in_with_no_fields(serve):
    body = slack_of(serve())

    assert (body["auth"], body["fields"], body["connected"], body["site"]) == ("oauth", [], False, None)


def test_starting_gives_slacks_own_address_asking_for_user_scopes_only(serve):
    response = serve().post("/connectors/slack/oauth/start", headers=ALICE)
    address = urlsplit(response.json()["authorize_url"])
    query = parse_qs(address.query)

    assert (address.scheme, address.netloc, address.path) == ("https", "slack.com", "/oauth/v2/authorize")
    assert query["client_id"] == [CLIENT_ID] and query["redirect_uri"] == [CALLBACK]
    assert query["user_scope"] == ["channels:read,groups:read,channels:history,groups:history,chat:write"]
    assert "scope" not in query
    assert CLIENT_SECRET not in response.text


# --- Coming back ----------------------------------------------------------------------


def test_coming_back_connects_at_once_with_no_site_and_shows_no_token(serve, slack_sign_in, app_sessions, caplog):
    http = serve()

    with caplog.at_level(logging.DEBUG):
        state, code = start(http), slack_sign_in.approve()
        response = finish(http, code, state)

    body = response.json()

    assert response.status_code == 200
    assert (body["connector"]["connected"], body["connector"]["account"]) == (True, "alice in Alice's class")
    assert body["connector"]["site"] is None and body["return_to"] is None
    assert slack_of(http)["connected"] is True

    with app_sessions() as session:
        sealed = session.execute(text("SELECT sealed FROM connector_credentials")).scalars().all()

    for secret in [code, state, CLIENT_SECRET, *slack_sign_in.tokens()]:
        assert secret not in response.text + caplog.text + "".join(sealed)


def test_the_same_code_and_state_work_once(serve, slack_sign_in):
    http = serve()
    state, code = start(http), slack_sign_in.approve()

    assert finish(http, code, state).status_code == 200
    asked = len(slack_sign_in.requests)
    again = finish(http, code, state)

    assert (again.status_code, again.json()["error"]["code"]) == (422, "oauth_state_invalid")
    assert len(slack_sign_in.requests) == asked


def test_one_users_state_does_not_work_for_another(serve, slack_sign_in):
    http = serve()
    state = start(http, ALICE)

    response = finish(http, slack_sign_in.approve(), state, BOB)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "oauth_state_invalid")
    assert slack_sign_in.requests == []


def test_a_code_slack_does_not_know_is_refused_and_nothing_is_stored(serve, slack_sign_in, caplog):
    http = serve()

    with caplog.at_level(logging.DEBUG):
        response = finish(http, "not-a-code-" + os.urandom(8).hex(), start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    assert SECRET_REPLY not in response.text + caplog.text and CLIENT_SECRET not in response.text + caplog.text
    assert slack_of(http)["connected"] is False


def test_an_approval_without_every_scope_is_refused(serve, slack_sign_in):
    http = serve()
    slack_sign_in.scope = "channels:read,channels:history"

    response = finish(http, slack_sign_in.approve(), start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    assert slack_of(http)["connected"] is False


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("no route to slack.com"), httpx.Response(503, text=SECRET_REPLY),
    httpx.Response(302, headers={"location": "https://evil.example"}), httpx.Response(200, text="not json"),
    httpx.Response(200, json={"ok": False, "error": "ratelimited"}),
])
def test_a_slack_that_cannot_be_reached_is_unavailable(serve, slack_sign_in, failure, caplog):
    http = serve()
    state = start(http)
    slack_sign_in.fail = failure

    with caplog.at_level(logging.DEBUG):
        response = finish(http, slack_sign_in.approve(), state)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "connector_unavailable")
    assert SECRET_REPLY not in response.text + caplog.text and "evil.example" not in response.text


def test_slack_has_no_sites_routes(serve, slack_sign_in):
    http = serve()
    connect(http, slack_sign_in)

    listed = http.get("/connectors/slack/sites", headers=ALICE)
    chosen = http.put("/connectors/slack/site", json={"id": "T01"}, headers=ALICE)

    assert (listed.status_code, listed.json()["error"]["code"]) == (404, "connector_not_found")
    assert (chosen.status_code, chosen.json()["error"]["code"]) == (404, "connector_not_found")


def test_a_typed_token_is_no_longer_accepted(serve, slack_sign_in):
    token = "xoxb-" + os.urandom(12).hex()

    response = serve().put("/connectors/slack/credentials", json={"credentials": {"token": token}}, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "connector_uses_oauth")
    assert token not in response.text and slack_sign_in.requests == []


# --- Using it ----------------------------------------------------------------------------


def test_a_question_is_answered_with_the_approved_users_token(serve, slack_sign_in, service):
    first = next(iter(service.workspaces))
    service.seed(first, "C0ALICE01", "Demo moved to Friday")
    http = serve(
        decision("use", operation="read_channel", arguments={"channel": "C0ALICE01", "limit": 20}),
        decision("answer", answer="The demo moved to Friday."),
    )
    connect(http, slack_sign_in)

    body = http.post("/ask", json={"question": "What did the team say?"}, headers=ALICE).json()

    assert body["connector_reads"][0]["summary"] == "Read 1 message in Slack channel C0ALICE01"
    assert {host for _, host, _ in slack_sign_in.calls()} == {"slack.com"}
    bearer = slack_sign_in.requests[-1].headers["authorization"].removeprefix("Bearer ")
    assert bearer in slack_sign_in.tokens()


def test_a_message_is_posted_only_after_confirmation(serve, slack_sign_in, service):
    http = serve(decision("use", operation="post_message", arguments=POST))
    connect(http, slack_sign_in)
    action = http.post("/ask", json={"question": "Post the stand-up."}, headers=ALICE).json()["proposed_action"]
    posts = lambda: [r for r in slack_sign_in.requests if r.url.path == "/api/chat.postMessage"]  # noqa: E731

    assert action["status"] == "pending" and posts() == []

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert done["status"] == "done" and len(posts()) == 1


def test_without_token_rotation_nothing_is_ever_renewed(serve, slack_sign_in, clock):
    http = serve(decision("use", operation="list_channels", arguments={"limit": 5}), decision("answer", answer="One."))
    connect(http, slack_sign_in)
    clock["now"] += 10 * 365 * 24 * 3600

    assert http.post("/ask", json={"question": "Which channels?"}, headers=ALICE).json()["connector_reads"]
    assert len([r for r in slack_sign_in.requests if r.url.path == "/api/oauth.v2.access"]) == 1


def test_with_token_rotation_a_token_about_to_run_out_is_renewed_and_kept(serve, slack_sign_in, clock):
    slack_sign_in.rotation = True
    http = serve(
        decision("use", operation="list_channels", arguments={"limit": 5}), decision("answer", answer="One."),
        decision("use", operation="list_channels", arguments={"limit": 5}), decision("answer", answer="One."),
    )
    connect(http, slack_sign_in)
    first_refresh = next(iter(slack_sign_in.refresh))
    clock["now"] += 43200

    assert http.post("/ask", json={"question": "Which channels?"}, headers=ALICE).json()["connector_reads"]
    assert first_refresh not in slack_sign_in.refresh
    assert http.post("/ask", json={"question": "Again?"}, headers=ALICE).json()["connector_reads"]
    assert len([r for r in slack_sign_in.requests if r.url.path == "/api/oauth.v2.access"]) == 2


def test_when_slack_no_longer_renews_the_user_is_not_connected_and_actions_are_cancelled(serve, slack_sign_in, clock):
    slack_sign_in.rotation = True
    http = serve(decision("use", operation="post_message", arguments=POST))
    connect(http, slack_sign_in)
    action = http.post("/ask", json={"question": "Post it."}, headers=ALICE).json()["proposed_action"]
    clock["now"] += 43200
    slack_sign_in.withdrawn = True

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert (done["status"], done["result"]["code"]) == ("failed", "connector_not_connected")
    assert slack_of(http)["connected"] is False


def test_connecting_another_workspace_cancels_what_was_proposed_for_the_first(serve, slack_sign_in):
    http = serve(decision("use", operation="post_message", arguments=POST))
    connect(http, slack_sign_in)
    action = http.post("/ask", json={"question": "Post it."}, headers=ALICE).json()["proposed_action"]

    body = connect(http, slack_sign_in, name="bob")

    assert body["connector"]["account"] == "bob in Bob's class"
    assert http.get(f"/actions/{action['id']}", headers=ALICE).json()["status"] == "cancelled"


def test_disconnecting_forgets_the_token(serve, slack_sign_in, app_sessions):
    http = serve()
    connect(http, slack_sign_in)

    assert http.delete("/connectors/slack/credentials", headers=ALICE).status_code == 204

    with app_sessions() as session:
        assert session.execute(text("SELECT count(*) FROM connector_credentials")).scalar_one() == 0


# --- Settings -----------------------------------------------------------------------------


def settings(**changes):
    return {
        "AIPM_CONNECTORS": "slack", "AIPM_CONNECTOR_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
        "AIPM_SLACK_OAUTH_CLIENT_ID": CLIENT_ID, "AIPM_SLACK_OAUTH_CLIENT_SECRET": CLIENT_SECRET,
        "AIPM_AUTH_LINK_BASE_URL": PAGE + "/sign-in/verify", **changes,
    }


def test_the_settings_switch_slack_on_with_slacks_sign_in():
    slack = from_env(settings()).get("slack")

    assert (slack.auth, slack.fields) == ("oauth", ())
    assert slack.oauth.client.redirect_uri == CALLBACK
    assert CLIENT_SECRET not in repr(slack.oauth.client)


@pytest.mark.parametrize("missing", ["AIPM_SLACK_OAUTH_CLIENT_ID", "AIPM_SLACK_OAUTH_CLIENT_SECRET", "AIPM_AUTH_LINK_BASE_URL"])
def test_slack_without_its_registration_does_not_start(missing):
    with pytest.raises(ConnectorConfigurationError) as refused:
        from_env(settings(**{missing: " "}))

    assert missing in str(refused.value)
    assert CLIENT_SECRET not in str(refused.value) and CLIENT_ID not in str(refused.value)


@pytest.mark.parametrize("pasted", ["cd /somewhere\npbpaste | tool set NAME", "two words"])
def test_a_setting_that_holds_something_pasted_by_mistake_does_not_start(pasted):
    with pytest.raises(ConnectorConfigurationError):
        from_env(settings(AIPM_SLACK_OAUTH_CLIENT_SECRET=pasted))


def test_a_refusal_is_not_repeated(slack_sign_in):
    oauth = SlackSignIn(SignInApp(CLIENT_ID, CLIENT_SECRET, CALLBACK), transport=slack_sign_in.transport)

    with pytest.raises(RejectedCredentials) as raised:
        oauth.exchange("unknown")

    assert SECRET_REPLY not in str(raised.value) and CLIENT_SECRET not in str(raised.value)
