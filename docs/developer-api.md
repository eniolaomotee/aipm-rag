# Using the scheduler from your own code

The scheduler is an HTTP API. You send a list of tasks with their durations and dependencies; it returns every task's dates, its slack, the project's finish date and the critical path. That is the data of a Gantt chart: the server does not draw one, your code does.

The full contract, with every field and error, is in [api.md](api.md#schedules-and-the-critical-path). This page is the short way in.

**Base address of the live site:** `https://web-production-10226a38.up.railway.app/api`

## The quick way: no sign-in

`POST https://web-production-10226a38.up.railway.app/api/public/schedules`

Send the task list, get the schedule. No account, no token, and a page on any website may call it. At most 60 requests a minute from one address.

```bash
curl -s -X POST https://web-production-10226a38.up.railway.app/api/public/schedules \
  -H 'Content-Type: application/json' \
  -d '{
    "start_date": "2027-01-04",
    "tasks": [
      {"id": "A", "name": "Design", "duration_days": 5,  "depends_on": []},
      {"id": "B", "name": "Build",  "duration_days": 10, "depends_on": ["A"]},
      {"id": "C", "name": "Docs",   "duration_days": 3,  "depends_on": ["A"]},
      {"id": "D", "name": "Test",   "duration_days": 4,  "depends_on": ["B", "C"]}
    ]
  }'
```

The request and the response are those described under "Three calls" below, step 2. Opening the address in a browser (a `GET`) shows what to send.

It is switched on by the server's owner (`AIPM_PUBLIC_SCHEDULES=on`). It only computes: it cannot draft a plan from a description or save a schedule; those need an account, as below.

### A Gantt chart in one HTML file

Save this as `gantt.html` and open it. It calls the address above and draws the chart with no library: one row per task, one column per working day, critical tasks in red, slack as a pale tail.

```html
<!doctype html>
<meta charset="utf-8">
<title>Gantt chart</title>
<style>
  body { font: 14px system-ui, sans-serif; margin: 2rem; }
  .row { display: grid; grid-template-columns: 12rem 1fr 14rem; align-items: center; gap: .75rem; margin: .35rem 0; }
  .track { position: relative; height: 1.4rem; background: #f1f3f5; border-radius: 4px; }
  .bar, .slack { position: absolute; top: 0; height: 100%; border-radius: 4px; }
  .bar { background: #3b82f6; }
  .bar.critical { background: #dc2626; }
  .slack { background: #bfdbfe; }
  small { color: #555; }
</style>
<h1>Project schedule</h1>
<p id="summary">Loading…</p>
<div id="chart"></div>
<script>
const API = "https://web-production-10226a38.up.railway.app/api/public/schedules";
const project = {
  start_date: "2027-01-04",
  tasks: [
    { id: "A", name: "Design", duration_days: 5,  depends_on: [] },
    { id: "B", name: "Build",  duration_days: 10, depends_on: ["A"] },
    { id: "C", name: "Docs",   duration_days: 3,  depends_on: ["A"] },
    { id: "D", name: "Test",   duration_days: 4,  depends_on: ["B", "C"] },
  ],
};

fetch(API, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(project) })
  .then(async (response) => {
    const body = await response.json();
    if (!response.ok) throw new Error(body.error.message);   // safe to show
    return body.schedule;
  })
  .then((schedule) => {
    const total = schedule.duration_days;
    const pct = (days) => (100 * days / total) + "%";
    document.getElementById("summary").textContent =
      `${schedule.start_date} to ${schedule.finish_date}: ${total} working days. ` +
      `Critical path: ${schedule.critical_path.join(" → ")}`;

    const chart = document.getElementById("chart");
    for (const task of schedule.tasks) {
      const row = document.createElement("div");
      row.className = "row";

      const name = document.createElement("span");
      name.textContent = task.name;                           // textContent: never innerHTML

      const track = document.createElement("div");
      track.className = "track";

      const slack = document.createElement("div");            // from earliest finish to latest finish
      slack.className = "slack";
      slack.style.left = pct(task.earliest_finish);
      slack.style.width = pct(task.latest_finish - task.earliest_finish);

      const bar = document.createElement("div");              // day numbers start at 1
      bar.className = task.critical ? "bar critical" : "bar";
      bar.style.left = pct(task.earliest_start - 1);
      bar.style.width = pct(task.duration_days);

      const dates = document.createElement("small");
      dates.textContent = `${task.start_date} to ${task.finish_date}` +
        (task.critical ? ", critical" : `, ${task.slack_days} days of slack`);

      track.append(slack, bar);
      row.append(name, track, dates);
      chart.append(row);
    }
  })
  .catch((error) => { document.getElementById("summary").textContent = "Could not load: " + error.message; });
</script>
```

To use a chart library instead (Frappe Gantt, Google Charts, Mermaid), map each task to `{id, name, start: start_date, end: finish_date, dependencies: depends_on}` and colour by `critical`.

## With an account

The rest of this page is the signed-in API: the same scheduler, plus drafting a plan from a description and saving schedules.

### What you need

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

- **No API keys.** For the signed-in routes a program holds an account's password. Use an account made for the program, not a person's.
- **Only the open route can be called from another website's page.** The signed-in routes allow only the origins in `AIPM_API_CORS_ORIGINS`: call them from your server.
- **No chart image.** The API returns data; it does not render a PNG or SVG.
- **No interactive docs on the live site.** `/docs` and `/openapi.json` are served only when sign-in is switched off, which is local development.
