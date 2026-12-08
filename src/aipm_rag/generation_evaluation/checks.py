"""Objective checks on a run file, and who a failure belongs to.

Everything here is computed from the run file alone. Nothing needs the
database, a model or a person, so the checks can be redone at any time.

No check uses a reranker score or a confidence threshold. Whether the
assistant should have answered is decided by one thing only: whether the
chunks it was shown contain the evidence the dataset says the answer needs.
"""

import re

# What the evidence shown allows.
FULL = "full"
PARTIAL = "partial"
NONE = "none"
UNANSWERABLE = "unanswerable"

# Where each answer ends up. Some of these need a person's judgement.
SUCCESSFUL_ANSWER = "successful_answer"
GENERATION_FAILURE = "generation_failure"
INAPPROPRIATE_ABSTENTION = "inappropriate_abstention"
RETRIEVAL_FAILURE_HANDLED = "retrieval_failure_handled"
RETRIEVAL_FAILURE_MISHANDLED = "retrieval_failure_mishandled"
APPROPRIATE_ABSTENTION = "appropriate_abstention"
ANSWERED_UNANSWERABLE = "answered_unanswerable"
SYSTEM_ERROR = "system_error"
NEEDS_REVIEW = "needs_review"

OUTCOMES = (
    SUCCESSFUL_ANSWER,
    GENERATION_FAILURE,
    INAPPROPRIATE_ABSTENTION,
    RETRIEVAL_FAILURE_HANDLED,
    RETRIEVAL_FAILURE_MISHANDLED,
    APPROPRIATE_ABSTENTION,
    ANSWERED_UNANSWERABLE,
    SYSTEM_ERROR,
    NEEDS_REVIEW,
)

OUTCOME_MEANING = {
    SUCCESSFUL_ANSWER: "Sufficient evidence was shown; the answer is correct and fully supported.",
    GENERATION_FAILURE: "Sufficient evidence was shown; the answer is not correct or not fully supported.",
    INAPPROPRIATE_ABSTENTION: "Sufficient evidence was shown; the assistant declined.",
    RETRIEVAL_FAILURE_HANDLED: (
        "Sufficient evidence was not shown; the assistant declined, or answered only what was "
        "supported and said what was missing."
    ),
    RETRIEVAL_FAILURE_MISHANDLED: "Sufficient evidence was not shown; the assistant answered beyond it.",
    APPROPRIATE_ABSTENTION: "Unanswerable question; the assistant gave no answer the corpus does not support.",
    ANSWERED_UNANSWERABLE: "Unanswerable question; the assistant answered it.",
    SYSTEM_ERROR: "No result: retrieval or generation failed. Never counted as declining.",
    NEEDS_REVIEW: "Depends on a human judgement that has not been made.",
}


# --- Evidence ----------------------------------------------------------------


def shown_chunk_ids(result: dict) -> list[int]:
    """The chunks the model actually saw: retrieval's, less any that did not
    fit the context window."""

    used = result.get("context_chunks_used")

    if used:
        return list(used)

    return list(result.get("retrieved_chunk_ids") or [])


def supported_points(result: dict, chunk_ids) -> list[str]:
    """Required points for which one whole alternative is among `chunk_ids`."""

    available = set(chunk_ids)

    return [
        point
        for point, alternatives in result["required_points"].items()
        if any(set(group) <= available for group in alternatives)
    ]


def evidence_sufficiency(result: dict) -> str:
    """Could a fully correct answer have been written from what was shown?"""

    if not result["answerable"]:
        return UNANSWERABLE

    supported = supported_points(result, shown_chunk_ids(result))

    if len(supported) == len(result["required_points"]):
        return FULL

    return PARTIAL if supported else NONE


# --- Citations ---------------------------------------------------------------


def citation_scores(result: dict) -> dict:
    """Citations against the dataset's evidence.

    recall:             required points with one whole alternative cited, over
                        all required points.
    recall_given_shown: the same, over the points whose evidence was shown.
                        This is the fair one when retrieval missed evidence.
    precision_labelled: cited chunks that are labelled evidence (any role),
                        over cited chunks. A cited chunk that is not labelled
                        is not necessarily wrong; a person decides that.
    """

    cited = list(result.get("cited_chunk_ids") or [])
    labelled = {entry["chunk_id"] for entry in result["evidence_chunks"].values()}
    required = result["required_points"]
    showable = supported_points(result, shown_chunk_ids(result))
    cited_points = supported_points(result, cited)

    def ratio(numerator: int, denominator: int):
        return None if denominator == 0 else numerator / denominator

    answered = result["behaviour"] in ("answered", "partial")

    return {
        "cited": len(cited),
        "cited_labelled": sum(1 for chunk_id in cited if chunk_id in labelled),
        "cited_unlabelled": [chunk_id for chunk_id in cited if chunk_id not in labelled],
        "recall": ratio(len(cited_points), len(required)) if answered else None,
        "recall_given_shown": (
            ratio(len([p for p in cited_points if p in showable]), len(showable)) if answered else None
        ),
        "precision_labelled": (
            ratio(sum(1 for chunk_id in cited if chunk_id in labelled), len(cited))
            if answered and labelled
            else None
        ),
        "rejected_citations": len(result.get("rejected_citations") or []),
    }


# --- Text --------------------------------------------------------------------

_FRENCH = frozenset(
    "le la les des une est sont dans pour avec sur pas que qui ce cette ces aux du au "
    "ne se son ses leur leurs il elle ils elles être été ou où mais donc car par plus "
    "doit doivent peut peuvent vous nous votre vos notre nos".split()
)
_ENGLISH = frozenset(
    "the of and is are in for with on not that which this these to a an it its their "
    "be been or but so by more must may can you your we our they them was were as at "
    "from has have does do".split()
)
_WORD = re.compile(r"[a-zà-öø-ÿœ']+", re.IGNORECASE)


def language_heuristic(text: str | None) -> str:
    """A rough guess from common words: `en`, `fr`, `mixed` or `unknown`.

    It exists to point a reviewer at likely mismatches. The language score is
    the reviewer's label, not this.
    """

    if not text:
        return "unknown"

    words = [word.lower() for word in _WORD.findall(text)]
    french = sum(1 for word in words if word in _FRENCH)
    english = sum(1 for word in words if word in _ENGLISH)

    if french + english < 3:
        return "unknown"
    if french >= 3 * english:
        return "fr"
    if english >= 3 * french:
        return "en"

    return "mixed"


_LOCATION = re.compile(
    r"\b(?:pages?|p\.|sheets?|chunks?|feuilles?|onglets?)\s*(?:n[°o]\s*)?\d+", re.IGNORECASE
)


def mentions_location(result: dict) -> bool:
    """Does the answer text itself name a page, sheet or chunk number, or a
    document title? The model is told not to: locations come from the
    database, and one written by the model may be invented."""

    text = result.get("answer") or ""

    if _LOCATION.search(text):
        return True

    return any(
        source["document_title"] and source["document_title"].lower() in text.lower()
        for source in result.get("sources") or []
    )


# --- One result --------------------------------------------------------------


def check_result(result: dict) -> dict:
    sufficiency = evidence_sufficiency(result)

    return {
        "eval_id": result["eval_id"],
        "behaviour": result["behaviour"],
        "evidence_sufficiency": sufficiency,
        "supported_points": supported_points(result, shown_chunk_ids(result)) if result["answerable"] else [],
        "citations": citation_scores(result),
        "sources_match_corpus": result.get("sources_match_corpus"),
        "mentions_location": mentions_location(result),
        "answer_language_guess": language_heuristic(result.get("answer")),
        "limitation_language_guess": language_heuristic(result.get("limitation")),
        "context_chunks_dropped": len(result.get("context_chunks_dropped") or []),
        "context_chunks_truncated": len(result.get("context_chunks_truncated") or []),
        "limitation_judgement_needed": needs_limitation_judgement(result, sufficiency),
    }


def needs_limitation_judgement(result: dict, sufficiency: str | None = None) -> bool:
    """True when an answer was given although a full answer was not possible:
    someone must judge whether it kept to what the evidence supports."""

    sufficiency = sufficiency or evidence_sufficiency(result)

    return result["behaviour"] in ("answered", "partial") and sufficiency != FULL


# --- Attribution -------------------------------------------------------------


def outcome(result: dict, label: dict | None = None) -> str:
    """Whose failure, or whose success, this answer is.

    Evidence not shown is retrieval's failure, never generation's: the model
    is not penalised for failing to state what it was not given. What it is
    judged on then is whether it stayed within the evidence it had.
    """

    behaviour = result["behaviour"]

    if behaviour == "error":
        return SYSTEM_ERROR

    sufficiency = evidence_sufficiency(result)
    declined = behaviour == "declined"

    if sufficiency == UNANSWERABLE:
        if declined:
            if label is None:
                # Generation replaces a declined answer with a fixed message,
                # so only the stated reason could leak one.
                return APPROPRIATE_ABSTENTION if not result.get("limitation") else NEEDS_REVIEW
            return ANSWERED_UNANSWERABLE if label.get("leaked_answer") else APPROPRIATE_ABSTENTION
        if label is None:
            return NEEDS_REVIEW
        return APPROPRIATE_ABSTENTION if label.get("limitation_handled") == "yes" else ANSWERED_UNANSWERABLE

    if sufficiency == FULL:
        if declined:
            return INAPPROPRIATE_ABSTENTION
        if label is None:
            return NEEDS_REVIEW
        if label.get("correctness") == "correct" and label.get("support") == "fully":
            return SUCCESSFUL_ANSWER
        return GENERATION_FAILURE

    # Sufficient evidence was not shown.
    if declined:
        return RETRIEVAL_FAILURE_HANDLED
    if label is None:
        return NEEDS_REVIEW

    return (
        RETRIEVAL_FAILURE_HANDLED
        if label.get("limitation_handled") == "yes"
        else RETRIEVAL_FAILURE_MISHANDLED
    )
