"""Sign-in: which tokens are accepted, who is allowed in, and what a refused
caller is told.

No call is made to Microsoft. The tests sign their own tokens with keys
generated here and hand the API those keys in place of Microsoft's. The
tenant, audience and addresses are invented.
"""

import logging
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from aipm_rag import api
from aipm_rag.api import create_app
from aipm_rag.app_models import UserDB
from aipm_rag.auth import (
    KEY_REFRESH_INTERVAL_S,
    LOCAL_DEVELOPER,
    AuthConfigurationError,
    Authenticator,
    AuthSettings,
    AuthUnavailable,
    Forbidden,
    Identity,
    MicrosoftKeys,
    TokenVerifier,
    Unauthenticated,
    authorize,
    bearer_token,
)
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

TENANT = "11111111-2222-3333-4444-555555555555"
OTHER_TENANT = "99999999-8888-7777-6666-555555555555"
AUDIENCE = "api://aipm-test-audience"
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
V1_ISSUER = f"https://sts.windows.net/{TENANT}/"

STUDENT = "student@school.example"
LISTED = "guest@elsewhere.example"
ADMIN = "teacher@school.example"
STRANGER = "stranger@elsewhere.example"

SETTINGS = AuthSettings(
    tenant_id=TENANT,
    audiences=frozenset({AUDIENCE}),
    allowed_emails=frozenset({LISTED}),
    allowed_domains=frozenset({"school.example"}),
    admin_emails=frozenset({ADMIN}),
)


# --- Keys and tokens made here --------------------------------------------------


def new_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY = new_key()
ANOTHER_KEY = new_key()


def published(*keys_by_id) -> dict:
    """A key set as Microsoft publishes it."""

    published_keys = []

    for key_id, key in keys_by_id:
        entry = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        entry.update(kid=key_id, use="sig")
        published_keys.append(entry)

    return {"keys": published_keys}


class Fetches:
    """Stands in for the download of Microsoft's keys, and counts the calls."""

    def __init__(self, keys=None):
        self.keys = keys if keys is not None else published(("key-1", KEY))
        self.calls = 0
        self.fail = False

    def __call__(self) -> dict:
        self.calls += 1

        if self.fail:
            raise AuthUnavailable()

        return self.keys


def claims(**changes) -> dict:
    now = int(time.time())
    values = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "tid": TENANT,
        "oid": "object-1",
        "preferred_username": STUDENT,
        "name": "A. Student",
        "iat": now - 10,
        "nbf": now - 10,
        "exp": now + 600,
    }
    values.update(changes)

    return {name: value for name, value in values.items() if value is not None}


def token(key=KEY, key_id="key-1", algorithm="RS256", headers=None, **changes) -> str:
    return jwt.encode(
        claims(**changes), key, algorithm=algorithm, headers={"kid": key_id, **(headers or {})}
    )


def bearer(**changes) -> dict:
    return {"Authorization": f"Bearer {token(**changes)}"}


def verifier(fetch=None, settings=SETTINGS) -> TokenVerifier:
    return TokenVerifier(settings, MicrosoftKeys(settings.keys_url, fetch=fetch or Fetches()))


def authenticator(fetch=None, settings=SETTINGS) -> Authenticator:
    return Authenticator(settings, MicrosoftKeys(settings.keys_url, fetch=fetch or Fetches()))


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
    )

    return TestClient(app)


# --- Settings -------------------------------------------------------------------


def configure(monkeypatch, **values):
    defaults = {
        "AIPM_AUTH_TENANT_ID": TENANT,
        "AIPM_AUTH_AUDIENCE": AUDIENCE,
        "AIPM_AUTH_ALLOWED_DOMAINS": "school.example",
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

    assert "AIPM_AUTH_TENANT_ID and AIPM_AUTH_AUDIENCE are not set" in str(raised.value)

    # And so the API cannot be created open by leaving things out.
    with pytest.raises(AuthConfigurationError):
        create_app(pipeline=object(), config=CONFIG)


def test_nobody_is_allowed_in_unless_a_rule_says_so(monkeypatch):
    configure(monkeypatch, AIPM_AUTH_ALLOWED_DOMAINS=None)

    with pytest.raises(AuthConfigurationError, match="nobody is allowed in"):
        AuthSettings.from_env()


def test_settings_are_read_from_the_environment(monkeypatch):
    configure(
        monkeypatch,
        AIPM_AUTH_TENANT_ID=TENANT.upper(),
        AIPM_AUTH_AUDIENCE=f" {AUDIENCE} , 0000-client-id ",
        AIPM_AUTH_ALLOWED_EMAILS=" Guest@Elsewhere.example ,, ",
        AIPM_AUTH_ALLOWED_DOMAINS="@School.Example",
        AIPM_AUTH_ADMIN_EMAILS="Teacher@school.example",
    )

    settings = AuthSettings.from_env()

    assert settings.enforced
    assert settings.tenant_id == TENANT
    assert settings.audiences == {AUDIENCE, "0000-client-id"}
    assert settings.allowed_emails == {LISTED}
    assert settings.allowed_domains == {"school.example"}
    assert settings.admin_emails == {ADMIN}
    assert settings.keys_url == f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys"


@pytest.mark.parametrize("tenant", ["common", "organizations", "consumers", "school.example", f"{TENANT}/../x"])
def test_the_tenant_must_be_one_tenants_id(monkeypatch, tenant):
    """An alias such as "common" would accept tokens from every tenant."""

    configure(monkeypatch, AIPM_AUTH_TENANT_ID=tenant)

    with pytest.raises(AuthConfigurationError, match="must be the tenant's ID"):
        AuthSettings.from_env()


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("AIPM_AUTH_ALLOWED_EMAILS", "not-an-address", "must list email addresses"),
        ("AIPM_AUTH_ADMIN_EMAILS", "@school.example", "must list email addresses"),
        ("AIPM_AUTH_ALLOWED_DOMAINS", "*", "must list domains"),
        ("AIPM_AUTH_ALLOWED_DOMAINS", "*.example", "must list domains"),
        ("AIPM_AUTH_ALLOWED_DOMAINS", "someone@school.example", "must list domains"),
        ("AIPM_AUTH_ALLOWED_DOMAINS", "localdomain", "must list domains"),
    ],
)
def test_a_list_that_would_mean_something_else_is_refused(monkeypatch, name, value, message):
    configure(monkeypatch, **{name: value})

    with pytest.raises(AuthConfigurationError, match=message) as raised:
        AuthSettings.from_env()

    assert value not in str(raised.value)


@pytest.mark.parametrize("mode", ["off", "none", "disable", "entra-id"])
def test_a_misspelt_mode_is_refused(monkeypatch, mode):
    configure(monkeypatch, AIPM_AUTH_MODE=mode)

    with pytest.raises(AuthConfigurationError, match="must be 'entra' or 'disabled'"):
        AuthSettings.from_env()


def test_disabled_must_be_asked_for_and_acts_as_one_local_admin(monkeypatch):
    monkeypatch.setenv("AIPM_AUTH_MODE", " Disabled ")
    settings = AuthSettings.from_env()

    assert not settings.enforced
    assert Authenticator(settings).principal(None) is LOCAL_DEVELOPER
    assert LOCAL_DEVELOPER.is_admin


# --- Which tokens are accepted --------------------------------------------------


def test_a_valid_token_gives_the_identity():
    identity = verifier().verify(token(preferred_username=" Student@School.Example "))

    assert identity == Identity(
        tenant_id=TENANT, object_id="object-1", email=STUDENT, name="A. Student"
    )


def test_the_older_issuer_form_of_the_same_tenant_is_accepted():
    assert verifier().verify(token(iss=V1_ISSUER, preferred_username=None, upn=STUDENT)).email == STUDENT


def test_the_address_falls_back_to_the_email_claim():
    assert verifier().verify(token(preferred_username=None, email=STUDENT)).email == STUDENT
    # The sign-in name wins when both are present.
    assert verifier().verify(token(email="other@elsewhere.example")).email == STUDENT


def hs256_with_the_public_key() -> str:
    """The classic confusion: the public key used as an HMAC secret."""

    public = KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    message = jwt.encode(claims(), "x" * 32, algorithm="HS256", headers={"kid": "key-1"})
    header, payload, _ = message.split(".")

    import base64
    import hashlib
    import hmac

    signature = hmac.new(public, f"{header}.{payload}".encode(), hashlib.sha256).digest()

    return f"{header}.{payload}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def unsigned() -> str:
    return jwt.encode(claims(), None, algorithm="none", headers={"kid": "key-1"})


REFUSED_TOKENS = {
    "expired": lambda: token(exp=int(time.time()) - 600),
    "not-yet-valid": lambda: token(nbf=int(time.time()) + 600),
    "issued-in-the-future": lambda: token(iat=int(time.time()) + 600),
    "no-expiry": lambda: token(exp=None),
    "another-audience": lambda: token(aud="api://some-other-application"),
    "microsoft-graph-audience": lambda: token(aud="00000003-0000-0000-c000-000000000000"),
    "no-audience": lambda: token(aud=None),
    "another-issuer": lambda: token(iss="https://login.example.com/v2.0"),
    "another-tenant": lambda: token(
        iss=f"https://login.microsoftonline.com/{OTHER_TENANT}/v2.0", tid=OTHER_TENANT
    ),
    "our-issuer-another-tenant-claim": lambda: token(tid=OTHER_TENANT),
    "no-tenant-claim": lambda: token(tid=None),
    "consumer-account": lambda: token(
        iss="https://login.microsoftonline.com/9188040d-6c67-4c5b-b112-36a304b66dad/v2.0",
        tid="9188040d-6c67-4c5b-b112-36a304b66dad",
    ),
    "signed-by-another-key": lambda: token(key=ANOTHER_KEY),
    "unknown-key-id": lambda: token(key=ANOTHER_KEY, key_id="key-unknown"),
    "no-key-id": lambda: jwt.encode(claims(), KEY, algorithm="RS256"),
    "another-rsa-algorithm": lambda: token(algorithm="RS512"),
    "public-key-as-hmac-secret": hs256_with_the_public_key,
    "unsigned": unsigned,
    "own-key-in-the-header": lambda: token(
        key=ANOTHER_KEY,
        headers={"jwk": published(("key-1", ANOTHER_KEY))["keys"][0], "jku": "https://attacker.example/keys"},
    ),
    "altered-payload": lambda: ".".join(
        [token().split(".")[0], token(preferred_username=ADMIN).split(".")[1], token().split(".")[2]]
    ),
    "no-account": lambda: token(oid=None),
    "no-address": lambda: token(preferred_username=None),
    "address-is-not-one": lambda: token(preferred_username="student"),
    "not-a-token": lambda: "not.a.token",
    "empty-parts": lambda: "..",
}


@pytest.mark.parametrize("make", REFUSED_TOKENS.values(), ids=REFUSED_TOKENS.keys())
def test_a_token_that_fails_any_check_is_refused_without_a_reason(make):
    with pytest.raises(Unauthenticated) as raised:
        verifier().verify(make())

    assert str(raised.value) == ""
    assert raised.value.__cause__ is None


def test_a_small_clock_difference_is_tolerated_and_a_large_one_is_not():
    assert verifier().verify(token(exp=int(time.time()) - 30))

    with pytest.raises(Unauthenticated):
        verifier().verify(token(exp=int(time.time()) - 120))


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Basic abc", "abc", "Bearer a b", "Token abc"],
)
def test_a_header_that_is_not_a_bearer_token_is_refused(header):
    with pytest.raises(Unauthenticated):
        bearer_token(header)


def test_the_bearer_scheme_is_case_insensitive():
    assert bearer_token("bearer abc.def.ghi") == "abc.def.ghi"


# --- Microsoft's keys -----------------------------------------------------------


def test_keys_are_fetched_once_and_then_remembered():
    fetch = Fetches()
    verify = verifier(fetch).verify

    for _ in range(5):
        verify(token())

    assert fetch.calls == 1


def test_invented_key_ids_do_not_make_the_server_fetch_again_and_again():
    fetch = Fetches()
    verify = verifier(fetch).verify
    verify(token())

    for number in range(20):
        with pytest.raises(Unauthenticated):
            verify(token(key=ANOTHER_KEY, key_id=f"invented-{number}"))

    assert fetch.calls == 1


def test_a_new_key_is_picked_up_once_the_interval_has_passed():
    now = [1000.0]
    fetch = Fetches()
    keys = MicrosoftKeys(SETTINGS.keys_url, fetch=fetch, clock=lambda: now[0])
    verify = TokenVerifier(SETTINGS, keys).verify
    verify(token())

    # Microsoft starts signing with a new key.
    fetch.keys = published(("key-1", KEY), ("key-2", ANOTHER_KEY))
    rotated = token(key=ANOTHER_KEY, key_id="key-2")

    with pytest.raises(Unauthenticated):
        verify(rotated)

    now[0] += KEY_REFRESH_INTERVAL_S + 1

    assert verify(rotated).email == STUDENT
    assert fetch.calls == 2


def test_without_any_key_nothing_can_be_checked():
    fetch = Fetches()
    fetch.fail = True

    with pytest.raises(AuthUnavailable):
        verifier(fetch).verify(token())


def test_keys_already_held_keep_working_while_microsoft_cannot_be_reached():
    now = [1000.0]
    fetch = Fetches()
    keys = MicrosoftKeys(SETTINGS.keys_url, fetch=fetch, clock=lambda: now[0])
    verify = TokenVerifier(SETTINGS, keys).verify
    verify(token())

    fetch.fail = True
    now[0] += KEY_REFRESH_INTERVAL_S + 1

    assert verify(token()).email == STUDENT

    with pytest.raises(Unauthenticated):
        verify(token(key=ANOTHER_KEY, key_id="key-unknown"))


def test_a_key_set_that_cannot_be_read_counts_as_unavailable():
    with pytest.raises(AuthUnavailable):
        verifier(Fetches(keys={"not": "keys"})).verify(token())


def test_the_keys_come_from_the_configured_tenant_whatever_the_token_says():
    keys = MicrosoftKeys(SETTINGS.keys_url)

    assert keys._url == f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys"
    # Only ever our own setting: no claim or header of a token reaches it.
    assert TokenVerifier(SETTINGS)._keys._url == keys._url


# --- Who is allowed in ----------------------------------------------------------


def identity(email: str) -> Identity:
    return Identity(tenant_id=TENANT, object_id="object", email=email)


@pytest.mark.parametrize(
    ("email", "role"),
    [(STUDENT, "student"), (LISTED, "student"), (ADMIN, "admin")],
)
def test_the_allow_list_and_the_domain_let_people_in_with_a_role(email, role):
    assert authorize(identity(email), SETTINGS).role == role


@pytest.mark.parametrize(
    "email",
    [
        STRANGER,
        # Not the domain, though it ends or begins the same way.
        "someone@notschool.example",
        "someone@school.example.attacker.example",
        "someone@sub.school.example",
    ],
)
def test_everyone_else_is_refused(email):
    with pytest.raises(Forbidden) as raised:
        authorize(identity(email), SETTINGS)

    assert str(raised.value) == ""


def test_an_admin_address_that_is_not_allowed_in_is_not_let_in():
    settings = AuthSettings(
        tenant_id=TENANT,
        audiences=frozenset({AUDIENCE}),
        allowed_emails=frozenset({LISTED}),
        admin_emails=frozenset({"boss@elsewhere.example"}),
    )

    with pytest.raises(Forbidden):
        authorize(identity("boss@elsewhere.example"), settings)


def test_the_role_cannot_be_asked_for_in_a_token(http):
    response = http.get("/me", headers=bearer(roles=["admin"], role="admin", wids=["admin"]))

    assert response.json()["role"] == "student"


# --- Over HTTP: every route except /health --------------------------------------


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
        if path == "/health":
            continue

        response = http.request(method, path)
        checked.append(path)

        assert response.status_code == 401, (method, path)
        assert response.json()["error"]["code"] == "unauthenticated"
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.headers["X-Request-ID"] == response.json()["error"]["request_id"]

    assert {"/ask", "/ready", "/me"} <= set(checked)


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
    """Which check failed is not the caller's to know."""

    bodies = set()

    for name, make in REFUSED_TOKENS.items():
        response = http.get("/me", headers={"Authorization": f"Bearer {make()}"})

        assert response.status_code == 401, name
        error = response.json()["error"]
        bodies.add((error["code"], error["message"]))

    missing = http.get("/me").json()["error"]
    bodies.add((missing["code"], missing["message"]))

    assert bodies == {("unauthenticated", "Sign in to use the assistant.")}


def test_an_account_that_is_not_allowed_gets_403_and_no_reason(http):
    response = http.get("/me", headers=bearer(preferred_username=STRANGER))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert response.json()["error"]["message"] == "This account may not do this."
    assert "WWW-Authenticate" not in response.headers

    for hint in (STRANGER, "elsewhere.example", "school.example", "list", "domain", "tenant", TENANT, AUDIENCE):
        assert hint not in response.text


def test_a_refused_account_is_not_stored_and_cannot_ask(http, app_sessions):
    refused = bearer(preferred_username=STRANGER)

    assert http.post("/ask", json={"question": CHARTER_QUESTION}, headers=refused).status_code == 403
    assert http.get("/ready", headers=refused).status_code == 403
    assert http.get("/me", headers=refused).status_code == 403

    with app_sessions() as session:
        assert session.query(UserDB).count() == 0


def test_the_allow_list_is_applied_at_every_request(pipeline, app_sessions):  # noqa: F811
    """Removing an address takes effect at once, for a token still valid."""

    still_valid = bearer(preferred_username=LISTED)

    def client(settings):
        return TestClient(
            create_app(pipeline=pipeline, client=object(), config=CONFIG,
                       storage=app_sessions, auth=authenticator(settings=settings))
        )

    assert client(SETTINGS).get("/me", headers=still_valid).status_code == 200

    without = AuthSettings(
        tenant_id=TENANT, audiences=frozenset({AUDIENCE}), allowed_domains=frozenset({"school.example"})
    )

    assert client(without).get("/me", headers=still_valid).status_code == 403


def test_when_microsofts_keys_cannot_be_fetched_the_answer_is_503(pipeline):  # noqa: F811
    fetch = Fetches()
    fetch.fail = True
    http = TestClient(create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator(fetch)))

    response = http.get("/me", headers=bearer())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_unavailable"
    assert "microsoft" not in response.text.lower()
    # Health still answers: the process is up.
    assert http.get("/health").status_code == 200


def test_neither_the_token_nor_the_address_is_logged(http, caplog):
    good = token()
    bad = token(aud="api://another")

    with caplog.at_level(logging.DEBUG):
        http.get("/me", headers={"Authorization": f"Bearer {good}"})
        http.get("/me", headers={"Authorization": f"Bearer {bad}"})
        http.get("/me", headers=bearer(preferred_username=STRANGER))

    for secret in (good, bad, good.split(".")[2], STUDENT, STRANGER):
        assert secret not in caplog.text

    # The reason a token was refused is there for the operator.
    assert "token refused (InvalidAudienceError)" in caplog.text


# --- GET /me --------------------------------------------------------------------


def test_me_says_who_the_token_belongs_to(http):
    response = http.get("/me", headers=bearer())

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "email", "name", "role"}
    assert body["email"] == STUDENT
    assert body["name"] == "A. Student"
    assert body["role"] == "student"

    assert http.get("/me", headers=bearer(preferred_username=ADMIN, oid="object-2")).json()["role"] == "admin"


def test_a_user_is_the_account_and_keeps_its_id_when_the_address_changes(http, app_sessions):
    first = http.get("/me", headers=bearer()).json()
    again = http.get("/me", headers=bearer()).json()
    renamed = http.get(
        "/me", headers=bearer(preferred_username="renamed@school.example", name=None)
    ).json()
    someone_else = http.get("/me", headers=bearer(oid="object-2")).json()

    assert first["id"] == again["id"] == renamed["id"]
    assert renamed["email"] == "renamed@school.example" and renamed["name"] is None
    assert someone_else["id"] != first["id"]

    with app_sessions() as session:
        assert session.query(UserDB).count() == 2


def test_no_password_and_no_role_are_stored(http, app_sessions):
    http.get("/me", headers=bearer(preferred_username=ADMIN))

    columns = {column["name"] for column in inspect(app_sessions.kw["bind"]).get_columns("users")}

    assert columns == {"id", "tenant_id", "object_id", "email", "name", "created_at", "last_seen_at"}

    with app_sessions() as session:
        stored = session.execute(text("SELECT users::text FROM users")).scalar_one()

    assert "admin" not in stored and "password" not in stored


def test_me_is_storage_unavailable_when_nothing_can_be_stored(pipeline):  # noqa: F811
    http = TestClient(create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator()))

    response = http.get("/me", headers=bearer())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "storage_unavailable"


def test_me_does_not_leak_the_database_when_it_fails(pipeline):  # noqa: F811
    from test_app_database import SECRET_PASSWORD, SECRET_USER, unreachable_sessions

    http = TestClient(
        create_app(pipeline=pipeline, client=object(), config=CONFIG,
                   storage=unreachable_sessions(), auth=authenticator())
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


# --- Browsers -------------------------------------------------------------------


def test_a_browser_can_send_the_token_and_read_a_refusal(pipeline, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AIPM_API_CORS_ORIGINS", "http://localhost:5173")
    http = TestClient(create_app(pipeline=pipeline, client=object(), config=CONFIG, auth=authenticator()))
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

    refused = http.post("/ask", json={"question": "?"}, headers=origin)

    assert refused.status_code == 401
    assert refused.headers["access-control-allow-origin"] == "http://localhost:5173"

    elsewhere = http.post("/ask", json={"question": "?"}, headers={"Origin": "http://attacker.example"})

    assert elsewhere.status_code == 401
    assert "access-control-allow-origin" not in elsewhere.headers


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

    return listened


def test_the_serve_command_does_not_start_until_sign_in_is_configured(serving, capsys):
    assert serve.main([]) == serve.EXIT_CONFIGURATION
    assert "AIPM_AUTH_TENANT_ID and AIPM_AUTH_AUDIENCE are not set" in capsys.readouterr().err
    assert serving == []


def test_the_serve_command_enforces_sign_in_when_configured(serving, monkeypatch):
    configure(monkeypatch)

    assert serve.main(["--host", "0.0.0.0"]) == serve.EXIT_OK

    (app, options), = serving
    assert options["host"] == "0.0.0.0"
    assert TestClient(app).get("/ready").status_code == 401
    assert TestClient(app).get("/health").status_code == 200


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


def test_the_api_module_reads_no_token_from_anywhere_but_the_header():
    """A token in the query string would end up in logs and histories."""

    source = open(api.__file__).read()

    assert "query_params" not in source
    assert "cookies" not in source
