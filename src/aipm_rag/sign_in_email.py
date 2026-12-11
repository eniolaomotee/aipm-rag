"""Sending the sign-in link.

Sign-in only knows `EmailSender`: something that can deliver a link to an
address. Three implementations:

- `SmtpSender` sends it through an SMTP server. Its host, account and
  sender address come from the environment. The password is held here and
  nowhere else: it is never logged, and no error or log line carries it or
  anything the mail server said, only the type of the failure.
- `BrevoSender` sends it through Brevo's transactional email API, over
  HTTPS, for hosts that do not allow SMTP. Its API key is treated like the
  SMTP password: held here, never logged, never in an error.
- `LogSender` writes the link to the server log instead of sending it. For
  development: a link is a credential for 15 minutes, so this is refused
  when `AIPM_ENV=production`.

Which provider to use, its credentials and the sender address are the
owner's to choose. Nothing here has a default for them.
"""

import json
import logging
import os
import smtplib
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol

from aipm_rag.serving import PRODUCTION, serving_environment

logger = logging.getLogger(__name__)

MODE_SETTING = "AIPM_EMAIL_MODE"
FROM_SETTING = "AIPM_EMAIL_FROM"
HOST_SETTING = "AIPM_SMTP_HOST"
PORT_SETTING = "AIPM_SMTP_PORT"
USER_SETTING = "AIPM_SMTP_USER"
PASSWORD_SETTING = "AIPM_SMTP_PASSWORD"
SECURITY_SETTING = "AIPM_SMTP_SECURITY"
BREVO_KEY_SETTING = "AIPM_BREVO_API_KEY"

SMTP = "smtp"
BREVO = "brevo"
LOG = "log"

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
SENDER_NAME = "PM Assistant"

# How the connection to the mail server is protected.
STARTTLS = "starttls"   # connect in the clear, then upgrade; port 587
TLS = "tls"             # TLS from the first byte; port 465
NONE = "none"           # no encryption; a mail server on this machine only
DEFAULT_PORTS = {STARTTLS: 587, TLS: 465, NONE: 25}

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
SEND_TIMEOUT_S = 15

SUBJECT = "Your sign-in link for the PM Assistant"
LINK_MINUTES = 15


class EmailConfigurationError(RuntimeError):
    """Email cannot be sent as configured. Names settings, never values."""


class EmailNotSent(Exception):
    """The link could not be handed to the mail server. Carries no detail:
    the server's reply can repeat the account name."""


class EmailSender(Protocol):
    def send_sign_in_link(self, address: str, link: str) -> None:
        """Deliver `link` to `address`. Raises EmailNotSent."""


def sign_in_text(link: str) -> str:
    """The body of the email: fixed text and the link."""

    return (
        "Use this link to sign in to the PM Assistant:\n\n"
        f"{link}\n\n"
        f"It works once and expires in {LINK_MINUTES} minutes.\n\n"
        "If you did not ask to sign in, ignore this email. Nobody can sign in "
        "without the link.\n"
    )


def sign_in_message(sender: str, address: str, link: str) -> EmailMessage:
    """The email. Fixed text and the link: nothing from a request is in it
    except the address it goes to."""

    message = EmailMessage()
    message["Subject"] = SUBJECT
    message["From"] = sender
    message["To"] = address
    message.set_content(sign_in_text(link))

    return message


class LogSender:
    """Development only: the link goes to the server log, not to a mailbox."""

    def send_sign_in_link(self, address: str, link: str) -> None:
        logger.warning("DEVELOPMENT ONLY sign-in link for %s: %s", address, link)


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    sender: str
    security: str = STARTTLS
    user: str | None = None
    # Not shown when the settings are printed or logged.
    password: str | None = field(default=None, repr=False)


class SmtpSender:
    def __init__(self, settings: SmtpSettings, connect=None):
        self._settings = settings
        # For tests: `(settings) -> an smtplib.SMTP-like object`.
        self._connect = connect or _connect

    def send_sign_in_link(self, address: str, link: str) -> None:
        settings = self._settings

        try:
            message = sign_in_message(settings.sender, address, link)

            with self._connect(settings) as server:
                if settings.security == STARTTLS:
                    server.starttls(context=ssl.create_default_context())

                if settings.user:
                    server.login(settings.user, settings.password or "")

                server.send_message(message)
        except (smtplib.SMTPException, OSError, ValueError) as error:
            # The type only. An SMTP error's text is the server's reply,
            # which can repeat the account; the link and the address are
            # not logged either.
            logger.warning("email: the sign-in link could not be sent (%s)", type(error).__name__)
            raise EmailNotSent() from None


@dataclass(frozen=True)
class BrevoSettings:
    sender: str
    # Not shown when the settings are printed or logged.
    api_key: str = field(repr=False)


def _post(url: str, headers: dict, body: bytes) -> tuple[int, bytes]:
    """One HTTPS POST. Returns the status and the body, also for a refusal."""

    request = urllib.request.Request(url, data=body, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(request, timeout=SEND_TIMEOUT_S) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class BrevoSender:
    """Sends through Brevo's API. The sender address has to be one that is
    verified in the Brevo account."""

    def __init__(self, settings: BrevoSettings, post=None):
        self._settings = settings
        # For tests: `(url, headers, body) -> (status, body)`.
        self._post = post or _post

    def send_sign_in_link(self, address: str, link: str) -> None:
        settings = self._settings
        body = json.dumps({
            "sender": {"email": settings.sender, "name": SENDER_NAME},
            "to": [{"email": address}],
            "subject": SUBJECT,
            "textContent": sign_in_text(link),
        }).encode()
        headers = {
            "api-key": settings.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        try:
            status, reply = self._post(BREVO_URL, headers, body)
        except (OSError, ValueError) as error:
            logger.warning("email: the sign-in link could not be sent (%s)", type(error).__name__)
            raise EmailNotSent() from None

        if not 200 <= status < 300:
            # The status and Brevo's own short code, which is one of a fixed
            # list ("unauthorized", "not_enough_credits", ...). Not its
            # message, which can repeat the address or the sender.
            logger.warning(
                "email: the sign-in link could not be sent (status %s, %s)", status, _brevo_code(reply)
            )
            raise EmailNotSent()


BREVO_CODE_MAX = 64


def _brevo_code(reply: bytes) -> str:
    try:
        code = json.loads(reply).get("code")
    except (ValueError, AttributeError):
        return "no code"

    if not isinstance(code, str) or not code or len(code) > BREVO_CODE_MAX or "@" in code:
        return "no code"

    return "".join(character for character in code if character.isalnum() or character in " _-")


def brevo_settings_from_env() -> BrevoSettings:
    """Raises EmailConfigurationError, naming settings and never values."""

    sender = os.environ.get(FROM_SETTING, "").strip()
    api_key = os.environ.get(BREVO_KEY_SETTING, "").strip()
    missing = [name for name, value in ((BREVO_KEY_SETTING, api_key), (FROM_SETTING, sender)) if not value]

    if missing:
        raise EmailConfigurationError(
            f"{MODE_SETTING} is '{BREVO}' but {' and '.join(missing)} "
            f"{'is' if len(missing) == 1 else 'are'} not set. See docs/sign-in.md."
        )

    if not _sender_address(sender):
        raise EmailConfigurationError(f"{FROM_SETTING} must be one email address.")

    if any(character.isspace() or not character.isprintable() for character in api_key):
        raise EmailConfigurationError(f"{BREVO_KEY_SETTING} is not a key: it contains a space.")

    return BrevoSettings(sender=sender, api_key=api_key)


def _connect(settings: SmtpSettings):
    if settings.security == TLS:
        return smtplib.SMTP_SSL(
            settings.host, settings.port, timeout=SEND_TIMEOUT_S, context=ssl.create_default_context()
        )

    return smtplib.SMTP(settings.host, settings.port, timeout=SEND_TIMEOUT_S)


def _sender_address(value: str) -> bool:
    return (
        value.count("@") == 1
        and not value.startswith("@")
        and not value.endswith("@")
        and not any(character.isspace() or not character.isprintable() for character in value)
    )


def smtp_settings_from_env() -> SmtpSettings:
    """Raises EmailConfigurationError, naming settings and never values."""

    host = os.environ.get(HOST_SETTING, "").strip()
    sender = os.environ.get(FROM_SETTING, "").strip()
    missing = [name for name, value in ((HOST_SETTING, host), (FROM_SETTING, sender)) if not value]

    if missing:
        raise EmailConfigurationError(
            f"Sign-in links are sent by email but {' and '.join(missing)} "
            f"{'is' if len(missing) == 1 else 'are'} not set. For development without "
            f"email, set {MODE_SETTING}={LOG}. See docs/sign-in.md."
        )

    if not _sender_address(sender):
        raise EmailConfigurationError(f"{FROM_SETTING} must be one email address.")

    security = os.environ.get(SECURITY_SETTING, "").strip().lower() or STARTTLS

    if security not in DEFAULT_PORTS:
        raise EmailConfigurationError(
            f"{SECURITY_SETTING} must be '{STARTTLS}', '{TLS}' or '{NONE}'."
        )

    if security == NONE and host.lower() not in LOCAL_HOSTS:
        # The link and the account's password would cross the network in
        # the clear.
        raise EmailConfigurationError(
            f"{SECURITY_SETTING} is '{NONE}', which is allowed only for a mail server on "
            f"this machine."
        )

    raw_port = os.environ.get(PORT_SETTING, "").strip()

    try:
        port = int(raw_port) if raw_port else DEFAULT_PORTS[security]
    except ValueError:
        port = 0

    if not 1 <= port <= 65535:
        raise EmailConfigurationError(f"{PORT_SETTING} must be a port number.")

    user = os.environ.get(USER_SETTING, "").strip() or None
    password = os.environ.get(PASSWORD_SETTING) or None

    if (user is None) != (password is None):
        raise EmailConfigurationError(
            f"Set both {USER_SETTING} and {PASSWORD_SETTING}, or neither."
        )

    if user is not None and security == NONE:
        raise EmailConfigurationError(
            f"{SECURITY_SETTING} is '{NONE}', so no account can be used: its password "
            f"would be sent in the clear."
        )

    return SmtpSettings(
        host=host, port=port, sender=sender, security=security, user=user, password=password
    )


def email_mode() -> str:
    mode = os.environ.get(MODE_SETTING, "").strip().lower() or SMTP

    if mode not in (SMTP, BREVO, LOG):
        raise EmailConfigurationError(f"{MODE_SETTING} must be '{SMTP}', '{BREVO}' or '{LOG}'.")

    return mode


def sender_from_env() -> EmailSender:
    """The sender the environment asks for. Raises EmailConfigurationError.

    Nothing is connected to here: a wrong host or password shows when the
    first link is sent, in the log.
    """

    mode = email_mode()

    if mode == LOG:
        try:
            environment = serving_environment()
        except RuntimeError as error:
            raise EmailConfigurationError(str(error)) from None

        if environment == PRODUCTION:
            raise EmailConfigurationError(
                f"{MODE_SETTING} is '{LOG}', which writes sign-in links to the log and is "
                f"not allowed when AIPM_ENV is '{PRODUCTION}'."
            )

        return LogSender()

    if mode == BREVO:
        return BrevoSender(brevo_settings_from_env())

    return SmtpSender(smtp_settings_from_env())
