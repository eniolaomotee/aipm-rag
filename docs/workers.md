# Running several API workers

By default the API is one process, and the question queue and every limit live in its memory. This page is about running two to four processes ("workers") behind one port, and what has to be shared between them for that to be safe.

Status: built and tested. Tried once for real on the development laptop: two workers, one slot and one waiting place, five questions sent at once; two were answered (the second after waiting its turn) and three were refused as `busy`, counted across both processes. Not yet run on a server, under load, or behind a proxy.

## Do you need it?

Probably not at first. One worker already answers several questions at once (`AIPM_API_MAX_CONCURRENT`), because the slow part, the model, runs outside this process. More workers help when:

- the search step becomes the bottleneck (one worker runs one search at a time; `timings.search` and `queue` in [monitoring](monitoring.md) show it), or
- you want the API to stay up while one process restarts.

Each worker loads its own copy of the embedding model, the reranker and the BM25 index, so memory use and start-up time multiply by the number of workers. More workers do not make the model faster.

## How to run it

1. Migrate the application database and grant the new tables (once; see [app-database.md](app-database.md)).
2. Set `AIPM_API_SHARED_STATE=database`.
3. Start with `uv run python -m scripts.serve --workers 2`.

The server refuses `--workers` above 1 without step 2: each worker would have its own queue and counts, and every limit would be multiplied by the number of workers.

`AIPM_API_SHARED_STATE=database` also works with one worker. It makes the limits survive a restart, at the cost of a few small database queries per question.

## What is shared

| | `memory` (default) | `database` |
|---|---|---|
| Questions answered at once, and the waiting queue | per process | all workers together |
| One question at a time per user | per process | all workers |
| Per-user hourly and daily question limits | per process, reset on restart | all workers, survive a restart |
| Sign-in link and exchange limits, daily email caps | per process, reset on restart | all workers, survive a restart |
| Answer cache, conversations, feedback, sessions | database, always shared | same |

Still per process in both modes, by design:

- **Monitoring counters** ([monitoring.md](monitoring.md)): each call to `GET /admin/metrics` reports the worker that answered it. In `database` mode its `queue` numbers are for all workers.
- **The fallback provider's rest period** ([model-provider.md](model-provider.md)): each worker learns separately that the first provider is failing.

## How it works

Two tables in the application database: `queue_tickets` (one row per question waiting or being answered) and `limit_events` (one row per counted attempt). Changes to the queue take one database advisory lock for a few milliseconds, so places are given in order of joining across all workers. Time is the database's clock.

A worker that dies cannot hold a place: each worker marks its tickets as seen every 5 seconds, and a ticket not seen for 30 seconds is removed by whichever worker looks next.

Users, conversations, email addresses and client addresses are stored in these tables only as SHA-256 hashes. The tables can count; they cannot say who.

## Behaviour that differs from one process

- A waiting question checks its place twice a second, so its turn can start up to half a second after the slot frees.
- If the application database cannot be reached, a question is refused with `storage_unavailable` (503) before any work, since its place cannot be recorded. In `memory` mode only conversations need the database.
- After a worker is killed, its slots stay taken for up to 30 seconds.

## Known limits

- **Not load-tested.** `scripts/load_test.py` has not been run against several workers.
- **A setting that is wrong is reported by every worker**, and uvicorn restarts workers that fail to start. Check the settings with a single worker first.
- **`AIPM_API_MAX_CONCURRENT` is the total across workers** in `database` mode, and should still match what the model server can take (`OLLAMA_NUM_PARALLEL`, or the provider's limit); see [api.md](api.md#concurrency).
