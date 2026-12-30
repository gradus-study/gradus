"""On-demand learner-record detail contract, authorized by the current turn grant."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

LEARNER_RECORD_DETAIL_V1 = "dt.learner_record_detail.v1"
RecordRef = Annotated[StrictStr, Field(pattern=r"^[mstc]\d{1,3}$", min_length=2, max_length=4)]
DateText = Annotated[StrictStr, Field(max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$")]
Text = Annotated[StrictStr, Field(min_length=1, max_length=4000)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LearnerRecordDetailRequest(_Closed):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "allOf": [
                {
                    "if": {"required": ["page"]},
                    "then": {"properties": {"ref": {"pattern": r"^c\d{1,3}$"}}},
                }
            ]
        },
    )

    schema_version: Literal["dt.learner_record_detail.v1"]
    grant: Annotated[StrictStr, Field(min_length=1)]
    ref: RecordRef
    page: Annotated[StrictInt, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def page_is_for_conversations(self) -> LearnerRecordDetailRequest:
        if self.page is not None and not self.ref.startswith("c"):
            raise ValueError("page is only available for conversation refs")
        return self


class MasteryEvidence(_Closed):
    conversation_ref: RecordRef
    conversation_title: Annotated[StrictStr, Field(min_length=1, max_length=200)]
    turn: Annotated[StrictInt, Field(ge=1, le=10000)]
    learner_quote: Text
    judged_at: DateText


class MasteryConditionDetail(_Closed):
    condition_id: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    text: Text
    attainment: Literal["met_independently", "met_with_help", "not_met", "no_evidence"]
    evidence: list[MasteryEvidence] = Field(max_length=100)


class MasteryDetail(_Closed):
    kind: Literal["mastery"]
    ref: RecordRef
    conditions: list[MasteryConditionDetail] = Field(max_length=30)


class TraitEvidence(_Closed):
    conversation_ref: RecordRef
    conversation_title: Annotated[StrictStr, Field(min_length=1, max_length=200)]
    turn: Annotated[StrictInt, Field(ge=1, le=10000)]
    date: DateText
    learner_quote: Text


class TraitDetail(_Closed):
    kind: Literal["trait"]
    ref: RecordRef
    situation: Text
    ineffective_boundary: Text
    effective_approach: Text
    how_to_use: Text
    alternative_explanations: list[Text] = Field(max_length=10)
    future_check: Text
    evidence: list[TraitEvidence] = Field(max_length=100)


class ConversationTurn(_Closed):
    turn: Annotated[StrictInt, Field(ge=1, le=10000)]
    date: DateText
    learner_quote: Text
    tutor_reply_summary: Annotated[StrictStr, Field(min_length=1, max_length=1000)]


class ConversationDetail(_Closed):
    kind: Literal["conversation"]
    ref: RecordRef
    page: Annotated[StrictInt, Field(ge=1)]
    has_more: bool
    turns: list[ConversationTurn] = Field(max_length=20)


class LearnerRecordDetailResponse(_Closed):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"outcome": {"const": "ok"}}, "required": ["outcome"]},
                    "then": {
                        "required": ["detail"],
                        "properties": {"detail": {"not": {"type": "null"}}},
                    },
                },
                {
                    "if": {
                        "properties": {"outcome": {"const": "not_found"}},
                        "required": ["outcome"],
                    },
                    "then": {"properties": {"detail": False}},
                },
            ]
        },
    )

    schema_version: Literal["dt.learner_record_detail.v1"]
    outcome: Literal["ok", "not_found"]
    detail: MasteryDetail | TraitDetail | ConversationDetail | None = None

    @model_validator(mode="after")
    def outcome_matches_detail(self) -> LearnerRecordDetailResponse:
        if (self.outcome == "ok") != (self.detail is not None):
            raise ValueError("ok requires detail and not_found forbids it")
        return self
