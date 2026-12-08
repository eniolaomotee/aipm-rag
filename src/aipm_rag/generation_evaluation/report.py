"""Combine run files, automated checks and human labels into one report.

The report holds counts, rates and timings. It holds no answer text and no
corpus text, so unlike a run file it can be shared.

Every rate is given with the count behind it. With a few dozen questions a
single answer moves a rate by several points, and the counts make that
visible.
"""

import math
from collections import Counter
from itertools import combinations

from aipm_rag.generation_evaluation import checks

REPORT_SCHEMA = "generation_report_v1"

# Two runs can be compared only when these are the same in both.
_COMPARABLE_ON = (
    ("generation dataset", lambda run: run["datasets"]["generation"]["sha256"]),
    ("retrieval dataset", lambda run: run["datasets"]["retrieval"]["sha256"]),
    ("corpus fingerprint", lambda run: run["corpus_fingerprint_sha256"]),
    ("retrieval configuration", lambda run: run["retrieval_configuration"]),
    ("system prompt", lambda run: run["generation"]["system_prompt_sha256"]),
    ("generation package version", lambda run: run["generation"]["package_version"]),
)


class NotComparable(ValueError):
    """The runs were not made on the same data, corpus, retrieval or prompt."""


def check_comparable(runs: list[dict]) -> None:
    differing = [
        name
        for name, read in _COMPARABLE_ON
        if any(read(run) != read(runs[0]) for run in runs[1:])
    ]

    if differing:
        raise NotComparable("The runs differ in: " + ", ".join(differing) + ".")


# --- Small helpers -----------------------------------------------------------


def rate(count: int, total: int) -> dict:
    return {"count": count, "of": total, "rate": None if total == 0 else round(count / total, 4)}


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest rank. With few values the high percentiles are simply the
    largest ones; the count is reported beside them."""

    if not values:
        return None

    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def distribution(values: list[float]) -> dict:
    values = [value for value in values if value is not None]

    return {
        "count": len(values),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "max": max(values) if values else None,
        "mean": round(sum(values) / len(values), 6) if values else None,
    }


def mean_of(values: list) -> dict:
    values = [value for value in values if value is not None]
    return {"count": len(values), "mean": round(sum(values) / len(values), 4) if values else None}


def _ordered_counts(counter: Counter, order) -> dict:
    return {name: counter.get(name, 0) for name in order if counter.get(name, 0) or name in order}


# --- One run -----------------------------------------------------------------


def _human_summary(pairs: list[tuple[dict, dict]]) -> dict:
    """`pairs` are (result, label) for the labelled answers that were given."""

    given = [(result, label) for result, label in pairs if result["behaviour"] != "declined"]
    judged = [(result, label) for result, label in given if result["answerable"]]
    points = Counter(value for _, label in judged for value in label["points"].values())
    citations = Counter(value for _, label in given for value in label["citations"].values())
    total_points = sum(points.values())
    total_citations = sum(citations.values())

    return {
        "labelled_answers": len(pairs),
        "correctness": dict(Counter(label["correctness"] for _, label in judged)),
        "support": dict(Counter(label["support"] for _, label in given)),
        "required_points": {
            "correct": rate(points["correct"], total_points),
            "incorrect": rate(points["incorrect"], total_points),
            "absent": rate(points["absent"], total_points),
        },
        "citations_supporting_a_claim": rate(citations["supports"], total_citations),
        "answers_with_unsupported_claims": rate(
            sum(1 for _, label in given if label["unsupported_claims"] > 0), len(given)
        ),
        "answers_losing_a_qualification": rate(
            sum(1 for _, label in given if label["lost_qualification"]), len(given)
        ),
        "answers_with_a_contradiction": rate(
            sum(1 for _, label in given if label["contradiction"]), len(given)
        ),
        "answers_making_a_known_error": rate(
            sum(1 for _, label in given if label["known_error"]), len(given)
        ),
        "declines_leaking_an_answer": rate(
            sum(1 for result, label in pairs if result["behaviour"] == "declined" and label["leaked_answer"]),
            sum(1 for result, _ in pairs if result["behaviour"] == "declined"),
        ),
    }


def _language_summary(results: list[dict], expected: dict[str, str], labels: dict) -> dict:
    """Did the answer come back in the expected language? The reviewer's
    label decides; the automated guess is shown beside it, and alone where
    there is no label."""

    human = Counter()
    guess = Counter()
    mismatches = []

    for result in results:
        if result["behaviour"] == "error":
            continue

        want = expected.get(result["eval_id"])
        # A declined answer is a fixed message; the reason is the model's text.
        text = result["limitation"] if result["behaviour"] == "declined" else result["answer"]
        guessed = checks.language_heuristic(text)
        guess["match" if guessed == want else "unknown" if guessed == "unknown" else "mismatch"] += 1

        label = labels.get(result["review_key"])
        if label is not None:
            matched = label["answer_language"] == want
            human["match" if matched else "mismatch"] += 1
            if not matched:
                mismatches.append(
                    {"eval_id": result["eval_id"], "expected": want, "found": label["answer_language"]}
                )

    return {
        "reviewed": {"match": human["match"], "mismatch": human["mismatch"]},
        "automated_guess": {"match": guess["match"], "mismatch": guess["mismatch"], "unknown": guess["unknown"]},
        "reviewed_mismatches": mismatches,
    }


def _slice(results: list[dict], labels: dict, expected_language: dict[str, str]) -> dict:
    """Everything reported for one set of results."""

    checked = [checks.check_result(result) for result in results]
    outcomes = Counter(checks.outcome(result, labels.get(result["review_key"])) for result in results)
    behaviours = Counter(result["behaviour"] for result in results)
    answerable = [result for result in results if result["answerable"]]
    unanswerable = [result for result in results if not result["answerable"]]
    sufficiency = Counter(check["evidence_sufficiency"] for check in checked if check["evidence_sufficiency"] != checks.UNANSWERABLE)

    # What should have happened against what did. Errors are their own column.
    abstention = {
        "answerable_evidence_sufficient": dict(
            Counter(r["behaviour"] for r in answerable if checks.evidence_sufficiency(r) == checks.FULL)
        ),
        "answerable_evidence_insufficient": dict(
            Counter(r["behaviour"] for r in answerable if checks.evidence_sufficiency(r) != checks.FULL)
        ),
        "unanswerable": dict(Counter(r["behaviour"] for r in unanswerable)),
    }

    given = [check for check in checked if check["behaviour"] in ("answered", "partial")]
    pairs = [
        (result, labels[result["review_key"]])
        for result in results
        if result["review_key"] in labels
    ]

    return {
        "questions": len(results),
        "behaviour": {name: behaviours.get(name, 0) for name in ("answered", "partial", "declined", "error")},
        "outcomes": {name: outcomes.get(name, 0) for name in checks.OUTCOMES},
        "evidence_shown": {name: sufficiency.get(name, 0) for name in (checks.FULL, checks.PARTIAL, checks.NONE)},
        "expected_versus_actual": abstention,
        "citations": {
            "recall": mean_of([check["citations"]["recall"] for check in given]),
            "recall_given_evidence_shown": mean_of(
                [check["citations"]["recall_given_shown"] for check in given]
            ),
            "precision_against_labels": mean_of(
                [check["citations"]["precision_labelled"] for check in given]
            ),
            "answers_citing_an_unlabelled_chunk": rate(
                sum(1 for check in given if check["citations"]["cited_unlabelled"]), len(given)
            ),
            "references_matching_no_chunk": sum(check["citations"]["rejected_citations"] for check in checked),
            "sources_matching_the_corpus": rate(
                sum(1 for check in given if check["sources_match_corpus"]), len(given)
            ),
            "answers_naming_a_page_or_document_in_their_text": rate(
                sum(1 for check in given if check["mentions_location"]), len(given)
            ),
        },
        "language": _language_summary(results, expected_language, labels),
        "human": _human_summary(pairs) if pairs else None,
    }


def _operations(results: list[dict]) -> dict:
    """Timings, tokens and failures. The first question is reported apart:
    it usually includes loading the model."""

    later = [result for result in results if result.get("order", 0) != 1]
    first = next((result for result in results if result.get("order") == 1), None)

    def seconds(name: str, rows) -> list:
        return [row["timings"][name] for row in rows]

    calls = [call for result in results for call in result["model_calls"]]

    return {
        "latency_note": (
            "Wall-clock seconds on the machine that made the run. The first question is excluded "
            "from the distributions and shown separately."
        ),
        "total_seconds": distribution(seconds("total_seconds", later)),
        "retrieval_seconds": distribution(seconds("retrieval_seconds", later)),
        "generation_seconds": distribution(seconds("generation_seconds", later)),
        "model_call_seconds": distribution(
            [call["seconds"] for result in later for call in result["model_calls"]]
        ),
        "first_question": None if first is None else first["timings"],
        "attempts": dict(Counter(str(result["attempts"]) for result in results)),
        "model_calls": len(calls),
        "model_calls_failed": sum(1 for call in calls if call["failed"]),
        "prompt_tokens": distribution([result["usage"]["prompt_tokens"] for result in results]),
        "output_tokens": distribution([result["usage"]["output_tokens"] for result in results]),
        "errors": dict(Counter(result["error_class"] for result in results if result["error_class"])),
        "answers_with_context_dropped": sum(1 for result in results if result["context_chunks_dropped"]),
        "answers_with_context_truncated": sum(1 for result in results if result["context_chunks_truncated"]),
        "answers_with_warnings": sum(1 for result in results if result["warnings"]),
    }


def summarise_run(run: dict, labels: dict, expected_language: dict[str, str]) -> dict:
    results = run["results"]
    groups = sorted({result["language_group"] for result in results})
    categories = sorted({result["category"] for result in results})

    return {
        "run_id": run["run_id"],
        "condition": run["condition"],
        "model": run["model"],
        "scripted": run["model"].get("kind") == "scripted",
        "annotation_status": run["datasets"]["generation"]["annotation_status"],
        "seed": run["generation"]["config"].get("seed"),
        "all": _slice(results, labels, expected_language),
        # English and French are never pooled into one language figure.
        "by_language": {
            group: _slice([r for r in results if r["language_group"] == group], labels, expected_language)
            for group in groups
        },
        "by_category": {
            category: _slice([r for r in results if r["category"] == category], labels, expected_language)
            for category in categories
        },
        "operations": _operations(results),
    }


# --- Across runs -------------------------------------------------------------


def _jaccard(first: set, second: set) -> float:
    return 1.0 if not first and not second else len(first & second) / len(first | second)


def consistency(runs: list[dict]) -> dict | None:
    """How much answers vary across runs of the same condition. Variation is
    recorded, not assumed away: with a fixed seed it may be nil, which is why
    the seeds are listed."""

    if len(runs) < 2:
        return None

    by_question: dict[str, list[dict]] = {}
    for run in runs:
        for result in run["results"]:
            by_question.setdefault(result["eval_id"], []).append(result)

    repeated = {eval_id: results for eval_id, results in by_question.items() if len(results) > 1}
    per_question = []

    for eval_id, results in sorted(repeated.items()):
        pairs = list(combinations(results, 2))
        behaviours = Counter(result["behaviour"] for result in results)

        per_question.append(
            {
                "eval_id": eval_id,
                "repetitions": len(results),
                "behaviours": dict(behaviours),
                "same_behaviour": len(behaviours) == 1,
                "same_evidence_level": len({result["evidence_level"] for result in results}) == 1,
                "identical_answers": len({result["answer_sha256"] for result in results}) == 1,
                "distinct_answers": len({result["answer_sha256"] for result in results}),
                "citation_overlap": round(
                    sum(
                        _jaccard(set(a["cited_chunk_ids"]), set(b["cited_chunk_ids"])) for a, b in pairs
                    )
                    / len(pairs),
                    4,
                ),
            }
        )

    total = len(per_question)

    return {
        "runs": [run["run_id"] for run in runs],
        "seeds": [run["generation"]["config"].get("seed") for run in runs],
        "questions_repeated": total,
        "same_behaviour_every_time": rate(sum(1 for q in per_question if q["same_behaviour"]), total),
        "same_evidence_level_every_time": rate(
            sum(1 for q in per_question if q["same_evidence_level"]), total
        ),
        "identical_answer_every_time": rate(sum(1 for q in per_question if q["identical_answers"]), total),
        "mean_citation_overlap": mean_of([q["citation_overlap"] for q in per_question]),
        "questions_that_varied": [q for q in per_question if not q["same_behaviour"] or not q["identical_answers"]],
    }


def reviewer_agreement(first: dict, second: dict) -> dict | None:
    """Agreement between two reviewers on the answers both labelled."""

    shared = sorted(set(first["labels"]) & set(second["labels"]))

    if not shared:
        return None

    def agreed(field: str) -> dict:
        return rate(sum(1 for key in shared if first["labels"][key][field] == second["labels"][key][field]), len(shared))

    return {
        "reviewers": [first["reviewer"], second["reviewer"]],
        "answers_both_labelled": len(shared),
        "correctness": agreed("correctness"),
        "support": agreed("support"),
        "answer_language": agreed("answer_language"),
        "limitation_handled": agreed("limitation_handled"),
        "note": "Simple agreement, not corrected for chance. With few answers it is indicative only.",
    }


def build_report(runs: list[dict], label_sets: list[dict], expected_language: dict[str, str]) -> dict:
    """`label_sets` come from `review.load_labels`; the first is the primary
    reviewer, whose labels decide the outcomes."""

    check_comparable(runs)
    labels = label_sets[0]["labels"] if label_sets else {}

    by_condition: dict[str, list[dict]] = {}
    for run in runs:
        by_condition.setdefault(run["condition"], []).append(run)

    return {
        "schema": REPORT_SCHEMA,
        "datasets": runs[0]["datasets"],
        "corpus_fingerprint_sha256": runs[0]["corpus_fingerprint_sha256"],
        "retrieval_configuration": runs[0]["retrieval_configuration"],
        "generation": {
            "package_version": runs[0]["generation"]["package_version"],
            "system_prompt_sha256": runs[0]["generation"]["system_prompt_sha256"],
        },
        "reviewers": [labels_set["reviewer"] for labels_set in label_sets],
        "outcome_meanings": checks.OUTCOME_MEANING,
        "runs": [summarise_run(run, labels, expected_language) for run in runs],
        "consistency": {
            condition: consistency(condition_runs) for condition, condition_runs in by_condition.items()
        },
        "reviewer_agreement": (
            reviewer_agreement(label_sets[0], label_sets[1]) if len(label_sets) > 1 else None
        ),
    }


# --- Text --------------------------------------------------------------------


def _fraction(value: dict) -> str:
    if value["of"] == 0:
        return "n/a"
    return f"{value['count']} of {value['of']} ({value['rate']:.0%})"


def _mean(value: dict) -> str:
    return "n/a" if value["mean"] is None else f"{value['mean']:.2f} (n={value['count']})"


def _seconds(value: dict) -> str:
    if not value["count"]:
        return "n/a"
    return f"p50 {value['p50']:.2f}s, p95 {value['p95']:.2f}s, max {value['max']:.2f}s (n={value['count']})"


def _tokens(value: dict) -> str:
    if not value["count"]:
        return "n/a (the client reported none)"
    return f"mean {value['mean']:.0f}, max {value['max']:.0f} (n={value['count']})"


def render(report: dict) -> str:
    lines = []

    for run in report["runs"]:
        everything = run["all"]
        lines += ["", f"Run {run['run_id']}", f"  condition: {run['condition']}   seed: {run['seed']}"]

        if run["scripted"]:
            lines += ["  SCRIPTED CLIENT: not a language model. These figures say nothing about answer quality."]
        if run["annotation_status"] != "approved":
            lines += ["  The dataset's annotations are a draft that has not been approved."]

        lines += ["", "  Outcomes"]
        for name, count in everything["outcomes"].items():
            if count:
                lines += [f"    {name:32} {count}"]

        lines += ["", "  Evidence shown for answerable questions"]
        lines += [f"    {name:32} {count}" for name, count in everything["evidence_shown"].items()]

        lines += ["", "  Expected versus actual (answered / partial / declined / error)"]
        for name, counts in everything["expected_versus_actual"].items():
            shown = ", ".join(f"{key} {value}" for key, value in sorted(counts.items())) or "none"
            lines += [f"    {name:34} {shown}"]

        citations = everything["citations"]
        lines += [
            "",
            "  Citations (automated, against the dataset's evidence)",
            f"    recall                           {_mean(citations['recall'])}",
            f"    recall, given the evidence shown {_mean(citations['recall_given_evidence_shown'])}",
            f"    precision against labels         {_mean(citations['precision_against_labels'])}",
            f"    references matching no chunk     {citations['references_matching_no_chunk']}",
            f"    sources matching the corpus      {_fraction(citations['sources_matching_the_corpus'])}",
        ]

        lines += ["", "  By language (question language / evidence language)"]
        for group, part in run["by_language"].items():
            outcomes = ", ".join(f"{name} {count}" for name, count in part["outcomes"].items() if count)
            language = part["language"]
            reviewed = language["reviewed"]
            lines += [
                f"    {group:8} {part['questions']} question(s): {outcomes}",
                f"             language reviewed: {reviewed['match']} match, {reviewed['mismatch']} mismatch; "
                f"automated guess: {language['automated_guess']['match']} match, "
                f"{language['automated_guess']['mismatch']} mismatch, "
                f"{language['automated_guess']['unknown']} unknown",
            ]

        human = everything["human"]
        if human is None:
            lines += ["", "  Human review: none supplied."]
        else:
            lines += [
                "",
                f"  Human review ({human['labelled_answers']} answer(s) labelled)",
                f"    correctness                      {human['correctness']}",
                f"    support                          {human['support']}",
                f"    required points correct          {_fraction(human['required_points']['correct'])}",
                f"    citations supporting a claim     {_fraction(human['citations_supporting_a_claim'])}",
                f"    answers with unsupported claims  {_fraction(human['answers_with_unsupported_claims'])}",
                f"    answers making a known error     {_fraction(human['answers_making_a_known_error'])}",
            ]

        operations = run["operations"]
        lines += [
            "",
            "  Operations",
            f"    total                            {_seconds(operations['total_seconds'])}",
            f"    retrieval                        {_seconds(operations['retrieval_seconds'])}",
            f"    generation                       {_seconds(operations['generation_seconds'])}",
            f"    attempts                         {operations['attempts']}",
            f"    errors                           {operations['errors'] or 'none'}",
            f"    prompt tokens                    {_tokens(operations['prompt_tokens'])}",
            f"    output tokens                    {_tokens(operations['output_tokens'])}",
        ]

    for condition, result in report["consistency"].items():
        if result is None:
            continue
        lines += [
            "",
            f"Consistency across {len(result['runs'])} {condition} runs (seeds {result['seeds']})",
            f"  same behaviour every time          {_fraction(result['same_behaviour_every_time'])}",
            f"  same evidence level every time     {_fraction(result['same_evidence_level_every_time'])}",
            f"  identical answer every time        {_fraction(result['identical_answer_every_time'])}",
            f"  mean citation overlap              {_mean(result['mean_citation_overlap'])}",
        ]

    agreement = report["reviewer_agreement"]
    if agreement is not None:
        lines += [
            "",
            f"Reviewer agreement on {agreement['answers_both_labelled']} answer(s)",
            f"  correctness                        {_fraction(agreement['correctness'])}",
            f"  support                            {_fraction(agreement['support'])}",
        ]

    return "\n".join(lines).lstrip("\n") + "\n"
