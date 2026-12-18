# Using the scheduler from your own code

The scheduler is an HTTP API. You send a list of tasks with their durations and dependencies; it returns every task's dates, its slack, the project's finish date and the critical path. That is the data of a Gantt chart: the server does not draw one, your code does.

The full contract, with every field and error, is in [api.md](api.md#schedules-and-the-critical-path). This page is the short way in.

**Base address of the live site:** `https://web-production-10226a38.up.railway.app/api`

## What you need

An account on the site with a password. Create one on the site's "Create an account" page. There are no API keys: a program signs in like a person and gets a session token.

## Three calls

**1. Sign in.** No session needed.

```bash
curl -s -X POST "$AIPM_API_URL/auth/password-sessions" \
  -H 'Content-Type: application/json' \
  -d '{"email": "you@example.com", "password": "your password"}'
```

The response has a `token`. Send it as `Authorization: Bearer <token>` on every other call. A session lasts seven days.

**2. Compute a schedule.**

```bash
curl -s -X POST "$AIPM_API_URL/schedules" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
    "start_date": "2027-01-04",
    "tasks": [
      {"id": "REQ",   "name": "Gather requirements",     "duration_days": 5, "depends_on": []},
      {"id": "DES",   "name": "Design the solution",     "duration_days": 5, "depends_on": ["REQ"]},
      {"id": "PLAN",  "name": "Write the test plan",     "duration_days": 3, "depends_on": ["REQ"]},
      {"id": "BUILD", "name": "Build the first release", "duration_days": 8, "depends_on": ["DES"]},
      {"id": "TEST",  "name": "Test and fix",            "duration_days": 4, "depends_on": ["BUILD", "PLAN"]},
      {"id": "HAND",  "name": "Hand over and present",   "duration_days": 2, "depends_on": ["TEST"]}
    ],
    "holidays": []
  }'
```

The response is `{"schedule": {...}}`:

```json
{
  "start_date": "2027-01-04",
  "finish_date": "2027-02-04",
  "duration_days": 24,
  "critical_path": ["REQ", "DES", "BUILD", "TEST", "HAND"],
  "calendar": "weekdays",
  "holidays": [],
  "tasks": [
    {"id": "PLAN", "name": "Write the test plan", "duration_days": 3, "depends_on": ["REQ"],
     "start_date": "2027-01-11", "finish_date": "2027-01-13",
     "earliest_start": 6, "earliest_finish": 8, "latest_start": 16, "latest_finish": 18,
     "slack_days": 10, "critical": false}
  ]
}
```

(one task shown; all six come back.)

**3. Sign out** when you are done: `DELETE /auth/sessions/current` with the same header. Status 204.

## Drawing the chart

Each task is one bar:

- it starts at `start_date` and ends at `finish_date`, both inclusive; or, counted in working days, from `earliest_start` to `earliest_finish`, the project's first day being 1;
- colour it differently when `critical` is true;
- `slack_days` is how far it can slip without moving the finish date; `latest_finish` is where the slack ends;
- `depends_on` gives the arrows.

Day numbers skip weekends and the `holidays` you sent, so a chart drawn from day numbers has no gaps and one drawn from dates does.

## The other routes

| Route | What it does |
|---|---|
| `POST /schedules/draft` | Turns a description ("A booking website for a small clinic, built by four students over a term") into a draft task list you can edit and send to `POST /schedules`. This one asks the language model, so it counts towards the question limits. |
| `POST /saved-schedules`, `GET /saved-schedules`, `GET`, `PUT`, `DELETE /saved-schedules/{id}` | Keep a schedule's input under a name in your account. |

## A complete example

`scripts/schedule_api_example.py` does the three calls and prints a text Gantt chart. It uses the standard library only, so it can be copied into another project.

```bash
AIPM_API_URL=https://web-production-10226a38.up.railway.app/api \
AIPM_API_EMAIL=you@example.com AIPM_API_PASSWORD='...' \
python -m scripts.schedule_api_example
```

```
2027-01-04 to 2027-02-04: 24 working days (32 calendar days)
Critical path: REQ -> DES -> BUILD -> TEST -> HAND
Gather requirements      |#####                   |  2027-01-04 to 2027-01-08, critical
Design the solution      |     #####              |  2027-01-11 to 2027-01-15, critical
Write the test plan      |     ===                |  2027-01-11 to 2027-01-13, 10 days of slack
Build the first release  |          ########      |  2027-01-18 to 2027-01-27, critical
Test and fix             |                  ####  |  2027-01-28 to 2027-02-02, critical
Hand over and present    |                      ##|  2027-02-03 to 2027-02-04, critical
```

This output is from a run against the live site on 2026-12-18.

## Rules and limits

- At most 60 tasks, 20 dependencies each, durations of 1 to 365 working days, 100 holidays.
- Working days are Monday to Friday. The server knows no public holidays: send the dates.
- Every dependency is finish-to-start with no lag.
- `POST /schedules` asks no model, stores nothing and does not count towards the question limits, so it can be called on every edit.
- A mistake in the input is 422 `invalid_schedule` with a message that names the task, for example `Tasks "B" and "D" depend on each other, directly or through other tasks.` It is safe to show.
- 401 `unauthenticated` means the token is missing or has ended: sign in again.

## Known limits

- **No API keys.** A program holds an account's password. Use an account made for the program, not a person's.
- **Server-side callers only.** A page on another website cannot call the API from the browser: only the origins in `AIPM_API_CORS_ORIGINS` are allowed. Ask the owner to add yours, or call from your server.
- **No chart image.** The API returns data; it does not render a PNG or SVG.
- **No interactive docs on the live site.** `/docs` and `/openapi.json` are served only when sign-in is switched off, which is local development.
