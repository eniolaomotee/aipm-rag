"""Follow-up evaluation: cases, runner, rewrite labels and report.

No test here calls a language model. Runs use a scripted client on
aipm_rag_test.
"""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from aipm_generation import LLMResponse
from aipm_rag.followup import REWRITE_PROMPT_SHA256, REWRITE_SCHEMA
from aipm_rag.generation_evaluation import checks, followups, review, runner
from aipm_rag.generation_evaluation.dataset import load_generation_dataset
from aipm_rag.knowledge_evaluation import DatasetError
from aipm_rag.retrieval.pipeline import build_retrieval_pipeline
from conftest import FakeCrossEncoder, FakeEmbeddingModel
from scripts import evaluate_followups
from test_generation_evaluation import (  # noqa: F401 - fixtures
    CONFIG,
    REAL_DATASET,
    REAL_SOURCE,
    ScriptedModel,
    completed,
    dataset,
    knowledge,
    pipeline,
    read_only,
)
from test_knowledge_evaluation import table_checksums

REAL_CASES = Path(__file__).resolve().parents[1] / "data" / "evaluation" / "generation_followups_v1.json"
# generation_questions_v1 as it was when the follow-up cases were written.
V1_SHA256 = "e586e67c41682385142cc91f94b78e2e78cedb6f5b5a741eea5465efbc16d719"

PASSWORDS_Q = "Must students keep passwords secret?"
CHARTER_Q = "What does a project charter state about objectives?"
BOTH_Q = "What are the rules on passwords and on printing?"
EARNED_VALUE_Q = "How is earned value calculated?"

SIMPLER = "Say that more simply."
PRINTING_TOO = "And what about printing as well?"
HOW_CALCULATED = "How is it calculated?"

REWRITES = {SIMPLER: PASSWORDS_Q, PRINTING_TOO: BOTH_Q, HOW_CALCULATED: EARNED_VALUE_Q}


def raw_cases(source) -> dict:
    return {
        "dataset": followups.DATASET_NAME,
        "annotation_status": "draft",
        "source": {"dataset": source.name, "file": "generation.json", "sha256": source.sha256},
        "history_rule": followups.HISTORY_RULE,
        "cases": [
            {"id": "fu001", "kind": "restyle", "history": ["ge001"], "follow_up": SIMPLER, "target": "ge001",
             "reference_rewrite": "Explain more simply whether students must keep passwords secret."},
            {"id": "fu002", "kind": "reference", "history": ["ge001"], "follow_up": PRINTING_TOO, "target": "ge004",
             "reference_rewrite": BOTH_Q, "notes": "Two chunks are needed."},
            {"id": "fu003", "kind": "new_subject", "history": ["ge005"], "follow_up": CHARTER_Q, "target": "ge002",
             "reference_rewrite": CHARTER_Q},
            {"id": "fu004", "kind": "reference", "history": ["ge002"], "follow_up": HOW_CALCULATED, "target": "ge005",
             "reference_rewrite": EARNED_VALUE_Q},
        ],
    }


def parse(source, mutate=None):
    raw = raw_cases(source)
    if mutate is not None:
        mutate(raw)
    return followups.parse_followup_dataset(raw, "0" * 64, source)


@pytest.fixture
def cases(dataset):
    return parse(dataset)


class FollowupModel:
    """Not a model. Rewrites a follow-up as REWRITES says (unchanged if it is
    not listed) and answers through the generation tests' scripted model."""

    def __init__(self, rewrites=None, answers=None):
        self.rewrites = REWRITES if rewrites is None else rewrites
        self.answers = answers or ScriptedModel()
        self.rewrite_prompts: list[str] = []
        self.answer_prompts: list[str] = []

    def complete_json(self, messages, schema, config):
        content = "\n".join(message["content"] for message in messages)

        if schema is not REWRITE_SCHEMA:
            self.answer_prompts.append(content)
            return self.answers.complete_json(messages, schema, config)

        self.rewrite_prompts.append(content)
        asked = content.split("<new_question>")[1].split("</new_question>")[0]
        reply = self.rewrites.get(asked, asked)

        if isinstance(reply, Exception):
            raise reply

        text = reply if reply.startswith("{") or reply == "not json" else json.dumps({"standalone_question": reply})
        return LLMResponse(text, prompt_tokens=50, output_tokens=10)


def make_run(cases, pipeline, client=None, **options):
    client = client or FollowupModel()
    return followups.execute_run(
        cases, pipeline, CONFIG, client, runner.describe_scripted_model(client), **options
    )


def by_id(run) -> dict:
    return {result["eval_id"]: result for result in run["results"]}


# --- The committed cases --------------------------------------------------------


@pytest.fixture(scope="module")
def real():
    return followups.load_followup_dataset(REAL_CASES, load_generation_dataset(REAL_DATASET, REAL_SOURCE))


def test_the_committed_cases_validate(real):
    kinds = [case.kind for case in real.cases]

    assert real.name == "generation_followups_v1"
    assert len(real.cases) == 25
    assert {kind: kinds.count(kind) for kind in followups.KINDS} == {"restyle": 6, "reference": 13, "new_subject": 6}
    assert sum(1 for case in real.cases if not real.target(case).answerable) == 6
    # French follow-ups and English follow-ups on French evidence are both present.
    assert {real.target(case).language_group for case in real.cases} >= {"en/en", "fr/fr", "en/fr", "en/none"}


def test_generation_questions_v1_is_not_edited_by_this_dataset(real):
    assert hashlib.sha256(REAL_DATASET.read_bytes()).hexdigest() == V1_SHA256
    assert real.source.sha256 == V1_SHA256
    assert json.loads(REAL_CASES.read_text())["source"]["sha256"] == V1_SHA256


def test_the_cases_copy_no_question_or_answer_of_the_source_except_a_new_subject(real):
    questions = real.source.by_id()
    raw = json.loads(REAL_CASES.read_text())

    for entry in raw["cases"]:
        assert set(entry) <= {"id", "kind", "history", "follow_up", "target", "reference_rewrite", "notes"}
        if entry["kind"] != "new_subject":
            assert entry["follow_up"] != questions[entry["target"]].question


def test_one_committed_case_has_more_history_than_the_rewrite_is_shown(real):
    assert max(len(case.history) for case in real.cases) > followups.MAX_HISTORY_TURNS


# --- Validation -------------------------------------------------------------------


def _case(raw, case_id):
    return next(entry for entry in raw["cases"] if entry["id"] == case_id)


def _set(case_id, **values):
    return lambda raw: _case(raw, case_id).update(values)


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda raw: raw.update(dataset="other"), "dataset must be"),
        (lambda raw: raw.update(annotation_status="done"), "annotation_status"),
        (lambda raw: raw.update(history_rule="Anything."), "history_rule"),
        (lambda raw: raw["source"].update(sha256="1" * 64), "has changed since these cases were written"),
        (lambda raw: raw.update(cases=[]), "non-empty list"),
        (_set("fu001", id="case1"), "id must look like fu001"),
        (_set("fu002", id="fu001"), "id is used twice"),
        (_set("fu001", kind="chat"), "kind must be one of"),
        (_set("fu001", follow_up="  "), "follow_up must be text"),
        (_set("fu001", reference_rewrite=""), "reference_rewrite must be text"),
        (_set("fu001", history=[]), "at least one source question"),
        (_set("fu001", history=["ge999"]), "unknown question(s): ge999"),
        (_set("fu001", target="ge999"), "target must be a source question"),
        (_set("fu001", history=["ge001", "ge002"]), "targets the last turn"),
        (_set("fu001", history=["ge005"], target="ge005"), "targets the last turn"),
        (_set("fu002", history=["ge004"]), "something other than the last turn"),
        (_set("fu002", follow_up=BOTH_Q), "must not already be its target's question"),
        (_set("fu003", follow_up="What does a charter say?"), "word for word"),
        (_set("fu003", history=["ge002"]), "must not be in the history"),
        (_set("fu003", reference_rewrite="Something else?"), "question unchanged"),
    ],
)
def test_invalid_cases_are_refused_with_the_reason(dataset, mutate, expected):
    with pytest.raises(DatasetError) as refused:
        parse(dataset, mutate)

    assert any(expected in problem for problem in refused.value.problems)


def test_history_is_the_source_questions_with_their_reference_answers(cases, dataset):
    questions = dataset.by_id()
    restyle, _, after_declined, _ = cases.cases

    [turn] = cases.turns(restyle)
    assert (turn.question, turn.answer) == (questions["ge001"].question, questions["ge001"].expected_answer)

    # An unanswerable question is a turn the assistant declined.
    [turn] = cases.turns(after_declined)
    assert (turn.question, turn.answer) == (EARNED_VALUE_Q, None)


# --- Running ------------------------------------------------------------------------


def test_each_case_is_rewritten_and_then_answered_by_the_real_assistant(cases, pipeline):
    client = FollowupModel()
    run = make_run(cases, pipeline, client)
    results = by_id(run)

    assert run["schema"] == "followup_run_v1" and run["questions"] == 4
    assert [results[case]["followup"]["retrieval_query"] for case in sorted(results)] == [
        PASSWORDS_Q, BOTH_Q, CHARTER_Q, EARNED_VALUE_Q,
    ]
    assert [results[case]["followup"]["changed"] for case in sorted(results)] == [True, True, False, True]
    assert [results[case]["behaviour"] for case in sorted(results)] == ["answered", "answered", "answered", "declined"]

    # One rewrite call and one answer call per case.
    assert len(client.rewrite_prompts) == len(client.answer_prompts) == 4
    for result in run["results"]:
        assert len(result["followup"]["rewrite_calls"]) == 1 and len(result["model_calls"]) == 1
        assert result["timings"]["total_seconds"] >= result["followup"]["rewrite_seconds"]

    # Scored under the case's ID, with the target's rubric.
    both = results["fu002"]
    assert both["source_question_id"] == "kq004" and set(both["required_points"]) == {"r1", "r2"}
    assert both["followup"] == {**both["followup"], "kind": "reference", "target": "ge004", "history": ["ge001"]}
    assert checks.evidence_sufficiency(both) == checks.FULL
    assert results["fu004"]["answerable"] is False


def test_retrieval_is_asked_the_rewritten_question_not_the_follow_up(cases, pipeline):
    results = by_id(make_run(cases, pipeline))

    for result in results.values():
        baseline = result["followup"]["baseline_chunk_ids"]
        # The scripted rewrite is the target's own question.
        assert result["retrieved_chunk_ids"] == baseline["target_question"]

    # A question that was already complete has one baseline, not two.
    unchanged = results["fu003"]["followup"]["baseline_chunk_ids"]
    assert unchanged["follow_up_as_typed"] == unchanged["target_question"]


def test_the_answering_call_is_never_shown_the_conversation(cases, pipeline, dataset):
    client = FollowupModel()
    make_run(cases, pipeline, client)
    earlier_answer = dataset.by_id()["ge001"].expected_answer

    assert any(earlier_answer in prompt for prompt in client.rewrite_prompts)
    for prompt in client.answer_prompts:
        assert earlier_answer not in prompt
        assert SIMPLER not in prompt and "<turn>" not in prompt


def test_a_rewrite_that_fails_is_a_result_and_the_run_goes_on(cases, pipeline):
    client = FollowupModel({**REWRITES, SIMPLER: "not json"})
    run = make_run(cases, pipeline, client)
    failed, *others = run["results"]

    assert failed["behaviour"] == "error" and failed["error_class"] == "InvalidGenerationOutputError"
    assert failed["followup"]["rewrite_status"] == "error"
    assert failed["followup"]["retrieval_query"] is None and failed["followup"]["changed"] is None
    assert len(failed["followup"]["rewrite_calls"]) == CONFIG.max_retries + 1
    # Nothing was guessed and nothing was answered.
    assert failed["answer"] is None and failed["retrieved_chunk_ids"] == []
    assert len(client.answer_prompts) == 3
    assert [result["behaviour"] for result in others] == ["answered", "answered", "declined"]

    report = followups.build_report(run, None, None)
    assert report["all"]["rewrite"]["failed"] == 1
    assert report["all"]["outcomes"]["system_error"] == 1
    assert [label["case"] for label in followups.rewrite_label_template(run)["labels"]] == ["fu002", "fu003", "fu004"]


def test_a_run_records_what_produced_it_including_both_prompts(cases, pipeline, dataset):
    run = make_run(cases, pipeline)

    assert run["rewrite"]["prompt_sha256"] == REWRITE_PROMPT_SHA256
    assert run["generation"]["system_prompt_sha256"] == runner.prompt_sha256()
    assert run["rewrite"]["prompt_sha256"] != run["generation"]["system_prompt_sha256"]
    assert run["datasets"]["followups"] == {"name": cases.name, "sha256": cases.sha256, "annotation_status": "draft"}
    assert run["datasets"]["generation"]["sha256"] == dataset.sha256
    assert run["condition"] == "followup_fixed_history"
    assert run["model"]["kind"] == "scripted"
    assert "host" not in run["generation"]["config"]


def test_a_run_writes_nothing_to_the_database(cases, pipeline, knowledge):
    before = table_checksums(knowledge)

    make_run(cases, pipeline)

    assert table_checksums(knowledge) == before


def test_a_pipeline_not_restricted_to_approved_documents_is_refused(cases, knowledge):
    unfiltered = build_retrieval_pipeline(
        knowledge, embedding_model=FakeEmbeddingModel(), cross_encoder=FakeCrossEncoder()
    )
    client = FollowupModel()

    with pytest.raises(runner.RunRefused, match="approved"):
        make_run(cases, unfiltered, client)

    assert client.rewrite_prompts == []


def test_run_files_are_never_overwritten_and_only_follow_up_runs_load(cases, pipeline, tmp_path):
    run = make_run(cases, pipeline)
    path = followups.write_run(run, tmp_path)

    assert followups.load_run(path)["run_id"] == run["run_id"]
    with pytest.raises(runner.RunRefused, match="not overwritten"):
        followups.write_run(run, tmp_path)

    other = tmp_path / "other.json"
    other.write_text(json.dumps({"schema": "generation_run_v1", "results": []}))
    with pytest.raises(runner.RunRefused, match="followup_run_v1"):
        followups.load_run(other)
    # And a follow-up run is not mistaken for a generation run.
    with pytest.raises(runner.RunRefused):
        runner.load_run(path)


def test_the_rehearsal_client_returns_a_follow_up_unchanged(cases, pipeline):
    client = followups.RehearsalClient()
    run = followups.execute_run(cases, pipeline, CONFIG, client, runner.describe_scripted_model(client))

    assert all(result["followup"]["changed"] is False for result in run["results"])
    assert all(result["answer"] == client.ANSWER for result in run["results"])
    assert "SCRIPTED CLIENT" in followups.render(followups.build_report(run, None, None))


# --- Rewrite labels -----------------------------------------------------------------


def rewrite_labels(run, reviewer="reviewer-a", **changes) -> dict:
    template = followups.rewrite_label_template(run)
    template["reviewer"] = reviewer

    for label in template["labels"]:
        label.update(rewrite="faithful", carried_from_answer=False)
        label.update(changes.get(label["case"], {}))

    return template


def answer_labels(run, reviewer="reviewer-a") -> dict:
    template = review.label_template([run])
    results = {result["review_key"]: result for result in run["results"]}
    template["reviewer"] = reviewer
    template["labels"] = [completed(label, results[label["review_key"]]) for label in template["labels"]]
    return template


def test_a_completed_rewrite_label_file_is_accepted(cases, pipeline):
    run = make_run(cases, pipeline)
    parsed = followups.parse_rewrite_labels(rewrite_labels(run), run)

    assert parsed["reviewer"] == "reviewer-a" and parsed["missing"] == []
    assert sorted(parsed["labels"]) == ["fu001", "fu002", "fu003", "fu004"]


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda raw: raw.update(reviewer=" "), "reviewer must be filled in"),
        (lambda raw: raw["labels"][0].update(rewrite="good"), "rewrite must be one of"),
        (lambda raw: raw["labels"][0].update(carried_from_answer="no"), "carried_from_answer must be true or false"),
        (lambda raw: raw["labels"][0].update(rewrite=None), "1 rewrite(s) are not labelled yet: fu001"),
        (lambda raw: raw["labels"].pop(), "1 rewrite(s) are not labelled yet: fu004"),
        (lambda raw: raw["labels"].append(copy.deepcopy(raw["labels"][0])), "labelled twice"),
        (lambda raw: raw["labels"][0].update(case="fu999"), "no rewritten question with this case ID"),
        (lambda raw: raw["labels"][0].update(query_sha256="0" * 64), "it may have changed"),
        (lambda raw: raw.update(schema="generation_review_v1"), "not a followup_rewrite_review_v1 file"),
    ],
)
def test_an_invalid_rewrite_label_file_is_refused(cases, pipeline, change, expected):
    run = make_run(cases, pipeline)
    raw = rewrite_labels(run)
    change(raw)

    with pytest.raises(review.ReviewError) as refused:
        followups.parse_rewrite_labels(raw, run)

    assert any(expected in problem for problem in refused.value.problems)


def test_a_label_does_not_carry_over_to_a_different_rewrite(cases, pipeline):
    labels = rewrite_labels(make_run(cases, pipeline))
    again = make_run(cases, pipeline, FollowupModel({**REWRITES, SIMPLER: BOTH_Q}))

    with pytest.raises(review.ReviewError, match="fu001: the rewritten question is not the one in the run"):
        followups.parse_rewrite_labels(labels, again)


def test_unfinished_labels_can_be_read_when_asked(cases, pipeline):
    run = make_run(cases, pipeline)
    raw = rewrite_labels(run)
    raw["labels"][1]["rewrite"] = None

    parsed = followups.parse_rewrite_labels(raw, run, allow_incomplete=True)

    assert parsed["missing"] == ["fu002"] and len(parsed["labels"]) == 3


# --- Report -------------------------------------------------------------------------


def test_the_report_keeps_automatic_figures_apart_from_labelled_ones(cases, pipeline):
    run = make_run(cases, pipeline)
    report = followups.build_report(run, None, None)
    everything = report["all"]

    # Without labels: what a text comparison and the evidence labels can say.
    assert everything["rewrite"]["changed_when_a_change_was_needed"] == {"count": 3, "of": 3, "rate": 1.0}
    assert everything["rewrite"]["unchanged_when_already_complete"] == {"count": 1, "of": 1, "rate": 1.0}
    assert everything["retrieval_found_all_labelled_evidence"]["with_the_rewrite"] == {"count": 3, "of": 3, "rate": 1.0}
    # The two baselines are reported beside it, over the same answerable targets.
    assert everything["retrieval_found_all_labelled_evidence"]["with_the_targets_own_question"]["of"] == 3
    assert everything["retrieval_found_all_labelled_evidence"]["with_the_follow_up_as_typed"]["of"] == 3
    # And nothing that needs a judgement is claimed.
    assert everything["rewrite"]["labelled"] == 0
    # (A declined answer that states a reason needs a reviewer too: the reason could leak an answer.)
    assert everything["outcomes"]["needs_review"] == 4 and everything["outcomes"]["successful_answer"] == 0
    assert everything["answerable_answered_correctly_and_supported"]["count"] == 0
    assert report["labels"]["answers"] == {"reviewer": None, "labelled": 0, "to_label": 4}
    assert report["labels"]["rewrites"] == {"reviewer": None, "labelled": 0, "to_label": 4}

    text = followups.render(report)
    assert "DRAFT CASES" in text and "(no label file given)" in text


def test_the_report_counts_labels_and_says_who_gave_them(cases, pipeline):
    run = make_run(cases, pipeline)
    rewrites = followups.parse_rewrite_labels(
        rewrite_labels(run, "claude-draft", fu002={"rewrite": "changed_meaning", "carried_from_answer": True}), run
    )
    answers = review.parse_labels(answer_labels(run, "claude-draft"), [run])
    report = followups.build_report(run, answers, rewrites)

    assert report["labels"]["rewrites"] == {"reviewer": "claude-draft", "labelled": 4, "to_label": 4}
    assert report["labels"]["answers"] == {"reviewer": "claude-draft", "labelled": 4, "to_label": 4}
    assert report["all"]["rewrite"]["labels"] == {
        "faithful": 3, "changed_meaning": 1, "not_self_contained": 0, "added_content": 0,
        "changed_language": 0,
    }
    assert report["all"]["rewrite"]["carried_from_answer"] == 1
    assert report["all"]["answerable_answered_correctly_and_supported"] == {"count": 3, "of": 3, "rate": 1.0}
    assert report["all"]["unanswerable_handled_appropriately"] == {"count": 1, "of": 1, "rate": 1.0}

    assert set(report["by_kind"]) == {"restyle", "reference", "new_subject"}
    assert report["by_kind"]["reference"]["cases"] == 2
    assert report["by_kind"]["reference"]["rewrite"]["labels"]["changed_meaning"] == 1
    assert sum(part["cases"] for part in report["by_language"].values()) == 4
    assert "by claude-draft" in followups.render(report)


def test_a_report_holds_no_question_answer_or_rewrite_text(cases, pipeline):
    run = make_run(cases, pipeline)
    text = json.dumps(followups.build_report(run, None, None))

    for words in (PASSWORDS_Q, SIMPLER, "Scripted answer", EARNED_VALUE_Q):
        assert words not in text


def test_the_review_packet_shows_the_conversation_the_rewrite_and_the_answers(cases, pipeline, dataset):
    run = make_run(cases, pipeline)
    packet = followups.review_packet(run, cases, {})

    assert packet.startswith("# Follow-up review packet")
    assert f"**Follow-up:** {SIMPLER}" in packet
    assert f"- Turn 1, answer: {dataset.by_id()['ge001'].expected_answer}" in packet
    assert "- Turn 1, answer: (the assistant declined)" in packet
    assert f"**The model's rewrite:** {PASSWORDS_Q}" in packet
    assert f"**The model's rewrite (unchanged):** {CHARTER_Q}" in packet
    assert "**Note:** Two chunks are needed." in packet
    # The answers, with the target's rubric and the question that was answered.
    assert "## Part 2: the answers" in packet and "**Required points:**" in packet
    assert f"**Question (en):** {BOTH_Q}" in packet


# --- Command line ---------------------------------------------------------------------


def test_the_command_validates_the_committed_cases_without_a_database(capsys):
    assert evaluate_followups.main(["validate"]) == 0

    output = capsys.readouterr().out
    assert "Cases: 25" in output and "generation_questions_v1 unchanged" in output


def test_the_command_refuses_to_run_a_model_on_draft_cases(capsys):
    assert json.loads(REAL_CASES.read_text())["annotation_status"] == "draft"

    assert evaluate_followups.main(["run"]) == 2
    assert "still a draft" in capsys.readouterr().err


def test_the_command_reports_and_checks_labels_from_files(cases, pipeline, tmp_path, capsys):
    run = make_run(cases, pipeline)
    path = followups.write_run(run, tmp_path)
    labels = tmp_path / "labels.json"
    rewrites = tmp_path / "rewrites.json"
    labels.write_text(json.dumps(answer_labels(run)))
    rewrites.write_text(json.dumps(rewrite_labels(run)))
    arguments = [str(path), "--labels", str(labels), "--rewrite-labels", str(rewrites)]

    assert evaluate_followups.main(["check-labels", *arguments]) == 0
    assert evaluate_followups.main(["report", *arguments, "--output", str(tmp_path / "report.json")]) == 0

    output = capsys.readouterr().out
    assert "Rewrites, reviewer reviewer-a: 4 labelled. Valid." in output
    assert "answerable, correct and supported: 3 of 3 (100%)" in output
    assert json.loads((tmp_path / "report.json").read_text())["schema"] == "followup_report_v1"

    # A report is never overwritten, and a bad label file is refused with its reason.
    assert evaluate_followups.main(["report", *arguments, "--output", str(tmp_path / "report.json")]) == 2
    rewrites.write_text(json.dumps({"schema": "x"}))
    assert evaluate_followups.main(["check-labels", *arguments]) == 2
    assert "followup_rewrite_review_v1" in capsys.readouterr().err


def test_runs_and_packets_go_to_a_folder_git_ignores():
    ignored = (Path(__file__).resolve().parents[1] / ".gitignore").read_text().splitlines()

    assert evaluate_followups.DEFAULT_RUNS.name == "followup_runs"
    assert "data/evaluation/followup_runs/" in ignored
    assert "generation_runs" not in str(evaluate_followups.DEFAULT_RUNS)
