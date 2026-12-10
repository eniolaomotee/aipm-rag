"""Measure time per answer at 1, 2, 4 and 8 simultaneous questions.

    python -m scripts.load_test --url http://127.0.0.1:8000

Needs a running API (`python -m scripts.serve`) with its model. For each
level it sends that many questions to `POST /ask` at the same moment, waits
for all of them, and reports how long each took as the asker saw it, which
includes time spent waiting in the API's queue and in Ollama's.

A signed-in user may have one question in progress at a time, so one session
cannot send several at once: they would be refused with
`question_in_progress`. Run this against a server started with
`AIPM_AUTH_MODE=disabled` on the local machine, where that rule is off. If
`AIPM_LOAD_TEST_TOKEN` is set it is sent as the session token.

The server's `AIPM_API_MAX_QUEUE` must be at least the largest level less
`AIPM_API_MAX_CONCURRENT`, or the questions beyond it are refused with
`busy`. Refusals are counted and reported, never hidden in the timings.

Nothing is stored: no conversation is used. The questions and answers are
not printed. See docs/api.md, "Concurrency".
"""

import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request

LEVELS = (1, 2, 4, 8)

# Answerable questions from data/evaluation/generation_questions_v1.json,
# one per simultaneous asker at the highest level.
QUESTIONS = (
    "What stages does the white paper on productive meetings break meeting management into?",
    "What categories should I sort meeting invitees into, and how should the most important group be handled?",
    "What is the difference between a risk and an issue according to the project workbook?",
    "Which sheet of the project workbook is meant for recording what each stakeholder expects from the project?",
    "In a cost-benefit analysis, what kinds of cost count as non-recurring and what kinds as recurring?",
    "Which project constraints does a flexibility matrix ask me to rank?",
    "How do I work out the present value of an amount I will receive in a future year?",
    "What do the high, medium and low priority levels mean in the use case template?",
)


def ask(url: str, question: str, token: str | None, timeout_s: float) -> dict:
    """One question. Returns {"seconds", "status", "code"}; never raises for
    a refusal or a failure, which are results."""

    headers = {"Content-Type": "application/json"}

    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(
        url.rstrip("/") + "/ask", data=json.dumps({"question": question}).encode(), headers=headers
    )
    started = time.perf_counter()
    code = None

    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status = response.status
            response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        try:
            code = json.loads(error.read())["error"]["code"]
        except (ValueError, KeyError, TypeError):
            code = "unreadable"
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        status, code = 0, type(error).__name__

    return {"seconds": time.perf_counter() - started, "status": status, "code": code}


def run_level(url: str, level: int, token: str | None, timeout_s: float, questions=QUESTIONS) -> dict:
    """Send `level` questions at once and wait for all of them."""

    results: list[dict | None] = [None] * level
    together = threading.Barrier(level)

    def one(index: int) -> None:
        together.wait()
        results[index] = ask(url, questions[index % len(questions)], token, timeout_s)

    threads = [threading.Thread(target=one, args=(index,)) for index in range(level)]
    started = time.perf_counter()

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    return summarise(level, results, time.perf_counter() - started)


def summarise(level: int, results: list[dict], wall_seconds: float) -> dict:
    """Timings are of answered questions only. The rest are counted by code."""

    answered = sorted(result["seconds"] for result in results if result["status"] == 200)
    refused: dict[str, int] = {}

    for result in results:
        if result["status"] != 200:
            name = result["code"] or str(result["status"])
            refused[name] = refused.get(name, 0) + 1

    return {
        "simultaneous": level,
        "answered": len(answered),
        "not_answered": refused,
        "seconds_per_answer": {
            "fastest": round(answered[0], 1) if answered else None,
            "median": round(statistics.median(answered), 1) if answered else None,
            "slowest": round(answered[-1], 1) if answered else None,
        },
        "wall_seconds": round(wall_seconds, 1),
        "answers_per_minute": round(len(answered) * 60 / wall_seconds, 2) if wall_seconds else None,
    }


def render(rows: list[dict]) -> str:
    def cell(value) -> str:
        return "-" if value is None else f"{value}"

    lines = [
        "simultaneous  answered  fastest s  median s  slowest s  wall s  answers/min  not answered",
    ]

    for row in rows:
        timing = row["seconds_per_answer"]
        refused = ", ".join(f"{name} {count}" for name, count in sorted(row["not_answered"].items())) or "-"
        lines.append(
            f"{row['simultaneous']:>12}  {row['answered']:>8}  {cell(timing['fastest']):>9}  "
            f"{cell(timing['median']):>8}  {cell(timing['slowest']):>9}  {row['wall_seconds']:>6}  "
            f"{cell(row['answers_per_minute']):>11}  {refused}"
        )

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="where the API is listening")
    parser.add_argument("--levels", type=int, nargs="+", default=list(LEVELS))
    parser.add_argument("--timeout", type=float, default=900.0, help="seconds to wait for one answer")
    parser.add_argument("--warm-up", action=argparse.BooleanOptionalAction, default=True,
                        help="ask one question first, so that loading the model is not measured")
    parser.add_argument("--output", help="also write the figures as JSON")
    arguments = parser.parse_args(argv)

    if any(level < 1 for level in arguments.levels):
        parser.error("levels must be at least 1")

    token = os.environ.get("AIPM_LOAD_TEST_TOKEN") or None

    if arguments.warm_up:
        first = ask(arguments.url, QUESTIONS[0], token, arguments.timeout)
        print(f"warm-up: status {first['status']} in {first['seconds']:.1f} s", file=sys.stderr)

        if first["status"] != 200:
            print(f"The API did not answer the warm-up question ({first['code']}). Nothing was measured.",
                  file=sys.stderr)
            return 2

    rows = []

    for level in arguments.levels:
        row = run_level(arguments.url, level, token, arguments.timeout)
        rows.append(row)
        print(f"{level} at once: {row['answered']} answered in {row['wall_seconds']} s", file=sys.stderr)

    print(render(rows))

    if arguments.output:
        with open(arguments.output, "w", encoding="utf-8") as file:
            json.dump(rows, file, indent=2)
            file.write("\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
