#!/usr/bin/env bash
# Create the Hermes jobs this repository defines. Run it once, from the
# repository, after the steps in docs/hermes.md:
#
#     bash scripts/hermes_jobs.sh
#
# Every job runs a script (--no-agent: no model reads or writes anything)
# and delivers locally: nothing is sent. Settings and credentials are read
# from ~/.hermes/.env by the scripts; none is written here.
#
# The times are in HERMES_JOBS_TIMEZONE (default Europe/Lisbon). Running
# it twice creates the jobs twice: remove the old ones first with
# `hermes cron list` and `hermes cron remove <id>`.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
scripts="$HOME/.hermes/scripts"
zone="${HERMES_JOBS_TIMEZONE:-Europe/Lisbon}"

command -v hermes >/dev/null || { echo "hermes is not installed: see docs/hermes.md" >&2; exit 1; }
mkdir -p "$scripts"

# One file, three names: the digest is chosen by the name it is started under.
ln -sf "$repo/scripts/weekly_critical_digest.py" "$scripts/weekly_critical_digest.py"
for kind in standup overdue weekly; do
  ln -sf "$repo/scripts/jira_digest.py" "$scripts/jira_$kind.py"
done

job() {  # name, cron expression, script
  hermes cron create "$2" \
    --name "$1" \
    --deliver local \
    --no-agent \
    --no-wrap-response \
    --timezone "$zone" \
    --grace-minutes 0 \
    --script "$scripts/$3"
}

job jira-standup    "0 9 * * 1-5"  jira_standup.py
job jira-overdue    "15 9 * * 1-5" jira_overdue.py
job jira-weekly     "0 16 * * 5"   jira_weekly.py
job weekly-critical "0 16 * * 5"   weekly_critical_digest.py

hermes cron list
