#!/usr/bin/env bash
# Start Hermes Agent with this repository's digest jobs, on a server.
#
# 1. Puts the job scripts where Hermes accepts them ($HERMES_HOME/scripts).
# 2. Writes the AIPM_* settings of this container to ~/.hermes/.env, the one
#    place the scripts read them, readable by this user only. Hermes gives a
#    job a cleaned environment, so they cannot be relied on to arrive there.
# 3. Creates the four jobs unless they are already there (a volume keeps them).
# 4. Runs once, now, the jobs named in AIPM_DIGEST_RUN_AT_START
#    (standup, overdue, weekly, critical, comma-separated, or "all"), so a
#    restart gives fresh drafts without waiting for the clock.
# 5. Runs the Hermes gateway, which is the scheduler, in the foreground.
#
# No model is used (--no-agent), nothing is sent (--deliver local), and no
# value of a setting is printed. See docs/hermes.md, "On a server".
set -euo pipefail

home="${HERMES_HOME:-$HOME/.hermes}"
zone="${HERMES_JOBS_TIMEZONE:-Europe/Lisbon}"
source_dir="${AIPM_JOB_SCRIPTS:-/opt/aipm/scripts}"

mkdir -p "$home/scripts" "$HOME/.hermes"

# Copies, not links: Hermes refuses a script that resolves outside its folder.
# One file, three names: the Jira digest is chosen by the name it is started under.
cp "$source_dir/weekly_critical_digest.py" "$home/scripts/weekly_critical_digest.py"
for kind in standup overdue weekly; do
  cp "$source_dir/jira_digest.py" "$home/scripts/jira_$kind.py"
done

(umask 077; env | grep '^AIPM_' > "$HOME/.hermes/.env" || true)
echo "[aipm] settings written: $(grep -c '' "$HOME/.hermes/.env") (names only: $(cut -d= -f1 "$HOME/.hermes/.env" | sort | tr '\n' ' '))"

existing="$(hermes cron list 2>/dev/null || true)"

job() {  # name, cron expression, script
  if grep -Eq "Name:[[:space:]]+$1\$" <<<"$existing"; then
    echo "[aipm] job $1 is already there"
    return
  fi

  hermes cron create "$2" \
    --name "$1" \
    --deliver local \
    --no-agent \
    --no-wrap-response \
    --timezone "$zone" \
    --grace-minutes 0 \
    --script "$3" >/dev/null
  echo "[aipm] job $1 created ($2, $zone)"
}

job jira-standup    "0 9 * * 1-5"  jira_standup.py
job jira-overdue    "15 9 * * 1-5" jira_overdue.py
job jira-weekly     "0 16 * * 5"   jira_weekly.py
job weekly-critical "0 16 * * 5"   weekly_critical_digest.py

now="${AIPM_DIGEST_RUN_AT_START:-}"
[ "$now" = "all" ] && now="standup,overdue,weekly,critical"

for kind in ${now//,/ }; do
  case "$kind" in
    standup|overdue|weekly) name="jira-$kind" ;;
    critical) name="weekly-critical" ;;
    *) echo "[aipm] AIPM_DIGEST_RUN_AT_START: unknown job, skipped"; continue ;;
  esac

  # Hermes says whether the run succeeded; the draft itself goes to its
  # output folder (and to the API when handing in is on), not to this log.
  if result="$(hermes cron run "$name" 2>&1)"; then
    echo "[aipm] ran $name now: $(grep -Eo 'Ran now: [a-z]+' <<<"$result" || echo done)"
  else
    echo "[aipm] ran $name now: FAILED"
  fi
done

echo "[aipm] starting the Hermes gateway (scheduler)"
exec hermes gateway run --no-supervise
