"""Run the PM Assistant's HTTP API.

    python -m scripts.serve
    python -m scripts.serve --host 127.0.0.1 --port 8000

The application database is opened first (see docs/app-database.md), then
retrieval is built exactly as for `scripts.ask`: `aipm_rag_knowledge`,
read-only, approved documents only. If either fails the reason is printed
and nothing listens. Ollama is not contacted until a question is asked; `GET
/ready` reports whether it can be used.

Sign-in by invitation is enforced unless AIPM_AUTH_MODE=disabled, and the
server does not start until it and the sending of its email are configured;
see docs/sign-in.md. With sign-in disabled it listens on this machine only,
and refuses any other `--host`. See docs/api.md.

Needs the optional dependencies: uv sync --extra api --extra llm

Exit status: 0 stopped normally, 5 configuration error.
"""

import argparse
import logging
import os
import sys

from aipm_rag.app_database import AppDatabaseConfigurationError, open_app_engine
from aipm_rag.assistant import AssistantConfigurationError, build_pm_assistant
from aipm_rag.auth import AuthConfigurationError, Authenticator, AuthSettings
from aipm_rag.database import create_session_factory
from aipm_rag.serving import PRODUCTION, ServingConfigurationError, serving_environment
from aipm_rag.sign_in_email import EmailConfigurationError, LogSender, sender_from_env

EXIT_OK = 0
EXIT_CONFIGURATION = 5

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
# How the address being listened on reaches the worker processes.
WORKER_HOST_SETTING = "AIPM_API_WORKER_HOST"


def sign_in_settings(host: str) -> AuthSettings:
    """The sign-in settings, refused if they would leave the API open.

    Sign-in may be switched off only for development on this machine: not in
    production, and not when listening on any other address.
    """

    settings = AuthSettings.from_env()

    if not settings.enforced:
        if serving_environment() == PRODUCTION:
            raise AuthConfigurationError(
                "AIPM_AUTH_MODE is 'disabled', which is not allowed when AIPM_ENV is 'production'."
            )

        if host not in LOCAL_HOSTS:
            raise AuthConfigurationError(
                f"AIPM_AUTH_MODE is 'disabled', so the API listens on this machine only; "
                f"refusing --host {host}. Configure sign-in to listen elsewhere; see docs/sign-in.md."
            )

    return settings


def worker_app():
    """The app of one worker process, built from the environment exactly as
    the single-process server builds it. Called by uvicorn in each worker."""

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(process)d %(name)s: %(message)s",
    )

    from aipm_rag.api import create_app

    auth = Authenticator(sign_in_settings(os.environ.get(WORKER_HOST_SETTING, "127.0.0.1")))
    email = sender_from_env() if auth.enforced else None
    storage = create_session_factory(open_app_engine())

    return create_app(pipeline=build_pm_assistant(), storage=storage, auth=auth, email=email)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the PM Assistant's HTTP API.")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--workers", type=int, default=1,
        help="API processes to run. More than one needs AIPM_API_SHARED_STATE=database; see docs/workers.md",
    )
    arguments = parser.parse_args(argv)

    if arguments.workers < 1:
        parser.error("--workers must be at least 1")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        import uvicorn

        from aipm_rag.api import create_app, shared_state
    except ImportError:
        print(
            "Configuration error: the API's dependencies are not installed. "
            "Run: uv sync --extra api --extra llm",
            file=sys.stderr,
        )
        return EXIT_CONFIGURATION

    log = logging.getLogger(__name__)

    try:
        # Sign-in and the application database first: they are quick to
        # refuse, and the retrieval models take seconds to load.
        auth = Authenticator(sign_in_settings(arguments.host))
        email = sender_from_env() if auth.enforced else None
        storage = create_session_factory(open_app_engine())

        if arguments.workers > 1:
            # Each worker would otherwise have its own queue and its own
            # counts, and every limit would be multiplied by their number.
            if not shared_state():
                raise AssistantConfigurationError(
                    f"--workers {arguments.workers} needs AIPM_API_SHARED_STATE=database, so that the "
                    "workers share one queue and one set of limits. See docs/workers.md."
                )

            # Each worker builds its own app: checked here first, so that a
            # setting that is wrong is reported once and not by every worker.
            storage.kw["bind"].dispose()
            app = None
        else:
            app = create_app(pipeline=build_pm_assistant(), storage=storage, auth=auth, email=email)
    except (
        ServingConfigurationError,
        AssistantConfigurationError,
        AppDatabaseConfigurationError,
        AuthConfigurationError,
        EmailConfigurationError,
    ) as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return EXIT_CONFIGURATION

    if not auth.enforced:
        log.warning(
            "Sign-in is disabled (AIPM_AUTH_MODE=disabled): every request acts "
            "as a local admin. For development on this machine only."
        )

    if isinstance(email, LogSender):
        log.warning(
            "Sign-in links are written to this log, not sent (AIPM_EMAIL_MODE=log). "
            "For development only: whoever can read the log can sign in."
        )

    if arguments.host not in LOCAL_HOSTS:
        log.warning(
            "Listening on %s, beyond this machine. There is no rate limit, and "
            "TLS must be provided by a proxy in front; see docs/api.md.",
            arguments.host,
        )

    if app is None:
        os.environ[WORKER_HOST_SETTING] = arguments.host
        log.info("Starting %s workers; each loads its own copy of the retrieval models.", arguments.workers)
        uvicorn.run(
            "scripts.serve:worker_app", factory=True, workers=arguments.workers,
            host=arguments.host, port=arguments.port, log_config=None,
        )
    else:
        uvicorn.run(app, host=arguments.host, port=arguments.port, log_config=None)

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
