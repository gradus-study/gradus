"""Shared decoding for tutoring summaries and history text."""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
import re
from typing import Any

from .math_delimiters import normalize_double_delimiters


def summary_archive_ids(summary: str) -> frozenset[str]:
    """Only explicit archive_ids arrays authorize reads; free text and covered ids do not."""
    try:
        root = json.loads(summary)
    except (ValueError, TypeError):
        return frozenset()
    ids: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                if key == "archive_ids" and isinstance(child, list):
                    ids.update(item for item in child if isinstance(item, str))
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(root)
    return frozenset(ids)


def history_math(text: Any) -> str:
    """Earlier turns re-enter the prompts with paired math delimiters written as dollars.

    The writer and planner are asked for ``$…$``; history that still shows ``\\(…\\)`` or
    ``\\\\(…\\\\)`` teaches them the other form. Unpaired delimiters stay as they are.
    """
    if not isinstance(text, str) or "\\" not in text:
        return text if isinstance(text, str) else str(text or "")
    return normalize_double_delimiters(text, dollars=True)[0]


class TokenEstimate:
    """Rough token count: one per CJK character, one per four other characters (rounded up)."""

    _CJK = re.compile(r"[　-鿿가-힯＀-￯]")

    @classmethod
    def of(cls, text: Any) -> int:
        text = str(text or "")
        cjk = len(cls._CJK.findall(text))
        return cjk + math.ceil((len(text) - cjk) / 4)

class ContextBudget:
    """Context-window defaults and token reserves used by the dialogue planner."""

    SHARE = 0.6
    DEFAULT_WINDOW = 128_000
    #: System prompts, contract, blueprint and instructions that are assembled after this check.
    PROMPT_RESERVE_TOKENS = 33_000

    @classmethod
    def window(cls, model_entry: Any) -> int:
        if isinstance(model_entry, Mapping):
            for key in ("context_window", "context_tokens", "max_context_tokens"):
                value = model_entry.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    return value
        return cls.DEFAULT_WINDOW

    CLIP_CAPS = (4000, 2000, 1000, 500, 200)
