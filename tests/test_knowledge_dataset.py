"""The tracked v1 dataset follows the sampling rules in docs/knowledge-evaluation.md.

These checks read only the JSON file. Whether its positions resolve against the
indexed corpus is checked by `python -m scripts.evaluate_knowledge --validate-only`.
"""

from collections import Counter

import pytest

from aipm_rag.knowledge_evaluation import QUESTION_TYPES, load_knowledge_dataset
from scripts.evaluate_knowledge import DEFAULT_DATASET, KNOWLEDGE_DATABASE


@pytest.fixture(scope="module")
def dataset():
    return load_knowledge_dataset(DEFAULT_DATASET)


def test_dataset_is_valid_and_describes_the_knowledge_corpus(dataset):
    assert dataset.name == "knowledge_questions_v1"
    assert dataset.corpus.database == KNOWLEDGE_DATABASE
    assert (dataset.corpus.documents, dataset.corpus.chunks) == (42, 193)
    assert (dataset.corpus.chunk_size, dataset.corpus.overlap) == (300, 50)


def test_question_counts_per_category(dataset):
    assert len(dataset.answerable) == 32
    assert len(dataset.unanswerable) == 8
    assert Counter(q.category for q in dataset.questions) == {
        "general": 14,
        "template": 8,
        "school": 6,
        "multi_evidence": 4,
        "unanswerable": 8,
    }


def test_question_ids_are_sequential(dataset):
    assert [q.id for q in dataset.questions] == [f"kq{n:03d}" for n in range(1, 41)]


def test_school_questions_are_half_french_half_english(dataset):
    languages = Counter(q.language for q in dataset.questions if q.category == "school")

    assert languages == {"fr": 3, "en": 3}


def test_school_questions_cite_only_the_school_document(dataset):
    for question in dataset.questions:
        school = [d for d in question.relevant_documents if d.startswith("school/")]

        assert bool(school) == (question.category == "school"), question.id


def test_no_document_has_more_than_four_questions_except_the_school_one(dataset):
    per_document = Counter(d for q in dataset.questions for d in q.relevant_documents)
    school = {d for d in per_document if d.startswith("school/")}

    assert len(school) == 1
    assert per_document[school.pop()] == 6
    assert all(n <= 4 for d, n in per_document.items() if not d.startswith("school/"))


def test_at_least_25_documents_are_covered(dataset):
    assert len({d for q in dataset.questions for d in q.relevant_documents}) >= 25


def test_every_question_type_is_used(dataset):
    assert {q.question_type for q in dataset.answerable} == set(QUESTION_TYPES)
