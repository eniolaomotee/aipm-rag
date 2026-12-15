# Hermes Agent

Hermes is a separate local agent. It does not run inside this API and it is not deployed on Railway. Once a week it loads a saved schedule, asks `POST /schedules` for the dates, and writes a draft of this week's critical tasks. The account and the token are supplied outside this repository. A person reads that draft before anything is sent. Hermes has no Telegram, Slack, Discord or email connection.

Checked on 15 December 2026, on an Apple M2 with 16 GB of RAM: Hermes Agent v1.0.4, Ollama 0.40.22, model `qwen3.5:4b`, context 64000. A one-shot prompt answered `pong` from that local model. The gateway log said `No messaging platforms enabled` and `Channel directory built: 0 target(s)`.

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

## The three drafts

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

Whoever connects Hermes to the API puts these three lines in `~/.hermes/.env`. They are not committed.

```
AIPM_API_URL=https://the-api
AIPM_API_TOKEN=the-bearer-token
AIPM_SAVED_SCHEDULE_ID=the-uuid-of-the-saved-schedule
```

`AIPM_DIGEST_OUT` is where the draft is written. Leave it unset to use only the job's own output.

Point the job at the script in this repository:

```
mkdir -p "$HOME/.hermes/scripts"
ln -sf "$PWD/scripts/weekly_critical_digest.py" "$HOME/.hermes/scripts/weekly_critical_digest.py"
hermes cron create "0 16 * * 5" \
  --name weekly-critical \
  --deliver local \
  --no-agent \
  --no-wrap-response \
  --timezone Europe/Lisbon \
  --grace-minutes 0 \
  --script "$HOME/.hermes/scripts/weekly_critical_digest.py"
```

Run it once, after the three lines are in place: `hermes cron run` with the id from `hermes cron list`. The draft is the job's output. A missing setting prints the name of the setting and does not call the API.
