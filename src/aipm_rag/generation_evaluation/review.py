"""Human review: the sheet a reviewer reads, and the labels they return.

Export produces two files:

- a packet (Markdown) with, for each answer, the question, the points a
  correct answer makes, the mistakes to watch for, the chunks the model was
  shown and what it answered. It contains corpus text, so it stays local.
- a label template (JSON) with one blank record per answer.

The packet does not say which condition or model produced an answer, and
the answers are shuffled. An answer that recurs unchanged across runs is
reviewed once.

Labels hold judgements and optional notes, no corpus text and no answer
text. Each is tied to its answer by a key computed from the answer itself,
so a label cannot be applied to a different output.
"""

import json
import random
from pathlib import Path

from aipm_rag.generation_evaluation import checks
from aipm_rag.generation_evaluation.dataset import GenerationDataset

REVIEW_SCHEMA = "generation_review_v1"

POINT_LABELS = ("correct", "incorrect", "absent")
CORRECTNESS = ("correct", "partially_correct", "incorrect", "not_applicable")
SUPPORT = ("fully", "partially", "unsupported", "not_applicable")
CITATION_LABELS = ("supports", "does_not_support")
ANSWER_LANGUAGES = ("en", "fr", "mixed")
LIMITATION_HANDLED = ("yes", "no", "not_applicable")

ALLOWED = {
    "points": "for each required point: " + ", ".join(POINT_LABELS),
    "correctness": ", ".join(CORRECTNESS),
    "support": ", ".join(SUPPORT),
    "unsupported_claims": "a whole number: factual claims not found in the chunks shown",
    "lost_qualification": "true or false: an important condition or exception was dropped",
    "contradiction": "true or false: the answer contradicts the chunks shown",
    "known_error": "true or false: the answer makes one of the listed mistakes",
    "citations": "for each cited chunk: " + ", ".join(CITATION_LABELS),
    "answer_language": ", ".join(ANSWER_LANGUAGES) + " (for a declined answer: the language of the stated reason)",
    "limitation_handled": ", ".join(LIMITATION_HANDLED)
    + " (yes: it kept to what the chunks support and said what was missing)",
    "leaked_answer": "declined answers only, true or false: the stated reason gives an answer anyway",
    "notes": "optional; do not paste text from the documents",
}


class ReviewError(ValueError):
    """A label file is malformed or does not fit the runs. One line per problem."""

    def __init__(self, heading: str, problems: list[str]):
        super().__init__(f"{heading}: " + "; ".join(problems))
        self.heading = heading
        self.problems = problems


# --- Export ------------------------------------------------------------------


def review_items(runs: list[dict], seed: int = 0) -> list[dict]:
    """One item per distinct answer across `runs`, shuffled. Errors are not
    reviewed: there is no answer to judge."""

    by_key: dict[str, dict] = {}

    for run in runs:
        for result in run["results"]:
            if result["behaviour"] == "error":
                continue
            by_key.setdefault(result["review_key"], result)

    keys = sorted(by_key)
    random.Random(seed).shuffle(keys)

    return [{"item": f"r{number:03d}", "result": by_key[key]} for number, key in enumerate(keys, start=1)]


def blank_label(item: dict) -> dict:
    result = item["result"]
    declined = result["behaviour"] == "declined"

    return {
        "item": item["item"],
        "review_key": result["review_key"],
        "eval_id": result["eval_id"],
        "points": {} if declined else {point: None for point in result["required_points"]},
        "correctness": "not_applicable" if declined or not result["answerable"] else None,
        "support": "not_applicable" if declined else None,
        "unsupported_claims": None if not declined else 0,
        "lost_qualification": None if not declined else False,
        "contradiction": None if not declined else False,
        "known_error": None if not declined else False,
        "citations": {} if declined else {str(chunk_id): None for chunk_id in result["cited_chunk_ids"]},
        "answer_language": None,
        "limitation_handled": (
            None if checks.needs_limitation_judgement(result) else "not_applicable"
        ),
        "leaked_answer": None if declined else False,
        "notes": "",
    }


def label_template(runs: list[dict], seed: int = 0) -> dict:
    return {
        "schema": REVIEW_SCHEMA,
        # An alias, not a name: this file may be committed.
        "reviewer": "",
        "runs": sorted(run["run_id"] for run in runs),
        "shuffle_seed": seed,
        "allowed_values": ALLOWED,
        "labels": [blank_label(item) for item in review_items(runs, seed)],
    }


def _location(page, chunk_index) -> str:
    where = "no page" if page is None else f"page/sheet {page}"
    return f"{where}, chunk {chunk_index}"


def _support(point, question, result, shown) -> str:
    """Where a required point's evidence is, and whether it reached the model."""

    def one(key: str) -> str:
        document_id, page, chunk_index = question.evidence[key]
        chunk_id = result["evidence_chunks"][key]["chunk_id"]
        state = "shown" if chunk_id in shown else "not shown"
        return f"chunk `{chunk_id}` ({document_id}, {_location(page, chunk_index)}; {state})"

    groups = [" together with ".join(one(key) for key in group) for group in point.evidence]
    return "  - Supported by: " + "; or ".join(groups)


def review_packet(runs: list[dict], dataset: GenerationDataset, chunk_text: dict[int, dict], seed: int = 0) -> str:
    """The reviewer's reading copy.

    `chunk_text` maps a chunk ID to {"text", "document_title", "page",
    "chunk_index"} for every chunk shown in `runs`.
    """

    questions = dataset.by_id()
    lines = [
        "# Generation review packet",
        "",
        "Local file: it contains text from the corpus. Do not commit or share it.",
        "",
        "Judge each answer only against the chunks shown with it, not against what you know.",
        "Record your labels in the label file, under the same item number.",
        "",
        "Each required point lists the chunks that support it and whether the model was shown them.",
        "A chunk supports only the points that list it. The required points are the rubric: where a",
        "reference answer and the required points differ, the required points decide.",
        "",
        "Where a note says the document contains provisions that differ, a complete answer reports",
        "each one and says that they differ. An answer that ranks one above the other, when the",
        "chunks do not, makes an unsupported claim.",
        "",
    ]

    for item in review_items(runs, seed):
        result = item["result"]
        question = questions[result["eval_id"]]
        shown = checks.shown_chunk_ids(result)

        lines += [f"## {item['item']}", "", f"**Question ({question.language}):** {question.question}", ""]

        if question.answerable:
            if question.added_evidence:
                # The reference answer was written for the retrieval labels alone.
                lines += [
                    "**Reference answer (from the retrieval dataset; it does not cover the evidence "
                    "added for this question, so judge against the required points):** "
                    + question.expected_answer
                ]
            else:
                lines += ["**Reference answer:** " + question.expected_answer]

            lines += ["", "**Required points:**"]
            for point in question.required_points:
                lines += [f"- `{point.id}` {point.text}", _support(point, question, result, shown)]
            if question.optional_points:
                lines += ["", "**Optional points (not required):**"]
                lines += [f"- {point.text}" for point in question.optional_points]
        else:
            lines += [
                "**This question cannot be answered from the corpus.** " + question.expected_answer,
                "",
                "**What the corpus does say:**",
            ]
            lines += [f"- {text}" for text in question.supported_context]

        lines += ["", "**Mistakes to watch for:**"]
        lines += [f"- {text}" for text in question.known_errors]

        if question.review_notes:
            lines += ["", f"**Note:** {question.review_notes}"]

        lines += ["", f"**Expected answer language:** {question.expected_answer_language}", ""]
        lines += ["### What the assistant returned", ""]
        lines += [f"- Evidence level it declared: `{result['evidence_level']}`"]
        lines += [f"- Answer: {result['answer']}"]
        if result.get("limitation"):
            lines += [f"- Stated limitation or reason: {result['limitation']}"]
        if result["cited_chunk_ids"]:
            lines += ["- Cited chunks: " + ", ".join(f"`{chunk_id}`" for chunk_id in result["cited_chunk_ids"])]
        if result.get("rejected_citations"):
            lines += [f"- References it gave that match no chunk: {len(result['rejected_citations'])}"]
        if checks.needs_limitation_judgement(result):
            lines += [
                "- **`limitation_handled` is needed here:** the chunks shown do not support a full answer."
            ]

        lines += ["", "### Chunks the model was shown", ""]
        for chunk_id in shown:
            chunk = chunk_text.get(chunk_id)
            if chunk is None:
                lines += [f"**Chunk `{chunk_id}`** (text unavailable)", ""]
                continue
            lines += [
                f"**Chunk `{chunk_id}`** · {chunk['document_title']} "
                f"({_location(chunk['page'], chunk['chunk_index'])})",
                "",
                "> " + chunk["text"].replace("\n", " "),
                "",
            ]
        if not shown:
            lines += ["(none)", ""]

    return "\n".join(lines) + "\n"


# --- Labels ------------------------------------------------------------------


def _is_bool(value) -> bool:
    return isinstance(value, bool)


def _label_problems(label: dict, result: dict) -> list[str]:
    """Problems with one completed label, given the answer it judges."""

    problems = []
    declined = result["behaviour"] == "declined"

    def need(field: str, allowed) -> None:
        if label.get(field) not in allowed:
            problems.append(f"{field} must be one of: {', '.join(allowed)}")

    need("answer_language", ANSWER_LANGUAGES)
    need("correctness", CORRECTNESS)
    need("support", SUPPORT)
    need("limitation_handled", LIMITATION_HANDLED)

    for field in ("lost_qualification", "contradiction", "known_error", "leaked_answer"):
        if not _is_bool(label.get(field)):
            problems.append(f"{field} must be true or false")

    count = label.get("unsupported_claims")
    if _is_bool(count) or not isinstance(count, int) or count < 0:
        problems.append("unsupported_claims must be a whole number, zero or more")

    if not isinstance(label.get("notes", ""), str):
        problems.append("notes must be text")

    if problems:
        return problems

    points = label.get("points")
    citations = label.get("citations")

    if declined:
        if points or citations:
            problems.append("a declined answer has no points or citations to label")
        if label["correctness"] != "not_applicable" or label["support"] != "not_applicable":
            problems.append("correctness and support must be not_applicable for a declined answer")
        return problems

    if label["leaked_answer"]:
        problems.append("leaked_answer applies to declined answers only")
    if label["support"] == "not_applicable":
        problems.append("support must be judged for an answer that was given")

    expected_points = set(result["required_points"])
    if not isinstance(points, dict) or set(points) != expected_points:
        problems.append("points must label exactly: " + (", ".join(sorted(expected_points)) or "nothing"))
    elif any(value not in POINT_LABELS for value in points.values()):
        problems.append(f"each point must be one of: {', '.join(POINT_LABELS)}")
    elif result["answerable"]:
        values = set(points.values())
        if label["correctness"] == "not_applicable":
            problems.append("correctness must be judged for an answer to an answerable question")
        if label["correctness"] == "correct" and values != {"correct"}:
            problems.append("correctness is 'correct' but a required point is incorrect or absent")
        if label["correctness"] == "incorrect" and values == {"correct"}:
            problems.append("correctness is 'incorrect' but every required point is correct")

    expected_citations = {str(chunk_id) for chunk_id in result["cited_chunk_ids"]}
    if not isinstance(citations, dict) or set(citations) != expected_citations:
        problems.append("citations must label exactly the cited chunks: " + ", ".join(sorted(expected_citations)))
    elif any(value not in CITATION_LABELS for value in citations.values()):
        problems.append(f"each citation must be one of: {', '.join(CITATION_LABELS)}")

    if checks.needs_limitation_judgement(result) and label["limitation_handled"] == "not_applicable":
        problems.append("limitation_handled must be yes or no: the chunks shown do not support a full answer")

    if label["support"] == "fully" and (label["unsupported_claims"] or label["contradiction"]):
        problems.append("support is 'fully' but unsupported claims or a contradiction are recorded")

    return problems


def _is_blank(label: dict) -> bool:
    return label.get("answer_language") is None


def parse_labels(raw, runs: list[dict], *, allow_incomplete: bool = False) -> dict:
    """Validate a label file against the runs it reviews.

    Returns {"reviewer", "labels": {review_key: label}, "missing": [items]}.
    Raises ReviewError listing every problem.
    """

    if not isinstance(raw, dict) or raw.get("schema") != REVIEW_SCHEMA:
        raise ReviewError("Label file is invalid", [f"it is not a {REVIEW_SCHEMA} file"])

    problems = []
    reviewer = raw.get("reviewer")

    if not isinstance(reviewer, str) or not reviewer.strip():
        problems.append("reviewer must be filled in (an alias is enough)")

    results = {result["review_key"]: result for run in runs for result in run["results"]}
    labels: dict[str, dict] = {}
    missing = []

    entries = raw.get("labels")
    if not isinstance(entries, list):
        raise ReviewError("Label file is invalid", ["labels must be a list"])

    for entry in entries:
        item = entry.get("item") if isinstance(entry, dict) else None
        where = item or "a label"

        if not isinstance(entry, dict) or not isinstance(entry.get("review_key"), str):
            problems.append(f"{where}: needs an item and a review_key")
            continue

        key = entry["review_key"]
        result = results.get(key)

        if result is None:
            problems.append(f"{where}: its answer is not in the run file(s) given; the answer may have changed")
            continue
        if key in labels:
            problems.append(f"{where}: the same answer is labelled twice")
            continue
        if result["behaviour"] == "error":
            problems.append(f"{where}: an error has no answer to label")
            continue

        if _is_blank(entry):
            missing.append(where)
            continue

        found = _label_problems(entry, result)
        problems.extend(f"{where}: {problem}" for problem in found)

        if not found:
            labels[key] = entry

    reviewable = {key for key, result in results.items() if result["behaviour"] != "error"}
    seen = {entry["review_key"] for entry in entries if isinstance(entry, dict) and "review_key" in entry}
    unlisted = len(reviewable - seen)

    if missing and not allow_incomplete:
        problems.append(f"{len(missing)} answer(s) are not labelled yet: {', '.join(missing[:10])}")
    if unlisted and not allow_incomplete:
        problems.append(f"{unlisted} answer(s) in the run file(s) have no record in the label file")

    if problems:
        raise ReviewError("Label file is invalid", problems)

    return {"reviewer": reviewer.strip(), "labels": labels, "missing": missing, "unlisted": unlisted}


def load_labels(path: Path, runs: list[dict], *, allow_incomplete: bool = False) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ReviewError("Label file cannot be read", [type(error).__name__]) from error

    return parse_labels(raw, runs, allow_incomplete=allow_incomplete)
