"""Per-turn learner-record summary supplied to the tutor planner."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

LEARNER_RECORD_V1 = "deeptutor.learner_record.v1"


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


RecordRef = Annotated[StrictStr, Field(pattern=r"^[mstc]\d{1,3}$", min_length=2, max_length=4)]
ShortText = Annotated[StrictStr, Field(min_length=1, max_length=1000)]
DateText = Annotated[StrictStr, Field(max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$")]
Attainment = Literal["met_independently", "met_with_help", "not_met", "no_evidence"]
MasteryStatus = Literal["unassessed", "not_mastered", "partial", "mastered"]


class RecordCondition(_Closed):
    condition_id: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    text: ShortText
    attainment: Attainment
    evidence_count: Annotated[StrictInt, Field(ge=0, le=10000)]
    last_date: DateText | None


class UnresolvedMisconception(_Closed):
    text: ShortText
    date: DateText


class MasterySummary(_Closed):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "properties": {"scope": {"const": "related"}},
                        "required": ["scope"],
                    },
                    "then": {
                        "properties": {
                            "conditions": {"minItems": 1, "maxItems": 1},
                            "is_reference_only": {"const": True},
                        }
                    },
                },
                {
                    "if": {
                        "properties": {"scope": {"enum": ["current", "prerequisite", "previous"]}},
                        "required": ["scope"],
                    },
                    "then": {"properties": {"is_reference_only": {"type": "null"}}},
                },
            ]
        },
    )

    ref: RecordRef
    scope: Literal["current", "prerequisite", "previous", "related"]
    course_name: Annotated[StrictStr, Field(max_length=160)] | None
    knowledge_point_name: Annotated[StrictStr, Field(min_length=1, max_length=160)]
    status: MasteryStatus
    conditions: list[RecordCondition] = Field(max_length=30)
    unresolved_misconceptions: list[UnresolvedMisconception] = Field(max_length=20)
    is_reference_only: Literal[True] | None = None


class SelfReport(_Closed):
    ref: RecordRef
    text: ShortText
    source: Annotated[StrictStr, Field(min_length=1, max_length=160)]
    date: DateText
    provenance: Literal["learner_self_report"] = "learner_self_report"
    is_evidence: Literal[False] = False


class TraitSummary(_Closed):
    ref: RecordRef
    situation: ShortText
    how_to_use: ShortText
    confidence: Literal["confirmed", "weak"]


class ConversationSummary(_Closed):
    ref: RecordRef
    date: DateText
    course_name: Annotated[StrictStr, Field(max_length=160)] | None
    title: Annotated[StrictStr, Field(min_length=1, max_length=200)]
    turn_count: Annotated[StrictInt, Field(ge=1, le=10000)]


class LearnerRecordV1(_Closed):
    schema_: Literal["deeptutor.learner_record.v1"] = Field(alias="schema")
    mastery: list[MasterySummary] = Field(
        max_length=16,
        json_schema_extra={
            "allOf": [
                {
                    "contains": {
                        "type": "object",
                        "properties": {"scope": {"const": scope}},
                        "required": ["scope"],
                    },
                    "minContains": 0,
                    "maxContains": maximum,
                }
                for scope, maximum in (
                    ("current", 1),
                    ("prerequisite", 8),
                    ("previous", 1),
                    ("related", 3),
                )
            ]
        },
    )
    self_reports: list[SelfReport] = Field(max_length=30)
    # Learning traits are never trimmed by the learner-record budget.
    traits: list[TraitSummary]
    conversations: list[ConversationSummary] = Field(max_length=5)
    truncated: bool

    @model_validator(mode="after")
    def rows_match_scopes(self) -> LearnerRecordV1:
        scopes = [row.scope for row in self.mastery]
        if (
            scopes.count("current") > 1
            or scopes.count("previous") > 1
            or scopes.count("prerequisite") > 8
        ):
            raise ValueError("mastery has at most one current/previous and eight prerequisites")
        related = [row for row in self.mastery if row.scope == "related"]
        if len(related) > 3:
            raise ValueError("at most three related conditions are allowed")
        if any(row.is_reference_only is not True or len(row.conditions) != 1 for row in related):
            raise ValueError("related rows have one condition and are marked reference-only")
        if any(row.is_reference_only is not None for row in self.mastery if row.scope != "related"):
            raise ValueError("only related mastery rows may carry the reference-only marker")
        refs = [
            row.ref
            for rows in (self.mastery, self.self_reports, self.traits, self.conversations)
            for row in rows
        ]
        if len(refs) != len(set(refs)):
            raise ValueError("record refs are unique within the turn")
        return self
