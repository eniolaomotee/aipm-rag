"""Evaluate follow-up questions: runs, review, report.

    python -m scripts.evaluate_followups validate
    python -m scripts.evaluate_followups run --allow-draft
    python -m scripts.evaluate_followups export-review RUN.json
    python -m scripts.evaluate_followups check-labels RUN.json --labels A.json --rewrite-labels R.json
    python -m scripts.evaluate_followups report RUN.json --labels A.json --rewrite-labels R.json

Each case is an earlier conversation and a follow-up, built from
generation_questions_v1 by ID; that dataset is read, never changed. A case is
run as the API runs it: the follow-up is rewritten into a self-contained
question, which the unchanged assistant then answers.

`run` needs a model served by Ollama, already running with the model
installed. `run --rehearsal` uses a scripted stand-in: its figures say
nothing about a model.

The corpus is read through the serving layer: read-only, approved documents
only. Nothing is written to any database.

Run files and review packets contain answers and corpus text. They are
written under data/evaluation/followup_runs/, which git ignores.
See docs/followup-evaluation.md.

Exit status: 0 on success, 2 if the command was refused.
"""

import argparse
import json
import sys
from pathlib import Path

from aipm_generation import GenerationConfig
from aipm_generation.clients import default_client
from aipm_rag.model_provider import (
    ModelProviderConfigurationError,
    ProviderSettings,
    client_from_settings,
    describe_hosted_model,
    named_for,
)
from aipm_rag.assistant import AssistantConfigurationError, build_pm_assistant
from aipm_rag.generation_evaluation import followups
from aipm_rag.generation_evaluation.dataset import load_generation_dataset
from aipm_rag.generation_evaluation.review import ReviewError, label_template, load_labels
from aipm_rag.generation_evaluation.runner import (
    RunRefused,
    describe_ollama_model,
    describe_scripted_model,
)
from aipm_rag.knowledge_evaluation import DatasetError
from aipm_rag.serving import ServingConfigurationError
from scripts.evaluate_generation import (
    DEFAULT_DATASET,
    DEFAULT_SOURCE,
    EVALUATION,
    EXIT_OK,
    EXIT_REFUSED,
    REPOSITORY,
    _chunk_text,
)

DEFAULT_CASES = EVALUATION / "generation_followups_v1.json"
DEFAULT_RUNS = EVALUATION / "followup_runs"


def load_dataset(arguments) -> followups.FollowupDataset:
    source = load_generation_dataset(arguments.generation, arguments.source)
    return followups.load_followup_dataset(arguments.cases, source)


def validate(arguments) -> int:
    dataset = load_dataset(arguments)
    kinds = {}
    for case in dataset.cases:
        kinds[case.kind] = kinds.get(case.kind, 0) + 1

    unanswerable = sum(1 for case in dataset.cases if not dataset.target(case).answerable)
    print(f"Dataset: {dataset.name} ({dataset.annotation_status} annotations)")
    print(f"Cases: {len(dataset.cases)} ({', '.join(f'{kind} {count}' for kind, count in sorted(kinds.items()))})")
    print(f"Targets: {len(dataset.cases) - unanswerable} answerable, {unanswerable} unanswerable")
    print(f"{dataset.source.name} unchanged: sha256 {dataset.source.sha256}")
    print("Valid. No retrieval or generation was run.")
    return EXIT_OK


def run(arguments) -> int:
    dataset = load_dataset(arguments)
    overrides = {} if arguments.seed is None else {"seed": arguments.seed}

    try:
        config = GenerationConfig.from_env(**overrides)
    except (TypeError, ValueError) as error:
        raise RunRefused(f"A generation setting in the environment is invalid ({error}).") from error

    if arguments.rehearsal:
        client = followups.RehearsalClient()
        model = describe_scripted_model(client)
    else:
        if dataset.annotation_status != "approved" and not arguments.allow_draft:
            raise RunRefused(
                "The follow-up cases are still a draft. Have them reviewed and set "
                "annotation_status to 'approved', or pass --allow-draft."
            )
        try:
            provider = ProviderSettings.from_env()
        except ModelProviderConfigurationError as error:
            raise RunRefused(str(error)) from error

        if provider.hosted:
            # The same setting the API reads: the evaluation is run against
            # the model that would answer students.
            config = named_for(provider, config)
            model = describe_hosted_model(provider)
            client = client_from_settings(provider, config)
        else:
            model = describe_ollama_model(config)
            client = default_client(config)

    pipeline = build_pm_assistant()

    def progress(done: int, total: int, result: dict) -> None:
        changed = {True: "rewritten", False: "unchanged", None: "rewrite failed"}[result["followup"]["changed"]]
        print(f"  {done}/{total} {result['eval_id']}: {changed}, {result['behaviour']}", file=sys.stderr)

    results = followups.execute_run(dataset, pipeline, config, client, model, progress=progress)
    path = followups.write_run(results, arguments.output_dir)

    print(f"Run {results['run_id']}: {results['questions']} case(s)")
    if arguments.rehearsal:
        print("Rehearsal with a scripted client: not a model result.")
    print(f"Written to {path.relative_to(REPOSITORY) if path.is_relative_to(REPOSITORY) else path.name}")
    print("This file contains answers that quote the corpus. Keep it local.")
    return EXIT_OK


def export_review(arguments) -> int:
    dataset = load_dataset(arguments)
    results = followups.load_run(arguments.run)
    stem = arguments.name or results["run_id"]
    files = {
        arguments.output_dir / f"{stem}.review-packet.md": None,
        arguments.output_dir / f"{stem}.labels.json": label_template([results], arguments.shuffle_seed),
        arguments.output_dir / f"{stem}.rewrite-labels.json": followups.rewrite_label_template(results),
    }

    for path in files:
        if path.exists():
            raise RunRefused(f"{path.name} already exists; it was not overwritten.")

    arguments.output_dir.mkdir(parents=True, exist_ok=True)

    for path, template in files.items():
        if template is None:
            packet = followups.review_packet(results, dataset, _chunk_text([results]), arguments.shuffle_seed)
            path.write_text(packet, encoding="utf-8")
        else:
            path.write_text(json.dumps(template, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    names = [path.name for path in files]
    print(f"Read:    {names[0]}  (contains corpus text; keep it local)")
    print(f"Fill in: {names[2]} ({len(files[arguments.output_dir / names[2]]['labels'])} rewrite(s))")
    print(f"Fill in: {names[1]} ({len(files[arguments.output_dir / names[1]]['labels'])} answer(s))")
    return EXIT_OK


def _labels(arguments, results):
    answers = (
        load_labels(arguments.labels, [results], allow_incomplete=arguments.allow_incomplete)
        if arguments.labels
        else None
    )
    rewrites = (
        followups.load_rewrite_labels(
            arguments.rewrite_labels, results, allow_incomplete=arguments.allow_incomplete
        )
        if arguments.rewrite_labels
        else None
    )
    return answers, rewrites


def check_labels(arguments) -> int:
    results = followups.load_run(arguments.run)
    answers, rewrites = _labels(arguments, results)

    if answers is not None:
        print(f"Answers, reviewer {answers['reviewer']}: {len(answers['labels'])} labelled. Valid.")
    if rewrites is not None:
        print(f"Rewrites, reviewer {rewrites['reviewer']}: {len(rewrites['labels'])} labelled. Valid.")
    return EXIT_OK


def report(arguments) -> int:
    results = followups.load_run(arguments.run)
    answers, rewrites = _labels(arguments, results)
    result = followups.build_report(results, answers, rewrites)

    print(followups.render(result))

    if arguments.output:
        if arguments.output.exists():
            raise RunRefused(f"{arguments.output.name} already exists; it was not overwritten.")
        arguments.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Report written to {arguments.output.name}. It holds no question, answer or corpus text.")

    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--generation", type=Path, default=DEFAULT_DATASET, help="generation_questions_v1")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="the frozen retrieval dataset")
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("validate", help="check the cases against generation_questions_v1")
    command.set_defaults(handler=validate)

    command = commands.add_parser("run", help="run every case and write a run file")
    command.add_argument("--seed", type=int, help="override the generation seed for this run")
    command.add_argument("--rehearsal", action="store_true", help="use a scripted stand-in, not a model")
    command.add_argument("--allow-draft", action="store_true", help="run a model on unapproved cases")
    command.add_argument("--output-dir", type=Path, default=DEFAULT_RUNS)
    command.set_defaults(handler=run)

    command = commands.add_parser("export-review", help="write a review packet and two label templates")
    command.add_argument("run", type=Path)
    command.add_argument("--name", help="file name stem; by default the run's ID")
    command.add_argument("--shuffle-seed", type=int, default=0)
    command.add_argument("--output-dir", type=Path, default=DEFAULT_RUNS)
    command.set_defaults(handler=export_review)

    for name, handler, text in (
        ("check-labels", check_labels, "validate label files against their run"),
        ("report", report, "combine a run, its checks and its labels"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("run", type=Path)
        command.add_argument("--labels", type=Path, help="labels on the answers")
        command.add_argument("--rewrite-labels", type=Path, help="labels on the rewrites")
        command.add_argument("--allow-incomplete", action="store_true")
        command.set_defaults(handler=handler)

    command.add_argument("--output", type=Path, help="also write the report as JSON")

    arguments = parser.parse_args(argv)

    try:
        return arguments.handler(arguments)
    except (DatasetError, ReviewError) as error:
        print(f"{error.heading}:", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {problem}", file=sys.stderr)
    except (RunRefused, ServingConfigurationError, AssistantConfigurationError) as error:
        print(f"Refused: {error}", file=sys.stderr)

    return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
