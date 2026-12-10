# Monitoring

What to look at during the beta to see where the assistant strains: the log line of each answer, and one admin-only route with the totals.

Status: built and tested with a stand-in model. The numbers have not yet been read on a real run with students.

## Each answer's log line

```
ask request_id=… status=200 evidence=sufficient k=5 retrieved=5 sources=2 turn=- rewritten=False duration_ms=41270 cache=miss queue_ms=0 search_ms=880 generate_ms=40390
```

| Field | Meaning |
|---|---|
| `queue_ms` | Waiting for a turn, when more questions arrive than `AIPM_API_MAX_CONCURRENT` allows. |
| `search_ms` | Retrieval and reranking, including waiting for another question's search to finish. |
| `generate_ms` | Everything the model did: the answer, any retry, and the rewrite of a follow-up. |
| `cache` | `hit`, `miss`, or `off` (a follow-up, or the cache is disabled). |

The three times add up to a little less than `duration_ms`; the rest is storing the turn. The question and the answer are never logged.

## `GET /admin/metrics`

Admins only. Counts and timings since the server process started:

```json
{
  "uptime_s": 5400,
  "answers": {"total": 212, "declined": 31, "follow_ups": 48},
  "cache": {"hit": 60, "miss": 104, "off": 48, "entries": 97, "given_from_entries": 60},
  "errors": {"rate_limited": 4, "busy": 1, "model_unavailable": 2},
  "model_failures": {"ProviderThrottled": 2},
  "left_the_queue": 3,
  "timings": {
    "total":    {"count": 152, "median_ms": 38200, "p95_ms": 71400, "max_ms": 90300},
    "queue":    {"count": 152, "median_ms": 0,     "p95_ms": 21000, "max_ms": 44000},
    "search":   {"count": 152, "median_ms": 900,   "p95_ms": 2100,  "max_ms": 4800},
    "generate": {"count": 152, "median_ms": 36800, "p95_ms": 52000, "max_ms": 61000},
    "from_cache": {"count": 60, "median_ms": 12, "p95_ms": 30, "max_ms": 41}
  },
  "queue": {"answering": 2, "waiting": 0, "max_concurrent": 2, "max_waiting": 8},
  "feedback": {"up": 80, "down": 9, "down_share": 0.101,
               "last_7_days": {"up": 80, "down": 9, "down_share": 0.101}}
}
```

(The figures above are an illustration of the shape, not a measurement.)

How to read it:

- **`timings.queue` p95 climbing** means more students than the server answers at once. Raise `AIPM_API_MAX_CONCURRENT` if the model server has room, or add capacity.
- **`timings.generate`** is the model. If it dominates and is slow, the model or its hardware is the limit, not this server.
- **`errors.busy` or `errors.rate_limited` above zero** means students were turned away: the queue was full, or one student passed their limit.
- **`model_failures`** names what the provider did by error type (`ProviderThrottled` is a rate limit). With a fallback provider, the log line `model: answered by the fallback provider` says how often it stepped in.
- **`cache.hit` against `cache.miss`** is how much the answer cache saves.
- **`feedback.down_share`** is thumbs-down as a share of all ratings; `null` until there is a rating. `feedback` is `null` when the application database cannot be read.
- **`left_the_queue`** counts students who closed the page while waiting.

Timings are of the most recent 500 answers that were not served from the cache. Nothing in the response identifies a user or repeats a question, an answer or a feedback reason.

## Limits

- **The numbers reset when the server restarts** and are per process. With several workers, each call reports the worker that answered it; the feedback totals and cache entries come from the database and are the same everywhere.
- **No history and no alerts.** This is a snapshot to look at, not a time series. If the beta needs graphs or alerts, the log lines carry everything needed to feed a log collector.
- **No per-stage time inside the model call** (first token, citation check). `generate_ms` covers them together.
