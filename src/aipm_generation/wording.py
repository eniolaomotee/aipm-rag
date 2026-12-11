"""Keep the model's bookkeeping out of what a student reads.

The model is given passages as `<chunk id="12">…</chunk>` and cites them by
id in a separate field. Whatever the prompt says, it sometimes also writes
those references into the answer itself: "(chunk 12)", "According to chunk
12, …", "[12]". A student never sees a chunk, so in the answer they are
noise. The sources are shown from the checked citations, not from the text.

`without_chunk_mentions` removes them, whatever the model wrote. It is a
rule on this side, like the citation check: it does not depend on the model
following an instruction.
"""

from __future__ import annotations

import re

_ID = r"(?:\#\s*)?\d+"
_SEP = r"\s*(?:,\s*(?:and\s+|or\s+)?|;\s*|&\s*|\band\b\s*|\bor\b\s*|\bto\b\s*|\bthrough\b\s*|[-–—/]\s*)"
_WORD = r"chunks?(?:[\s_-]*ids?)?"
_LIST = rf"{_ID}(?:{_SEP}(?:{_WORD}\s*[:=]?\s*)?{_ID})*"
# "chunk 12", "chunks 12 and 40", "chunk id=12", "chunk_id: 12", "chunk #12"
_REF = rf"{_WORD}\s*[:=]?\s*{_LIST}"
_LEAD = r"(?:(?:see|see\s+also|cf\.?|from|source|sources|ref\.?|refs\.?|reference|references|per|in|as\s+in|e\.g\.,?|cited\s+in|citing|citation|citations)\s*:?\s+)*"

_FLAGS = re.IGNORECASE

_TAG = re.compile(r"<\s*/?\s*chunk\b[^>]*>?", _FLAGS)
_BRACKETED = re.compile(
    rf"[\(\[\{{【]\s*{_LEAD}(?:{_REF}|ids?\s*[:=]?\s*{_LIST})(?:{_SEP}{_REF})*\s*[\)\]\}}】]", _FLAGS
)
_BARE_BRACKETS = re.compile(r"[\[【]\s*(\d+(?:\s*[,;]\s*\d+)*)\s*[\]】]")
_INLINE = re.compile(rf"(?:\b(?:the|this|that|these|those)\s+)?\b({_REF})(?!\w)", _FLAGS)
_POINTING = (
    "the|this|that|these|those|provided|supplied|retrieved|given|cited|relevant|context|reference|"
    "above|following|first|second|third|fourth|fifth|last|same|another"
)
_GENERIC = re.compile(rf"\b({_POINTING})\s+(chunk)(s?)\b(?:[\s_-]*ids?\b)?", _FLAGS)
_LEFTOVER = re.compile(rf"\b{_WORD}\s*[:=\#]?\s*\d+|<\s*/?\s*chunk\b", _FLAGS)

_EMPTY_BRACKETS = re.compile(r"[\(\[\{]\s*[,;]?\s*[\)\]\}]")
_SPACE_BEFORE_PUNCTUATION = re.compile(r"[ \t]+([,.;:!?\)\]])")
_SPACE_AFTER_OPENING = re.compile(r"([\(\[])[ \t]+")
_REPEATED_PUNCTUATION = re.compile(r"([,;:])(?:\s*[,;:])+")
_COMMA_BEFORE_STOP = re.compile(r"[,;:]\s*([.!?])")
_SPACES = re.compile(r"[ \t]{2,}")


def _same_case(replacement: str, original: str) -> str:
    return replacement[:1].upper() + replacement[1:] if original[:1].isupper() else replacement


def _noun(match: re.Match) -> str:
    reference = match.group(1)
    several = len(re.findall(r"\d+", reference)) > 1 or reference.lower().startswith("chunks")

    return _same_case("the documents" if several else "one of the documents", match.group(0))


def _passage(match: re.Match) -> str:
    word = "passage" if match.group(2).islower() else "Passage"

    return f"{match.group(1)} {word}{match.group(3)}"


def mentions_chunks(text: str) -> bool:
    """Whether the text still names a chunk by number or shows the tag."""

    return bool(_LEFTOVER.search(text or ""))


def without_chunk_mentions(text: str | None, chunk_ids=()) -> tuple[str | None, int]:
    """-> (the text without references to chunks, how many were removed).

    `chunk_ids` are the ids of the passages the model was given. A bare
    bracketed number such as "[12]" is removed only when every number in it
    is one of them, so that a bracketed number that means something else
    stays.
    """

    if not text:
        return text, 0

    known = {str(chunk_id).strip() for chunk_id in chunk_ids}
    removed = 0

    def count(pattern: re.Pattern, replacement, value: str) -> str:
        nonlocal removed
        value, found = pattern.subn(replacement, value)
        removed += found

        return value

    def bare(match: re.Match) -> str:
        nonlocal removed
        numbers = re.findall(r"\d+", match.group(1))

        if known and all(number in known for number in numbers):
            removed += 1
            return ""

        return match.group(0)

    cleaned = count(_TAG, "", text)
    cleaned = count(_BRACKETED, "", cleaned)
    cleaned = _BARE_BRACKETS.sub(bare, cleaned)
    cleaned = count(_INLINE, _noun, cleaned)
    cleaned = count(_GENERIC, _passage, cleaned)
    cleaned = cleaned.replace("documents's", "documents'").replace("documents’s", "documents’")

    if removed == 0:
        return text, 0

    for _ in range(2):
        cleaned = _EMPTY_BRACKETS.sub("", cleaned)
        cleaned = _SPACE_AFTER_OPENING.sub(r"\1", cleaned)
        cleaned = _SPACE_BEFORE_PUNCTUATION.sub(r"\1", cleaned)
        cleaned = _REPEATED_PUNCTUATION.sub(r"\1", cleaned)
        cleaned = _COMMA_BEFORE_STOP.sub(r"\1", cleaned)
        cleaned = _SPACES.sub(" ", cleaned)

    cleaned = "\n".join(line.strip() for line in cleaned.splitlines()).strip()

    return cleaned, removed
