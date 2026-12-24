"""Academic fact contracts served to the tutor.

``deeptutor.mastery_snapshot.v3`` is attached to every mastery turn (``MasterySnapshotBuilder``) and
``dt.learning_record.v1`` is served at ``POST /internal/tm/learning/record``. Model docstrings and titles are
part of the published schemas.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import MasteryOpenQuestion, NotationItem

MASTERY_SNAPSHOT_V3 = "deeptutor.mastery_snapshot.v3"
LEARNING_RECORD_V1 = "dt.learning_record.v1"

ExplanationState = Literal["not_started", "in_progress", "explained", "explained_qa_only"]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LearningRecordTurn(_Closed):
    """One explanation turn; summaries are facts, not instructions for the next turn."""

    turn_id: str
    session_id: str
    at: float = Field(allow_inf_nan=False, description="Unix seconds.")
    relation: Literal["teach", "qa"]
    coverage: Literal["partial", "complete"]
    learner_said: str = Field(description="One-sentence summary of what the learner said.")
    taught: str = Field(description="One-sentence summary of what was explained.")


class MasteryFact(_Closed):
    """Measured mastery only; untested means no scored attempt, not failure."""

    level: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None
    status: Literal["untested", "learning", "mastered"]


class SnapshotPrerequisite(_Closed):
    kp_id: str
    name: str
    learning_objective: str | None
    explanation_state: ExplanationState
    mastery: MasteryFact


class SnapshotCurrent(SnapshotPrerequisite):
    recent_turns: list[LearningRecordTurn] = Field(
        max_length=5, description="At most five most recent explanation turns, oldest first."
    )


class SnapshotPrevious(_Closed):
    """The knowledge point taught before the current one, not the preceding outline node."""

    kp_id: str
    name: str
    learning_objective: str | None
    last_turn: LearningRecordTurn | None


_READY_FIELDS = ("current", "prerequisites", "previous")


class MasterySnapshotV3(_Closed):
    """Academic facts for one turn, never teaching tiers; attached to the turn request."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"status": {"const": "ready"}}, "required": ["status"]},
                    "then": {"required": list(_READY_FIELDS)},
                }
            ]
        },
    )

    schema_: Literal["deeptutor.mastery_snapshot.v3"] = Field(alias="schema")
    path_id: str
    path_revision: int | None = None
    status: Literal["ready", "unavailable"]
    current: SnapshotCurrent | None = None
    prerequisites: list[SnapshotPrerequisite] = Field(default_factory=list, max_length=8)
    previous: SnapshotPrevious | None = None
    module_id: str | None = Field(
        default=None, description="Current point's module; null without a cursor."
    )
    module_title: str | None = Field(default=None, description="Current point's module title.")
    notation: list[NotationItem] | None = Field(default=None, max_length=60)
    open_question: MasteryOpenQuestion | None = None
    last_attempt: dict[str, Any] | None = None
    review_due: list[dict[str, Any]] | None = Field(default=None, max_length=16)

    @model_validator(mode="before")
    @classmethod
    def _ready_has_view(cls, value: Any) -> Any:
        # An unavailable snapshot may carry only its envelope; require an explicit view when ready.
        if isinstance(value, dict) and value.get("status") == "ready":
            if any(field not in value for field in _READY_FIELDS):
                raise ValueError("a ready snapshot requires current, prerequisites and previous")
        return value


class LearningRecordExplanationTurn(LearningRecordTurn):
    kind: Literal["explanation_turn"]


class LearningRecordAttempt(_Closed):
    kind: Literal["attempt"]
    turn_id: str
    session_id: str
    at: float = Field(allow_inf_nan=False, description="Unix seconds.")
    question_id: str
    result: Literal["correct", "incorrect", "partial"]
    scored: bool


LearningRecordEntry = Annotated[
    LearningRecordExplanationTurn | LearningRecordAttempt, Field(discriminator="kind")
]


class LearningRecordRequest(_Closed):
    """Read-only query; owner, workspace and turn authorization come from the per-turn grant."""

    schema_version: Literal["dt.learning_record.v1"]
    grant: str
    kp_id: str
    limit: int = Field(default=20, ge=1, le=50)


class LearningRecordResponse(_Closed):
    schema_version: Literal["dt.learning_record.v1"]
    kp_id: str
    entries: list[LearningRecordEntry] = Field(
        max_length=50, description="Newest first; at most the request's limit."
    )
