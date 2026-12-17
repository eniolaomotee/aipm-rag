"""The deployment files agree with each other and with what the docs promise.
They are not run here: this only keeps them from drifting."""

import os
import re
import secrets
import stat
import subprocess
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


# --- Hermes Agent on a server ------------------------------------------------------

HERMES_IMAGE = (DEPLOY / "Dockerfile.hermes").read_text()
HERMES_START = DEPLOY / "hermes-start.sh"

# Stands in for the `hermes` command: keeps what it was asked, one line each.
FAKE_HERMES = """#!/usr/bin/env bash
echo "$*" >> "$HERMES_CALLS"
if [ "$1 $2" = "cron list" ]; then cat "$HERMES_LISTED"; fi
if [ "$1 $2" = "cron run" ]; then
  if [ "$3" = "weekly-critical" ]; then echo "Ran now: failed."; exit 1; fi
  echo "Ran now: succeeded."
fi
exit 0
"""


def test_the_hermes_image_is_the_official_one_at_a_named_release_with_no_secret():
    assert re.search(r"^FROM nousresearch/hermes-agent:v\d+\.\d+\.\d+$", HERMES_IMAGE, re.M)
    assert 'CMD ["/opt/aipm/start.sh"]' in HERMES_IMAGE
    assert "scripts/jira_digest.py scripts/weekly_critical_digest.py" in HERMES_IMAGE
    assert not re.search(r"COPY .*\.env|TOKEN|PASSWORD|API_KEY", HERMES_IMAGE)


def start_hermes(tmp_path, listed="", **settings):
    """Run the start script with a stand-in `hermes`. -> (what it printed, the calls, the home)."""

    home, tools = tmp_path / "home", tmp_path / "bin"
    home.mkdir(), tools.mkdir()
    fake = tools / "hermes"
    fake.write_text(FAKE_HERMES)
    fake.chmod(0o755)
    (tmp_path / "listed").write_text(listed)
    calls = tmp_path / "calls"
    calls.write_text("")

    run = subprocess.run(
        ["bash", str(HERMES_START)], capture_output=True, text=True, timeout=30,
        env={
            "PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(home), "HERMES_HOME": str(home / "data"),
            "AIPM_JOB_SCRIPTS": str(ROOT / "scripts"), "HERMES_CALLS": str(calls),
            "HERMES_LISTED": str(tmp_path / "listed"), **settings,
        },
    )
    assert run.returncode == 0, run.stderr

    return run.stdout + run.stderr, calls.read_text().splitlines(), home


def test_the_start_script_creates_four_script_jobs_that_deliver_locally_and_runs_the_gateway(tmp_path):
    token, password = secrets.token_urlsafe(24), secrets.token_urlsafe(12)
    said, calls, home = start_hermes(
        tmp_path, AIPM_JIRA_TOKEN=token, AIPM_API_PASSWORD=password, AIPM_JIRA_PROJECT="DEMO",
        HERMES_JOBS_TIMEZONE="Europe/Paris", OTHER_SECRET="not-ours",
    )

    created = [call for call in calls if call.startswith("cron create")]
    assert len(created) == 4
    for call in created:
        assert "--no-agent" in call and "--deliver local" in call and "--timezone Europe/Paris" in call
    assert {call.split("--name ")[1].split()[0] for call in created} == {
        "jira-standup", "jira-overdue", "jira-weekly", "weekly-critical",
    }
    # Nothing is run unless asked, and the last thing started is the scheduler.
    assert not any(call.startswith("cron run") for call in calls)
    assert calls[-1] == "gateway run --no-supervise"

    # The scripts are copies inside Hermes's folder: it refuses a link that leaves it.
    scripts = home / "data" / "scripts"
    assert sorted(path.name for path in scripts.iterdir()) == [
        "jira_overdue.py", "jira_standup.py", "jira_weekly.py", "weekly_critical_digest.py",
    ]
    assert not any(path.is_symlink() for path in scripts.iterdir())

    # Only this application's settings are written, for this user only, and no value is printed.
    kept = home / ".hermes" / ".env"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert f"AIPM_JIRA_TOKEN={token}" in kept.read_text() and "OTHER_SECRET" not in kept.read_text()
    assert token not in said and password not in said and "AIPM_JIRA_TOKEN" in said


def test_the_start_script_runs_the_jobs_asked_for_and_says_which_failed(tmp_path):
    said, calls, _ = start_hermes(tmp_path, AIPM_DIGEST_RUN_AT_START="standup,critical,nonsense")

    assert [call for call in calls if call.startswith("cron run")] == [
        "cron run jira-standup", "cron run weekly-critical",
    ]
    assert "ran jira-standup now: Ran now: succeeded" in said
    assert "ran weekly-critical now: FAILED" in said
    assert "unknown job, skipped" in said
    assert calls[-1] == "gateway run --no-supervise"


def test_the_start_script_does_not_create_a_job_that_is_already_there(tmp_path):
    listed = "  abc123 [active]\n    Name:      jira-standup\n    Schedule:  0 9 * * 1-5\n"
    said, calls, _ = start_hermes(tmp_path, listed=listed, AIPM_DIGEST_RUN_AT_START="all")

    created = [call.split("--name ")[1].split()[0] for call in calls if call.startswith("cron create")]
    assert sorted(created) == ["jira-overdue", "jira-weekly", "weekly-critical"]
    assert "job jira-standup is already there" in said
    assert len([call for call in calls if call.startswith("cron run")]) == 4
