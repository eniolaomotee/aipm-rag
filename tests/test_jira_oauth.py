"""Connecting Jira on Atlassian's own sign-in page, against a fake Atlassian:
no real service, no network.

`FakeAtlassian` behaves like the three addresses the server calls: the token
endpoint, the list of sites an approval reaches, and the API gateway (which
it answers with `FakeJira`, the same fake the connector's own tests use).
"""

import base64
import json
import logging
import os
import uuid
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from aipm_rag.api import create_app
from aipm_rag.api_connectors import ConnectorSetup, return_path
from aipm_rag.connector_store import CredentialBox
from aipm_rag.connectors import ConnectorConfigurationError, Registry, from_env
from aipm_rag.connectors.atlassian_oauth import SCOPES, AtlassianOAuth, OAuthClient
from aipm_rag.connectors.jira import JiraConnector
from generation_fakes import FakeClient
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE, BOB
from test_jira_connector import ALICE_TOKEN, BOB_TOKEN, CREATE, SECRET_REPLY, FakeJira, decision

# Generated at run time: the secret scan flags fixed values that look like credentials.
CLIENT_ID = "client-" + os.urandom(6).hex()
CLIENT_SECRET = "secret-" + os.urandom(12).hex()
PAGE = "https://assistant.example"
ALICE_SITE_ID = str(uuid.uuid4())
OTHER_SITE_ID = str(uuid.uuid4())
JIRA_SCOPES = ["read:jira-work", "write:jira-work", "read:jira-user"]


class FakeAtlassian:
    """Codes are handed out by `approve`, as Atlassian's page would after the
    user agrees. Tokens are random; a refresh token works once."""

    def __init__(self, jira: FakeJira):
        self.jira = jira
        self.requests: list[httpx.Request] = []
        self.codes: dict[str, str] = {}
        self.refresh: dict[str, str] = {}
        self.access: dict[str, str] = {}
        self.sites = {"alice": [{"id": ALICE_SITE_ID, "name": "Alice team", "url": "https://alice-team.atlassian.net",
                                 "scopes": JIRA_SCOPES, "avatarUrl": "https://x.example/a.png"}]}
        # What the gateway reaches for each site id. The second is not in `sites` until a test adds it.
        self.gateway = {
            ALICE_SITE_ID: ("alice-team.atlassian.net", "alice@school.example", ALICE_TOKEN),
            OTHER_SITE_ID: ("bob-team.atlassian.net", "bob@school.example", BOB_TOKEN),
        }
        self.lasts = 3600
        self.fail: object = None
        self.withdrawn = False

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)

    def approve(self, who="alice") -> str:
        code = "code-" + os.urandom(8).hex()
        self.codes[code] = who
        return code

    def _issue(self, who):
        access, refresh = "access-" + os.urandom(8).hex(), "refresh-" + os.urandom(8).hex()
        self.access[access], self.refresh[refresh] = who, who
        return httpx.Response(200, json={"access_token": access, "refresh_token": refresh,
                                         "expires_in": self.lasts, "scope": " ".join(SCOPES)})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)

        if isinstance(self.fail, Exception):
            raise self.fail

        if isinstance(self.fail, httpx.Response):
            return self.fail

        host, path = request.url.host, request.url.path

        if (host, path) == ("auth.atlassian.com", "/oauth/token"):
            body = json.loads(request.content)

            if (body.get("client_id"), body.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
                return httpx.Response(401, json={"error": "access_denied", "error_description": SECRET_REPLY})

            if body["grant_type"] == "authorization_code":
                who = self.codes.pop(body.get("code"), None)

                if who is None or body.get("redirect_uri") != PAGE + "/connectors/jira/callback":
                    return httpx.Response(400, json={"error": "invalid_grant", "error_description": SECRET_REPLY})

                return self._issue(who)

            who = None if self.withdrawn else self.refresh.pop(body.get("refresh_token"), None)

            if who is None:
                return httpx.Response(403, json={"error": "invalid_grant", "error_description": SECRET_REPLY})

            return self._issue(who)

        who = self.access.get(request.headers.get("authorization", "").removeprefix("Bearer "))

        if host != "api.atlassian.com" or who is None:
            return httpx.Response(401, json={"message": SECRET_REPLY})

        if path == "/oauth/token/accessible-resources":
            return httpx.Response(200, json=self.sites[who])

        parts = path.split("/")
        reached = {site["id"] for site in self.sites[who]}

        if parts[:3] != ["", "ex", "jira"] or parts[3] not in reached or parts[3] not in self.gateway:
            return httpx.Response(404, json={"message": SECRET_REPLY})

        # The gateway: the same request, as the site itself would receive it.
        prefix = f"/ex/jira/{parts[3]}"
        site, email, token = self.gateway[parts[3]]
        inner = httpx.Request(
            request.method, f"https://{site}{path.removeprefix(prefix)}", params=request.url.params,
            content=request.content,
            headers={"authorization": "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()},
        )

        return self.jira.handle(inner)

    def calls(self):
        return [(r.method, r.url.host, r.url.path) for r in self.requests]


@pytest.fixture
def service():
    return FakeJira()


@pytest.fixture
def atlassian(service):
    return FakeAtlassian(service)


@pytest.fixture
def clock():
    return {"now": 1_800_000_000.0}


@pytest.fixture
def jira(atlassian, clock):
    client = OAuthClient(CLIENT_ID, CLIENT_SECRET, PAGE + "/connectors/jira/callback")
    oauth = AtlassianOAuth(client, transport=atlassian.transport, clock=lambda: clock["now"])

    return JiraConnector(transport=atlassian.transport, oauth=oauth)


@pytest.fixture
def serve(pipeline, app_sessions, jira):  # noqa: F811
    def build(*script):
        app = create_app(
            pipeline=pipeline, client=FakeClient(*script), config=CONFIG, storage=app_sessions,
            auth=authenticator(), connectors=ConnectorSetup(Registry([jira]), CredentialBox(os.urandom(32))),
        )
        return TestClient(app)

    return build


def start(http, who=ALICE, body=None):
    response = http.post("/connectors/jira/oauth/start", json=body, headers=who) if body is not None else \
        http.post("/connectors/jira/oauth/start", headers=who)
    assert response.status_code == 200, response.text
    return parse_qs(urlsplit(response.json()["authorize_url"]).query)["state"][0]


def finish(http, code, state, who=ALICE):
    return http.post("/connectors/jira/oauth/callback", json={"code": code, "state": state}, headers=who)


def connect(http, atlassian, who=ALICE):
    response = finish(http, atlassian.approve(), start(http, who), who)
    assert response.status_code == 200, response.text
    return response.json()


def jira_of(http, who=ALICE):
    return http.get("/connectors", headers=who).json()["connectors"][0]


# --- Starting -------------------------------------------------------------------------


def test_jira_is_offered_as_a_sign_in_with_no_fields(serve):
    body = jira_of(serve())

    assert (body["auth"], body["fields"], body["connected"], body["site"]) == ("oauth", [], False, None)


def test_starting_gives_atlassians_own_address_with_this_applications_details(serve, atlassian):
    http = serve()

    response = http.post("/connectors/jira/oauth/start", headers=ALICE)
    address = urlsplit(response.json()["authorize_url"])
    query = {name: values[0] for name, values in parse_qs(address.query).items()}

    assert (address.scheme, address.netloc, address.path) == ("https", "auth.atlassian.com", "/authorize")
    assert query["audience"] == "api.atlassian.com" and query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID and query["prompt"] == "consent"
    assert query["redirect_uri"] == PAGE + "/connectors/jira/callback"
    assert query["scope"].split() == ["read:jira-work", "write:jira-work", "read:jira-user", "offline_access"]
    assert len(query["state"]) >= 40
    assert CLIENT_SECRET not in response.text
    assert response.json()["expires_at"].endswith("Z")
    # Nothing is asked of Atlassian until the user comes back.
    assert atlassian.requests == []


def test_the_state_is_stored_only_as_a_hash(serve, app_sessions):
    state = start(serve())

    with app_sessions() as session:
        stored = session.execute(text("SELECT state_hash FROM connector_oauth_states")).scalars().all()

    assert len(stored) == 1 and stored[0] != state and len(stored[0]) == 64


@pytest.mark.parametrize("path", ["/schedule", "/account?tab=connections", "/a/b-c_d"])
def test_a_path_on_this_site_is_accepted_to_return_to(path):
    assert return_path(path) == path


@pytest.mark.parametrize("path", [
    "https://evil.example", "//evil.example", "/\\evil.example", "schedule", "/a//b", "/a b", "/a\nb", "", "/" + "a" * 200,
])
def test_anything_else_is_refused_to_return_to(serve, path):
    with pytest.raises(ValueError):
        return_path(path)

    response = serve().post("/connectors/jira/oauth/start", json={"return_to": path}, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_request")


def test_starting_is_limited_per_user(serve):
    http = serve()

    answers = [http.post("/connectors/jira/oauth/start", headers=ALICE).status_code for _ in range(11)]

    assert answers == [200] * 10 + [429]
    assert http.post("/connectors/jira/oauth/start", headers=BOB).status_code == 200


def test_a_connector_that_takes_typed_credentials_has_no_sign_in(pipeline, app_sessions):  # noqa: F811
    typed = JiraConnector(transport=FakeJira().transport)
    http = TestClient(create_app(
        pipeline=pipeline, client=FakeClient(), config=CONFIG, storage=app_sessions, auth=authenticator(),
        connectors=ConnectorSetup(Registry([typed]), CredentialBox(os.urandom(32))),
    ))

    for call in (
        lambda: http.post("/connectors/jira/oauth/start", headers=ALICE),
        lambda: http.post("/connectors/jira/oauth/callback", json={"code": "c", "state": "s"}, headers=ALICE),
        lambda: http.get("/connectors/jira/sites", headers=ALICE),
        lambda: http.put("/connectors/jira/site", json={"id": ALICE_SITE_ID}, headers=ALICE),
    ):
        response = call()
        assert (response.status_code, response.json()["error"]["code"]) == (409, "connector_uses_credentials")

    assert http.post("/connectors/nothing/oauth/start", headers=ALICE).status_code == 404


def test_every_route_needs_a_signed_in_user(serve):
    http = serve()

    assert http.post("/connectors/jira/oauth/start").status_code == 401
    assert http.post("/connectors/jira/oauth/callback", json={"code": "c", "state": "s"}).status_code == 401
    assert http.get("/connectors/jira/sites").status_code == 401
    assert http.put("/connectors/jira/site", json={"id": ALICE_SITE_ID}).status_code == 401


# --- Coming back ----------------------------------------------------------------------


def test_coming_back_connects_the_one_site_and_shows_no_token(serve, atlassian, app_sessions, caplog):
    http = serve()

    with caplog.at_level(logging.DEBUG):
        state = start(http, body={"return_to": "/schedule"})
        code = atlassian.approve()
        response = finish(http, code, state)

    body = response.json()

    assert response.status_code == 200
    assert body["return_to"] == "/schedule"
    assert body["connector"]["connected"] is True and body["connector"]["account"] == "Alice Student"
    assert body["connector"]["site"] == {"id": ALICE_SITE_ID, "name": "Alice team", "url": "https://alice-team.atlassian.net"}
    assert jira_of(http)["site"]["id"] == ALICE_SITE_ID

    with app_sessions() as session:
        sealed = session.execute(text("SELECT sealed FROM connector_credentials")).scalars().all()

    secrets = [code, state, CLIENT_SECRET, *atlassian.access, *atlassian.refresh]

    for secret in secrets:
        assert secret not in response.text + caplog.text + "".join(sealed)


def test_the_same_code_and_state_work_once_and_the_page_can_tell(serve, atlassian):
    http = serve()
    state, code = start(http), atlassian.approve()

    assert finish(http, code, state).status_code == 200
    asked = len(atlassian.requests)
    again = finish(http, code, state)

    assert (again.status_code, again.json()["error"]["code"]) == (422, "oauth_state_invalid")
    # Atlassian is not asked a second time, and the first connection stands.
    assert len(atlassian.requests) == asked
    assert jira_of(http)["connected"] is True


def test_a_state_that_was_never_issued_is_refused_before_atlassian_is_asked(serve, atlassian):
    http = serve()

    response = finish(http, atlassian.approve(), "made-up-" + os.urandom(8).hex())

    assert (response.status_code, response.json()["error"]["code"]) == (422, "oauth_state_invalid")
    assert atlassian.requests == []


def test_one_users_state_does_not_work_for_another(serve, atlassian):
    http = serve()
    state = start(http, ALICE)

    response = finish(http, atlassian.approve(), state, BOB)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "oauth_state_invalid")
    assert atlassian.requests == []
    assert jira_of(http, BOB)["connected"] is False
    # Bob's attempt did not use Alice's state up.
    assert finish(http, atlassian.approve(), state, ALICE).status_code == 200


def test_a_state_older_than_ten_minutes_is_refused(serve, atlassian, app_sessions):
    http = serve()
    state = start(http)

    with app_sessions.begin() as session:
        session.execute(text("UPDATE connector_oauth_states SET expires_at = now() - interval '1 second'"))

    response = finish(http, atlassian.approve(), state)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "oauth_state_invalid")
    assert atlassian.requests == []


def test_an_expired_session_does_not_use_the_state_up(serve, atlassian):
    http = serve()
    state, code = start(http), atlassian.approve()

    assert http.post("/connectors/jira/oauth/callback", json={"code": code, "state": state}).status_code == 401
    assert finish(http, code, state).status_code == 200


def test_a_code_atlassian_does_not_know_is_refused_and_nothing_is_stored(serve, atlassian, caplog):
    http = serve()

    with caplog.at_level(logging.DEBUG):
        response = finish(http, "not-a-code-" + os.urandom(8).hex(), start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    assert SECRET_REPLY not in response.text + caplog.text and CLIENT_SECRET not in response.text + caplog.text
    assert jira_of(http)["connected"] is False


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("no route to auth.atlassian.com"), httpx.Response(503, text=SECRET_REPLY),
    httpx.Response(302, headers={"location": "https://evil.example"}), httpx.Response(200, text="not json"),
])
def test_an_atlassian_that_cannot_be_reached_is_unavailable(serve, atlassian, failure, caplog):
    http = serve()
    state = start(http)
    atlassian.fail = failure

    with caplog.at_level(logging.DEBUG):
        response = finish(http, atlassian.approve(), state)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "connector_unavailable")
    assert SECRET_REPLY not in response.text + caplog.text and "evil.example" not in response.text
    assert all(request.url.host != "evil.example" for request in atlassian.requests)


def test_an_account_with_no_jira_site_is_refused(serve, atlassian):
    http = serve()
    atlassian.sites["alice"] = [{"id": OTHER_SITE_ID, "name": "Wiki", "url": "https://wiki.atlassian.net",
                                 "scopes": ["read:confluence-content.all"]}]

    response = finish(http, atlassian.approve(), start(http))

    assert (response.status_code, response.json()["error"]["code"]) == (422, "connector_rejected_credentials")
    assert jira_of(http)["connected"] is False


@pytest.mark.parametrize("field,value", [("code", ""), ("state", ""), ("code", "c" * 2001), ("state", "s" * 2001)])
def test_a_code_or_state_of_the_wrong_size_is_invalid(serve, atlassian, field, value):
    response = serve().post(
        "/connectors/jira/oauth/callback", json={"code": "c", "state": "s", field: value}, headers=ALICE
    )

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_request")
    assert atlassian.requests == []


# --- Several sites ---------------------------------------------------------------------


def two_sites(atlassian):
    atlassian.sites["alice"].append({"id": OTHER_SITE_ID, "name": "Other team", "url": "https://bob-team.atlassian.net",
                                     "scopes": JIRA_SCOPES})


def test_with_several_sites_nothing_is_connected_until_one_is_chosen(serve, atlassian):
    http = serve()
    two_sites(atlassian)

    body = finish(http, atlassian.approve(), start(http)).json()

    assert (body["connector"]["connected"], body["connector"]["site"]) == (False, None)
    assert [site["name"] for site in http.get("/connectors/jira/sites", headers=ALICE).json()["sites"]] == \
        ["Alice team", "Other team"]
    assert set(http.get("/connectors/jira/sites", headers=ALICE).json()["sites"][0]) == {"id", "name", "url"}

    chosen = http.put("/connectors/jira/site", json={"id": ALICE_SITE_ID}, headers=ALICE)

    assert chosen.status_code == 200
    assert (chosen.json()["connected"], chosen.json()["site"]["id"], chosen.json()["account"]) == \
        (True, ALICE_SITE_ID, "Alice Student")


def test_a_site_the_account_does_not_reach_cannot_be_chosen(serve, atlassian):
    http = serve()
    two_sites(atlassian)
    finish(http, atlassian.approve(), start(http))

    response = http.put("/connectors/jira/site", json={"id": str(uuid.uuid4())}, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_request")
    assert jira_of(http)["connected"] is False


def test_sites_are_only_for_someone_who_has_approved(serve, atlassian):
    http = serve()

    listed = http.get("/connectors/jira/sites", headers=ALICE)
    chosen = http.put("/connectors/jira/site", json={"id": ALICE_SITE_ID}, headers=ALICE)

    assert (listed.status_code, listed.json()["error"]["code"]) == (409, "connector_not_connected")
    assert (chosen.status_code, chosen.json()["error"]["code"]) == (409, "connector_not_connected")
    assert atlassian.requests == []


def test_one_users_approval_shows_another_nothing(serve, atlassian):
    http = serve()
    connect(http, atlassian)

    assert http.get("/connectors/jira/sites", headers=BOB).status_code == 409
    assert jira_of(http, BOB)["connected"] is False


# --- Using it ----------------------------------------------------------------------------


def test_a_question_is_answered_through_the_gateway_for_the_chosen_site(serve, atlassian, service):
    service.seed("alice-team.atlassian.net", "Write the charter", "Plan sprint 1")
    http = serve(
        decision("use", operation="list_issues", arguments={"project": "DEMO", "status": "open", "limit": 20}),
        decision("answer", answer="Two issues are open."),
    )
    connect(http, atlassian)

    body = http.post("/ask", json={"question": "What is open in my DEMO project?"}, headers=ALICE).json()

    assert body["connector_reads"][0]["summary"] == "Listed 2 open issues in Jira project DEMO"
    # Only Atlassian's own two hosts were ever called, the site only through the gateway.
    assert {host for _, host, _ in atlassian.calls()} == {"auth.atlassian.com", "api.atlassian.com"}
    assert ("POST", "api.atlassian.com", f"/ex/jira/{ALICE_SITE_ID}/rest/api/3/search/jql") in atlassian.calls()


def test_confirmed_issues_are_created_and_link_to_the_users_own_site(serve, atlassian, service):
    http = serve(decision("use", operation="create_issues", arguments=CREATE))
    connect(http, atlassian)
    action = http.post("/ask", json={"question": "Create these in DEMO."}, headers=ALICE).json()["proposed_action"]

    assert service.issues["alice-team.atlassian.net"] == []

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert done["status"] == "done" and len(service.issues["alice-team.atlassian.net"]) == 3
    assert done["result"]["data"][0]["url"] == "https://alice-team.atlassian.net/browse/DEMO-1"


def test_access_about_to_run_out_is_renewed_and_the_new_tokens_are_kept(serve, atlassian, clock):
    http = serve(
        decision("use", operation="list_projects", arguments={"limit": 20}), decision("answer", answer="One."),
        decision("use", operation="list_projects", arguments={"limit": 20}), decision("answer", answer="One."),
    )
    connect(http, atlassian)
    first_refresh = next(iter(atlassian.refresh))
    clock["now"] += 3600

    assert http.post("/ask", json={"question": "Which Jira projects do I have?"}, headers=ALICE).json()["connector_reads"]

    renewals = [r for r in atlassian.requests if r.url.path == "/oauth/token" and b"refresh_token" in r.content]

    assert len(renewals) == 1 and first_refresh not in atlassian.refresh
    # The replaced refresh token was stored: the next question needs no renewal, and works.
    assert http.post("/ask", json={"question": "And again, my Jira projects?"}, headers=ALICE).json()["connector_reads"]
    assert len([r for r in atlassian.requests if r.url.path == "/oauth/token"]) == 2


def test_when_atlassian_no_longer_renews_the_user_is_not_connected_and_actions_are_cancelled(serve, atlassian, clock):
    http = serve(decision("use", operation="create_issues", arguments=CREATE), decision("documents"))
    connect(http, atlassian)
    action = http.post("/ask", json={"question": "Create these in DEMO."}, headers=ALICE).json()["proposed_action"]
    clock["now"] += 3600
    atlassian.withdrawn = True

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert (done["status"], done["result"]["code"]) == ("failed", "connector_not_connected")
    assert jira_of(http)["connected"] is False
    assert SECRET_REPLY not in json.dumps(done)


def test_disconnecting_forgets_the_tokens_and_an_unchosen_approval(serve, atlassian, app_sessions):
    http = serve()
    connect(http, atlassian)
    two_sites(atlassian)
    finish(http, atlassian.approve(), start(http))

    assert http.delete("/connectors/jira/credentials", headers=ALICE).status_code == 204

    with app_sessions() as session:
        assert session.execute(text("SELECT count(*) FROM connector_credentials")).scalar_one() == 0

    assert http.get("/connectors/jira/sites", headers=ALICE).status_code == 409


def test_choosing_another_site_cancels_what_was_proposed_for_the_first(serve, atlassian):
    http = serve(decision("use", operation="create_issues", arguments=CREATE))
    connect(http, atlassian)
    action = http.post("/ask", json={"question": "Create these in DEMO."}, headers=ALICE).json()["proposed_action"]
    two_sites(atlassian)

    chosen = http.put("/connectors/jira/site", json={"id": OTHER_SITE_ID}, headers=ALICE)

    assert (chosen.status_code, chosen.json()["site"]["id"]) == (200, OTHER_SITE_ID)
    assert http.get(f"/actions/{action['id']}", headers=ALICE).json()["status"] == "cancelled"
    assert http.post(f"/actions/{action['id']}/confirm", headers=ALICE).status_code == 409


def test_a_site_that_cannot_be_checked_changes_nothing(serve, atlassian):
    http = serve(decision("use", operation="create_issues", arguments=CREATE))
    connect(http, atlassian)
    action = http.post("/ask", json={"question": "Create these in DEMO."}, headers=ALICE).json()["proposed_action"]
    two_sites(atlassian)
    del atlassian.gateway[OTHER_SITE_ID]

    response = http.put("/connectors/jira/site", json={"id": OTHER_SITE_ID}, headers=ALICE)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "connector_unavailable")
    assert http.get(f"/actions/{action['id']}", headers=ALICE).json()["status"] == "pending"
    assert jira_of(http)["site"]["id"] == ALICE_SITE_ID


# --- No more typed tokens -----------------------------------------------------------------


def test_a_typed_token_is_no_longer_accepted(serve, atlassian):
    response = serve().put(
        "/connectors/jira/credentials",
        json={"credentials": {"site": "https://alice-team.atlassian.net", "email": "alice@school.example", "token": ALICE_TOKEN}},
        headers=ALICE,
    )

    assert (response.status_code, response.json()["error"]["code"]) == (409, "connector_uses_oauth")
    assert ALICE_TOKEN not in response.text and atlassian.requests == []


# --- Settings -----------------------------------------------------------------------------


def settings(**changes):
    return {
        "AIPM_CONNECTORS": "jira", "AIPM_CONNECTOR_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
        "AIPM_JIRA_OAUTH_CLIENT_ID": CLIENT_ID, "AIPM_JIRA_OAUTH_CLIENT_SECRET": CLIENT_SECRET,
        "AIPM_AUTH_LINK_BASE_URL": PAGE + "/", **changes,
    }


@pytest.mark.parametrize("page", [PAGE, PAGE + "/", PAGE + "/sign-in/verify", PAGE + "/sign-in/verify?x=1#y"])
def test_the_callback_is_at_the_top_of_the_site_whatever_page_the_setting_names(page):
    jira = from_env(settings(AIPM_AUTH_LINK_BASE_URL=page)).get("jira")

    assert jira.oauth.client.redirect_uri == PAGE + "/connectors/jira/callback"


@pytest.mark.parametrize("name", ["AIPM_JIRA_OAUTH_CLIENT_ID", "AIPM_JIRA_OAUTH_CLIENT_SECRET"])
@pytest.mark.parametrize("pasted", ["cd /somewhere\npbpaste | tool set NAME", "two words"])
def test_a_setting_that_holds_something_pasted_by_mistake_does_not_start(name, pasted):
    with pytest.raises(ConnectorConfigurationError) as refused:
        from_env(settings(**{name: pasted}))

    assert name in str(refused.value) and "pbpaste" not in str(refused.value)


def test_the_settings_switch_jira_on_with_atlassian_sign_in():
    jira = from_env(settings()).get("jira")

    assert (jira.auth, jira.fields) == ("oauth", ())
    assert jira.oauth.client.redirect_uri == PAGE + "/connectors/jira/callback"
    assert CLIENT_SECRET not in repr(jira.oauth.client)


@pytest.mark.parametrize("missing", ["AIPM_JIRA_OAUTH_CLIENT_ID", "AIPM_JIRA_OAUTH_CLIENT_SECRET", "AIPM_AUTH_LINK_BASE_URL"])
def test_jira_without_its_registration_does_not_start(missing):
    with pytest.raises(ConnectorConfigurationError) as refused:
        from_env(settings(**{missing: " "}))

    assert missing in str(refused.value)
    assert CLIENT_SECRET not in str(refused.value) and CLIENT_ID not in str(refused.value)
