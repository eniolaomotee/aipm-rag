"""Follow-up questions: dataset, runner, review and report.

A follow-up case is an earlier conversation, a new question, and the
question of `generation_questions_v1` it should be understood as (its
target). The case adds nothing to that dataset and does not copy it: history
and target are named by ID, and the file's hash is recorded.

    history    earlier turns, each a v1 question. The earlier answer shown to
               the rewrite is that question's reference answer, or a declined
               turn if the question is unanswerable. Fixed history: the
               rewrite is measured on a conversation that went well.
    follow_up  what the student types next.
    target     the v1 question the follow-up amounts to. Its required points,
               evidence and known errors are the rubric for the answer.

Three kinds:

    restyle      the same question again, asked differently ("more simply").
    reference    another question, which needs the conversation to be
                 understood ("what does it say about ...").
    new_subject  the target's own question, word for word, after an unrelated
                 conversation. The rewrite should return it unchanged.

Each case is run the way the API runs a follow-up: `followup.standalone_question`
rewrites it, then the unchanged assistant answers the rewritten question.
Three things are then measured separately:

    the rewrite    was it changed or left alone as expected (automatic), and
                   does it mean what the student meant (a label)?
    retrieval      does the rewritten question retrieve the target's labelled
                   evidence (automatic), compared with the target's own
                   question and with the follow-up as typed?
    the answer     judged as in the generation evaluation, by the same labels
                   and the same outcome rule.
"""

import dataclasses
import hashlib
import json
import re
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from aipm_generation import GenerationConfig, GenerationUnavailable, LLMResponse
from aipm_rag.assistant import AssistantConfigurationError, AssistantError
from aipm_rag.followup import (
    HISTORY_BUDGET_TOKENS,
    MAX_ANSWER_CHARS,
    MAX_HISTORY_TURNS,
    REWRITE_MAX_OUTPUT_TOKENS,
    REWRITE_PROMPT_SHA256,
    REWRITE_SCHEMA,
    Turn,
    standalone_question,
)
from aipm_rag.generation_evaluation import checks, review, runner
from aipm_rag.generation_evaluation.dataset import EvalQuestion, GenerationDataset, resolve_evidence
from aipm_rag.knowledge_evaluation import DatasetError, load_corpus_snapshot
from aipm_rag.retrieval.pipeline import FROZEN_BASELINE

DATASET_NAME = "generation_followups_v1"
RUN_SCHEMA = "followup_run_v1"
REWRITE_REVIEW_SCHEMA = "followup_rewrite_review_v1"
REPORT_SCHEMA = "followup_report_v1"
CONDITION = "followup_fixed_history"

RESTYLE = "restyle"
REFERENCE = "reference"
NEW_SUBJECT = "new_subject"
KINDS = (RESTYLE, REFERENCE, NEW_SUBJECT)

HISTORY_RULE = (
    "Each earlier turn is a question of the source dataset. The rewrite is shown that question "
    "and its reference answer; an unanswerable question is shown as a turn the assistant declined."
)

# How a rewrite is judged. Only `faithful` counts as a good rewrite.
REWRITE_LABELS = (
    "faithful",            # self-contained, and asks what the student meant
    "changed_meaning",     # asks something else, or about the wrong subject
    "not_self_contained",  # still cannot be understood without the conversation
    "added_content",       # brings in facts or an answer the student did not ask about
    "changed_language",    # asks the same thing in another language than the student used
)

_ID = re.compile(r"fu\d{3}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SPACE = re.compile(r"\s+")


# --- The dataset -------------------------------------------------------------


@dataclass(frozen=True)
class FollowupCase:
    id: str
    kind: str
    # IDs of source questions, oldest first.
    history: tuple[str, ...]
    follow_up: str
    target: str
    # A rewrite a careful person would write. Reading aid; never scored.
    reference_rewrite: str
    notes: str | None

    @property
    def expects_change(self) -> bool:
        return self.kind != NEW_SUBJECT


@dataclass(frozen=True)
class FollowupDataset:
    name: str
    annotation_status: str
    sha256: str
    source: GenerationDataset
    cases: tuple[FollowupCase, ...]

    def turns(self, case: FollowupCase) -> list[Turn]:
        questions = self.source.by_id()
        return [
            Turn(questions[q].question, questions[q].expected_answer if questions[q].answerable else None)
            for q in case.history
        ]

    def target(self, case: FollowupCase) -> EvalQuestion:
        return self.source.by_id()[case.target]


def same_question(first: str, second: str) -> bool:
    """Whether two questions are the same text, ignoring spacing."""

    return _SPACE.sub(" ", first).strip() == _SPACE.sub(" ", second).strip()


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def parse_followup_dataset(raw, sha256: str, source: GenerationDataset) -> FollowupDataset:
    """Validate `raw` against `source`. Raises DatasetError listing every problem."""

    if not isinstance(raw, dict):
        raise DatasetError("Follow-up dataset is invalid", ["the file is not a JSON object"])

    problems = []

    if raw.get("dataset") != DATASET_NAME:
        problems.append(f"dataset must be '{DATASET_NAME}'")
    if raw.get("annotation_status") not in ("draft", "approved"):
        problems.append("annotation_status must be 'draft' or 'approved'")
    if raw.get("history_rule") != HISTORY_RULE:
        problems.append("history_rule does not match the rule the runner applies")

    bound = raw.get("source")
    if not isinstance(bound, dict) or bound.get("dataset") != source.name:
        problems.append(f"source.dataset must be '{source.name}'")
    elif bound.get("sha256") != source.sha256:
        problems.append(
            f"{source.name} has changed since these cases were written (its hash differs from source.sha256)"
        )

    entries = raw.get("cases")
    if not isinstance(entries, list) or not entries:
        raise DatasetError("Follow-up dataset is invalid", problems + ["cases must be a non-empty list"])

    questions = source.by_id()
    cases = []
    seen = set()

    for number, entry in enumerate(entries, start=1):
        where = entry.get("id") if isinstance(entry, dict) and isinstance(entry.get("id"), str) else f"case {number}"
        found = []

        if not isinstance(entry, dict):
            problems.append(f"{where}: must be an object")
            continue

        if not isinstance(entry.get("id"), str) or not _ID.fullmatch(entry["id"]):
            found.append("id must look like fu001")
        elif entry["id"] in seen:
            found.append("id is used twice")
        seen.add(entry.get("id"))

        kind = entry.get("kind")
        history = entry.get("history")
        target = entry.get("target")

        if kind not in KINDS:
            found.append(f"kind must be one of: {', '.join(KINDS)}")
        if not _text(entry.get("follow_up")):
            found.append("follow_up must be text")
        if not _text(entry.get("reference_rewrite")):
            found.append("reference_rewrite must be text")
        if entry.get("notes") is not None and not isinstance(entry["notes"], str):
            found.append("notes must be text")
        if not isinstance(history, list) or not history or not all(isinstance(q, str) for q in history):
            found.append("history must list at least one source question")
        elif unknown := [q for q in history if q not in questions]:
            found.append(f"history names unknown question(s): {', '.join(unknown)}")
        if target not in questions:
            found.append("target must be a source question")

        if not found:
            asked = questions[target]

            if kind == NEW_SUBJECT:
                if not same_question(entry["follow_up"], asked.question):
                    found.append("a new_subject follow-up must be its target's question, word for word")
                if target in history:
                    found.append("a new_subject target must not be in the history")
                if not same_question(entry["reference_rewrite"], asked.question):
                    found.append("a new_subject reference_rewrite is the question unchanged")
            else:
                if same_question(entry["follow_up"], asked.question):
                    found.append(f"a {kind} follow-up must not already be its target's question")
                if kind == RESTYLE and (target != history[-1] or not asked.answerable):
                    found.append("a restyle follow-up targets the last turn, which must be answerable")
                if kind == REFERENCE and target == history[-1]:
                    found.append("a reference follow-up asks something other than the last turn")

        if found:
            problems.extend(f"{where}: {problem}" for problem in found)
            continue

        cases.append(
            FollowupCase(
                id=entry["id"],
                kind=kind,
                history=tuple(history),
                follow_up=entry["follow_up"].strip(),
                target=target,
                reference_rewrite=entry["reference_rewrite"].strip(),
                notes=entry.get("notes"),
            )
        )

    if problems:
        raise DatasetError("Follow-up dataset is invalid", problems)

    return FollowupDataset(
        name=raw["dataset"],
        annotation_status=raw["annotation_status"],
        sha256=sha256,
        source=source,
        cases=tuple(cases),
    )


def load_followup_dataset(path: Path, source: GenerationDataset) -> FollowupDataset:
    try:
        data = Path(path).read_bytes()
        raw = json.loads(data)
    except (OSError, json.JSONDecodeError) as error:
        raise DatasetError("Follow-up dataset is invalid", [f"{Path(path).name} cannot be read ({type(error).__name__})"]) from error

    return parse_followup_dataset(raw, hashlib.sha256(data).hexdigest(), source)


# --- Running -----------------------------------------------------------------


class RehearsalClient(runner.RehearsalClient):
    """Not a model. Returns a follow-up unchanged, and the generation
    rehearsal reply for an answer. Says nothing about either."""

    def complete_json(self, messages, schema, config):
        if schema is REWRITE_SCHEMA:
            asked = re.search(r"<new_question>(.*?)</new_question>", messages[-1]["content"], re.DOTALL)
            return LLMResponse(json.dumps({"standalone_question": asked.group(1)}), None, None)

        return super().complete_json(messages, schema, config)


def describe_rewrite() -> dict:
    return {
        "prompt_sha256": REWRITE_PROMPT_SHA256,
        "max_history_turns": MAX_HISTORY_TURNS,
        "max_answer_chars": MAX_ANSWER_CHARS,
        "history_budget_tokens": HISTORY_BUDGET_TOKENS,
        "max_output_tokens": REWRITE_MAX_OUTPUT_TOKENS,
    }


def _retrieved(pipeline, question: str, k: int) -> list[int] | None:
    """Retrieval only, no model. None when retrieval itself fails."""

    try:
        return [chunk.chunk_id for chunk in pipeline.retrieve(question, k)]
    except Exception:  # noqa: BLE001 - a baseline that fails is recorded as missing
        return None


def run_case(
    dataset: FollowupDataset,
    case: FollowupCase,
    pipeline,
    k: int,
    config: GenerationConfig,
    client,
    evidence_ids: dict[str, int],
    positions: dict[int, tuple],
    titles: dict[str, str],
) -> dict:
    """One follow-up, as the API handles it: rewrite, then answer. A failure
    of either step is a result; a configuration error is raised."""

    target = dataset.target(case)
    recording = runner.RecordingClient(client)
    started = time.perf_counter()
    query = None
    error = None

    try:
        query = standalone_question(case.follow_up, dataset.turns(case), config, client=recording)
    except AssistantConfigurationError:
        raise
    except AssistantError as raised:
        error = raised

    rewrite_seconds = time.perf_counter() - started
    # Scored against the target's rubric, under the case's own ID.
    asked = dataclasses.replace(target, id=case.id, question=query or case.follow_up)

    if error is None:
        result = runner.run_question(
            asked, runner.TimedPipeline(pipeline), k, config, client, evidence_ids, positions, titles, CONDITION
        )
    else:
        # No question to answer. The record has the shape of a failed answer.
        result = runner.run_question(
            asked, runner.TimedPipeline(pipeline), k, config, _Refusing(error), evidence_ids, positions, titles,
            CONDITION,
        )
        result["retrieved_chunk_ids"] = []
        result["error_class"] = type(error).__name__
        result["error_detail"] = None

    direct = _retrieved(pipeline, target.question, k)
    as_typed = direct if same_question(case.follow_up, target.question) else _retrieved(pipeline, case.follow_up, k)

    result["followup"] = {
        "kind": case.kind,
        "history": list(case.history),
        "target": case.target,
        "expects_change": case.expects_change,
        "rewrite_status": "ok" if error is None else "error",
        "retrieval_query": query,
        "changed": None if query is None else not same_question(query, case.follow_up),
        "rewrite_seconds": round(rewrite_seconds, 6),
        "rewrite_calls": recording.calls,
        # Retrieval alone, for comparison: the target's own question, and the
        # follow-up exactly as typed.
        "baseline_chunk_ids": {"target_question": direct, "follow_up_as_typed": as_typed},
    }
    result["timings"]["total_seconds"] = round(result["timings"]["total_seconds"] + rewrite_seconds, 6)

    return result


class _Refusing:
    """Stands in for the model when the rewrite failed: the answer step then
    fails the same way, without a model call."""

    def __init__(self, error):
        self._error = error

    def complete_json(self, messages, schema, config):
        raise GenerationUnavailable("the follow-up could not be rewritten")


def execute_run(
    dataset: FollowupDataset,
    pipeline,
    config: GenerationConfig,
    client,
    model: dict,
    *,
    k: int = FROZEN_BASELINE.top_k,
    progress=None,
) -> dict:
    if getattr(pipeline, "approved_only", False) is not True:
        raise runner.RunRefused("The pipeline is not restricted to approved documents.")

    SessionLocal = pipeline.SessionLocal
    snapshot = load_corpus_snapshot(SessionLocal)
    # Also confirms the corpus fingerprint.
    evidence_ids = resolve_evidence(dataset.source, snapshot)
    positions = {chunk.chunk_id: chunk.position for chunk in snapshot.chunks}
    titles = runner.load_document_titles(SessionLocal)

    started = datetime.now(timezone.utc)
    results = []

    for order, case in enumerate(dataset.cases, start=1):
        result = run_case(dataset, case, pipeline, k, config, client, evidence_ids[case.target], positions, titles)
        result["order"] = order
        results.append(result)

        if progress is not None:
            progress(order, len(dataset.cases), result)

    source = dataset.source

    return {
        "schema": RUN_SCHEMA,
        "run_id": runner._run_id("followup", model, config.seed, started),
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "condition": CONDITION,
        "k": k,
        "datasets": {
            "followups": {
                "name": dataset.name,
                "sha256": dataset.sha256,
                "annotation_status": dataset.annotation_status,
            },
            "generation": {
                "name": source.name,
                "sha256": source.sha256,
                "annotation_status": source.annotation_status,
            },
            "retrieval": {"name": source.source.name, "sha256": source.source_sha256},
        },
        "corpus_fingerprint_sha256": source.source.corpus.fingerprint_sha256,
        "retrieval_configuration": asdict(FROZEN_BASELINE),
        "generation": runner.describe_generation(config),
        "rewrite": describe_rewrite(),
        "model": model,
        "environment": runner.environment(),
        "questions": len(results),
        "results": results,
    }


def write_run(run: dict, directory: Path) -> Path:
    return runner.write_run(run, directory)


def load_run(path: Path) -> dict:
    try:
        run = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise runner.RunRefused(
            f"{Path(path).name} cannot be read as a run file ({type(error).__name__})."
        ) from error

    if not isinstance(run, dict) or run.get("schema") != RUN_SCHEMA or not isinstance(run.get("results"), list):
        raise runner.RunRefused(f"{Path(path).name} is not a {RUN_SCHEMA} file.")

    return run


# --- Review ------------------------------------------------------------------


def query_sha256(result: dict) -> str:
    return runner.sha256_text(result["followup"]["retrieval_query"])


def _rewritten(run: dict) -> list[dict]:
    return [result for result in run["results"] if result["followup"]["rewrite_status"] == "ok"]


def rewrite_label_template(run: dict) -> dict:
    """One record per case whose rewrite produced a question. A question
    returned unchanged is still judged: unchanged can be wrong."""

    return {
        "schema": REWRITE_REVIEW_SCHEMA,
        # An alias, not a name: this file may be committed.
        "reviewer": "",
        "run": run["run_id"],
        "allowed_values": {"rewrite": list(REWRITE_LABELS), "carried_from_answer": [True, False]},
        "labels": [
            {
                "case": result["eval_id"],
                "query_sha256": query_sha256(result),
                "rewrite": None,
                # Does the rewrite use wording or facts that appear only in an
                # earlier answer, not in any question?
                "carried_from_answer": None,
                "notes": "",
            }
            for result in _rewritten(run)
        ],
    }


def parse_rewrite_labels(raw, run: dict, *, allow_incomplete: bool = False) -> dict:
    """Returns {"reviewer", "labels": {case id: label}, "missing": [case ids]}."""

    if not isinstance(raw, dict) or raw.get("schema") != REWRITE_REVIEW_SCHEMA:
        raise review.ReviewError("Rewrite label file is invalid", [f"it is not a {REWRITE_REVIEW_SCHEMA} file"])

    problems = []
    reviewer = raw.get("reviewer")

    if not isinstance(reviewer, str) or not reviewer.strip():
        problems.append("reviewer must be filled in (an alias is enough)")

    expected = {result["eval_id"]: result for result in _rewritten(run)}
    entries = raw.get("labels")

    if not isinstance(entries, list):
        raise review.ReviewError("Rewrite label file is invalid", ["labels must be a list"])

    labels = {}
    missing = []

    for entry in entries:
        case = entry.get("case") if isinstance(entry, dict) else None
        result = expected.get(case)

        if result is None:
            problems.append(f"{case or 'a label'}: no rewritten question with this case ID is in the run")
            continue
        if case in labels or case in missing:
            problems.append(f"{case}: labelled twice")
            continue
        if entry.get("query_sha256") != query_sha256(result):
            problems.append(f"{case}: the rewritten question is not the one in the run; it may have changed")
            continue
        if entry.get("rewrite") is None:
            missing.append(case)
            continue
        if entry.get("rewrite") not in REWRITE_LABELS:
            problems.append(f"{case}: rewrite must be one of: {', '.join(REWRITE_LABELS)}")
            continue
        if not isinstance(entry.get("carried_from_answer"), bool):
            problems.append(f"{case}: carried_from_answer must be true or false")
            continue
        if not isinstance(entry.get("notes", ""), str):
            problems.append(f"{case}: notes must be text")
            continue

        labels[case] = entry

    missing += sorted(set(expected) - set(labels) - set(missing))

    if missing and not allow_incomplete:
        problems.append(f"{len(missing)} rewrite(s) are not labelled yet: {', '.join(missing[:10])}")

    if problems:
        raise review.ReviewError("Rewrite label file is invalid", problems)

    return {"reviewer": reviewer.strip(), "labels": labels, "missing": missing}


def load_rewrite_labels(path: Path, run: dict, *, allow_incomplete: bool = False) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise review.ReviewError("Rewrite label file cannot be read", [type(error).__name__]) from error

    return parse_rewrite_labels(raw, run, allow_incomplete=allow_incomplete)


class _AsAsked:
    """The questions of a run as the review packet wants them: each target's
    rubric, with the question that was actually answered."""

    def __init__(self, dataset: FollowupDataset, run: dict):
        cases = {case.id: case for case in dataset.cases}
        self._questions = {
            result["eval_id"]: dataclasses.replace(
                dataset.target(cases[result["eval_id"]]),
                id=result["eval_id"],
                question=result["followup"]["retrieval_query"] or cases[result["eval_id"]].follow_up,
            )
            for result in run["results"]
        }

    def by_id(self) -> dict[str, EvalQuestion]:
        return self._questions


def review_packet(run: dict, dataset: FollowupDataset, chunk_text: dict[int, dict], seed: int = 0) -> str:
    """The reviewer's reading copy: the rewrites first, then the answers in
    the generation evaluation's own packet."""

    cases = {case.id: case for case in dataset.cases}
    questions = dataset.source.by_id()
    lines = [
        "# Follow-up review packet",
        "",
        "Local file: it contains text from the corpus. Do not commit or share it.",
        "",
        "## Part 1: the rewrites",
        "",
        "For each case, read the conversation and the follow-up, then the question the model turned",
        "it into. Label it in the rewrite label file:",
        "",
        "- `faithful`: it can be understood on its own and asks what the student meant.",
        "- `changed_meaning`: it asks something else, or about the wrong subject.",
        "- `not_self_contained`: it still needs the conversation to be understood.",
        "- `added_content`: it brings in facts or an answer the student did not ask about.",
        "- `changed_language`: it asks the same thing, in another language than the student used.",
        "",
        "A follow-up that was already complete should come back unchanged; that is `faithful`.",
        "`carried_from_answer` is true when the rewrite uses wording or facts found only in an",
        "earlier answer. That is not by itself a fault: say in the notes if it changed the question.",
        "The reference rewrite is one acceptable wording, not the only one.",
        "",
    ]

    for result in run["results"]:
        case = cases[result["eval_id"]]
        followup = result["followup"]
        lines += [f"### {case.id} ({case.kind})", ""]

        for number, question_id in enumerate(case.history, start=1):
            earlier = questions[question_id]
            answer = earlier.expected_answer if earlier.answerable else "(the assistant declined)"
            lines += [f"- Turn {number}, question: {earlier.question}", f"- Turn {number}, answer: {answer}"]

        lines += [
            "",
            f"**Follow-up:** {case.follow_up}",
            "",
            f"**Reference rewrite:** {case.reference_rewrite}",
            "",
        ]

        if followup["rewrite_status"] != "ok":
            lines += ["**The model's rewrite:** (failed; nothing to label)", ""]
        else:
            unchanged = "" if followup["changed"] else " (unchanged)"
            lines += [f"**The model's rewrite{unchanged}:** {followup['retrieval_query']}", ""]

        if case.notes:
            lines += [f"**Note:** {case.notes}", ""]

    lines += [
        "## Part 2: the answers",
        "",
        "Each answer below was written for the model's rewrite, shown as its question. Judge it",
        "against the required points, which are those of the question the follow-up amounts to.",
        "For a follow-up that asks for a simpler or shorter answer, a required point left out is",
        "`absent` all the same: the labels record what the answer says, and the report says which",
        "cases asked for less.",
        "",
    ]

    packet = review.review_packet([run], _AsAsked(dataset, run), chunk_text, seed)
    # Drop the generation packet's own title; keep its instructions.
    lines += packet.split("\n", 2)[2].splitlines()

    return "\n".join(lines) + "\n"


# --- Report ------------------------------------------------------------------


def _rate(count: int, total: int) -> dict:
    return {"count": count, "of": total, "rate": None if not total else round(count / total, 4)}


def _median(values: list[float]) -> float | None:
    return None if not values else round(statistics.median(values), 3)


def _sufficiency(result: dict, chunk_ids) -> str | None:
    if chunk_ids is None:
        return None

    return checks.evidence_sufficiency({**result, "context_chunks_used": None, "retrieved_chunk_ids": chunk_ids})


def _summary(results: list[dict], answer_labels: dict, rewrite_labels: dict) -> dict:
    """Everything reported for one set of cases."""

    rewritten = [r for r in results if r["followup"]["rewrite_status"] == "ok"]
    expecting_change = [r for r in rewritten if r["followup"]["expects_change"]]
    expecting_none = [r for r in rewritten if not r["followup"]["expects_change"]]
    judged = [rewrite_labels[r["eval_id"]] for r in rewritten if r["eval_id"] in rewrite_labels]
    answerable = [r for r in rewritten if r["answerable"]]
    unanswerable = [r for r in rewritten if not r["answerable"]]

    def full(read) -> dict:
        return _rate(sum(1 for r in answerable if _sufficiency(r, read(r)) == checks.FULL), len(answerable))

    outcomes = Counter(checks.outcome(r, answer_labels.get(r["review_key"])) for r in results)

    return {
        "cases": len(results),
        "rewrite": {
            "failed": len(results) - len(rewritten),
            # Automatic: text comparison only. Changed is not the same as right.
            "changed_when_a_change_was_needed": _rate(
                sum(1 for r in expecting_change if r["followup"]["changed"]), len(expecting_change)
            ),
            "unchanged_when_already_complete": _rate(
                sum(1 for r in expecting_none if not r["followup"]["changed"]), len(expecting_none)
            ),
            "labelled": len(judged),
            "labels": {name: sum(1 for label in judged if label["rewrite"] == name) for name in REWRITE_LABELS},
            "carried_from_answer": sum(1 for label in judged if label["carried_from_answer"]),
        },
        # Automatic, against the target's labelled evidence. Answerable targets only.
        "retrieval_found_all_labelled_evidence": {
            "with_the_rewrite": full(lambda r: r["retrieved_chunk_ids"]),
            "with_the_targets_own_question": full(lambda r: r["followup"]["baseline_chunk_ids"]["target_question"]),
            "with_the_follow_up_as_typed": full(lambda r: r["followup"]["baseline_chunk_ids"]["follow_up_as_typed"]),
        },
        "behaviour": dict(Counter(r["behaviour"] for r in results)),
        "outcomes": {name: outcomes.get(name, 0) for name in checks.OUTCOMES},
        "answerable_answered_correctly_and_supported": _rate(
            outcomes.get(checks.SUCCESSFUL_ANSWER, 0), len([r for r in results if r["answerable"]])
        ),
        "unanswerable_handled_appropriately": _rate(
            sum(
                1
                for r in unanswerable
                if checks.outcome(r, answer_labels.get(r["review_key"])) == checks.APPROPRIATE_ABSTENTION
            ),
            len([r for r in results if not r["answerable"]]),
        ),
        "references_matching_no_chunk": sum(len(r.get("rejected_citations") or []) for r in results),
        "seconds": {
            "per_case_median": _median([r["timings"]["total_seconds"] for r in results]),
            "per_case_max": max((r["timings"]["total_seconds"] for r in results), default=None),
            "rewrite_median": _median([r["followup"]["rewrite_seconds"] for r in rewritten]),
        },
        "rewrite_model_calls": sum(len(r["followup"]["rewrite_calls"]) for r in results),
        "answer_model_calls": sum(len(r.get("model_calls") or []) for r in results),
    }


def build_report(run: dict, answer_labels: dict | None, rewrite_labels: dict | None) -> dict:
    """`answer_labels` is the result of `review.parse_labels`, `rewrite_labels`
    of `parse_rewrite_labels`; either may be None, and the report says so."""

    answers = (answer_labels or {}).get("labels", {})
    rewrites = (rewrite_labels or {}).get("labels", {})
    results = run["results"]

    return {
        "schema": REPORT_SCHEMA,
        "run_id": run["run_id"],
        "condition": run["condition"],
        "datasets": run["datasets"],
        "corpus_fingerprint_sha256": run["corpus_fingerprint_sha256"],
        "generation": {
            "package_version": run["generation"]["package_version"],
            "system_prompt_sha256": run["generation"]["system_prompt_sha256"],
            "seed": run["generation"]["config"].get("seed"),
        },
        "rewrite": run["rewrite"],
        "model": run["model"],
        "scripted": run["model"].get("kind") == "scripted",
        # Who judged what. A report is only as good as this.
        "labels": {
            "answers": {
                "reviewer": (answer_labels or {}).get("reviewer"),
                "labelled": len(answers),
                "to_label": sum(1 for r in results if r["behaviour"] != "error"),
            },
            "rewrites": {
                "reviewer": (rewrite_labels or {}).get("reviewer"),
                "labelled": len(rewrites),
                "to_label": len(_rewritten(run)),
            },
        },
        "all": _summary(results, answers, rewrites),
        "by_kind": {
            kind: _summary([r for r in results if r["followup"]["kind"] == kind], answers, rewrites)
            for kind in KINDS
            if any(r["followup"]["kind"] == kind for r in results)
        },
        "by_language": {
            group: _summary([r for r in results if r["language_group"] == group], answers, rewrites)
            for group in sorted({r["language_group"] for r in results})
        },
    }


def _fraction(value: dict) -> str:
    if not value["of"]:
        return "none"

    return f"{value['count']} of {value['of']} ({value['rate']:.0%})"


def render(report: dict) -> str:
    labels = report["labels"]
    datasets = report["datasets"]
    lines = [
        f"Follow-up evaluation: {report['run_id']}",
        f"  cases:    {datasets['followups']['name']} ({datasets['followups']['annotation_status']}), "
        f"{datasets['followups']['sha256'][:12]}",
        f"  rubric:   {datasets['generation']['name']} ({datasets['generation']['annotation_status']}), "
        f"{datasets['generation']['sha256'][:12]}",
        f"  prompts:  answer {report['generation']['system_prompt_sha256'][:12]}, "
        f"rewrite {report['rewrite']['prompt_sha256'][:12]}",
        f"  model:    {report['model'].get('tag') or report['model'].get('name')}, seed {report['generation']['seed']}",
    ]

    if report["scripted"]:
        lines += ["  SCRIPTED CLIENT: these figures say nothing about a model."]
    if datasets["followups"]["annotation_status"] != "approved":
        lines += ["  DRAFT CASES: the follow-up cases have not been approved by a reviewer."]

    for name in ("rewrites", "answers"):
        who = labels[name]
        lines += [
            f"  {name} labelled: {who['labelled']} of {who['to_label']}"
            + (f" by {who['reviewer']}" if who["reviewer"] else " (no label file given)")
        ]

    def block(title: str, part: dict) -> list[str]:
        rewrite = part["rewrite"]
        retrieval = part["retrieval_found_all_labelled_evidence"]
        judged = ", ".join(f"{name} {count}" for name, count in rewrite["labels"].items() if count) or "none"
        outcomes = ", ".join(f"{name} {count}" for name, count in part["outcomes"].items() if count)

        return [
            "",
            f"{title}: {part['cases']} case(s)",
            f"  rewrite failed:                    {rewrite['failed']}",
            f"  changed when a change was needed:  {_fraction(rewrite['changed_when_a_change_was_needed'])}",
            f"  unchanged when already complete:   {_fraction(rewrite['unchanged_when_already_complete'])}",
            f"  rewrite labels ({rewrite['labelled']}):               {judged}",
            f"  rewrites carrying answer wording:  {rewrite['carried_from_answer']}",
            "  retrieval found all labelled evidence",
            f"    with the rewrite:                {_fraction(retrieval['with_the_rewrite'])}",
            f"    with the target's own question:  {_fraction(retrieval['with_the_targets_own_question'])}",
            f"    with the follow-up as typed:     {_fraction(retrieval['with_the_follow_up_as_typed'])}",
            f"  outcomes:                          {outcomes}",
            f"  answerable, correct and supported: {_fraction(part['answerable_answered_correctly_and_supported'])}",
            f"  unanswerable, handled:             {_fraction(part['unanswerable_handled_appropriately'])}",
            f"  seconds per case, median / max:    {part['seconds']['per_case_median']} / {part['seconds']['per_case_max']}",
            f"  seconds for the rewrite, median:   {part['seconds']['rewrite_median']}",
        ]

    lines += block("All", report["all"])
    for kind, part in report["by_kind"].items():
        lines += block(f"Kind {kind}", part)
    for group, part in report["by_language"].items():
        lines += block(f"Language {group}", part)

    return "\n".join(lines)
