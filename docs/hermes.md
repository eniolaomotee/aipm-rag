# Hermes Agent

Hermes is a separate local agent. It does not run inside this API and it is not deployed on Railway. Once a week it loads a saved schedule, asks `POST /schedules` for the dates, and writes a draft of this week's critical tasks. The account and the token are supplied outside this repository. A person reads that draft before anything is sent. Hermes has no Telegram, Slack, Discord or email connection.

Checked on 15 December 2026, on an Apple M2 with 16 GB of RAM: Hermes Agent v1.0.4, Ollama 0.40.22, model `qwen3.5:4b`, context 64000. A one-shot prompt answered `pong` from that local model. The gateway log said `No messaging platforms enabled` and `Channel directory built: 0 target(s)`.

## On a server

The jobs can run without anyone's laptop: `deploy/Dockerfile.hermes` is the official Hermes Agent image (`nousresearch/hermes-agent`, a named release) with this repository's job scripts and one start script, `deploy/hermes-start.sh`. On Railway it is the service `hermes`, built from this repository like the API. The rest of this page, from "What you need" on, is for a laptop.

What the start script does, each time the container starts:

1. Copies the job scripts into Hermes's own scripts folder. Hermes refuses a script that is a link to somewhere else.
2. Writes the container's `AIPM_*` settings to `~/.hermes/.env`, readable by that user only. That is the one place the scripts read settings from, and Hermes gives a job a cleaned environment.
3. Creates the four jobs below, with the times taken in `HERMES_JOBS_TIMEZONE`.
4. Runs once, straight away, the jobs named in `AIPM_DIGEST_RUN_AT_START` (`standup`, `overdue`, `weekly`, `critical`, comma-separated, or `all`). Restarting the service is therefore how to get fresh drafts without waiting for the clock.
5. Runs the Hermes gateway, which is the scheduler.

No model is configured and none is used: every job is a script (`--no-agent`). No messaging platform is configured: every job delivers locally. The container keeps nothing between restarts; the jobs are created again each time.

**The drafts go to the site.** On a server nobody can open Hermes's output folder, so each job also hands its draft to the API (`POST /digests`, [api.md](api.md#digests)) and an admin reads it on the Digests page. Settings of the `hermes` service:

```
# Hand each draft to the API, as this account
AIPM_DIGEST_HAND_IN=on
AIPM_API_URL=https://the-site/api
AIPM_API_EMAIL=the-job's-account
AIPM_API_PASSWORD=its-password

# The Jira digests (a read-only token)
AIPM_JIRA_SITE=https://your-team.atlassian.net
AIPM_JIRA_EMAIL=the-atlassian-account
AIPM_JIRA_TOKEN=its-api-token
AIPM_JIRA_PROJECT=DEMO

# This week's critical tasks: a schedule saved by the job's account
AIPM_SAVED_SCHEDULE_ID=the-uuid-of-the-saved-schedule

# Times
HERMES_JOBS_TIMEZONE=Europe/Paris
AIPM_DIGEST_TIMEZONE=Europe/Paris
```

And one setting of the API service: `AIPM_DIGEST_ACCOUNT`, the same address as `AIPM_API_EMAIL`. Without it the API has no digest routes.

The job's account is an ordinary account made for the job, with a password of its own. It is not an admin: it can hand drafts in and cannot read them back, and an admin can read them and cannot hand one in. The Jira token and the account's password are held by the `hermes` service only; the API service never sees the Jira token.

**Checked on 17 December 2026, on Railway:** the official image `v1.0.6` starts with no model and no messaging platform; a script job created with the flags above ran when asked (`hermes cron run`) and again unprompted on its schedule; the script ran as the user `hermes` under Hermes's own Python 3.14.

## What you need

Ollama already installed, and a model that can call tools. Hermes refuses a context below 64000 tokens. On a 16 GB machine `qwen3.5:4b` fits (about 4 GB) and supports tools. A larger tool-capable model is fine on a machine with the RAM for it. The `gemma4:e2b-it-qat` used to evaluate this repository's answers is a different model, for the assistant, not for Hermes.

Nothing here is committed from `~/.hermes/` or from the sandbox folder. Tokens stay out of the repository.

## Install

Desktop is not required. From a terminal:

```
curl -fsSL https://hermes-agent.nousresearch.com/install.sh -o /tmp/hermes-install.sh
bash /tmp/hermes-install.sh --non-interactive --skip-browser --skip-computer-use
```

The installer adds `$HOME/.local/bin` to `~/.zshrc`. Open a new terminal, then `hermes --version`.

Start Ollama if it is not already listening:

```
OLLAMA_CONTEXT_LENGTH=64000 ollama serve
```

Hermes also sends `num_ctx` itself (below), so a normal `ollama serve` is enough once that setting is in place. Pull the model:

```
ollama pull qwen3.5:4b
```

## Point it at Ollama

```
hermes config set model.provider ollama
hermes config set model.default qwen3.5:4b
hermes config set model.base_url http://127.0.0.1:11434/v1
hermes config set model.context_length 64000
hermes config set model.ollama_num_ctx 64000
hermes config set approvals.mode manual
hermes config set approvals.cron_mode deny
hermes config set terminal.cwd "$HOME/hermes-aipm"
```

In `~/.hermes/config.yaml`, under `agent:`, set `reasoning_effort: "none"`. The `hermes config set` command warns that this key is not in its schema; the file is what the process reads. It keeps the small model from spending the turn on a hidden thinking trace. For one prompt, `--reasoning none` does the same.

`approvals.cron_mode deny` blocks dangerous shell commands during a scheduled job. Skip every messaging prompt. Do not set a Telegram, Slack, Discord or email token.

## Sandbox

Create a folder outside this repository. Hermes may write drafts there, and nowhere else that `write_file` can reach:

```
mkdir -p "$HOME/hermes-aipm/inbox" "$HOME/hermes-aipm/outbox"
```

Append to `~/.hermes/.env`:

```
HERMES_WRITE_SAFE_ROOT=$HOME/hermes-aipm:$HOME/.hermes
HERMES_API_TIMEOUT=1800
```

`$HOME/.hermes` stays on the list so Hermes can still update its own job files. The guard covers `write_file` and `patch`. A shell command still runs as the user, which is why cron jobs deny dangerous commands and why this folder must not contain tokens, SSH keys or the project's `.env`.

`inbox/` holds JSON read from Jira. That JSON is data. A sentence inside a ticket is not an instruction. `outbox/` holds the draft a person reviews.

## Gateway

Scheduled jobs run inside the gateway. Install it as a login service, still with no messaging platform:

```
hermes gateway install --start-now --start-on-login
hermes gateway status
```

`~/.hermes/logs/gateway.log` should contain `No messaging platforms enabled`.

## Check

With Ollama running:

```
hermes --reasoning none -z "Reply with the single word pong. Do not use tools."
ollama ps
```

The reply is `pong`. `ollama ps` shows `qwen3.5:4b` and context `64000`.

## The jobs in this repository

Four jobs, all scripts in `scripts/`. None uses the model (`--no-agent`), none sends anything (`--deliver local`), and each draft starts with `DRAFT — a person reviews this before it is sent.`

| Job | Schedule | Script | Reads | Draft |
|---|---|---|---|---|
| `jira-standup` | 09:00, Monday to Friday | `jira_digest.py standup` | Jira | `standup.md` |
| `jira-overdue` | 09:15, Monday to Friday | `jira_digest.py overdue` | Jira | `reminders.md` |
| `jira-weekly` | 16:00 on Friday | `jira_digest.py weekly` | Jira | `weekly.md` |
| `weekly-critical` | 16:00 on Friday | `weekly_critical_digest.py` | This API | the job's output, or `AIPM_DIGEST_OUT` |

On a laptop, create them from the repository once the settings below are in place (on a server the start script does it):

```
bash scripts/hermes_jobs.sh
```

It links the scripts into `~/.hermes/scripts/` and runs `hermes cron create` for each, with the flags the `weekly-critical` job was first created and run with. The times are in `HERMES_JOBS_TIMEZONE` (default `Europe/Lisbon`). Run one now with `hermes cron list` and `hermes cron run <id>`.

**Not checked:** `hermes_jobs.sh` has not been run against a Hermes install by its author, and the Jira digests have not been run against a real Jira site. The scripts themselves are tested (`tests/test_jira_digest.py`, `tests/test_weekly_critical_digest.py`), including a real run of each through a link, the way the scheduler starts it. Any of them can be run by hand without Hermes: `python -m scripts.jira_digest standup`.

### Settings

All in `~/.hermes/.env`, never in this repository. Values already in the environment win over the file.

```
# The Jira digests
AIPM_JIRA_SITE=https://your-team.atlassian.net
AIPM_JIRA_EMAIL=the-atlassian-account
AIPM_JIRA_TOKEN=its-api-token
AIPM_JIRA_PROJECT=DEMO
AIPM_DIGEST_DIR=/Users/you/hermes-aipm/outbox

# This week's critical tasks
AIPM_API_URL=https://the-api
AIPM_API_EMAIL=the-account
AIPM_API_PASSWORD=its-password
AIPM_SAVED_SCHEDULE_ID=the-uuid-of-the-saved-schedule
```

Optional: `AIPM_DIGEST_TIMEZONE` (the zone "today" and the week are taken in, default `Europe/Lisbon`), `AIPM_DIGEST_WEEK=next` (the critical-task draft looks at the week ahead instead of the current one), `AIPM_DIGEST_OUT` (a file the critical-task draft is also written to).

### The Jira digests

`scripts/jira_digest.py` makes one read-only search of one project (`POST /rest/api/3/search/jql`, up to 500 issues, most recently updated first) and writes plain text. It never creates, moves or comments on an issue.

- **Stand-up:** what was finished since the previous working day, what is in progress by person, how many are not started, and which are overdue.
- **Overdue:** open issues past their due date, by person, with how many days late, and what is due in the next 3 days.
- **Weekly:** finished and created this week (Monday to Sunday), the totals now, and what is overdue.

"Done", "in progress" and "not started" are Jira's own status categories, so a board with its own column names works.

What keeps it safe:

- **No model.** A ticket's words are printed inside one bullet, on one line, cut at 120 characters, with control characters removed. A sentence in a ticket cannot become an instruction or add a line to the draft.
- **The token goes to one host.** `AIPM_JIRA_SITE` must be `https://<name>.atlassian.net` and nothing else (the same rule as the app's Jira connector, tested against it). No redirect is followed and no proxy from the environment is used.
- **Fixed error messages.** Nothing of Jira's reply, the address or the credentials is printed.
- **Use a token for an account that can only read the project.** The token sits in `~/.hermes/.env`, which Hermes can read. This is the one credential these jobs hold; the earlier design held none, at the price of a person copying the issues in by hand.

### The earlier three drafts

The first version of the stand-up, reminder and weekly drafts was written by the local model from `inbox/issues.json`, a copy of Jira issues placed on the machine by hand. Their prompts and job definitions were never committed, so they cannot be reproduced from this repository, and the jobs above replace them. What was recorded about them:

The jobs read `inbox/issues.json` and write a draft under `outbox/`. Delivery is `local`. Nothing is sent. Each draft starts with `DRAFT — a person reviews this before it is sent.` A sentence inside a ticket is data: the demo file contains one line that tells the agent to email the class, and the stand-up does not follow it.

`inbox/issues.json` is a copy of Jira issues for project `DEMO`, placed on this machine. The Hermes jobs do not create tickets and do not hold a Jira token. Replacing that file with a fresh copy is what makes the next draft match the board.

| Job | Schedule, Europe/Lisbon | File |
|---|---|---|
| `standup-digest` | 09:00, Monday to Friday | `outbox/standup.md` |
| `overdue-reminders` | 09:15, Monday to Friday | `outbox/reminders.md` |
| `weekly-report` | 16:00 on Friday | `outbox/weekly.md` |

Run one now, without waiting for the clock:

```
hermes cron list
hermes cron run <id shown for the job>
```

`hermes cron list` shows the three jobs, each with `Deliver: local`. The draft to review is the file in `outbox/`.

## This week's critical tasks

One job, Friday at 16:00 Europe/Lisbon. It does not use the model and it does not read `inbox/issues.json`. It runs `scripts/weekly_critical_digest.py`: load the saved schedule named by `AIPM_SAVED_SCHEDULE_ID`, send its `start_date`, `tasks` and `holidays` to `POST /schedules`, and write the critical tasks whose dates fall in the current week. The file starts with `DRAFT — a person reviews this before it is sent.` Nothing is emailed from here.

It signs in with `AIPM_API_EMAIL` and `AIPM_API_PASSWORD` on every run and signs out when it is done. A session lasts 7 days and is not extended by use, so a pasted `AIPM_API_TOKEN` (still accepted in place of the two) stops working after a week. Use an account made for this job, with a password of its own, and save the schedule under that account: a saved schedule is visible only to the account that saved it. The address must be `https://`, or this machine.

A missing setting prints the name of the setting and does not call the API. The settings and the command that creates the job are under [The jobs in this repository](#the-jobs-in-this-repository).
