"""The scheduler without sign-in (`POST /public/schedules`, `AIPM_PUBLIC_SCHEDULES`)."""

import pytest
from fastapi.testclient import TestClient

from aipm_rag import api_public
from aipm_rag.api import create_app
from aipm_rag.api_sign_in import AttemptLimiter
from aipm_rag.assistant import AssistantConfigurationError
from generation_fakes import FakeClient
from test_assistant import CONFIG, corpus, pipeline, read_only  # noqa: F401  (fixtures)
from test_auth import authenticator
from test_conversations import ALICE

PATH = api_public.PATH
BODY = api_public.EXAMPLE


@pytest.fixture
def serve(pipeline, app_sessions):  # noqa: F811
    def build(public=True, **options):
        app = create_app(
            pipeline=pipeline, client=FakeClient(), config=CONFIG, storage=app_sessions,
            auth=authenticator(), public_schedules=public, **options,
        )
        return TestClient(app)

    return build


# --- the setting ----------------------------------------------------------------------------


def test_it_is_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("AIPM_PUBLIC_SCHEDULES", raising=False)
    assert api_public.enabled() is False

    for value, expected in (("on", True), ("ON", True), ("off", False), ("0", False)):
        monkeypatch.setenv("AIPM_PUBLIC_SCHEDULES", value)
        assert api_public.enabled() is expected


def test_a_setting_that_is_neither_on_nor_off_stops_the_server(pipeline, app_sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_PUBLIC_SCHEDULES", "maybe")

    with pytest.raises(AssistantConfigurationError, match="AIPM_PUBLIC_SCHEDULES"):
        create_app(pipeline=pipeline, client=FakeClient(), config=CONFIG, storage=app_sessions, auth=authenticator())


def test_switched_off_the_address_is_like_any_other_and_needs_sign_in(serve):
    http = serve(public=False)

    assert http.post(PATH, json=BODY).status_code == 401
    assert http.post(PATH, json=BODY, headers=ALICE).status_code == 404
    assert "access-control-allow-origin" not in http.post(PATH, json=BODY).headers


# --- the answer -----------------------------------------------------------------------------


def test_anyone_gets_the_same_schedule_as_a_signed_in_user(serve):
    http = serve()
    open_answer = http.post(PATH, json=BODY)

    assert open_answer.status_code == 200
    assert open_answer.json() == http.post("/schedules", json=BODY, headers=ALICE).json()

    schedule = open_answer.json()["schedule"]
    assert schedule["duration_days"] == 19 and schedule["critical_path"] == ["A", "B", "D"]


def test_opening_the_address_says_what_to_send(serve):
    body = serve().get(PATH).json()

    assert body["example_request"] == BODY and "POST" in body["use"]


def test_a_mistake_is_refused_with_a_message_to_show(serve):
    loop = {**BODY, "tasks": [{"id": "A", "name": "a", "duration_days": 1, "depends_on": ["A"]}]}
    response = serve().post(PATH, json=loop)

    assert response.status_code == 422
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("invalid_schedule", 'Task "A" depends on itself.')


def test_a_body_that_is_not_json_or_is_too_large_is_refused(serve):
    http = serve()
    json_type = {"content-type": "application/json"}

    assert http.post(PATH, content=b"{not json", headers=json_type).status_code == 422

    large = http.post(PATH, content=b" " * (api_public.MAX_BODY_BYTES + 1), headers=json_type)
    assert large.status_code == 422 and large.json()["error"]["message"] == "The request is too large."


# --- what it does not open --------------------------------------------------------------------


@pytest.mark.parametrize(
    "method, path",
    [("POST", "/schedules"), ("POST", "/schedules/draft"), ("GET", "/saved-schedules"), ("POST", "/ask"),
     ("GET", "/me"), ("GET", "/public/schedules/x"), ("GET", "/public")],
)
def test_every_other_route_still_needs_sign_in(serve, method, path):
    assert serve().request(method, path, json={}).status_code == 401


def test_a_token_sent_to_it_is_neither_needed_nor_read(serve):
    assert serve().post(PATH, json=BODY, headers={"Authorization": "Bearer not-a-session"}).status_code == 200


# --- the limit --------------------------------------------------------------------------------


def test_one_address_is_limited_and_told_when_to_come_back(pipeline, app_sessions):  # noqa: F811
    app = create_app(
        pipeline=pipeline, client=FakeClient(), config=CONFIG, storage=app_sessions, auth=authenticator(),
        public_schedules=False,
    )
    api_public.register(app, AttemptLimiter(2, period_s=60))
    http = TestClient(app)
    # Registered by hand here, so the sign-in rule does not know the path: use a session.
    assert [http.post(PATH, json=BODY, headers=ALICE).status_code for _ in range(3)] == [200, 200, 429]

    refused = http.post(PATH, json=BODY, headers=ALICE)
    assert refused.json()["error"]["code"] == "rate_limited" and int(refused.headers["Retry-After"]) >= 1
    assert refused.headers["access-control-allow-origin"] == "*"


# --- from a page on another site ----------------------------------------------------------------


@pytest.mark.parametrize("cors", [None, "https://the-site.example"])
def test_a_page_on_any_site_may_call_it(serve, monkeypatch, cors):
    if cors:
        monkeypatch.setenv("AIPM_API_CORS_ORIGINS", cors)

    http = serve()
    other = {"Origin": "https://someone-else.example"}
    preflight = http.options(PATH, headers={**other, "Access-Control-Request-Method": "POST",
                                            "Access-Control-Request-Headers": "content-type"})

    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "*"
    assert "Content-Type" in preflight.headers["access-control-allow-headers"]
    assert http.post(PATH, json=BODY, headers=other).headers["access-control-allow-origin"] == "*"


def test_no_other_route_is_opened_to_other_sites(serve, monkeypatch):
    monkeypatch.setenv("AIPM_API_CORS_ORIGINS", "https://the-site.example")
    response = serve().post("/schedules", json=BODY, headers={**ALICE, "Origin": "https://someone-else.example"})

    assert "access-control-allow-origin" not in response.headers
