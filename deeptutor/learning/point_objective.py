"""Checks on the learning objective and granularity of a generated knowledge point.

A knowledge point is the smallest unit with one learning objective that can be learnt and assessed on its
own (学务词表「知识点」). Generated outlines must state that objective for every point; older outlines
have none and stay valid. The checks here only read text the model wrote; they never repair it:
a failing outline is sent back to the model with the problem as one sentence.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

#: One sentence that names an observable ability; longer text is a paragraph, not an objective.
MAX_OBJECTIVE_CHARS = 200
#: The shortest objective that can hold a verb and its object.
MIN_OBJECTIVE_CHARS = 4
#: Keys a model uses for the point's objective; only ``learning_objective`` is asked for.
_OBJECTIVE_KEYS = ("learning_objective", "objective", "can_do")
#: A point name that joins topics with these marks packs several points into one (for example
#: "样本空间与事件代数 + 概率公理与性质").
_JOINED_NAME = re.compile(r"[+＋&＆]")


class PointObjective:
    """Read and check one point's learning objective and name."""

    @staticmethod
    def text(raw: Any) -> str | None:
        """The objective a model or client wrote for one point, stripped, or None."""
        if not isinstance(raw, Mapping):
            return None
        for key in _OBJECTIVE_KEYS:
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return " ".join(value.split())
        return None

    @classmethod
    def stored(cls, raw: Any) -> str | None:
        """The objective to store: the written one cut to the length bound, or None when absent."""
        if cls._conditions_enabled():
            return None
        text = cls.text(raw)
        return None if text is None else text[:MAX_OBJECTIVE_CHARS]

    @classmethod
    def problem(cls, name: str, raw: Any) -> str | None:
        """Why a generated point fails the objective and granularity rules, as one sentence; None when it passes."""
        if _JOINED_NAME.search(name or ""):
            return (
                f"Knowledge point {name!r} joins several topics into one; split it into one point per "
                "teachable idea, each with its own learning_objective."
            )
        if cls._conditions_enabled():
            return None
        if cls.text(raw) is None:
            return (
                f"Knowledge point {name!r} needs a learning_objective: one sentence, starting with an "
                "observable verb, saying what the learner can do once the point is learnt."
            )
        return cls.form_problem(name, raw)

    @classmethod
    def form_problem(cls, name: str, raw: Any) -> str | None:
        """Why a supplied objective is malformed (not one sentence, or out of bounds); None when it is
        absent or well formed. Points written by hand may omit the objective, like legacy points."""
        if cls._conditions_enabled():
            return None
        text = cls.text(raw)
        if text is None:
            return None
        if len(text) < MIN_OBJECTIVE_CHARS or len(text) > MAX_OBJECTIVE_CHARS:
            return (
                f"The learning_objective of {name!r} must be one sentence of {MIN_OBJECTIVE_CHARS}-"
                f"{MAX_OBJECTIVE_CHARS} characters."
            )
        if "\n" in str((raw or {}).get("learning_objective") or "") or cls._two_sentences(text):
            return (
                f"Knowledge point {name!r} has more than one objective; keep one sentence, and split the "
                "point if it really teaches two things."
            )
        return None

    @staticmethod
    def _two_sentences(text: str) -> bool:
        """Whether the text ends a sentence before its last character."""
        body = text.rstrip(".。!！?？ ")
        return bool(re.search(r"[。！？]|[.!?]\s+[A-Z]", body))

    @staticmethod
    def _conditions_enabled() -> bool:
        # Imported here: objective_conditions imports this module.
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        return ObjectiveConditions.enabled()

    @classmethod
    def conditions_problem(cls, conditions: Any) -> str | None:
        """Return one format problem without repairing the model's conditions."""
        if not isinstance(conditions, list) or not 2 <= len(conditions) <= 5:
            return "条件必须是 2 到 5 条的一句话列表。"
        for index, condition in enumerate(conditions, 1):
            if (
                not isinstance(condition, str)
                or not condition.strip()
                or len(condition) > MAX_OBJECTIVE_CHARS
                or "\n" in condition
                or "\r" in condition
                or cls._two_sentences(condition)
                or re.search(r"[.!?]\s+\S", condition)
            ):
                return f"第 {index} 条条件必须是非空的一句话，不超过 200 字。"
        return None


__all__ = ["MAX_OBJECTIVE_CHARS", "PointObjective"]
