"""Detached knowledge-point facts and the four derived teaching states."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

TeachingState = Literal["untaught", "in_progress", "taught", "taught_qa"]
PointLearningReadState = Literal["untaught", "in_progress", "taught", "taught_qa", "migration_pending"]


class PointTeachingState:
    @staticmethod
    def derive(records: list[dict[str, Any]]) -> TeachingState:
        turns = [r for r in records if r["entry_type"] == "teaching_turn"]
        if not turns:
            return "untaught"
        main = [r for r in turns if r["relation"] == "teach"]
        if not main:
            return "taught_qa"
        return "taught" if any(r["coverage"] == "complete" for r in main) else "in_progress"


@dataclass(frozen=True)
class PointLearningState:
    course_id: str
    kp_id: str
    revision: int
    state: PointLearningReadState
    taught: bool


@dataclass(frozen=True)
class PointLearningRecordPage:
    course_id: str
    kp_id: str
    revision: int
    state: PointLearningReadState
    taught: bool
    entries: tuple[dict[str, Any], ...]
    next_before: str | None


class PointLearningUnavailable(ValueError):
    """The authorized record or its installed schema is unavailable."""


class PointLearningPageExpired(ValueError):
    """The cursor belongs to another scope, point, or path revision."""
