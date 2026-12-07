"""Ask the PM Assistant one question.

    python -m scripts.ask "What are the stages of managing a meeting?"
    python -m scripts.ask --k 5 --json "..."

Retrieval reads `aipm_rag_knowledge` read-only and searches approved documents
only. The answer comes from a model served by Ollama, which must already be
running with the model installed; nothing is downloaded or started here.
Needs the optional dependency: uv sync --extra llm

Exit status: 0 answered or declined, 2 invalid question or option,
3 retrieval failed, 4 generation failed, 5 configuration error.
"""

import argparse
import json
import sys

from aipm_rag.assistant import (
    DEFAULT_K,
    AssistantAnswer,
    AssistantConfigurationError,
    GenerationError,
    RetrievalError,
    answer,
    build_pm_assistant,
)
from aipm_rag.serving import ServingConfigurationError

EXIT_OK = 0
# 2 is also what argparse uses for an unusable command line.
EXIT_INVALID_INPUT = 2
EXIT_RETRIEVAL_FAILED = 3
EXIT_GENERATION_FAILED = 4
EXIT_CONFIGURATION = 5


def format_location(page: int | None, chunk_index: int) -> str:
    # `page` is a page number for a PDF and a sheet position for a workbook.
    where = "no page" if page is None else f"page/sheet {page}"
    return f"{where}, chunk {chunk_index}"


def print_answer(result: AssistantAnswer) -> None:
    print(result.answer)

    if result.limitation:
        label = "Why there is no answer" if result.insufficient_context else "Not covered"
        print(f"\n{label}: {result.limitation}")

    if result.sources:
        print("\nSources:")

    for number, source in enumerate(result.sources, start=1):
        print(
            f"  {number}. {source.document_title} "
            f"({format_location(source.page, source.chunk_index)})"
        )
        if source.attribution:
            print(f"     {source.attribution}")
        if source.usage_conditions:
            print(f"     Terms: {source.usage_conditions}")


def main(argv: list[str] | None = None, *, pipeline=None, client=None) -> int:
    """`pipeline` and `client` exist so tests can supply their own."""

    parser = argparse.ArgumentParser(description="Ask the PM Assistant one question.")
    parser.add_argument("question")
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="chunks to retrieve")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    arguments = parser.parse_args(argv)

    try:
        if pipeline is None:
            pipeline = build_pm_assistant()

        result = answer(arguments.question, pipeline, arguments.k, client=client)
    except (ServingConfigurationError, AssistantConfigurationError) as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return EXIT_CONFIGURATION
    except ValueError as error:
        print(f"Invalid input: {error}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    except RetrievalError as error:
        print(f"Retrieval failed. {error}", file=sys.stderr)
        return EXIT_RETRIEVAL_FAILED
    except GenerationError as error:
        print(f"Generation failed. {error}", file=sys.stderr)
        return EXIT_GENERATION_FAILED

    if arguments.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print_answer(result)

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
