"""Plugin-owned reading of ``deeptutor.mastery_snapshot.v4`` (the slim academic view).

The schema file under ``contracts/`` is the producer's contract; this module is the tm side's
single reading of it. A snapshot that fails is a failed turn (the existing error path); the turn never continues
on empty values. There is no v2 path: contract versions are cut, not bridged.

The view carries facts only: the current point with its objective, explanation state, mastery
value and state and at most five recent explanation turns; at most eight prerequisites; the previous point with
its last explanation turn. Nothing here derives a teaching tier from those facts.

Error strings are ``<path>: <code>`` and carry no snapshot content.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError

SNAPSHOT_SCHEMA = "deeptutor.mastery_snapshot.v4"

ExplanationState = Literal["not_started", "in_progress", "explained", "explained_qa_only"]
MasteryStatus = Literal["untested", "learning", "mastered"]


class MasteryFact(BaseModel):
    """One of the four contract states, with no continuous score."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["unassessed", "not_mastered", "partial", "mastered"]


class ObjectiveCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1000)
    attainment: Literal["met_independently", "met_with_help", "not_met", "no_evidence"]
    evidence_count: int = Field(ge=0, le=10000)
    last_date: str | None = Field(max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$")


class LearningRecordTurn(BaseModel):
    """One explanation turn; the two summaries are facts, not instructions for the next turn."""

    model_config = ConfigDict(extra="forbid")

    turn_id: str
    session_id: str
    at: float
    relation: Literal["teach", "qa"]
    coverage: Literal["partial", "complete"]
    learner_said: str
    taught: str


class SnapshotCurrent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kp_id: str
    name: str
    learning_objective: str | None
    explanation_state: ExplanationState
    mastery: MasteryFact
    conditions: list[ObjectiveCondition] = Field(max_length=30)
    recent_turns: list[LearningRecordTurn] = Field(max_length=5)


class SnapshotPrerequisite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kp_id: str
    name: str
    learning_objective: str | None
    explanation_state: ExplanationState
    mastery: MasteryFact


class SnapshotPrevious(BaseModel):
    """The point taught before the current one, not the preceding outline node."""

    model_config = ConfigDict(extra="forbid")

    kp_id: str
    name: str
    learning_objective: str | None
    mastery: MasteryFact
    last_turn: LearningRecordTurn | None


class SnapshotV4(BaseModel):
    """The whole v4 snapshot; unknown keys are refused like the published schema does."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_: Literal["deeptutor.mastery_snapshot.v4"] = Field(alias="schema")
    path_id: str
    status: Literal["ready", "unavailable"]
    path_revision: int | None = None
    module_id: str | None = None
    module_title: str | None = None
    current: SnapshotCurrent | None = None
    # An array in every status, never null; the unavailable envelope may omit it (read as empty).
    prerequisites: list[SnapshotPrerequisite] = Field(default_factory=list, max_length=8)
    previous: SnapshotPrevious | None = None
    notation: list[dict[str, Any]] | None = Field(default=None, max_length=60)
    last_attempt: dict[str, Any] | None = None
    review_due: list[dict[str, Any]] | None = Field(default=None, max_length=16)

    @model_validator(mode="after")
    def _ready_needs_the_view(self) -> SnapshotV4:
        # The schema requires the keys on a ready snapshot (``current``/``previous`` may be null off the cursor).
        if self.status == "ready":
            missing = {"current", "prerequisites", "previous"} - self.model_fields_set
            if missing:
                raise PydanticCustomError(
                    "ready_without_view",
                    "a ready snapshot needs current, prerequisites and previous",
                )
        return self


class SnapshotChecker:
    """Validates ``metadata.deeptutor.mastery_snapshot``; returns ``path: code`` strings (empty = valid)."""

    @staticmethod
    def raw(metadata: Any) -> Any:
        deeptutor = metadata.get("deeptutor") if isinstance(metadata, dict) else None
        return deeptutor.get("mastery_snapshot") if isinstance(deeptutor, dict) else None

    @classmethod
    def errors(cls, metadata: Any) -> list[str]:
        raw = cls.raw(metadata)
        if raw is None:
            return []
        return cls.snapshot_errors(raw)

    @classmethod
    def snapshot_errors(cls, raw: Any) -> list[str]:
        if not isinstance(raw, dict):
            return ["mastery_snapshot: not_an_object"]
        try:
            snapshot = SnapshotV4.model_validate(raw)
        except ValidationError as exc:
            return [
                f"mastery_snapshot.{'.'.join(str(p) for p in e['loc'])}: {e['type']}"
                for e in exc.errors()
            ]
        return cls.view_errors(snapshot)

    @staticmethod
    def view_errors(snapshot: SnapshotV4) -> list[str]:
        """Rules the JSON Schema cannot express: each point appears once across the view."""
        errors: list[str] = []
        ids = [p.kp_id for p in snapshot.prerequisites]
        if len(set(ids)) != len(ids):
            errors.append("mastery_snapshot.prerequisites: duplicate_id")
        if snapshot.current is not None:
            if snapshot.current.kp_id in ids:
                errors.append("mastery_snapshot.prerequisites: contains_current")
            if snapshot.previous is not None and snapshot.previous.kp_id == snapshot.current.kp_id:
                errors.append("mastery_snapshot.previous: is_current")
        return errors

    @classmethod
    def parse(cls, raw: Any) -> SnapshotV4 | None:
        """The validated snapshot, or ``None`` when absent or invalid (the service edge already failed the turn)."""
        if not isinstance(raw, dict) or cls.snapshot_errors(raw):
            return None
        return SnapshotV4.model_validate(raw)
