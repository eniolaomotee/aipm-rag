"""The deployment files agree with each other and with what the docs promise.
They are not run here: this only keeps them from drifting."""

import re
from pathlib import Path

import pytest

from aipm_rag.app_models import APP_TABLES

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
COMPOSE = (DEPLOY / "compose.yaml").read_text()
EXAMPLE = (DEPLOY / ".env.example").read_text()
GUIDE = (ROOT / "docs" / "deployment.md").read_text()


def service(name: str) -> str:
    """The text of one service of the Compose file."""

    found = re.search(rf"^  {name}:\n(.*?)(?=^  \w[\w-]*:\n|^\w)", COMPOSE, re.M | re.S)
    assert found, name

    return found.group(1)


def test_every_setting_the_compose_file_asks_for_is_in_the_example():
    asked = set(re.findall(r"\$\{([A-Z_]+)", COMPOSE))
    offered = set(re.findall(r"^([A-Z_]+)=", EXAMPLE, re.M))

    # Optional, with defaults in the Compose file.
    optional = {"AIPM_GEN_HOST", "AIPM_API_SHARED_STATE", "DB_NAME"}

    assert asked - offered - optional == set()
    assert offered - asked == set(), "a setting in the example that nothing reads"


def test_the_example_holds_no_secret():
    for name, value in re.findall(r"^([A-Z_]+)=(.*)$", EXAMPLE, re.M):
        if any(word in name for word in ("PASSWORD", "KEY", "EMAILS", "FROM")):
            assert value == "", name


def test_the_api_is_given_only_the_least_privileged_roles():
    api = service("api")

    assert "SERVING_DB_USER" in api and "APP_DB_USER" in api
    assert "DB_OWNER" not in api and not re.search(r"^\s+DB_(USER|PASSWORD):", api, re.M)
    assert "AIPM_ENV: production" in api
    # The owner's credentials go to the database and to the by-hand admin container only.
    assert "DB_OWNER_PASSWORD" in service("db") and "DB_OWNER_PASSWORD" in service("admin")
    assert 'profiles: ["admin"]' in service("admin")


def test_only_the_proxy_is_reachable_from_outside():
    for name in ("db", "api", "ollama", "admin"):
        assert not re.search(r"^\s+ports:", service(name), re.M), name

    assert '"443:443"' in service("web")


def test_the_forwarded_address_is_trusted_from_the_proxy_alone():
    address = re.search(r"FORWARDED_ALLOW_IPS: (\S+)", service("api")).group(1)

    assert address != "*" and f"ipv4_address: {address}" in service("web")


def test_the_proxy_serves_the_page_for_emailed_links_and_forwards_the_api():
    caddy = (DEPLOY / "Caddyfile").read_text()

    assert "try_files {path} /index.html" in caddy
    assert "handle_path /api/*" in caddy and "reverse_proxy api:8000" in caddy
    assert "flush_interval -1" in caddy                     # progress events are not buffered
    assert "https://${SITE_ADDRESS:?}/sign-in/verify" in service("api")


def test_the_page_is_built_against_the_real_backend():
    web = (DEPLOY / "Dockerfile.web").read_text()

    assert "VITE_API_MODE=http" in web and "npm ci" in web


def test_the_api_image_does_not_run_as_root_and_takes_no_secret_file():
    image = (DEPLOY / "Dockerfile.api").read_text()
    ignored = (ROOT / ".dockerignore").read_text().split()

    assert re.search(r"^USER aipm$", image, re.M)
    assert ".env" in ignored and "**/.env" in ignored
    assert not re.search(r"COPY .*\.env", image)


def test_the_guide_grants_every_application_table():
    grant = re.search(r"GRANT SELECT, INSERT, UPDATE, DELETE\s+ON (.*?) TO aipm_app;", GUIDE, re.S).group(1)

    assert {name.strip() for name in grant.replace("\n", " ").split(",")} == set(APP_TABLES)


@pytest.mark.parametrize("name", ["aipm_rag_app", "aipm_rag_knowledge"])
def test_the_backup_script_knows_both_databases_and_no_other(name):
    script = (DEPLOY / "backup.sh").read_text()

    assert name in script and "Unknown database" in script and "umask 077" in script


def test_the_linux_install_brings_no_gpu_libraries():
    """The server runs its two retrieval models on CPU. The lock file must
    keep choosing PyTorch's CPU-only build on Linux."""

    lock = (ROOT / "uv.lock").read_text()

    assert 'name = "nvidia-' not in lock
    assert "download.pytorch.org/whl/cpu" in lock


RAILWAY = (DEPLOY / "Caddyfile.railway").read_text()


def test_on_railway_the_proxy_obtains_no_certificate_and_listens_where_it_is_told():
    assert "auto_https off" in RAILWAY
    assert ":{$PORT:8080} {" in RAILWAY
    assert "reverse_proxy {$API_UPSTREAM}" in RAILWAY


def test_on_railway_the_api_is_told_one_client_address_and_nothing_the_caller_sent():
    assert "client_ip_headers X-Real-IP" in RAILWAY
    assert "header_up X-Forwarded-For {client_ip}" in RAILWAY
    # Not the incoming list, which a caller can start with anything.
    assert "{http.request.header.X-Forwarded-For}" not in RAILWAY


def test_the_railway_proxy_serves_the_page_and_the_api_like_the_single_server_one():
    single = (DEPLOY / "Caddyfile").read_text()

    for line in ("handle_path /api/* {", "flush_interval -1", "try_files {path} /index.html",
                 'X-Frame-Options "DENY"', 'Referrer-Policy "no-referrer"'):
        assert line in RAILWAY and line in single, line


def test_the_page_image_uses_the_single_server_proxy_unless_told_otherwise():
    recipe = (DEPLOY / "Dockerfile.web").read_text()

    assert "ARG CADDYFILE=deploy/Caddyfile\n" in recipe
    assert "COPY ${CADDYFILE} /etc/caddy/Caddyfile" in recipe
