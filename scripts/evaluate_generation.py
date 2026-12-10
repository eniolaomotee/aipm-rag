"""Evaluate what the PM Assistant writes: runs, human review, report.

    python -m scripts.evaluate_generation validate
    python -m scripts.evaluate_generation export-annotation-review
    python -m scripts.evaluate_generation check-annotation-review DECISIONS.json
    python -m scripts.evaluate_generation approve-annotations DECISIONS.json
    python -m scripts.evaluate_generation run --condition end_to_end
    python -m scripts.evaluate_generation run --condition fixed_evidence --seed 11
    python -m scripts.evaluate_generation export-review RUN.json [RUN.json ...]
    python -m scripts.evaluate_generation check-labels LABELS.json RUN.json [...]
    python -m scripts.evaluate_generation report RUN.json [...] --labels LABELS.json

`run` needs a model served by Ollama, already running with the model
installed; nothing is downloaded or started. `run --rehearsal` uses a
scripted stand-in instead of a model, to rehearse every step on the real
corpus: its figures say nothing about answer quality.

The corpus is read through the serving layer: `aipm_rag_knowledge`,
read-only, approved documents only. Nothing is written to any database.

Run files and review packets contain answers and corpus text. They are
written under data/evaluation/generation_runs/, which git ignores.
See docs/generation-evaluation.md.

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
from aipm_rag.database import create_session_factory
from aipm_rag.generation_evaluation import annotation_review, checks
from aipm_rag.generation_evaluation.dataset import (
    GenerationDataset,
    load_generation_dataset,
    resolve_evidence,
)
from aipm_rag.generation_evaluation.report import NotComparable, build_report, render
from aipm_rag.generation_evaluation.review import (
    ReviewError,
    label_template,
    load_labels,
    review_packet,
)
from aipm_rag.generation_evaluation.runner import (
    CONDITIONS,
    RehearsalClient,
    RunRefused,
    describe_ollama_model,
    describe_scripted_model,
    execute_run,
    load_run,
    write_run,
)
from aipm_rag.knowledge_evaluation import DatasetError, load_corpus_snapshot
from aipm_rag.retrieval.chunks import fetch_chunks
from aipm_rag.serving import ServingConfigurationError, open_read_only_engine

REPOSITORY = Path(__file__).resolve().parents[1]
EVALUATION = REPOSITORY / "data" / "evaluation"
DEFAULT_DATASET = EVALUATION / "generation_questions_v1.json"
DEFAULT_SOURCE = EVALUATION / "knowledge_questions_v1.json"
DEFAULT_RUNS = EVALUATION / "generation_runs"

EXIT_OK = 0
EXIT_REFUSED = 2


def load_dataset(arguments) -> GenerationDataset:
    return load_generation_dataset(arguments.dataset, arguments.source)


def validate(arguments) -> int:
    dataset = load_dataset(arguments)
    print(f"Dataset: {dataset.name} ({dataset.annotation_status} annotations)")
    print(f"Questions: {len(dataset.answerable)} answerable, {len(dataset.unanswerable)} unanswerable")
    print(f"Retrieval dataset unchanged: sha256 {dataset.source_sha256}")

    groups = {}
    for question in dataset.questions:
        groups[question.language_group] = groups.get(question.language_group, 0) + 1
    print("By language (question/evidence): " + ", ".join(f"{k} {v}" for k, v in sorted(groups.items())))

    if arguments.offline:
        print("Valid. The corpus was not checked (--offline).")
        return EXIT_OK

    engine = open_read_only_engine()
    try:
        resolved = resolve_evidence(dataset, load_corpus_snapshot(create_session_factory(engine)))
    finally:
        engine.dispose()

    print(f"Corpus fingerprint matches: {dataset.source.corpus.fingerprint_sha256}")
    print(f"Evidence positions resolved: {sum(len(keys) for keys in resolved.values())}")
    print("Valid. No retrieval or generation was run.")
    return EXIT_OK


def _evidence_chunks(dataset: GenerationDataset) -> dict[str, dict[str, dict]]:
    """Question ID -> evidence key -> the chunk's ID, text and document title."""

    engine = open_read_only_engine()

    try:
        SessionLocal = create_session_factory(engine)
        resolved = resolve_evidence(dataset, load_corpus_snapshot(SessionLocal))
        chunk_ids = sorted({chunk_id for keys in resolved.values() for chunk_id in keys.values()})
        chunks = {chunk.chunk_id: chunk for chunk in fetch_chunks(SessionLocal, chunk_ids)}
    finally:
        engine.dispose()

    return {
        eval_id: {
            key: {"chunk_id": chunk_id, "text": chunks[chunk_id].text, "title": chunks[chunk_id].title}
            for key, chunk_id in keys.items()
        }
        for eval_id, keys in resolved.items()
    }


def export_annotation_review(arguments) -> int:
    dataset = load_dataset(arguments)
    directory = arguments.output_dir

    if directory.exists() and any(directory.iterdir()):
        raise RunRefused(f"{directory.name} already holds files; nothing was overwritten. Choose another --output-dir.")

    previous = None
    if arguments.carry_over:
        try:
            previous = json.loads(arguments.carry_over.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RunRefused(f"{arguments.carry_over.name} cannot be read ({type(error).__name__}).") from error
        annotation_review.check_decisions(previous, dataset)

    files = annotation_review.packet(dataset, _evidence_chunks(dataset))
    template = annotation_review.decisions_template(dataset, previous)

    directory.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    (directory / "annotation-decisions.json").write_text(
        json.dumps(template, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    carried = sum(1 for record in template["decisions"] if record["decision"] is not None)
    print(f"{len(dataset.questions)} question(s) in {len(files) - 1} batch(es), written to {directory.name}/")
    for name in sorted(files):
        print(f"  {name}")
    print("  annotation-decisions.json" + (f"  ({carried} decision(s) carried over)" if previous else ""))
    print("The batch files contain corpus text; keep them local. Start with 00-index.md.")
    return EXIT_OK


def _print_review_summary(summary: dict, total: int) -> None:
    print(f"Reviewer {summary['reviewer']}: {len(summary['approved'])} of {total} approved.")
    for name, text in (
        ("changes_requested", "Changes requested"),
        ("undecided", "Not decided"),
        ("stale", "Annotation changed since the decision"),
    ):
        if summary[name]:
            print(f"{text} ({len(summary[name])}): {', '.join(summary[name])}")
    for eval_id in summary["changes_requested"]:
        print(f"  {eval_id}: {summary['notes'].get(eval_id, '')}")


def check_annotation_review(arguments) -> int:
    dataset = load_dataset(arguments)
    summary = annotation_review.load_decisions(arguments.decisions, dataset)
    _print_review_summary(summary, len(dataset.questions))

    if arguments.require_complete:
        annotation_review.require_complete(summary)
        print("Every question is approved as it stands. The dataset can be approved.")
    else:
        print("The decisions file is valid." + ("" if summary["complete"] else " The review is not complete."))

    return EXIT_OK


def approve_annotations(arguments) -> int:
    sha256 = annotation_review.approve(arguments.dataset, arguments.source, arguments.decisions)
    print("annotation_status is now 'approved'. Nothing else in the dataset changed.")
    print(f"Dataset sha256: {sha256}")
    return EXIT_OK


def run(arguments) -> int:
    dataset = load_dataset(arguments)
    overrides = {} if arguments.seed is None else {"seed": arguments.seed}

    try:
        config = GenerationConfig.from_env(**overrides)
    except (TypeError, ValueError) as error:
        raise RunRefused(f"A generation setting in the environment is invalid ({error}).") from error

    if arguments.rehearsal:
        client = RehearsalClient()
        model = describe_scripted_model(client)
    else:
        if dataset.annotation_status != "approved" and not arguments.allow_draft:
            raise RunRefused(
                "The dataset's annotations are still a draft. Have them reviewed and set "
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
        print(f"  {done}/{total} {result['eval_id']}: {result['behaviour']}", file=sys.stderr)

    results = execute_run(dataset, pipeline, arguments.condition, config, client, model, progress=progress)
    path = write_run(results, arguments.output_dir)

    behaviours = {}
    for result in results["results"]:
        behaviours[result["behaviour"]] = behaviours.get(result["behaviour"], 0) + 1

    print(f"Run {results['run_id']}: {results['questions']} question(s), {behaviours}")
    if arguments.rehearsal:
        print("Rehearsal with a scripted client: not a model result.")
    print(f"Written to {path.relative_to(REPOSITORY) if path.is_relative_to(REPOSITORY) else path.name}")
    print("This file contains answers that quote the corpus. Keep it local.")
    return EXIT_OK


def _chunk_text(runs: list[dict]) -> dict[int, dict]:
    chunk_ids = sorted({chunk_id for r in runs for result in r["results"] for chunk_id in checks.shown_chunk_ids(result)})
    engine = open_read_only_engine()

    try:
        chunks = fetch_chunks(create_session_factory(engine), chunk_ids)
    finally:
        engine.dispose()

    return {
        chunk.chunk_id: {
            "text": chunk.text,
            "document_title": chunk.title,
            "page": chunk.page,
            "chunk_index": chunk.chunk_index,
        }
        for chunk in chunks
    }


def export_review(arguments) -> int:
    dataset = load_dataset(arguments)
    runs = [load_run(path) for path in arguments.runs]
    template = label_template(runs, arguments.shuffle_seed)

    stem = arguments.name or runs[0]["run_id"]
    packet_path = arguments.output_dir / f"{stem}.review-packet.md"
    labels_path = arguments.output_dir / f"{stem}.labels.json"

    for path in (packet_path, labels_path):
        if path.exists():
            raise RunRefused(f"{path.name} already exists; it was not overwritten.")

    arguments.output_dir.mkdir(parents=True, exist_ok=True)
    packet_path.write_text(
        review_packet(runs, dataset, _chunk_text(runs), arguments.shuffle_seed), encoding="utf-8"
    )
    labels_path.write_text(json.dumps(template, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"{len(template['labels'])} answer(s) to review.")
    print(f"Read:    {packet_path.name}  (contains corpus text; keep it local)")
    print(f"Fill in: {labels_path.name}")
    return EXIT_OK


def check_labels(arguments) -> int:
    runs = [load_run(path) for path in arguments.runs]
    labels = load_labels(arguments.labels, runs, allow_incomplete=arguments.allow_incomplete)
    print(f"Reviewer {labels['reviewer']}: {len(labels['labels'])} answer(s) labelled, "
          f"{len(labels['missing']) + labels['unlisted']} not yet labelled. Valid.")
    return EXIT_OK


def report(arguments) -> int:
    dataset = load_dataset(arguments)
    runs = [load_run(path) for path in arguments.runs]
    label_sets = [
        load_labels(path, runs, allow_incomplete=arguments.allow_incomplete) for path in arguments.labels
    ]
    expected = {question.id: question.expected_answer_language for question in dataset.questions}
    result = build_report(runs, label_sets, expected)

    print(render(result))

    if arguments.output:
        if arguments.output.exists():
            raise RunRefused(f"{arguments.output.name} already exists; it was not overwritten.")
        arguments.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Report written to {arguments.output.name}. It holds no answer or corpus text.")

    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="the frozen retrieval dataset")
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("validate", help="check the dataset and, unless --offline, the corpus")
    command.add_argument("--offline", action="store_true", help="do not connect to the database")
    command.set_defaults(handler=validate)

    command = commands.add_parser("export-annotation-review", help="write the annotations for a person to review")
    command.add_argument("--output-dir", type=Path, default=DEFAULT_RUNS / "annotation-review")
    command.add_argument("--carry-over", type=Path, help="an earlier decisions file whose decisions still apply")
    command.set_defaults(handler=export_annotation_review)

    command = commands.add_parser("check-annotation-review", help="validate a decisions file")
    command.add_argument("decisions", type=Path)
    command.add_argument("--require-complete", action="store_true", help="fail unless every question is approved")
    command.set_defaults(handler=check_annotation_review)

    command = commands.add_parser("approve-annotations", help="mark the annotations approved, if all are")
    command.add_argument("decisions", type=Path)
    command.set_defaults(handler=approve_annotations)

    command = commands.add_parser("run", help="ask every question and write a run file")
    command.add_argument("--condition", choices=CONDITIONS, required=True)
    command.add_argument("--seed", type=int, help="override the generation seed for this run")
    command.add_argument("--rehearsal", action="store_true", help="use a scripted stand-in, not a model")
    command.add_argument("--allow-draft", action="store_true", help="run a model on unapproved annotations")
    command.add_argument("--output-dir", type=Path, default=DEFAULT_RUNS)
    command.set_defaults(handler=run)

    command = commands.add_parser("export-review", help="write a review packet and a label template")
    command.add_argument("runs", type=Path, nargs="+")
    command.add_argument("--name", help="file name stem; by default the first run's ID")
    command.add_argument("--shuffle-seed", type=int, default=0)
    command.add_argument("--output-dir", type=Path, default=DEFAULT_RUNS)
    command.set_defaults(handler=export_review)

    command = commands.add_parser("check-labels", help="validate a label file against its runs")
    command.add_argument("labels", type=Path)
    command.add_argument("runs", type=Path, nargs="+")
    command.add_argument("--allow-incomplete", action="store_true")
    command.set_defaults(handler=check_labels)

    command = commands.add_parser("report", help="combine runs, checks and labels")
    command.add_argument("runs", type=Path, nargs="+")
    command.add_argument("--labels", type=Path, action="append", default=[], help="repeat for a second reviewer")
    command.add_argument("--allow-incomplete", action="store_true")
    command.add_argument("--output", type=Path, help="also write the report as JSON")
    command.set_defaults(handler=report)

    arguments = parser.parse_args(argv)

    try:
        return arguments.handler(arguments)
    except DatasetError as error:
        print(f"{error.heading}:", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {problem}", file=sys.stderr)
    except (ReviewError, annotation_review.AnnotationReviewError) as error:
        print(f"{error.heading}:", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {problem}", file=sys.stderr)
    except (RunRefused, NotComparable, ServingConfigurationError, AssistantConfigurationError) as error:
        print(f"Refused: {error}", file=sys.stderr)

    return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
