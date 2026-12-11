"""Sending the sign-in link: the message, SMTP, the settings and the log."""

import json
import logging
import secrets
import smtplib

import pytest

from aipm_rag import sign_in_email
from aipm_rag.sign_in_email import (
    BrevoSender,
    BrevoSettings,
    EmailConfigurationError,
    EmailNotSent,
    LogSender,
    SmtpSender,
    SmtpSettings,
    sender_from_env,
    sign_in_message,
    smtp_settings_from_env,
)

ADDRESS = "alice@school.example"
SENDER = "assistant@school.example"
LINK = "https://assistant.school.example/sign-in/verify#token=" + secrets.token_urlsafe(32)
# Made up at run time; nothing here is a real account.
ACCOUNT = "mailer-" + secrets.token_hex(4)
ACCOUNT_KEY = secrets.token_urlsafe(18)

SETTINGS = ("AIPM_EMAIL_MODE", "AIPM_EMAIL_FROM", "AIPM_SMTP_HOST", "AIPM_SMTP_PORT",
            "AIPM_SMTP_USER", "AIPM_SMTP_PASSWORD", "AIPM_SMTP_SECURITY", "AIPM_ENV",
            "AIPM_BREVO_API_KEY")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)


def configure(monkeypatch, **values):
    defaults = {"AIPM_SMTP_HOST": "smtp.school.example", "AIPM_EMAIL_FROM": SENDER}

    for name, value in {**defaults, **values}.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


class FakeServer:
    """Stands in for smtplib.SMTP and records what was done to it."""

    def __init__(self, fail_at=None, error=None):
        self.did = []
        self.messages = []
        self.fail_at = fail_at
        self.error = error or smtplib.SMTPException("refused")

    def _step(self, name):
        self.did.append(name)
        if name == self.fail_at:
            raise self.error

    def __enter__(self):
        self._step("connect")
        return self

    def __exit__(self, *exc):
        self.did.append("quit")
        return False

    def starttls(self, context=None):
        assert context is not None and context.check_hostname
        self._step("starttls")

    def login(self, user, password):
        self.credentials = (user, password)
        self._step("login")

    def send_message(self, message):
        self._step("send")
        self.messages.append(message)


def sender(server, **changes):
    settings = SmtpSettings(**{
        "host": "smtp.school.example", "port": 587, "sender": SENDER,
        "user": ACCOUNT, "password": ACCOUNT_KEY, **changes,
    })

    return SmtpSender(settings, connect=lambda given: server)


# --- The message -------------------------------------------------------------------


def test_the_message_carries_the_link_and_fixed_text_only():
    message = sign_in_message(SENDER, ADDRESS, LINK)

    assert message["To"] == ADDRESS and message["From"] == SENDER
    assert message["Subject"] == sign_in_email.SUBJECT
    body = message.get_content()
    assert LINK in body and body.count("http") == 1
    assert "15 minutes" in body and "once" in body
    assert message.get_content_type() == "text/plain"


def test_a_header_cannot_be_injected_through_the_address():
    with pytest.raises(ValueError):
        sign_in_message(SENDER, "alice@school.example\r\nBcc: other@elsewhere.example", LINK)


# --- SMTP --------------------------------------------------------------------------


def test_the_link_is_sent_over_starttls_after_logging_in():
    server = FakeServer()

    sender(server).send_sign_in_link(ADDRESS, LINK)

    assert server.did == ["connect", "starttls", "login", "send", "quit"]
    assert server.credentials == (ACCOUNT, ACCOUNT_KEY)
    [message] = server.messages
    assert message["To"] == ADDRESS and LINK in message.get_content()


def test_with_tls_from_the_start_there_is_no_starttls():
    server = FakeServer()

    sender(server, security="tls", port=465).send_sign_in_link(ADDRESS, LINK)

    assert server.did == ["connect", "login", "send", "quit"]


def test_without_an_account_there_is_no_login():
    server = FakeServer()

    sender(server, user=None, password=None).send_sign_in_link(ADDRESS, LINK)

    assert "login" not in server.did and server.messages


def test_the_real_connection_uses_tls_for_tls_and_plain_smtp_for_starttls(monkeypatch):
    made = []
    monkeypatch.setattr(smtplib, "SMTP", lambda host, port, timeout: made.append(("smtp", host, port, timeout)))
    monkeypatch.setattr(
        smtplib, "SMTP_SSL",
        lambda host, port, timeout, context: made.append(("ssl", host, port, context.check_hostname)),
    )

    sign_in_email._connect(SmtpSettings(host="h.example", port=587, sender=SENDER))
    sign_in_email._connect(SmtpSettings(host="h.example", port=465, sender=SENDER, security="tls"))

    assert made == [("smtp", "h.example", 587, sign_in_email.SEND_TIMEOUT_S), ("ssl", "h.example", 465, True)]


@pytest.mark.parametrize("step", ["connect", "starttls", "login", "send"])
@pytest.mark.parametrize(
    "error",
    [
        lambda: smtplib.SMTPAuthenticationError(535, f"5.7.8 bad credentials for {ACCOUNT} {ACCOUNT_KEY}".encode()),
        lambda: smtplib.SMTPRecipientsRefused({ADDRESS: (550, b"no such user")}),
        lambda: ConnectionRefusedError(f"cannot reach smtp.school.example as {ACCOUNT}"),
        lambda: TimeoutError("timed out"),
    ],
)
def test_a_failure_is_one_error_with_no_detail_and_a_log_line_with_the_type_only(step, error, caplog):
    server = FakeServer(fail_at=step, error=error())
    caplog.set_level(logging.DEBUG)

    with pytest.raises(EmailNotSent) as raised:
        sender(server).send_sign_in_link(ADDRESS, LINK)

    assert str(raised.value) == "" and raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    said = caplog.text
    for hidden in (ACCOUNT, ACCOUNT_KEY, ADDRESS, LINK, "smtp.school.example", "bad credentials", "no such user"):
        assert hidden not in said
    assert type(server.error).__name__ in said


def test_the_password_is_not_in_the_settings_text():
    settings = SmtpSettings(host="h.example", port=587, sender=SENDER, user=ACCOUNT, password=ACCOUNT_KEY)

    assert ACCOUNT_KEY not in repr(settings) and ACCOUNT_KEY not in str(settings)


# --- Settings ----------------------------------------------------------------------


def test_the_settings_are_read_with_starttls_on_587_by_default(monkeypatch):
    configure(monkeypatch, AIPM_SMTP_USER=ACCOUNT, AIPM_SMTP_PASSWORD=ACCOUNT_KEY)

    settings = smtp_settings_from_env()

    assert (settings.host, settings.port, settings.security) == ("smtp.school.example", 587, "starttls")
    assert (settings.sender, settings.user, settings.password) == (SENDER, ACCOUNT, ACCOUNT_KEY)


def test_tls_defaults_to_465_and_a_port_can_be_set(monkeypatch):
    configure(monkeypatch, AIPM_SMTP_SECURITY="TLS")
    assert smtp_settings_from_env().port == 465

    configure(monkeypatch, AIPM_SMTP_PORT="2525")
    assert smtp_settings_from_env().port == 2525


@pytest.mark.parametrize(
    ("values", "names"),
    [
        ({"AIPM_SMTP_HOST": None}, ["AIPM_SMTP_HOST"]),
        ({"AIPM_EMAIL_FROM": None}, ["AIPM_EMAIL_FROM"]),
        ({"AIPM_SMTP_HOST": None, "AIPM_EMAIL_FROM": None}, ["AIPM_SMTP_HOST", "AIPM_EMAIL_FROM"]),
        ({"AIPM_EMAIL_FROM": "not an address"}, ["AIPM_EMAIL_FROM"]),
        ({"AIPM_EMAIL_FROM": "a@b.example\nBcc: c@d.example"}, ["AIPM_EMAIL_FROM"]),
        ({"AIPM_SMTP_SECURITY": "ssl3"}, ["AIPM_SMTP_SECURITY"]),
        ({"AIPM_SMTP_SECURITY": "none"}, ["AIPM_SMTP_SECURITY"]),
        ({"AIPM_SMTP_PORT": "smtp"}, ["AIPM_SMTP_PORT"]),
        ({"AIPM_SMTP_PORT": "0"}, ["AIPM_SMTP_PORT"]),
        ({"AIPM_SMTP_PORT": "70000"}, ["AIPM_SMTP_PORT"]),
        ({"AIPM_SMTP_USER": ACCOUNT}, ["AIPM_SMTP_USER", "AIPM_SMTP_PASSWORD"]),
        ({"AIPM_SMTP_PASSWORD": ACCOUNT_KEY}, ["AIPM_SMTP_USER", "AIPM_SMTP_PASSWORD"]),
    ],
)
def test_unusable_settings_are_refused_by_name_and_never_by_value(monkeypatch, values, names):
    configure(monkeypatch, **values)

    with pytest.raises(EmailConfigurationError) as raised:
        smtp_settings_from_env()

    message = str(raised.value)
    assert all(name in message for name in names)
    for value in values.values():
        if value and value not in ("none",):
            assert value not in message
    assert ACCOUNT_KEY not in message


def test_an_unencrypted_connection_is_allowed_only_to_this_machine_and_without_an_account(monkeypatch):
    configure(monkeypatch, AIPM_SMTP_HOST="localhost", AIPM_SMTP_SECURITY="none")
    assert smtp_settings_from_env().port == 25

    configure(monkeypatch, AIPM_SMTP_HOST="localhost", AIPM_SMTP_SECURITY="none",
              AIPM_SMTP_USER=ACCOUNT, AIPM_SMTP_PASSWORD=ACCOUNT_KEY)
    with pytest.raises(EmailConfigurationError, match="in the clear"):
        smtp_settings_from_env()


# --- Choosing the sender -----------------------------------------------------------


def test_smtp_is_the_default_and_needs_its_settings(monkeypatch):
    with pytest.raises(EmailConfigurationError, match="AIPM_EMAIL_MODE=log"):
        sender_from_env()

    configure(monkeypatch)
    assert isinstance(sender_from_env(), SmtpSender)


def test_a_misspelt_mode_is_refused(monkeypatch):
    configure(monkeypatch, AIPM_EMAIL_MODE="logs")

    with pytest.raises(EmailConfigurationError, match="AIPM_EMAIL_MODE"):
        sender_from_env()


def test_the_log_sender_is_for_development_and_refused_in_production(monkeypatch):
    monkeypatch.setenv("AIPM_EMAIL_MODE", "log")
    assert isinstance(sender_from_env(), LogSender)

    monkeypatch.setenv("AIPM_ENV", "production")
    with pytest.raises(EmailConfigurationError, match="production"):
        sender_from_env()

    monkeypatch.setenv("AIPM_ENV", "prod")
    with pytest.raises(EmailConfigurationError):
        sender_from_env()


def test_the_log_sender_writes_the_link_to_the_log_and_sends_nothing(caplog, monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **k: pytest.fail("connected to a mail server"))
    caplog.set_level(logging.WARNING)

    LogSender().send_sign_in_link(ADDRESS, LINK)

    [record] = caplog.records
    assert record.name == "aipm_rag.sign_in_email" and record.levelno == logging.WARNING
    assert record.getMessage() == f"DEVELOPMENT ONLY sign-in link for {ADDRESS}: {LINK}"


# --- Brevo, over HTTPS ----------------------------------------------------------------


class FakeBrevo:
    """Stands in for the HTTPS call: keeps what was posted and answers."""

    def __init__(self, status=201, reply=b'{"messageId": "<1@relay.example>"}', error=None):
        self.status, self.reply, self.error = status, reply, error
        self.calls = []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, json.loads(body)))

        if self.error:
            raise self.error

        return self.status, self.reply


def brevo(post, key=None):
    key = key or "xkeysib-" + secrets.token_hex(16)

    return BrevoSender(BrevoSettings(sender=SENDER, api_key=key), post=post), key


def test_brevo_is_sent_the_link_as_plain_text_with_the_key_in_a_header():
    post = FakeBrevo()
    sender, key = brevo(post)

    sender.send_sign_in_link("alice@school.example", LINK)

    (url, headers, body), = post.calls
    assert url == "https://api.brevo.com/v3/smtp/email"
    assert headers["api-key"] == key and headers["Content-Type"] == "application/json"
    assert body == {
        "sender": {"email": SENDER, "name": "PM Assistant"},
        "to": [{"email": "alice@school.example"}],
        "subject": sign_in_email.SUBJECT,
        "textContent": sign_in_email.sign_in_text(LINK),
    }
    assert LINK in body["textContent"] and key not in json.dumps(body)


@pytest.mark.parametrize(("post", "logged"), [
    (FakeBrevo(status=401, reply=b'{"code": "unauthorized", "message": "Key xkeysib-abc not found"}'),
     "status 401, unauthorized"),
    (FakeBrevo(status=400, reply=b'{"code": "not_enough_credits", "message": "alice@school.example"}'),
     "status 400, not_enough_credits"),
    (FakeBrevo(status=500, reply=b"<html>oops</html>"), "status 500, no code"),
    (FakeBrevo(status=400, reply=b'{"code": "sent to alice@school.example"}'), "status 400, no code"),
    (FakeBrevo(error=TimeoutError("api.brevo.com timed out")), "(TimeoutError)"),
    (FakeBrevo(error=OSError("connection refused by 1.2.3.4")), "(OSError)"),
])
def test_a_brevo_failure_is_one_error_and_a_log_line_without_the_key_the_link_or_the_address(
    post, logged, caplog
):
    sender, key = brevo(post)

    with caplog.at_level(logging.DEBUG), pytest.raises(EmailNotSent) as raised:
        sender.send_sign_in_link("alice@school.example", LINK)

    assert str(raised.value) == "" and raised.value.__cause__ is None
    assert logged in caplog.text
    for secret in (key, LINK, "alice@school.example", "xkeysib-abc", "1.2.3.4", "oops"):
        assert secret not in caplog.text


def test_the_brevo_key_is_not_in_the_settings_text():
    key = "xkeysib-" + secrets.token_hex(16)

    assert key not in repr(BrevoSettings(sender=SENDER, api_key=key))


def test_brevo_is_chosen_by_the_mode_and_needs_its_key_and_sender(monkeypatch):
    key = "xkeysib-" + secrets.token_hex(16)
    monkeypatch.setenv("AIPM_EMAIL_MODE", "brevo")

    with pytest.raises(EmailConfigurationError, match="AIPM_BREVO_API_KEY and AIPM_EMAIL_FROM"):
        sender_from_env()

    monkeypatch.setenv("AIPM_BREVO_API_KEY", key)
    monkeypatch.setenv("AIPM_EMAIL_FROM", "not an address")
    with pytest.raises(EmailConfigurationError, match="AIPM_EMAIL_FROM must be one email address") as raised:
        sender_from_env()
    assert key not in str(raised.value)

    monkeypatch.setenv("AIPM_EMAIL_FROM", SENDER)
    assert isinstance(sender_from_env(), BrevoSender)

    # Allowed in production, unlike the log sender, and needs no SMTP setting.
    monkeypatch.setenv("AIPM_ENV", "production")
    assert isinstance(sender_from_env(), BrevoSender)


def test_a_brevo_key_with_a_space_or_a_line_break_is_refused_without_being_shown(monkeypatch):
    monkeypatch.setenv("AIPM_EMAIL_MODE", "brevo")
    monkeypatch.setenv("AIPM_EMAIL_FROM", SENDER)
    monkeypatch.setenv("AIPM_BREVO_API_KEY", "xkeysib-abc def")

    with pytest.raises(EmailConfigurationError) as raised:
        sender_from_env()

    assert "AIPM_BREVO_API_KEY" in str(raised.value) and "xkeysib" not in str(raised.value)


def test_the_real_post_returns_a_refusal_instead_of_raising(monkeypatch):
    import io
    import urllib.error

    def refuse(request, timeout):
        assert request.full_url == "https://api.brevo.com/v3/smtp/email" and request.method == "POST"
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"code": "unauthorized"}'))

    monkeypatch.setattr(sign_in_email.urllib.request, "urlopen", refuse)

    assert sign_in_email._post(sign_in_email.BREVO_URL, {}, b"{}") == (401, b'{"code": "unauthorized"}')
