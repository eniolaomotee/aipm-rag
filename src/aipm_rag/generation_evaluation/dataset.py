"""The generation evaluation dataset and its validation.

The dataset does not copy the frozen retrieval dataset. Each of its first
records names a retrieval question by ID and adds what scoring an answer
needs: the points a correct answer must make, which evidence supports each
point, and the mistakes to watch for. The retrieval dataset's file hash is
recorded, so a change to either file is noticed.

A question's labelled chunks each get a role:

- `minimum`:     supplied in the fixed-evidence condition; enough, together,
                 for every required point.
- `alternative`: could stand in for a minimum chunk.
- `optional`:    supports an optional point only.

No labelled chunk is mandatory merely because retrieval labelled it.

Where an evidence entry comes from is its `origin`:

- `retrieval_label` (the default when the field is absent): a chunk the
  frozen retrieval dataset labels for the question. These must match the
  retrieval labels exactly.
- `generation_annotation`: a chunk the retrieval dataset does not label, but
  which a complete answer draws on. It is added here, never there, and the
  record must say why in `review_notes`. It takes a role and supports points
  like any other entry.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from aipm_rag.knowledge_evaluation import (
    CATEGORIES,
    LANGUAGES,
    QUESTION_TYPES,
    UNANSWERABLE,
    CorpusSnapshot,
    DatasetError,
    KnowledgeDataset,
    Position,
    check_corpus_matches,
    load_knowledge_dataset,
)

DATASET_NAME = "generation_questions_v1"
ANNOTATION_STATUSES = ("draft", "approved")
ROLES = ("minimum", "alternative", "optional")
RETRIEVAL_LABEL = "retrieval_label"
GENERATION_ANNOTATION = "generation_annotation"
ORIGINS = (RETRIEVAL_LABEL, GENERATION_ANNOTATION)

FIXED_EVIDENCE_RULE = (
    "Walk the required points in order. If one of a point's evidence alternatives is already "
    "covered by the chunks selected so far, add nothing. Otherwise add the chunks of its first "
    "alternative, in the order listed. The result is the question's fixed_evidence."
)

_ID = re.compile(r"ge\d{3}")
_SHA256 = re.compile(r"[0-9a-f]{64}")

# A record that points at a retrieval question must not restate it.
_OWN_QUESTION_KEYS = (
    "question",
    "category",
    "question_type",
    "language",
    "answerable",
    "expected_answer",
    "rationale",
)
_ANSWERABLE_KEYS = (
    "evidence_languages",
    "evidence",
    "required_points",
    "optional_points",
    "fixed_evidence",
)


@dataclass(frozen=True)
class Point:
    id: str
    text: str
    # Required point: any one alternative, each a group of evidence keys that
    # together support the point. Optional point: one group, possibly empty.
    evidence: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class EvalQuestion:
    id: str
    # The retrieval question this record annotates; None for a question that
    # exists only here.
    source_question_id: str | None
    question: str
    category: str
    question_type: str
    language: str
    answerable: bool
    expected_answer: str
    rationale: str
    expected_answer_language: str
    evidence_languages: tuple[str, ...]
    # evidence key -> position, in the order listed
    evidence: dict[str, Position]
    roles: dict[str, str]
    # Keys of evidence the retrieval dataset does not label for this question.
    added_evidence: tuple[str, ...]
    required_points: tuple[Point, ...]
    optional_points: tuple[Point, ...]
    fixed_evidence: tuple[str, ...]
    known_errors: tuple[str, ...]
    # Unanswerable questions: what the corpus does say on the subject.
    supported_context: tuple[str, ...]
    review_notes: str | None

    @property
    def language_group(self) -> str:
        """`en/en`, `fr/fr` or `en/fr`: question language, then evidence
        language. An unanswerable question has no evidence: `en/none`."""

        evidence = "+".join(self.evidence_languages) if self.evidence_languages else "none"
        return f"{self.language}/{evidence}"


@dataclass(frozen=True)
class GenerationDataset:
    name: str
    annotation_status: str
    sha256: str
    source: KnowledgeDataset
    source_sha256: str
    questions: tuple[EvalQuestion, ...]

    @property
    def answerable(self) -> tuple[EvalQuestion, ...]:
        return tuple(q for q in self.questions if q.answerable)

    @property
    def unanswerable(self) -> tuple[EvalQuestion, ...]:
        return tuple(q for q in self.questions if not q.answerable)

    def by_id(self) -> dict[str, EvalQuestion]:
        return {question.id: question for question in self.questions}


def select_fixed_evidence(required_points) -> tuple[str, ...]:
    """Apply FIXED_EVIDENCE_RULE. Deterministic, and never adds a chunk that
    a point does not need."""

    selected: list[str] = []

    for point in required_points:
        if any(all(key in selected for key in group) for group in point.evidence):
            continue

        for key in point.evidence[0]:
            if key not in selected:
                selected.append(key)

    return tuple(selected)


def expected_roles(evidence_keys, required_points, fixed_evidence) -> dict[str, str]:
    in_alternatives = {key for point in required_points for group in point.evidence for key in group}

    return {
        key: "minimum" if key in fixed_evidence else "alternative" if key in in_alternatives else "optional"
        for key in evidence_keys
    }


# --- Validation --------------------------------------------------------------


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _texts(value, minimum: int) -> bool:
    return isinstance(value, list) and len(value) >= minimum and all(_is_text(item) for item in value)


def _position(item) -> Position | None:
    if not isinstance(item, dict):
        return None

    document_id, page, chunk_index = item.get("document_id"), item.get("page"), item.get("chunk_index")

    if not _is_text(document_id):
        return None
    if page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 1):
        return None
    if isinstance(chunk_index, bool) or not isinstance(chunk_index, int) or chunk_index < 1:
        return None

    return (document_id, page, chunk_index)


def _points(items, keys: set[str], required: bool, where: str, problems: list[str]) -> tuple[Point, ...]:
    if not isinstance(items, list) or (required and not items):
        problems.append(f"{where} must be a list" + (" with at least one point" if required else ""))
        return ()

    points, seen = [], set()

    for index, item in enumerate(items, start=1):
        label = f"{where}[{index}]"

        if not isinstance(item, dict) or not _is_text(item.get("id")) or not _is_text(item.get("text")):
            problems.append(f"{label} needs an id and a text")
            continue
        if item["id"] in seen:
            problems.append(f"{label}: duplicate point id {item['id']}")
        seen.add(item["id"])

        evidence = item.get("evidence")
        groups = evidence if required else [evidence]

        if (
            not isinstance(groups, list)
            or (required and not groups)
            or not all(isinstance(group, list) for group in groups)
            or (required and not all(group for group in groups))
        ):
            problems.append(
                f"{label}: evidence must be "
                + ("a non-empty list of non-empty groups of evidence keys" if required else "a list of evidence keys")
            )
            continue

        unknown = sorted({key for group in groups for key in group if key not in keys})
        if unknown:
            problems.append(f"{label}: unknown evidence key(s) {', '.join(map(str, unknown))}")
            continue

        points.append(Point(item["id"], item["text"], tuple(tuple(group) for group in groups)))

    return tuple(points)


def _answerable_parts(item, where: str, problems: list[str]):
    """Evidence, points and the fixed selection of one answerable record."""

    languages = item.get("evidence_languages")
    if (
        not isinstance(languages, list)
        or not languages
        or any(language not in LANGUAGES for language in languages)
    ):
        problems.append(f"{where}: evidence_languages must list one or more of {', '.join(LANGUAGES)}")
        languages = []

    evidence: dict[str, Position] = {}
    roles: dict[str, str] = {}
    added: list[str] = []
    entries = item.get("evidence")

    if not isinstance(entries, list) or not entries:
        problems.append(f"{where}: evidence must be a non-empty list")
        entries = []

    for index, entry in enumerate(entries, start=1):
        position = _position(entry)
        key = entry.get("key") if isinstance(entry, dict) else None

        if position is None or not _is_text(key):
            problems.append(f"{where}: evidence[{index}] needs a key, document_id, page and chunk_index")
            continue
        if key in evidence:
            problems.append(f"{where}: duplicate evidence key {key}")
            continue
        if position in evidence.values():
            problems.append(f"{where}: evidence {key} repeats a position")
        if entry.get("role") not in ROLES:
            problems.append(f"{where}: evidence {key} needs a role: {', '.join(ROLES)}")

        origin = entry.get("origin", RETRIEVAL_LABEL)
        if origin not in ORIGINS:
            problems.append(f"{where}: evidence {key} has an unknown origin; use one of: {', '.join(ORIGINS)}")
        elif origin == GENERATION_ANNOTATION:
            added.append(key)

        evidence[key] = position
        roles[key] = entry.get("role")

    keys = set(evidence)
    before = len(problems)
    required = _points(item.get("required_points"), keys, True, f"{where}: required_points", problems)
    optional = _points(item.get("optional_points"), keys, False, f"{where}: optional_points", problems)

    duplicated = {p.id for p in required} & {p.id for p in optional}
    if duplicated:
        problems.append(f"{where}: point id(s) used twice: {', '.join(sorted(duplicated))}")

    fixed = item.get("fixed_evidence")
    if not isinstance(fixed, list):
        problems.append(f"{where}: fixed_evidence must be a list of evidence keys")
        fixed = []

    if len(problems) == before and required:
        selected = select_fixed_evidence(required)

        if tuple(fixed) != selected:
            problems.append(
                f"{where}: fixed_evidence is {fixed}, but the selection rule gives {list(selected)}"
            )

        for key, role in expected_roles(evidence, required, selected).items():
            if roles.get(key) != role:
                problems.append(f"{where}: evidence {key} has role '{roles.get(key)}' but is '{role}'")

        used = {key for point in (*required, *optional) for group in point.evidence for key in group}
        for key in evidence:
            if key not in used:
                problems.append(
                    f"{where}: evidence {key} supports no point; every labelled chunk must be "
                    "tied to a required or an optional point"
                )

    return tuple(languages), evidence, roles, tuple(added), required, optional, tuple(fixed)


def parse_generation_dataset(raw, source: KnowledgeDataset, source_sha256: str, sha256: str = "") -> GenerationDataset:
    """Build the dataset from parsed JSON, or raise DatasetError listing every problem."""

    if not isinstance(raw, dict):
        raise DatasetError("Generation dataset is invalid", ["the file must hold a JSON object"])

    problems: list[str] = []

    if raw.get("dataset") != DATASET_NAME:
        problems.append(f"dataset must be '{DATASET_NAME}'")
    if raw.get("annotation_status") not in ANNOTATION_STATUSES:
        problems.append(f"annotation_status must be one of {', '.join(ANNOTATION_STATUSES)}")
    if raw.get("fixed_evidence_rule") != FIXED_EVIDENCE_RULE:
        problems.append("fixed_evidence_rule does not match the rule the code applies")

    declared = raw.get("source")
    if not isinstance(declared, dict) or not _SHA256.fullmatch(str(declared.get("sha256", ""))):
        problems.append("source must give the retrieval dataset's name and sha256")
    else:
        if declared.get("dataset") != source.name:
            problems.append(f"source.dataset is '{declared.get('dataset')}', the retrieval dataset is '{source.name}'")
        if declared["sha256"] != source_sha256:
            problems.append(
                "the retrieval dataset has changed since this dataset was written: "
                f"expected sha256 {declared['sha256']}, found {source_sha256}"
            )

    described = source.corpus
    if raw.get("corpus") != {
        "database": described.database,
        "documents": described.documents,
        "chunks": described.chunks,
        "chunk_size": described.chunk_size,
        "overlap": described.overlap,
        "fingerprint_sha256": described.fingerprint_sha256,
    }:
        problems.append("corpus must equal the retrieval dataset's corpus block, fingerprint included")

    items = raw.get("questions")
    if not isinstance(items, list) or not items:
        problems.append("questions must be a non-empty list")
        items = []

    originals = {question.id: question for question in source.questions}
    questions: list[EvalQuestion] = []
    seen_ids: set[str] = set()
    seen_sources: set[str] = set()

    for index, item in enumerate(items, start=1):
        where = item.get("id") if isinstance(item, dict) and _is_text(item.get("id")) else f"question {index}"

        if not isinstance(item, dict):
            problems.append(f"{where}: must be an object")
            continue

        if not _ID.fullmatch(str(item.get("id", ""))):
            problems.append(f"{where}: id must look like ge001")
        elif item["id"] != f"ge{index:03d}":
            problems.append(f"{where}: ids must run in order; expected ge{index:03d}")
        if item.get("id") in seen_ids:
            problems.append(f"{where}: duplicate id")
        seen_ids.add(item.get("id"))

        source_id = item.get("source_question_id")

        if source_id is None:
            missing = [key for key in _OWN_QUESTION_KEYS if key not in item]
            if missing:
                problems.append(f"{where}: a question without a source needs {', '.join(missing)}")
                continue
            own = {key: item[key] for key in _OWN_QUESTION_KEYS}
            for key in ("question", "expected_answer", "rationale"):
                if not _is_text(own[key]):
                    problems.append(f"{where}: {key} must be text")
            if own["category"] not in CATEGORIES:
                problems.append(f"{where}: category must be one of {', '.join(CATEGORIES)}")
            if own["question_type"] not in QUESTION_TYPES:
                problems.append(f"{where}: question_type must be one of {', '.join(QUESTION_TYPES)}")
            if own["language"] not in LANGUAGES:
                problems.append(f"{where}: language must be one of {', '.join(LANGUAGES)}")
            if not isinstance(own["answerable"], bool):
                problems.append(f"{where}: answerable must be true or false")
                continue
            if own["answerable"] == (own["category"] == UNANSWERABLE):
                problems.append(f"{where}: only unanswerable questions take the unanswerable category")
        else:
            original = originals.get(source_id)
            if original is None:
                problems.append(f"{where}: source_question_id '{source_id}' is not in the retrieval dataset")
                continue
            if source_id in seen_sources:
                problems.append(f"{where}: {source_id} is annotated twice")
            seen_sources.add(source_id)

            restated = [key for key in _OWN_QUESTION_KEYS if key in item]
            if restated:
                problems.append(
                    f"{where}: must not restate {', '.join(restated)}; they come from {source_id}"
                )
            own = {
                "question": original.question,
                "category": original.category,
                "question_type": original.question_type,
                "language": original.language,
                "answerable": original.answerable,
                "expected_answer": original.expected_answer,
                "rationale": original.rationale,
            }

        if item.get("expected_answer_language") not in LANGUAGES:
            problems.append(f"{where}: expected_answer_language must be one of {', '.join(LANGUAGES)}")
        if not _texts(item.get("known_errors"), 1):
            problems.append(f"{where}: known_errors must list at least one mistake to watch for")
        notes = item.get("review_notes")
        if notes is not None and not _is_text(notes):
            problems.append(f"{where}: review_notes must be text when present")

        if own["answerable"]:
            if "supported_context" in item:
                problems.append(f"{where}: supported_context is for unanswerable questions")

            languages, evidence, roles, added, required, optional, fixed = _answerable_parts(
                item, where, problems
            )

            if source_id is None:
                # Its evidence is all its own: there is no retrieval label to differ from.
                if any(isinstance(entry, dict) and "origin" in entry for entry in item.get("evidence") or []):
                    problems.append(f"{where}: origin applies only to a question taken from the retrieval dataset")
            elif original is not None:
                labelled = set(original.relevant_chunks)
                annotated = {position for key, position in evidence.items() if key not in added}
                for position in sorted(labelled - annotated, key=str):
                    problems.append(f"{where}: the retrieval label {position} has no role here")
                for position in sorted(annotated - labelled, key=str):
                    problems.append(
                        f"{where}: {position} is not a retrieval label of {source_id}; "
                        f"evidence added here must have origin '{GENERATION_ANNOTATION}'"
                    )
                for key in added:
                    if evidence[key] in labelled:
                        problems.append(
                            f"{where}: evidence {key} is a retrieval label of {source_id}, "
                            f"so its origin cannot be '{GENERATION_ANNOTATION}'"
                        )
                if added and not _is_text(notes):
                    problems.append(
                        f"{where}: evidence added beyond the retrieval labels needs review_notes saying why"
                    )
            supported = ()
        else:
            present = [key for key in _ANSWERABLE_KEYS if key in item]
            if present:
                problems.append(f"{where}: an unanswerable question cannot have {', '.join(present)}")
            if not _texts(item.get("supported_context"), 1):
                problems.append(
                    f"{where}: supported_context must say what the corpus does contain on the subject"
                )
            languages, evidence, roles, added, required, optional, fixed = (), {}, {}, (), (), (), ()
            supported = tuple(item.get("supported_context") or ()) if _texts(item.get("supported_context"), 1) else ()

        questions.append(
            EvalQuestion(
                id=str(item.get("id")),
                source_question_id=source_id,
                question=own["question"],
                category=own["category"],
                question_type=own["question_type"],
                language=own["language"],
                answerable=own["answerable"],
                expected_answer=own["expected_answer"],
                rationale=own["rationale"],
                expected_answer_language=item.get("expected_answer_language"),
                evidence_languages=languages,
                evidence=evidence,
                roles=roles,
                added_evidence=added,
                required_points=required,
                optional_points=optional,
                fixed_evidence=fixed,
                known_errors=tuple(item.get("known_errors") or ()) if _texts(item.get("known_errors"), 1) else (),
                supported_context=supported,
                review_notes=notes,
            )
        )

    for missing in sorted(set(originals) - seen_sources):
        problems.append(f"the retrieval question {missing} has no record here")

    if problems:
        raise DatasetError("Generation dataset is invalid", problems)

    return GenerationDataset(
        name=raw["dataset"],
        annotation_status=raw["annotation_status"],
        sha256=sha256,
        source=source,
        source_sha256=source_sha256,
        questions=tuple(questions),
    )


def load_generation_dataset(path: Path, source_path: Path) -> GenerationDataset:
    """Read and validate both files. The retrieval dataset is only read."""

    source = load_knowledge_dataset(source_path)
    source_sha256 = hashlib.sha256(Path(source_path).read_bytes()).hexdigest()

    try:
        data = Path(path).read_bytes()
        raw = json.loads(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DatasetError("Generation dataset cannot be read", [str(error)]) from error

    return parse_generation_dataset(raw, source, source_sha256, hashlib.sha256(data).hexdigest())


# --- Tying the dataset to the corpus -----------------------------------------


def resolve_evidence(dataset: GenerationDataset, snapshot: CorpusSnapshot) -> dict[str, dict[str, int]]:
    """Question ID -> evidence key -> chunk ID in the indexed corpus.

    Refuses a corpus whose fingerprint is not the one both datasets were
    labelled on, and any position that is not a chunk in it.
    """

    check_corpus_matches(dataset.source, snapshot)

    chunk_ids = {chunk.position: chunk.chunk_id for chunk in snapshot.chunks}
    problems = []
    resolved: dict[str, dict[str, int]] = {}

    for question in dataset.questions:
        resolved[question.id] = {}

        for key, position in question.evidence.items():
            if position not in chunk_ids:
                document_id, page, chunk_index = position
                problems.append(
                    f"{question.id}: no chunk at {document_id}, "
                    f"page {'none' if page is None else page}, chunk {chunk_index}"
                )
            else:
                resolved[question.id][key] = chunk_ids[position]

    if problems:
        raise DatasetError("Evidence does not resolve to chunks in the corpus", problems)

    return resolved
