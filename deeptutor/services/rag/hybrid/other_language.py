# MIT-licensed project file (not derived from DeepTutor sources).
"""Passages that a question's own words cannot find, because they are in another language.

A reranker reads both languages, so these passages are ranked without being matched first:
the files of a conversation and the libraries a student owns.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import re
from typing import TypeVar

Row = TypeVar("Row")

#: Passages one search may have ranked, in six requests. A question about what the student has is
#: two searches: the files they sent, then their own libraries. They do not share the number,
#: because one long English file would take all of it and leave the libraries unsearched.
MAX_RANKED_PASSAGES = 300
_HAN = re.compile(r"[\u3400-\u9fff]+")


def in_chinese(text: str) -> bool:
    """Whether a noticeable part is Chinese; a few names in another script do not count."""
    letters = "".join(text.split())
    return (len(letters) - len(_HAN.sub("", letters))) * 20 >= len(letters) > 0


def other_language_test(question: str) -> Callable[[str], bool]:
    """Whether a text is not in the question's language."""
    chinese = in_chinese(question)
    return lambda text: in_chinese(text) != chinese


def with_other_language(matched: Sequence[Row], others: Sequence[Row]) -> tuple[list[Row], int]:
    """The passages to rank, and how many of ``others`` there is no room for."""
    room = max(0, MAX_RANKED_PASSAGES - len(matched))
    return [*matched, *others[:room]], len(others[room:])
