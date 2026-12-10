"""How large the prompt is, and what a provider's token limit would allow.

    python -m scripts.prompt_size
    python -m scripts.prompt_size --tokens-per-minute 30000

For each of the evaluation questions and each `k`, this runs the real
retrieval and builds the real prompt, exactly as an answer would, and
measures it. No model is called and nothing is written. The questions and
the passages are not printed: only sizes.

Tokens are estimated the way the assistant itself budgets them (characters
divided by `chars_per_token`, 3.5 by default, which is cautious). A
provider's own count will differ somewhat; treat the figures as upper
estimates, not as a bill.

Why it exists: a hosted provider's free tier is usually limited in tokens
per minute. Offering fewer passages (`k`) makes each question cheaper, but
it also gives the model less evidence, so a lower `k` must be checked with
the generation evaluation before it is used. This script only says how
much there is to gain. See docs/prompt-size.md.
"""

import argparse
import json
import math
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

from aipm_generation import GenerationConfig

EVALUATION = Path(__file__).resolve().parents[1] / "data" / "evaluation"
DEFAULT_DATASET = EVALUATION / "generation_questions_v1.json"
DEFAULT_SOURCE = EVALUATION / "knowledge_questions_v1.json"
DEFAULT_KS = (1, 2, 3, 4, 5)

EXIT_OK = 0
EXIT_CONFIGURATION = 5


class Recorder:
    """Stands in for the model: keeps the size of what it was sent and
    declines, so that nothing is generated."""

    def __init__(self):
        self.sent: list[tuple[int, int]] = []       # (characters, passages)

    def complete_json(self, messages, schema, config):
        text = "".join(message["content"] for message in messages)
        self.sent.append((len(text), messages[-1]["content"].count("<chunk id=")))

        return json.dumps(
            {"evidence_level": "none", "answer": "", "citations": [], "abstention_reason": "measuring only"}
        )


@dataclass(frozen=True)
class Size:
    """The prompts of every question at one `k`."""

    k: int
    questions: int
    passages_median: float
    prompt_tokens_median: int
    prompt_tokens_p95: int
    prompt_tokens_max: int
    reply_tokens_max: int

    @property
    def worst_case_tokens(self) -> int:
        """One call at its largest: the biggest prompt and a full reply."""

        return self.prompt_tokens_max + self.reply_tokens_max

    def questions_per_minute(self, tokens_per_minute: int) -> tuple[float, float]:
        """(typical, worst case) first-attempt answers a token limit allows."""

        typical = self.prompt_tokens_median + self.reply_tokens_max

        return tokens_per_minute / typical, tokens_per_minute / self.worst_case_tokens


def measure(questions: list[str], pipeline, ks=DEFAULT_KS, config: GenerationConfig | None = None) -> list[Size]:
    """The size of the first prompt of each question, for each k."""

    from aipm_rag.assistant import answer

    config = config or GenerationConfig()
    sizes = []

    for k in ks:
        tokens, passages = [], []

        for question in questions:
            recorder = Recorder()
            answer(question, pipeline, k, config=config, client=recorder)
            characters, offered = recorder.sent[0]
            tokens.append(math.ceil(characters / config.chars_per_token) + config.prompt_overhead_tokens)
            passages.append(offered)

        ordered = sorted(tokens)
        sizes.append(
            Size(
                k=k,
                questions=len(questions),
                passages_median=statistics.median(passages),
                prompt_tokens_median=round(statistics.median(ordered)),
                prompt_tokens_p95=ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)],
                prompt_tokens_max=ordered[-1],
                reply_tokens_max=config.max_output_tokens,
            )
        )

    return sizes


def report(sizes: list[Size], tokens_per_minute: int | None = None) -> str:
    lines = [
        f"{sizes[0].questions} questions. Estimated tokens per model call "
        f"(reply of up to {sizes[0].reply_tokens_max} tokens not included in the prompt columns).",
        "",
        "  k  passages  prompt median  prompt p95  prompt max" + ("  answers/min typical  worst" if tokens_per_minute else ""),
    ]

    for size in sizes:
        line = (
            f"{size.k:>3}  {size.passages_median:>8g}  {size.prompt_tokens_median:>13}  "
            f"{size.prompt_tokens_p95:>10}  {size.prompt_tokens_max:>10}"
        )

        if tokens_per_minute:
            typical, worst = size.questions_per_minute(tokens_per_minute)
            line += f"  {typical:>19.1f}  {worst:>5.1f}"

        lines.append(line)

    lines += [
        "",
        "An answer is one call, plus one per retry (up to 2), plus one for a follow-up's rewrite.",
        "A lower k must be checked with the generation evaluation before it is used.",
    ]

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the prompt at each k, without calling a model.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--ks", default=",".join(map(str, DEFAULT_KS)), help="comma-separated values of k")
    parser.add_argument("--tokens-per-minute", type=int, help="a provider's limit, to turn sizes into answers per minute")
    arguments = parser.parse_args(argv)

    try:
        ks = tuple(int(value) for value in arguments.ks.split(","))
    except ValueError:
        parser.error("--ks must be whole numbers separated by commas")

    if not ks or min(ks) < 1 or (arguments.tokens_per_minute is not None and arguments.tokens_per_minute < 1):
        parser.error("--ks and --tokens-per-minute must be at least 1")

    from aipm_rag.assistant import AssistantConfigurationError, AssistantError, build_pm_assistant
    from aipm_rag.generation_evaluation.dataset import DatasetError, load_generation_dataset
    from aipm_rag.serving import ServingConfigurationError

    try:
        dataset = load_generation_dataset(arguments.dataset, arguments.source)
        config = GenerationConfig.from_env()
        sizes = measure([item.question for item in dataset.questions], build_pm_assistant(), ks, config)
    except (DatasetError, ServingConfigurationError, AssistantConfigurationError, TypeError, ValueError) as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return EXIT_CONFIGURATION
    except AssistantError as error:
        # The type only: a database error can name the host and the user.
        print(f"Could not measure ({type(error).__name__}).", file=sys.stderr)
        return 1

    print(report(sizes, arguments.tokens_per_minute))

    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
