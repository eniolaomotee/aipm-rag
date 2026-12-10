"""Run the PM Assistant's HTTP API.

    python -m scripts.serve
    python -m scripts.serve --host 127.0.0.1 --port 8000

The application database is opened first (see docs/app-database.md), then
retrieval is built exactly as for `scripts.ask`: `aipm_rag_knowledge`,
read-only, approved documents only. If either fails the reason is printed
and nothing listens. Ollama is not contacted until a question is asked; `GET
/ready` reports whether it can be used.

The API has no authentication and no rate limit. It listens on this machine
only unless `--host` says otherwise; both are required before it is exposed
any more widely. See docs/api.md.

Needs the optional dependencies: uv sync --extra api --extra llm

Exit status: 0 stopped normally, 5 configuration error.
"""

import argparse
import logging
import sys

from aipm_rag.app_database import AppDatabaseConfigurationError, open_app_engine
from aipm_rag.assistant import AssistantConfigurationError, build_pm_assistant
from aipm_rag.database import create_session_factory
from aipm_rag.serving import ServingConfigurationError

EXIT_OK = 0
EXIT_CONFIGURATION = 5

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the PM Assistant's HTTP API.")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on")
    parser.add_argument("--port", type=int, default=8000)
    arguments = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        import uvicorn

        from aipm_rag.api import create_app
    except ImportError:
        print(
            "Configuration error: the API's dependencies are not installed. "
            "Run: uv sync --extra api --extra llm",
            file=sys.stderr,
        )
        return EXIT_CONFIGURATION

    try:
        # The application database first: it is quick to refuse, and the
        # retrieval models take seconds to load.
        storage = create_session_factory(open_app_engine())
        app = create_app(pipeline=build_pm_assistant(), storage=storage)
    except (
        ServingConfigurationError,
        AssistantConfigurationError,
        AppDatabaseConfigurationError,
    ) as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return EXIT_CONFIGURATION

    if arguments.host not in LOCAL_HOSTS:
        logging.getLogger(__name__).warning(
            "Listening on %s, beyond this machine. The API has no "
            "authentication and no rate limit; see docs/api.md.",
            arguments.host,
        )

    uvicorn.run(app, host=arguments.host, port=arguments.port, log_config=None)

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
