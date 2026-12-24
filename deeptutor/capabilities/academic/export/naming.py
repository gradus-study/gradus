# MIT-licensed project file (not derived from DeepTutor sources).
"""Short names for documents, also for a text that has no title."""

from __future__ import annotations

from itertools import pairwise
import re
import unicodedata

#: Columns, of which a Chinese character takes two.
_OPENING = 48
#: Less than this, such as "好的" or "So", says nothing about the text.
_TOO_SHORT = 6
_PHRASE_END = re.compile(r"[，,。；;：:！!？?\n]|\.(?=\s|$)")
_CITATION = re.compile(r"\[\d[\d, ]*\]")
#: Chinese words that join others; a phrase may end before them.
_JOINING = "的和与及或把被就让使"


def _columns(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def says_enough(phrase: str) -> bool:
    return _columns(phrase) >= _TOO_SHORT


def shortened(text: str, columns: int) -> str:
    """``text`` within ``columns``, cut between words where the text shows such a place."""
    if _columns(text) <= columns:
        return text
    while _columns(text) > columns:
        # One character beyond the end stays until last: it shows whether a word ends there.
        head, beyond = text[:-1], text[-1]
        text = head
    places = [
        index
        for index, (before, after) in enumerate(pairwise(text + beyond), start=1)
        if before.isspace()
        or after.isspace()
        or after in _JOINING
        or before.isascii() != after.isascii()
    ]
    if places and says_enough(text[: places[-1]]):
        text = text[: places[-1]]
    return text.strip()


def opening_phrase(text: str) -> str:
    """The first phrase that says something, for a text without a title."""
    phrases = [" ".join(part.split()) for part in _PHRASE_END.split(_CITATION.sub("", text))]
    phrases = [phrase for phrase in phrases if phrase]
    telling = filter(says_enough, phrases)
    return shortened(next(telling, "".join(phrases[:1])), _OPENING)


__all__ = ["opening_phrase", "says_enough", "shortened"]
