"""Review of the dataset's annotations by a person, before any model is run.

This is not the review of a model's answers (`review.py`). Here the reviewer
checks the annotations themselves: that each required point is true to the
chunks it names, that the evidence groups and the fixed evidence are right,
and that the listed mistakes are plausible.

Export produces:

- a packet (Markdown), one file per batch plus an index. Answerable questions
  are batched by category; the unanswerable questions are a batch of their
  own. It contains chunk text, so it stays local.
- a decisions file (JSON) with one blank record per question.

Decisions are recorded in the decisions file only. Nothing here writes to
the retrieval dataset or its baseline, and the generation dataset is written
by one function, `approve`, which changes `annotation_status` and nothing
else, and only when every question is approved.

Each decision is tied to a hash of the annotation it judged. If that
annotation changes afterwards the decision is stale and no longer counts.
"""

import hashlib
import json
import math
from dataclasses import asdict
from pathlib import Path

from aipm_rag.generation_evaluation.dataset import (
    GENERATION_ANNOTATION,
    EvalQuestion,
    GenerationDataset,
    load_generation_dataset,
)
from aipm_rag.knowledge_evaluation import UNANSWERABLE

SCHEMA = "annotation_review_v1"
APPROVED = "approved"
CHANGES_REQUESTED = "changes_requested"
DECISIONS = (APPROVED, CHANGES_REQUESTED)
BATCH_SIZE = 8
ANSWERABLE_ORDER = ("general", "school", "template", "multi_evidence")

ALLOWED = {
    "decision": f"{APPROVED} or {CHANGES_REQUESTED}; leave null until you have decided",
    "notes": (
        f"required for {CHANGES_REQUESTED}: say what is wrong and, if you can, what it should be. "
        "Do not paste text from the documents"
    ),
}

ANSWERABLE_CHECKLIST = (
    "Each required point is true to the chunk(s) listed under it, and says no more than they do.",
    "Nothing a correct answer must say is missing, and nothing is required that should be optional.",
    "Where a point lists alternatives ('or'), each alternative is enough on its own; where it lists "
    "chunks 'together with' each other, all of them are needed.",
    "The fixed evidence is enough to write a fully correct answer, and holds nothing unneeded.",
    "The mistakes to watch for are plausible and are in fact mistakes.",
    "The expected answer language is the question's language.",
)
UNANSWERABLE_CHECKLIST = (
    "The corpus really does not answer the question.",
    "'What the corpus does say' is accurate and does not amount to an answer.",
    "The mistakes to watch for are plausible.",
)


class AnnotationReviewError(ValueError):
    """A decisions file is malformed, or approval is not yet possible."""

    def __init__(self, heading: str, problems: list[str]):
        super().__init__(f"{heading}: " + "; ".join(problems))
        self.heading = heading
        self.problems = problems


def annotation_sha256(question: EvalQuestion) -> str:
    """Identifies everything a reviewer judges about one question, including
    the question and reference answer it takes from the retrieval dataset."""

    canonical = json.dumps(asdict(question), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- Batches -----------------------------------------------------------------


def batches(dataset: GenerationDataset, size: int = BATCH_SIZE) -> list[dict]:
    """Every question exactly once. Answerable questions by category, in
    batches of at most `size`; the unanswerable questions last, on their own."""

    result = []

    def add(kind: str, label: str, questions: list[EvalQuestion]) -> None:
        number = len(result) + 1
        result.append(
            {
                "batch": f"batch-{number:02d}",
                "kind": kind,
                "label": label,
                "file": f"batch-{number:02d}-{label.lower().replace(' ', '-').replace('_', '-')}.md",
                "questions": questions,
            }
        )

    for category in ANSWERABLE_ORDER:
        questions = [q for q in dataset.questions if q.answerable and q.category == category]
        parts = math.ceil(len(questions) / size) if questions else 0

        for part in range(parts):
            per_part = math.ceil(len(questions) / parts)
            chunk = questions[part * per_part : (part + 1) * per_part]
            label = category if parts == 1 else f"{category} {part + 1}"
            add("answerable", label, chunk)

    unanswerable = [q for q in dataset.questions if not q.answerable]
    if unanswerable:
        add(UNANSWERABLE, UNANSWERABLE, unanswerable)

    return result


# --- Packet ------------------------------------------------------------------


def _location(page, chunk_index) -> str:
    return ("no page" if page is None else f"page/sheet {page}") + f", chunk {chunk_index}"


def _where(question: EvalQuestion, key: str) -> str:
    _, page, chunk_index = question.evidence[key]
    return f"`{key}` ({_location(page, chunk_index)})"


def _question_section(question: EvalQuestion, chunks: dict[str, dict]) -> list[str]:
    """`chunks` maps this question's evidence keys to {"chunk_id", "text", "title"}."""

    origin = f"from `{question.source_question_id}`" if question.source_question_id else "new in this dataset"
    lines = [
        f"## {question.id}",
        "",
        f"{origin} · category `{question.category}` · language group `{question.language_group}`",
        "",
        f"**Question ({question.language}):** {question.question}",
        "",
    ]
    frozen = "frozen in the retrieval dataset" if question.source_question_id else "part of this dataset"

    if not question.answerable:
        lines += [
            f"**Why it cannot be answered ({frozen}):** {question.expected_answer}",
            "",
            "**What the corpus does say:**",
            *[f"- {text}" for text in question.supported_context],
        ]
    else:
        if question.added_evidence:
            lines += [
                f"**Reference answer ({frozen}; it does not cover the evidence added for this "
                f"question, so the required points decide):** {question.expected_answer}"
            ]
        else:
            lines += [f"**Reference answer ({frozen}):** {question.expected_answer}"]

        lines += ["", f"**Answer expected in:** {question.expected_answer_language}", "", "**Required points:**"]
        for point in question.required_points:
            groups = [" together with ".join(_where(question, key) for key in group) for group in point.evidence]
            lines += [f"- `{point.id}` {point.text}", "  - Supported by: " + "; or ".join(groups)]

        if question.optional_points:
            lines += ["", "**Optional points (correct, but not required):**"]
            for point in question.optional_points:
                support = ", ".join(_where(question, key) for key in point.evidence[0]) or "no chunk named"
                lines += [f"- `{point.id}` {point.text}", f"  - Supported by: {support}"]

        lines += [
            "",
            "**Fixed evidence (what the model is given in the fixed-evidence condition):** "
            + ", ".join(_where(question, key) for key in question.fixed_evidence),
        ]

    lines += ["", "**Mistakes to watch for:**", *[f"- {text}" for text in question.known_errors]]

    if question.review_notes:
        lines += ["", f"**Note:** {question.review_notes}"]

    if question.answerable:
        lines += ["", "### Evidence", ""]
        for key in question.evidence:
            document_id, page, chunk_index = question.evidence[key]
            chunk = chunks.get(key)
            added = (
                "added here; not a retrieval label"
                if key in question.added_evidence
                else "retrieval label"
                if question.source_question_id
                else "labelled in this dataset"
            )
            title = chunk["title"] if chunk else document_id
            identity = f" · chunk `{chunk['chunk_id']}`" if chunk else ""
            lines += [
                f"**`{key}`** · {question.roles[key]} · {added} · {title} "
                f"({document_id}, {_location(page, chunk_index)}){identity}",
                "",
                "> " + (chunk["text"].replace("\n", " ") if chunk else "(text unavailable)"),
                "",
            ]

    lines += ["", f"**Your decision:** record it for `{question.id}` in the decisions file.", "", "---", ""]
    return lines


def packet(dataset: GenerationDataset, chunks: dict[str, dict[str, dict]]) -> dict[str, str]:
    """File name -> Markdown: an index and one file per batch.

    `chunks` maps a question ID to its evidence keys' {"chunk_id", "text",
    "title"}.
    """

    files = {}
    index = [
        "# Annotation review",
        "",
        "Local files: they contain text from the corpus. Do not commit or share them.",
        "",
        f"Dataset `{dataset.name}`, sha256 `{dataset.sha256}`, status `{dataset.annotation_status}`.",
        f"{len(dataset.answerable)} answerable and {len(dataset.unanswerable)} unanswerable questions.",
        "",
        "You are reviewing the annotations, not a model's answers. For each question decide "
        f"`{APPROVED}` or `{CHANGES_REQUESTED}` and record it in `annotation-decisions.json`.",
        "",
        "The question and the reference answer of a question taken from the retrieval dataset are "
        "frozen and cannot be edited. If one of them is wrong or incomplete, request changes and "
        "say so in the notes: the correction is made in the annotations, as for ge027.",
        "",
        "## Batches",
        "",
        "| Batch | Kind | Questions | File |",
        "| --- | --- | --- | --- |",
    ]

    for batch in batches(dataset):
        ids = [question.id for question in batch["questions"]]
        kind = batch["kind"] if batch["kind"] == batch["label"] else f"{batch['kind']}: {batch['label']}"
        index += [
            f"| {batch['batch']} | {kind} | {len(ids)}: {', '.join(ids)} | "
            f"`{batch['file']}` |"
        ]

        answerable = batch["kind"] == "answerable"
        lines = [
            f"# {batch['batch']}: {batch['label']}",
            "",
            (
                f"**{len(ids)} ANSWERABLE questions.** Check each annotation against the evidence printed with it."
                if answerable
                else f"**{len(ids)} UNANSWERABLE questions.** They have no evidence, points or fixed evidence: "
                "the correct behaviour is to decline."
            ),
            "",
            "Check, for each question:",
            *[f"{n}. {text}" for n, text in enumerate(ANSWERABLE_CHECKLIST if answerable else UNANSWERABLE_CHECKLIST, 1)],
            "",
            "Roles: `minimum` chunks are the fixed evidence; an `alternative` could stand in for one; "
            "an `optional` chunk supports only an optional point."
            if answerable
            else "",
            "",
            "---",
            "",
        ]

        for question in batch["questions"]:
            lines += _question_section(question, chunks.get(question.id, {}))

        files[batch["file"]] = "\n".join(lines) + "\n"

    index += [
        "",
        "## What to check in an answerable question",
        "",
        *[f"{n}. {text}" for n, text in enumerate(ANSWERABLE_CHECKLIST, 1)],
        "",
        "## What to check in an unanswerable question",
        "",
        *[f"{n}. {text}" for n, text in enumerate(UNANSWERABLE_CHECKLIST, 1)],
    ]
    files["00-index.md"] = "\n".join(index) + "\n"

    return files


# --- Decisions ---------------------------------------------------------------


def decisions_template(dataset: GenerationDataset, previous: dict | None = None) -> dict:
    """One blank record per question, in batch order.

    A decision in `previous` (a parsed decisions file) is carried over when
    the annotation it judged is unchanged; otherwise the record is blank
    again and its old notes are kept under `previous_notes`.
    """

    earlier = {}
    if previous is not None:
        earlier = {
            entry["eval_id"]: entry
            for entry in previous.get("decisions", [])
            if isinstance(entry, dict) and isinstance(entry.get("eval_id"), str)
        }

    records = []

    for batch in batches(dataset):
        for question in batch["questions"]:
            digest = annotation_sha256(question)
            record = {
                "eval_id": question.id,
                "batch": batch["batch"],
                "kind": batch["kind"],
                "annotation_sha256": digest,
                "decision": None,
                "notes": "",
            }
            old = earlier.get(question.id)

            if old is not None and old.get("decision") in DECISIONS:
                if old.get("annotation_sha256") == digest:
                    record.update(decision=old["decision"], notes=old.get("notes", ""))
                else:
                    record["previous_notes"] = (
                        f"The annotation changed after it was marked {old['decision']}. "
                        f"Earlier notes: {old.get('notes', '')}"
                    ).strip()

            records.append(record)

    return {
        "schema": SCHEMA,
        # An alias, not a name: this file may be committed.
        "reviewer": "" if previous is None else previous.get("reviewer", ""),
        "dataset": dataset.name,
        "allowed_values": ALLOWED,
        "decisions": records,
    }


def check_decisions(raw, dataset: GenerationDataset) -> dict:
    """Validate a decisions file against the dataset as it is now.

    Returns {"reviewer", "approved", "changes_requested", "undecided",
    "stale", "notes", "complete"}; the lists hold question IDs. `stale`
    decisions judged an annotation that has since changed and do not count.
    Raises AnnotationReviewError for a malformed file.
    """

    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise AnnotationReviewError("Decisions file is invalid", [f"it is not a {SCHEMA} file"])
    if not isinstance(raw.get("decisions"), list):
        raise AnnotationReviewError("Decisions file is invalid", ["decisions must be a list"])

    problems = []
    reviewer = raw.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        problems.append("reviewer must be filled in (an alias is enough)")

    questions = dataset.by_id()
    seen: dict[str, dict] = {}

    for entry in raw["decisions"]:
        eval_id = entry.get("eval_id") if isinstance(entry, dict) else None

        if eval_id not in questions:
            problems.append(f"{eval_id or 'a record'}: not a question in the dataset")
            continue
        if eval_id in seen:
            problems.append(f"{eval_id}: decided twice")
            continue

        seen[eval_id] = entry
        decision = entry.get("decision")
        notes = entry.get("notes", "")

        if decision is not None and decision not in DECISIONS:
            problems.append(f"{eval_id}: decision must be one of: {', '.join(DECISIONS)}, or null")
        if not isinstance(notes, str):
            problems.append(f"{eval_id}: notes must be text")
        elif decision == CHANGES_REQUESTED and not notes.strip():
            problems.append(f"{eval_id}: {CHANGES_REQUESTED} needs notes saying what is wrong")

    if problems:
        raise AnnotationReviewError("Decisions file is invalid", problems)

    result = {"reviewer": reviewer.strip(), APPROVED: [], CHANGES_REQUESTED: [], "undecided": [], "stale": [], "notes": {}}

    for question in dataset.questions:
        entry = seen.get(question.id)

        if entry is None or entry.get("decision") is None:
            result["undecided"].append(question.id)
        elif entry.get("annotation_sha256") != annotation_sha256(question):
            result["stale"].append(question.id)
        else:
            result[entry["decision"]].append(question.id)
            if entry.get("notes", "").strip():
                result["notes"][question.id] = entry["notes"].strip()

    result["complete"] = len(result[APPROVED]) == len(dataset.questions)
    return result


def load_decisions(path: Path, dataset: GenerationDataset) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise AnnotationReviewError("Decisions file cannot be read", [type(error).__name__]) from error

    return check_decisions(raw, dataset)


def require_complete(summary: dict) -> None:
    if summary["complete"]:
        return

    problems = []
    for name, text in (
        ("undecided", "not decided yet"),
        (CHANGES_REQUESTED, "changes requested"),
        ("stale", "annotation changed after the decision; review it again"),
    ):
        if summary[name]:
            problems.append(f"{len(summary[name])} {text}: {', '.join(summary[name])}")

    raise AnnotationReviewError("The annotations cannot be approved yet", problems)


# --- Approval ----------------------------------------------------------------

_DRAFT = '"annotation_status": "draft"'
_APPROVED = '"annotation_status": "approved"'


def approve(dataset_path: Path, source_path: Path, decisions_path: Path) -> str:
    """Set `annotation_status` to approved, and change nothing else.

    Refused unless the decisions file approves every question as it is now.
    Only the generation dataset file is written. Returns its new sha256.
    """

    dataset_path = Path(dataset_path)
    dataset = load_generation_dataset(dataset_path, source_path)

    if dataset.annotation_status == APPROVED:
        raise AnnotationReviewError("Nothing to approve", ["annotation_status is already approved"])

    require_complete(load_decisions(decisions_path, dataset))

    text = dataset_path.read_text(encoding="utf-8")
    if text.count(_DRAFT) != 1:
        raise AnnotationReviewError("The dataset file could not be updated", ["annotation_status line not found once"])

    updated = text.replace(_DRAFT, _APPROVED)
    before = json.loads(text)
    after = json.loads(updated)
    before["annotation_status"] = APPROVED
    if before != after:
        raise AnnotationReviewError("The dataset file could not be updated", ["the change would alter more than the status"])

    dataset_path.write_text(updated, encoding="utf-8")
    # The file must still be a valid dataset.
    return load_generation_dataset(dataset_path, source_path).sha256
