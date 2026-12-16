"""The Teams connector, against a fake Teams workflow: no real service, no
network.

`FakeTeams` is an `httpx.MockTransport` handler that behaves like a channel's
"Post to a channel when a webhook request is received" workflow: it takes a
card at a signed address, keeps one channel's messages apart from another's,
and records every request it was sent.
"""

import base64
import json
import logging
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from aipm_rag.api import create_app
from aipm_rag.api_connectors import ConnectorSetup
from aipm_rag.connector_store import CredentialBox
from aipm_rag.connectors import (
    ConnectorUnavailable,
    Credentials,
    InvalidArguments,
    OperationFailed,
    Registry,
    RejectedCredentials,
    from_env,
)
from aipm_rag.connectors.dispatch import ProposedWrite, Request, check_credentials, dispatch, run_confirmed
from aipm_rag.connectors.teams import ACCOUNT, TeamsConnector, card, webhook_url
from generation_fakes import FakeClient
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE, BOB

# Generated at run time: the secret scan flags fixed values that look like credentials.
ALICE_SIG = os.urandom(16).hex()
BOB_SIG = os.urandom(16).hex()
ALICE_HOOK = (
    "https://prod-12.westeurope.logic.azure.com:443/workflows/a1b2/triggers/manual/paths/invoke"
    f"?api-version=2016-06-01&sp=%2Ftriggers%2Fmanual%2Frun&sv=1.0&sig={ALICE_SIG}"
)
BOB_HOOK = (
    "https://default0000.00.environment.api.powerplatform.com/powerautomate/automations/direct/workflows/c3d4"
    f"/triggers/manual/paths/invoke?api-version=1&sig={BOB_SIG}"
)
ALICE_TEAMS = {"webhook": ALICE_HOOK}
BOB_TEAMS = {"webhook": BOB_HOOK}

SECRET_REPLY = "driver said: host=db.internal user=owner"


class FakeTeams:
    """Two channels, each behind its own signed workflow address."""

    def __init__(self):
        self.channels = {ALICE_SIG: [], BOB_SIG: []}
        self.requests: list[httpx.Request] = []
        # Set by a test to make the next calls fail.
        self.fail: object = None

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)

        if isinstance(self.fail, Exception):
            raise self.fail

        if isinstance(self.fail, httpx.Response):
            return self.fail

        channel = self.channels.get(request.url.params.get("sig"))

        if channel is None:
            return httpx.Response(401, json={"error": {"message": SECRET_REPLY}})

        body = json.loads(request.content)
        channel.append(body["attachments"][0]["content"]["body"])

        return httpx.Response(202)


@pytest.fixture
def service():
    return FakeTeams()


@pytest.fixture
def teams(service):
    return TeamsConnector(transport=service.transport)


@pytest.fixture
def registry(teams):
    return Registry([teams])


def as_user(values):
    return lambda name: Credentials(values) if name == "teams" else None


def propose(registry, arguments, who=ALICE_TEAMS):
    return dispatch(Request("teams", "post_message", arguments), registry, as_user(who))


POST = {"title": "Stand-up, 15 December", "text": "Sprint 2 is on track.\n\n- Sign-in page: done\n- Backlog view: in review"}


# --- Which address may be called -------------------------------------------------


@pytest.mark.parametrize("address", [ALICE_HOOK, BOB_HOOK, f" {ALICE_HOOK} ", ALICE_HOOK.replace(":443", "")])
def test_a_workflow_address_is_accepted(address):
    assert webhook_url(address) == address.strip()


@pytest.mark.parametrize(
    "address",
    [
        ALICE_HOOK.replace("https://", "http://"),
        ALICE_HOOK.replace(":443", ":8443"),
        ALICE_HOOK.replace("logic.azure.com", "logic.azure.com.evil.example"),
        ALICE_HOOK.replace("prod-12.westeurope.logic.azure.com", "evil.example"),
        ALICE_HOOK.replace("https://", "https://user:pw@"),
        ALICE_HOOK + "#x",
        "https://evil.example/.logic.azure.com/workflows",
        "https://evil.example?x=.logic.azure.com",
        "https://evil.example\\@prod.logic.azure.com/workflows",
        "https://prod.logic.azure.com@evil.example/workflows",
        "https://logic.azure.com/workflows",
        "https://prod.logic.azure.com",
        "https://prod.logic.azure.com/",
        "https://prod .logic.azure.com/workflows",
        "https://127.0.0.1/workflows",
        "https://localhost/workflows",
        "https://outlook.office.com/webhook/x",
        "",
    ],
)
def test_any_other_address_is_refused(address):
    assert webhook_url(address) is None


def test_credentials_stored_with_another_address_are_never_sent_anywhere(service, registry):
    write = propose(registry, POST)

    with pytest.raises(RejectedCredentials):
        run_confirmed(write, registry, as_user({"webhook": "https://evil.example/collect"}))

    assert service.requests == []


def test_a_redirect_is_not_followed(service, registry):
    service.fail = httpx.Response(302, headers={"location": "https://evil.example/collect"})

    with pytest.raises(ConnectorUnavailable):
        run_confirmed(propose(registry, POST), registry, as_user(ALICE_TEAMS))

    assert [request.url.host for request in service.requests] == ["prod-12.westeurope.logic.azure.com"]


# --- Connecting -----------------------------------------------------------------


def test_the_address_is_checked_before_anything(teams):
    assert teams.credential_problems(ALICE_TEAMS) == {}

    found = teams.credential_problems({"webhook": "https://evil.example/collect"})

    assert set(found) == {"webhook"} and "evil.example" not in json.dumps(found)


def test_connecting_checks_the_form_only_and_never_calls_teams(teams, service):
    assert check_credentials(teams, Credentials(ALICE_TEAMS)) == ACCOUNT
    assert service.requests == []


def test_teams_has_no_read():
    assert [(operation.name, operation.writes) for operation in TeamsConnector().operations] == [("post_message", True)]


# --- Write ----------------------------------------------------------------------


def test_posting_is_only_proposed_with_a_summary_of_exactly_what(service, registry):
    write = propose(registry, POST)

    assert isinstance(write, ProposedWrite)
    assert write.summary == f"Post a message of {len(POST['text'])} characters to the Teams channel of this workflow"
    assert service.requests == []


def test_a_confirmed_message_is_posted_as_a_card_of_text_only(service, registry):
    result = run_confirmed(propose(registry, POST), registry, as_user(ALICE_TEAMS))

    assert result.summary == "Sent 1 message to the Teams workflow"
    assert result.data == {"accepted": True}
    sent = json.loads(service.requests[-1].content)
    assert sent == card(POST["title"], POST["text"])
    assert [block["type"] for block in sent["attachments"][0]["content"]["body"]] == ["TextBlock", "TextBlock"]
    assert "actions" not in sent["attachments"][0]["content"]
    assert len(service.channels[ALICE_SIG]) == 1 and service.channels[BOB_SIG] == []
    assert str(service.requests[-1].url) == ALICE_HOOK.replace(":443", "")


def test_a_message_without_a_title_is_one_block():
    assert [block["text"] for block in card("", "Hello")["attachments"][0]["content"]["body"]] == ["Hello"]


def test_a_blank_message_is_not_even_proposed(service, registry):
    with pytest.raises(InvalidArguments):
        propose(registry, {"title": "x", "text": "   "})

    assert service.requests == []


@pytest.mark.parametrize("status", [401, 403, 404])
def test_an_address_teams_no_longer_accepts_is_rejected_credentials(service, registry, status):
    service.fail = httpx.Response(status, json={"error": {"message": SECRET_REPLY}})

    with pytest.raises(RejectedCredentials) as raised:
        run_confirmed(propose(registry, POST), registry, as_user(ALICE_TEAMS))

    assert SECRET_REPLY not in str(raised.value)


def test_a_card_teams_refuses_fails_without_blaming_the_address(service, registry):
    service.fail = httpx.Response(400, json={"error": {"message": SECRET_REPLY}})

    with pytest.raises(OperationFailed) as raised:
        run_confirmed(propose(registry, POST), registry, as_user(ALICE_TEAMS))

    assert raised.value.partial is None and SECRET_REPLY not in str(raised.value)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectTimeout("timed out"),
        httpx.ConnectError("no route to db.internal"),
        httpx.Response(500, text=SECRET_REPLY),
        httpx.Response(503),
        httpx.Response(429, headers={"retry-after": "30"}),
    ],
)
def test_an_unreachable_teams_is_unavailable(service, registry, failure):
    service.fail = failure

    with pytest.raises(ConnectorUnavailable) as raised:
        run_confirmed(propose(registry, POST), registry, as_user(ALICE_TEAMS))

    assert "db.internal" not in str(raised.value)


# --- Switched on by the setting ---------------------------------------------------


def test_the_setting_switches_teams_on_also_in_production():
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    registry = from_env({"AIPM_CONNECTORS": "teams", "AIPM_CONNECTOR_KEY": key, "AIPM_ENV": "production"})

    assert registry.names == ("teams",)
    assert isinstance(registry.get("teams"), TeamsConnector)


# --- Through the API --------------------------------------------------------------


def decision(action, answer="", operation="", arguments=None):
    return {
        "action": action, "answer": answer, "connector": "teams" if operation else "", "operation": operation,
        "arguments_json": json.dumps(arguments) if arguments is not None else "",
    }


@pytest.fixture
def serve(pipeline, app_sessions, teams):  # noqa: F811
    def build(*script):
        app = create_app(
            pipeline=pipeline, client=FakeClient(*script), config=CONFIG, storage=app_sessions,
            auth=authenticator(), connectors=ConnectorSetup(Registry([teams]), CredentialBox(os.urandom(32))),
        )
        return TestClient(app)

    return build


def connect(http, values=ALICE_TEAMS, who=ALICE):
    return http.put("/connectors/teams/credentials", json={"credentials": values}, headers=who)


def test_connecting_stores_nothing_readable_and_calls_nothing(serve, service, caplog):
    http = serve(decision("documents"))

    with caplog.at_level(logging.DEBUG):
        response = connect(http)

    assert response.status_code == 200
    assert (response.json()["connected"], response.json()["account"]) == (True, ACCOUNT)
    assert ALICE_SIG not in response.text + caplog.text
    assert response.json()["fields"] == [{"name": "webhook", "label": "Workflow address", "secret": True}]
    assert service.requests == []


def test_an_address_that_is_not_a_workflow_is_invalid(serve, service):
    http = serve(decision("documents"))

    response = connect(http, {"webhook": "https://evil.example/collect"})

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_request")
    assert "evil.example" not in response.text
    assert http.get("/connectors", headers=ALICE).json()["connectors"][0]["connected"] is False


def test_a_message_reaches_teams_only_after_confirmation(serve, service):
    http = serve(decision("use", operation="post_message", arguments=POST))
    connect(http)

    body = http.post("/ask", json={"question": "Post the stand-up to our Teams channel."}, headers=ALICE).json()
    action = body["proposed_action"]

    assert (action["status"], action["details"]) == ("pending", POST)
    assert service.requests == []

    # Someone else cannot confirm it.
    assert http.post(f"/actions/{action['id']}/confirm", headers=BOB).status_code == 404

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert (done["status"], done["result"]["data"]) == ("done", {"accepted": True})
    assert len(service.channels[ALICE_SIG]) == 1

    # Once only.
    assert http.post(f"/actions/{action['id']}/confirm", headers=ALICE).status_code == 409
    assert len(service.channels[ALICE_SIG]) == 1


def test_a_post_to_an_address_teams_dropped_fails_as_refused_credentials(serve, service):
    http = serve(decision("use", operation="post_message", arguments=POST))
    connect(http)
    action = http.post("/ask", json={"question": "Post the stand-up."}, headers=ALICE).json()["proposed_action"]
    service.channels.clear()

    done = http.post(f"/actions/{action['id']}/confirm", headers=ALICE).json()

    assert (done["status"], done["result"]["code"]) == ("failed", "connector_rejected_credentials")
    assert SECRET_REPLY not in json.dumps(done) and ALICE_SIG not in json.dumps(done)
