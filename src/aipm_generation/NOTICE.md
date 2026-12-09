# Notice

## Origin

This package is the generation component of the PM Assistant. It was written by Nicolas, a member of the project team, and supplied to the team as `aipm-generation` version 0.1.0 for use with the retrieval backend in this repository.

It was supplied without a licence file, a licence declaration or a copyright notice. It is included here with the team's permission, for this project. That permission does not extend to reuse outside the project; anyone wishing to reuse this package elsewhere should ask its author.

The rest of this repository is separate work. Nothing in this notice applies to it.

## What was copied

Copied without modification from the supplied package:

- `generator.py`
- `parsing.py`
- `prompt.py`
- `schema.py`
- `service.py`

Copied with changes:

- `__init__.py`: the import and export of `MockRetriever` were removed, because `mock_retrieval.py` was not copied. A sentence pointing to this notice was added to the docstring.
- `config.py`: the default model was changed from `gemma4:e4b` to `gemma4:e2b-it-qat`, the model the project's machines can load. `AIPM_GEN_MODEL` still selects any other.
- `clients.py`: the default model named in the `OllamaClient` docstring was changed to match. No code was changed.

Tests, in `tests/` of this repository:

- `test_generation_generator.py`, from `tests/test_generator.py`: the import of the test helpers was changed from `conftest` to `generation_fakes`, and the model named in one test was changed to the new default.
- `test_generation_ollama_client.py`, from `tests/test_ollama_client.py`: the model named in one test was changed to the new default.
- `test_generation_service.py`, from `tests/test_service.py`: the helper import was changed as above; the two tests of `MockRetriever` were removed; the test of `answer_with_retriever` uses a small retriever defined in the test instead of `MockRetriever`; two configuration tests from `tests/test_evaluation.py` were added.
- `generation_fakes.py`, from `tests/conftest.py`: unchanged apart from the file name.

## What was not copied

- `mock_retrieval.py` and `__main__.py`: this repository has its own retrieval and its own command line.
- `evaluation.py`, `scripts/`, `examples/` and `tests/data/`: the generation evaluation harness, benchmark scripts and example. They are not needed to run the assistant.
- `README.md`: its content on the contract and behaviour is summarised in `docs/assistant.md`.

## Dependencies

The package needs the `ollama` Python package (`ollama>=0.5`, as its own `pyproject.toml` declared) to reach a model. It is an optional dependency of this repository: `uv sync --extra llm`.

The default model, Gemma 4 served by Ollama, is not part of this repository and is not downloaded by it. It has its own licence terms.
