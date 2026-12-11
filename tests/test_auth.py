"""Sign-in as the rest of the API sees it: the settings, which requests are
let through, what a refused caller is told, `GET /me`, and the serve command.

The link and session routes, with real invites, links and sessions, are in
test_sign_in_api.py. Here, and in the tests of conversations, feedback and
the rest, sessions come from a stand-in (`stand_in_sessions`) so that a test
can be a named user without the whole sign-in exchange.
"""

import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from aipm_rag import api, auth
from aipm_rag.api import create_app
from aipm_rag.app_models import UserDB
from aipm_rag.auth import (
    LOCAL_DEVELOPER,
    AuthConfigurationError,
    Authenticator,
    AuthSettings,
    Unauthenticated,
    bearer_token,
)
from aipm_rag.sign_in_store import identity_of
from scripts import serve
from test_assistant import (  # noqa: F401  (corpus, pipeline, read_only are fixtures)
    CHARTER_QUESTION,
    CONFIG,
    chunk_of,
    cite,
    corpus,
    pipeline,
    read_only,
)

STUDENT = "student@school.example"
ADMIN = "teacher@school.example"
STRANGER = "stranger@elsewhere.example"
PAGE = "https://assistant.school.example/sign-in/verify"

SETTINGS = AuthSettings(admin_emails=frozenset({ADMIN}), link_base_url=PAGE)

# --- A stand-in for stored sessions ----------------------------------------------

STAND_IN_PREFIX = "stand-in-session."


def bearer(preferred_username: str = STUDENT, **ignored) -> dict:
    """The header of a signed-in user with this address.

    `oid`, `name` and the like are accepted and ignored: with sign-in by
    invitation a user is their address and nothing else.
    """

    return {"Authorization": f"Bearer {STAND_IN_PREFIX}{preferred_username.lower()}"}


def stand_in_sessions(storage, token: str, admin_emails) -> str | None:
    """As if everyone at school.example were invited and signed in."""

    if not token.startswith(STAND_IN_PREFIX):
        return None

    email = token.removeprefix(STAND_IN_PREFIX)

    return email if email.endswith("@school.example") or email in admin_emails else None


def authenticator(settings: AuthSettings = SETTINGS, sessions=stand_in_sessions) -> Authenticator:
    return Authenticator(settings, sessions)


class Outbox:
    """Stands in for the email sender and keeps what it was asked to send."""

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send_sign_in_link(self, address: str, link: str) -> None:
        self.sent.append((address, link))


@pytest.fixture
def http(pipeline, app_sessions):  # noqa: F811
    """The API with sign-in enforced, real retrieval and a scripted model."""

    charter = chunk_of(pipeline, "pm-general/charter", CHARTER_QUESTION)
    app = create_app(
        pipeline=pipeline,
        client=cite(charter.chunk_id),
        config=CONFIG,
        storage=app_sessions,
        auth=authenticator(),
        email=Outbox(),
    )

    return TestClient(app)


# --- Settings -------------------------------------------------------------------


def configure(monkeypatch, **values):
    defaults = {
        "AIPM_AUTH_ADMIN_EMAILS": ADMIN,
        "AIPM_AUTH_LINK_BASE_URL": PAGE,
        "AIPM_EMAIL_MODE": "log",
    }
    defaults.update(values)

    for name, value in defaults.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_sign_in_is_enforced_by_default_and_unset_settings_stop_startup():
    with pytest.raises(AuthConfigurationError) as raised:
        AuthSettings.from_env()

    assert "AIPM_AUTH_ADMIN_EMAILS and AIPM_AUTH_LINK_BASE_URL are not set" in str(raised.value)
    # Open by the owner's decision: anyone with an email address may sign in.
    assert AuthSettings().mode == "open" and AuthSettings().enforced and AuthSettings().open_sign_up


def test_the_mode_is_open_unless_invite_is_asked_for(monkeypatch):
    configure(monkeypatch)
    assert AuthSettings.from_env().mode == "open" and AuthSettings.from_env().open_sign_up

    configure(monkeypatch, AIPM_AUTH_MODE="open")
    assert AuthSettings.from_env().open_sign_up

    configure(monkeypatch, AIPM_AUTH_MODE="invite")
    by_invitation = AuthSettings.from_env()
    assert by_invitation.mode == "invite" and by_invitation.enforced and not by_invitation.open_sign_up


def test_the_daily_email_caps_have_defaults_and_are_read_from_the_environment(monkeypatch):
    configure(monkeypatch)
    defaults = AuthSettings.from_env()
    assert (defaults.links_per_day, defaults.new_address_links_per_day) == (300, 100)

    configure(monkeypatch, AIPM_AUTH_MAX_LINKS_PER_DAY="50", AIPM_AUTH_MAX_NEW_ADDRESS_LINKS_PER_DAY="0")
    chosen = AuthSettings.from_env()
    assert (chosen.links_per_day, chosen.new_address_links_per_day) == (50, 0)


@pytest.mark.parametrize("name", ["AIPM_AUTH_MAX_LINKS_PER_DAY", "AIPM_AUTH_MAX_NEW_ADDRESS_LINKS_PER_DAY"])
@pytest.mark.parametrize("value", ["-1", "lots", "1.5", "1000001"])
def test_a_daily_email_cap_that_is_not_a_usable_number_is_refused(monkeypatch, name, value):
    configure(monkeypatch, **{name: value})

    with pytest.raises(AuthConfigurationError, match=name):
        AuthSettings.from_env()


def test_open_sign_in_makes_nobody_an_admin(monkeypatch):
    configure(monkeypatch, AIPM_AUTH_MODE="open")

    settings = AuthSettings.from_env()

    assert settings.role_of(STRANGER) == "student" and settings.role_of(ADMIN) == "admin"
    # And an admin is still required for the server to start.
    configure(monkeypatch, AIPM_AUTH_MODE="open", AIPM_AUTH_ADMIN_EMAILS=None)
    with pytest.raises(AuthConfigurationError, match="AIPM_AUTH_ADMIN_EMAILS is not set"):
        AuthSettings.from_env()


def test_without_an_admin_nobody_could_ever_be_invited(monkeypatch):
    configure(monkeypatch, AIPM_AUTH_ADMIN_EMAILS=None)

    with pytest.raises(AuthConfigurationError, match="AIPM_AUTH_ADMIN_EMAILS is not set"):
        AuthSettings.from_env()


def test_settings_are_read_from_the_environment(monkeypatch):
    configure(
        monkeypatch,
        AIPM_AUTH_MODE=" Invite ",
        AIPM_AUTH_ADMIN_EMAILS=" Teacher@School.Example , head@school.example ",
        AIPM_AUTH_SESSION_HOURS="12",
    )

    settings = AuthSettings.from_env()

    assert settings.enforced
    assert settings.admin_emails == {"teacher@school.example", "head@school.example"}
    assert settings.link_base_url == PAGE
    assert settings.session_lifetime == timedelta(hours=12)
    assert settings.role_of("head@school.example") == "admin"
    assert settings.role_of(STUDENT) == "student"


def test_a_session_lasts_seven_days_unless_set(monkeypatch):
    configure(monkeypatch)

    assert AuthSettings.from_env().session_lifetime == timedelta(days=7)


@pytest.mark.parametrize("hours", ["0", "-1", "721", "1.5", "a week"])
def test_a_session_length_out_of_range_is_refused(monkeypatch, hours):
    configure(monkeypatch, AIPM_AUTH_SESSION_HOURS=hours)

    with pytest.raises(AuthConfigurationError, match="AIPM_AUTH_SESSION_HOURS"):
        AuthSettings.from_env()


@pytest.mark.parametrize("value", ["school.example", "teacher@", "@school.example", "a@b@c", "*@school.example x"])
def test_the_admin_list_must_list_addresses(monkeypatch, value):
    configure(monkeypatch, AIPM_AUTH_ADMIN_EMAILS=value)

    with pytest.raises(AuthConfigurationError) as raised:
        AuthSettings.from_env()

    assert "AIPM_AUTH_ADMIN_EMAILS must list email addresses" in str(raised.value)
    assert value not in str(raised.value)


@pytest.mark.parametrize(
    "address",
    [
        "http://assistant.school.example/sign-in",      # a link is a credential: not in the clear
        "assistant.school.example/sign-in",
        "//assistant.school.example/sign-in",
        "ftp://assistant.school.example/sign-in",
        "javascript:alert(1)",
        "https://",
        "https://assistant.school.example/sign-in?next=x",
        "https://assistant.school.example/sign-in#token=",
        "https://user:pw@assistant.school.example/sign-in",
        "https://assistant.school.example/sign in",
        "http://localhost.attacker.example/sign-in",
    ],
)
def test_the_link_address_must_be_an_https_page_with_nothing_extra(monkeypatch, address):
    configure(monkeypatch, AIPM_AUTH_LINK_BASE_URL=address)

    with pytest.raises(AuthConfigurationError) as raised:
        AuthSettings.from_env()

    assert "AIPM_AUTH_LINK_BASE_URL" in str(raised.value) and address not in str(raised.value)


@pytest.mark.parametrize(
    "address", ["http://localhost:5173/sign-in/verify", "http://127.0.0.1:3000/sign-in", PAGE]
)
def test_the_link_address_may_be_plain_http_only_on_this_machine(monkeypatch, address):
    configure(monkeypatch, AIPM_AUTH_LINK_BASE_URL=address)

    assert AuthSettings.from_env().link_base_url == address


def test_the_link_carries_the_token_in_the_fragment():
    assert SETTINGS.link("abc-123") == PAGE + "#token=abc-123"


@pytest.mark.parametrize("mode", ["off", "none", "disable", "entra", "invites", "microsoft", "opened", "public", "*"])
def test_a_misspelt_or_removed_mode_is_refused(monkeypatch, mode):
    configure(monkeypatch, AIPM_AUTH_MODE=mode)

    with pytest.raises(AuthConfigurationError, match="must be 'open', 'invite' or 'disabled'"):
        AuthSettings.from_env()


def test_disabled_must_be_asked_for_and_acts_as_one_local_admin(monkeypatch):
    monkeypatch.setenv("AIPM_AUTH_MODE", "disabled")
    settings = AuthSettings.from_env()

    assert not settings.enforced
    assert Authenticator(settings).principal(None) is LOCAL_DEVELOPER
    assert LOCAL_DEVELOPER.is_admin


def test_the_settings_of_microsoft_sign_in_do_nothing_and_are_pointed_out(monkeypatch, caplog):
    configure(
        monkeypatch,
        AIPM_AUTH_TENANT_ID="11111111-2222-3333-4444-555555555555",
        AIPM_AUTH_ALLOWED_DOMAINS="elsewhere.example",
        AIPM_AUTH_ALLOWED_EMAILS=STRANGER,
    )

    with caplog.at_level(logging.WARNING, logger="aipm_rag.auth"):
        settings = AuthSettings.from_env()

    assert "AIPM_AUTH_TENANT_ID, AIPM_AUTH_ALLOWED_EMAILS, AIPM_AUTH_ALLOWED_DOMAINS are set but no longer used" in caplog.text
    # The values are not repeated, and they let nobody in.
    assert "elsewhere.example" not in caplog.text and "11111111" not in caplog.text
    assert not hasattr(settings, "allowed_domains") and not hasattr(settings, "tenant_id")
    assert authenticator(settings).principal(bearer(STUDENT)["Authorization"]).role == "student"
    with pytest.raises(Unauthenticated):
        authenticator(settings).principal(bearer(STRANGER)["Authorization"])


def test_nothing_of_microsoft_sign_in_is_left_in_the_module():
    source = open(auth.__file__).read().lower()

    for gone in ("jwt", "tenant_setting", "audience_setting", "login.microsoftonline", "rs256", "entra"):
        assert gone not in source, gone

    with pytest.raises(ImportError):
        from aipm_rag.auth import TokenVerifier  # noqa: F401


# --- The header and the session --------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Basic abc", "abc", "Bearer a b", "Token abc", "bearer"],
)
def test_a_header_that_is_not_a_bearer_token_is_refused(header):
    with pytest.raises(Unauthenticated):
        bearer_token(header)


def test_the_bearer_scheme_is_case_insensitive():
    assert bearer_token("bearer abc") == bearer_token("BEARER abc") == "abc"


def test_a_session_gives_the_user_of_its_address_with_the_role_from_configuration():
    student = authenticator().principal(bearer(STUDENT)["Authorization"])
    admin = authenticator().principal(bearer(ADMIN)["Authorization"])

    assert student.identity == identity_of(STUDENT) and student.role == "student"
    assert admin.role == "admin" and admin.is_admin and not student.is_admin


def test_a_token_that_is_no_session_is_refused_without_a_reason():
    for header in ("Bearer nonsense", bearer(STRANGER)["Authorization"], None):
        with pytest.raises(Unauthenticated) as raised:
            authenticator().principal(header)

        assert str(raised.value) == ""


def test_the_real_lookup_reads_stored_sessions(app_sessions):
    from datetime import timedelta as delta

    from aipm_rag.sign_in_store import create_invite, create_link, exchange_link

    create_invite(app_sessions, STUDENT)
    session = exchange_link(app_sessions, create_link(app_sessions, STUDENT), delta(hours=1))
    real = Authenticator(SETTINGS)

    principal = real.principal(f"Bearer {session.token}", app_sessions)

    assert principal.identity.email == STUDENT and principal.role == "student"
    with pytest.raises(Unauthenticated):
        real.principal(bearer(STUDENT)["Authorization"], app_sessions)


# --- Over HTTP: every route except /health and the sign-in routes -----------------

SIGN_IN_ROUTES = {
    "/auth/links", "/auth/sessions", "/auth/sessions/current",
    "/auth/register", "/auth/password-sessions",
}


def routes(http) -> list[tuple[str, str]]:
    found = []

    for route in http.app.routes:
        for method in sorted(getattr(route, "methods", None) or []):
            if method != "HEAD":
                found.append((method, route.path))

    return found


def test_health_needs_no_token(http):
    assert http.get("/health").status_code == 200
    # And is not fooled into checking one.
    assert http.get("/health", headers={"Authorization": "Bearer nonsense"}).status_code == 200


def test_every_other_route_refuses_a_request_without_a_token(http):
    checked = []

    for method, path in routes(http):
        if path == "/health" or path in SIGN_IN_ROUTES:
            continue

        response = http.request(method, path)
        checked.append(path)

        assert response.status_code == 401, (method, path)
        assert response.json()["error"]["code"] == "unauthenticated"
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.headers["X-Request-ID"] == response.json()["error"]["request_id"]

    assert {"/ask", "/ready", "/me", "/admin/invites", "/admin/invites/{invite_id}"} <= set(checked)


def test_only_the_sign_in_routes_are_open_and_only_by_their_exact_paths(http):
    open_paths = {
        path for method, path in routes(http)
        if http.request(method, path).status_code != 401
    }

    assert open_paths == {"/health", *SIGN_IN_ROUTES}

    for path in ("/auth", "/auth/", "/auth/links/", "/auth/links/x", "/auth/sessions/other",
                 "//auth/links", "/auth/invites", "/AUTH/LINKS", "/auth/register/",
                 "/auth/password-sessions/x", "/auth/password"):
        assert http.post(path, json={"email": STUDENT}).status_code == 401, path


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/nowhere"),
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
        ("GET", "/redoc"),
        ("DELETE", "/ask"),
        ("GET", "/health/"),
        ("GET", "/health/x"),
        ("GET", "//health"),
    ],
)
def test_the_token_is_checked_before_the_route_is_looked_up(http, method, path):
    assert http.request(method, path).status_code == 401


def test_a_question_is_not_answered_without_a_token(http):
    asked = []
    http.app.state.searches.retrieve = lambda *a, **k: asked.append(1)  # must not be reached

    response = http.post("/ask", json={"question": CHARTER_QUESTION})

    assert response.status_code == 401
    assert asked == []


def test_with_a_token_the_routes_work_as_before(http):
    answered = http.post("/ask", json={"question": CHARTER_QUESTION}, headers=bearer())

    assert answered.status_code == 200
    assert answered.json()["insufficient_context"] is False
    assert http.get("/ready", headers=bearer()).status_code == 200


def test_every_refused_token_gets_the_same_answer(http):
    """Why a token was refused is not the caller's to know."""

    bodies = set()

    for header in (
        None,
        "Bearer nonsense",
        "Basic c3R1ZGVudDpwYXNz",
        bearer(STRANGER)["Authorization"],
        "Bearer " + "x" * 5000,
        "Bearer ' OR 1=1 --",
    ):
        response = http.get("/me", headers={"Authorization": header} if header else {})

        assert response.status_code == 401, header
        assert response.headers["WWW-Authenticate"] == "Bearer"
        error = response.json()["error"]
        bodies.add((error["code"], error["message"]))

    assert bodies == {("unauthenticated", "Sign in to use the assistant.")}


def test_someone_who_is_not_invited_is_not_stored_and_cannot_ask(http, app_sessions):
    refused = bearer(STRANGER)

    assert http.post("/ask", json={"question": CHARTER_QUESTION}, headers=refused).status_code == 401
    assert http.get("/ready", headers=refused).status_code == 401
    response = http.get("/me", headers=refused)
    assert response.status_code == 401

    for hint in (STRANGER, "elsewhere.example", "school.example", "invite", "list", ADMIN):
        assert hint not in response.text

    with app_sessions() as session:
        assert session.query(UserDB).count() == 0


def test_the_role_is_decided_from_configuration_at_every_request(pipeline, app_sessions):  # noqa: F811
    """Taking an address off the admin list takes effect at once, for a
    session that is still valid."""

    def client(settings):
        return TestClient(
            create_app(pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions,
                       auth=authenticator(settings=settings), email=Outbox())
        )

    was_admin = bearer("head@school.example")
    with_head = AuthSettings(admin_emails=frozenset({ADMIN, "head@school.example"}), link_base_url=PAGE)

    assert client(with_head).get("/me", headers=was_admin).json()["role"] == "admin"
    assert client(with_head).get("/admin/feedback", headers=was_admin).status_code == 200
    assert client(SETTINGS).get("/me", headers=was_admin).json()["role"] == "student"
    assert client(SETTINGS).get("/admin/feedback", headers=was_admin).status_code == 403


def test_the_role_cannot_be_asked_for_in_a_request(http):
    response = http.get(
        "/me?role=admin", headers={**bearer(), "X-Role": "admin", "X-Admin": "true"}
    )

    assert response.json()["role"] == "student"


def test_a_student_on_an_admin_route_gets_403_and_no_reason(http):
    response = http.get("/admin/feedback", headers=bearer())

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert response.json()["error"]["message"] == "This account may not do this."
    assert "WWW-Authenticate" not in response.headers
    assert STUDENT not in response.text and ADMIN not in response.text


def test_when_sessions_cannot_be_read_every_route_says_storage_unavailable(pipeline):  # noqa: F811
    from test_app_database import unreachable_sessions

    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG,
                   storage=unreachable_sessions(), auth=Authenticator(SETTINGS), email=Outbox())
    )

    for method, path in (("GET", "/me"), ("POST", "/ask"), ("GET", "/documents"), ("GET", "/nowhere")):
        response = http.request(method, path, headers={"Authorization": "Bearer anything"})

        assert response.status_code == 503, path
        assert response.json()["error"]["code"] == "storage_unavailable"
        assert "127.0.0.1" not in response.text and "psycopg" not in response.text

    # No session is needed to be told that there is none, or that the process is up.
    assert http.get("/me").status_code == 401
    assert http.get("/health").status_code == 200


def test_auth_unavailable_is_no_longer_an_error_code():
    codes = {code for _, _, code, _ in api._FAILURES}

    assert "auth_unavailable" not in codes
    assert {"unauthenticated", "forbidden", "invalid_link", "invite_exists", "invite_not_found"} <= codes


def test_neither_the_token_nor_the_address_is_logged(http, caplog):
    good = bearer()["Authorization"].split()[1]

    with caplog.at_level(logging.DEBUG):
        http.get("/me", headers={"Authorization": f"Bearer {good}"})
        http.get("/me", headers={"Authorization": "Bearer made-up-token-value"})
        http.get("/me", headers=bearer(STRANGER))

    for secret in (good, "made-up-token-value", STUDENT, STRANGER):
        assert secret not in caplog.text

    assert "session token refused" in caplog.text


# --- GET /me --------------------------------------------------------------------


def test_me_says_who_the_session_belongs_to(http):
    response = http.get("/me", headers=bearer())

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "email", "name", "role", "has_password"}
    assert body["has_password"] is False
    assert body["email"] == STUDENT
    assert body["name"] is None
    assert body["role"] == "student"

    assert http.get("/me", headers=bearer(ADMIN)).json()["role"] == "admin"


def test_a_user_is_the_address_and_keeps_its_id(http, app_sessions):
    first = http.get("/me", headers=bearer()).json()
    again = http.get("/me", headers=bearer()).json()
    other_case = http.get("/me", headers=bearer("Student@School.Example")).json()
    someone_else = http.get("/me", headers=bearer("other@school.example")).json()

    assert first["id"] == again["id"] == other_case["id"]
    assert someone_else["id"] != first["id"]

    with app_sessions() as session:
        assert session.query(UserDB).count() == 2


def test_no_password_and_no_role_are_stored(http, app_sessions):
    http.get("/me", headers=bearer(ADMIN))

    columns = {column["name"] for column in inspect(app_sessions.kw["bind"]).get_columns("users")}

    assert columns == {"id", "tenant_id", "object_id", "email", "name", "created_at", "last_seen_at"}

    with app_sessions() as session:
        stored = session.execute(text("SELECT users::text FROM users")).scalar_one()

    assert "admin" not in stored and "password" not in stored


def test_me_is_storage_unavailable_when_nothing_can_be_stored(pipeline):  # noqa: F811
    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator(), email=Outbox())
    )

    response = http.get("/me", headers=bearer())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "storage_unavailable"


def test_me_does_not_leak_the_database_when_it_fails(pipeline):  # noqa: F811
    from test_app_database import SECRET_PASSWORD, SECRET_USER, unreachable_sessions

    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG,
                   storage=unreachable_sessions(), auth=authenticator(), email=Outbox())
    )

    response = http.get("/me", headers=bearer())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "storage_unavailable"

    for secret in (SECRET_USER, SECRET_PASSWORD, "127.0.0.1", "psycopg"):
        assert secret not in response.text


# --- The interactive documentation ----------------------------------------------


def test_the_documentation_is_not_served_while_sign_in_is_enforced(http):
    for path in ("/docs", "/openapi.json", "/redoc"):
        assert http.get(path, headers=bearer()).status_code == 404


def test_the_documentation_is_served_when_sign_in_is_disabled(pipeline):  # noqa: F811
    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG,
                   auth=Authenticator(AuthSettings(mode="disabled")))
    )

    assert http.get("/openapi.json").status_code == 200
    assert http.get("/me").status_code == 503  # the local developer, with no storage here


def test_with_sign_in_disabled_every_request_is_the_local_admin(pipeline, app_sessions):  # noqa: F811
    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions,
                   auth=Authenticator(AuthSettings(mode="disabled")))
    )

    body = http.get("/me").json()

    assert body["email"] == "developer@localhost"
    assert body["role"] == "admin"


def test_with_sign_in_disabled_there_are_no_sign_in_routes_and_no_email(pipeline, app_sessions, monkeypatch):  # noqa: F811
    # Nothing about email is configured, and nothing is needed.
    for name in ("AIPM_EMAIL_MODE", "AIPM_SMTP_HOST", "AIPM_EMAIL_FROM"):
        monkeypatch.delenv(name, raising=False)

    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG, storage=app_sessions,
                   auth=Authenticator(AuthSettings(mode="disabled")))
    )

    assert http.post("/auth/links", json={"email": STUDENT}).status_code == 404
    assert http.post("/auth/sessions", json={"token": "x"}).status_code == 404
    assert http.delete("/auth/sessions/current").status_code == 404
    # The local admin can still prepare invites.
    assert http.post("/admin/invites", json={"email": STUDENT}).status_code == 201


def test_the_app_does_not_start_enforced_without_a_way_to_send_the_link(pipeline, monkeypatch):  # noqa: F811
    from aipm_rag.sign_in_email import EmailConfigurationError

    for name in ("AIPM_EMAIL_MODE", "AIPM_SMTP_HOST", "AIPM_EMAIL_FROM"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(EmailConfigurationError, match="AIPM_SMTP_HOST"):
        create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator())


# --- Browsers -------------------------------------------------------------------


def test_a_browser_can_send_the_token_and_read_a_refusal(pipeline, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_CORS_ORIGINS", "http://localhost:5173")
    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator(), email=Outbox())
    )
    origin = {"Origin": "http://localhost:5173"}

    # The preflight carries no token and must not be refused for that.
    preflight = http.options(
        "/ask",
        headers={
            **origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert preflight.status_code == 200
    assert "authorization" in preflight.headers["access-control-allow-headers"].lower()
    # A header, not a cookie: the browser is never told to send credentials.
    assert "access-control-allow-credentials" not in preflight.headers

    refused = http.post("/ask", json={"question": "?"}, headers=origin)

    assert refused.status_code == 401
    assert refused.headers["access-control-allow-origin"] == "http://localhost:5173"

    elsewhere = http.post("/ask", json={"question": "?"}, headers={"Origin": "http://attacker.example"})

    assert elsewhere.status_code == 401
    assert "access-control-allow-origin" not in elsewhere.headers


def test_a_browser_may_sign_out_from_the_page(pipeline, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_CORS_ORIGINS", "http://localhost:5173")
    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator(), email=Outbox())
    )

    preflight = http.options(
        "/auth/sessions/current",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "authorization",
        },
    )

    assert preflight.status_code == 200
    assert "DELETE" in preflight.headers["access-control-allow-methods"]


# --- The command ----------------------------------------------------------------


@pytest.fixture
def serving(pipeline, app_sessions, monkeypatch):  # noqa: F811
    """`scripts.serve` with everything but sign-in in place. Returns what it
    listened with."""

    uvicorn = pytest.importorskip("uvicorn")
    listened = []
    monkeypatch.setattr(serve, "open_app_engine", lambda: app_sessions.kw["bind"])
    monkeypatch.setattr(serve, "build_pm_assistant", lambda: pipeline)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: listened.append((app, kwargs)))

    for name in ("AIPM_EMAIL_MODE", "AIPM_SMTP_HOST", "AIPM_EMAIL_FROM"):
        monkeypatch.delenv(name, raising=False)

    return listened


def test_the_serve_command_does_not_start_until_sign_in_is_configured(serving, capsys):
    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "AIPM_AUTH_ADMIN_EMAILS and AIPM_AUTH_LINK_BASE_URL are not set" in capsys.readouterr().err
    assert serving == []


def test_the_serve_command_does_not_start_until_email_is_configured(serving, monkeypatch, capsys):
    configure(monkeypatch, AIPM_EMAIL_MODE=None)

    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "AIPM_SMTP_HOST and AIPM_EMAIL_FROM are not set" in capsys.readouterr().err
    assert serving == []


def test_the_serve_command_enforces_sign_in_when_configured(serving, monkeypatch, caplog):
    configure(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="scripts.serve"):
        assert serve.main(["--host", "0.0.0.0"]) == serve.EXIT_OK

    (app, options), = serving
    assert options["host"] == "0.0.0.0"
    assert TestClient(app).get("/ready").status_code == 401
    assert TestClient(app).get("/health").status_code == 200
    assert TestClient(app).post("/auth/links", json={"email": STUDENT}).status_code == 202
    # Links in the log are for development, and the operator is told.
    assert "Sign-in links are written to this log" in caplog.text


def test_links_are_not_written_to_the_log_in_production(serving, monkeypatch, capsys):
    configure(monkeypatch)
    monkeypatch.setenv("AIPM_ENV", "production")

    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "AIPM_EMAIL_MODE is 'log'" in capsys.readouterr().err
    assert serving == []


def test_the_serve_command_sends_by_smtp_when_that_is_configured(serving, monkeypatch, caplog):
    configure(monkeypatch, AIPM_EMAIL_MODE="smtp", AIPM_SMTP_HOST="smtp.school.example",
              AIPM_EMAIL_FROM="assistant@school.example")

    with caplog.at_level(logging.WARNING, logger="scripts.serve"):
        assert serve.main([]) == serve.EXIT_OK

    assert len(serving) == 1
    assert "written to this log" not in caplog.text


def test_sign_in_can_be_disabled_on_this_machine_only(serving, monkeypatch, capsys, caplog):
    monkeypatch.setenv("AIPM_AUTH_MODE", "disabled")

    for host in ("0.0.0.0", "192.168.1.20", "example.org"):
        assert serve.main(["--host", host]) == serve.EXIT_CONFIGURATION
        assert "listens on this machine only" in capsys.readouterr().err

    assert serving == []

    with caplog.at_level(logging.WARNING, logger="scripts.serve"):
        assert serve.main([]) == serve.EXIT_OK

    assert "Sign-in is disabled" in caplog.text
    assert len(serving) == 1


def test_sign_in_cannot_be_disabled_in_production(serving, monkeypatch, capsys):
    monkeypatch.setenv("AIPM_AUTH_MODE", "disabled")
    monkeypatch.setenv("AIPM_ENV", "production")

    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "not allowed when AIPM_ENV is 'production'" in capsys.readouterr().err
    assert serving == []


def test_the_api_reads_no_token_from_anywhere_but_the_header_and_sets_no_cookie():
    """A token in the query string would end up in logs and histories, and a
    cookie would be sent by the browser on its own."""

    from aipm_rag import api_sign_in

    for module in (api, api_sign_in, auth):
        source = open(module.__file__).read()

        assert "query_params" not in source
        assert "cookies" not in source and "set_cookie" not in source
