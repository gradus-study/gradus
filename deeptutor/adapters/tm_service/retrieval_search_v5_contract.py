"""Served text-search v5 models; class docstrings and field descriptions are part of the schema."""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import RetrievalSourceItem
from .retrieval_service import SearchRequestFields

SEARCH_V5_SCHEMA_VERSION = "dt.retrieval_search.v5"
REASONS = {
    "results": ("retrieved",),
    "weak": ("low_match", "no_sources", "no_more_sources", "match_unmeasured"),
    "unavailable": (
        "search_timeout",
        "index_unavailable",
        "search_failed",
        "dependency_unavailable",
        "configuration_unavailable",
    ),
}
_MEASURED_MATCH = {
    "type": "object",
    "required": ["score"],
    "properties": {"score": {"type": "number", "minimum": 0, "maximum": 1}},
}
_OUTCOME_CONSTRAINTS = {
    "allOf": [
        {
            "if": {"properties": {"outcome": {"const": outcome}}, "required": ["outcome"]},
            "then": {"properties": {"reason_code": {"enum": list(reasons)}}},
        }
        for outcome, reasons in REASONS.items()
    ]
    + [
        {
            "if": {"properties": {"outcome": {"const": "results"}}, "required": ["outcome"]},
            "then": {"properties": {"sources": {"minItems": 1, "contains": _MEASURED_MATCH}}},
        },
        {
            "if": {
                "properties": {"reason_code": {"const": "low_match"}},
                "required": ["reason_code"],
            },
            "then": {"properties": {"sources": {"contains": _MEASURED_MATCH}}},
        },
        {
            "if": {
                "properties": {"reason_code": {"enum": ["no_sources", "no_more_sources"]}},
                "required": ["reason_code"],
            },
            "then": {"properties": {"sources": {"maxItems": 0}}},
        },
        {
            "if": {
                "properties": {"reason_code": {"enum": ["low_match", "match_unmeasured"]}},
                "required": ["reason_code"],
            },
            "then": {"properties": {"sources": {"minItems": 1}}},
        },
        {
            "if": {
                "properties": {"reason_code": {"const": "match_unmeasured"}},
                "required": ["reason_code"],
            },
            "then": {"properties": {"notes": {"minItems": 1}}},
        },
        {
            "if": {
                "properties": {"outcome": {"const": "unavailable"}},
                "required": ["outcome"],
            },
            "then": {
                "properties": {
                    "sources": {"maxItems": 0},
                    "notes": {"minItems": 1},
                }
            },
        },
    ]
}


_SCOPE_IS_FOR_REFERENCES = {
    "allOf": [
        {
            "if": {
                "properties": {"material_kind": {"const": "from_student"}},
                "required": ["material_kind"],
            },
            "then": {"properties": {"scope": {"type": "null"}}},
        }
    ]
}


class RetrievalSearchV5Request(SearchRequestFields):
    """Search request. It says which kind of material is wanted; where to look is up to the evidence
    context.

    ``grant`` proves who the student is and which shared libraries the turn may use. The libraries
    the student owns are looked up when they are needed and are not named in ``kb_names``.
    """

    model_config = ConfigDict(extra="forbid", json_schema_extra=_SCOPE_IS_FOR_REFERENCES)

    schema_version: Literal["dt.retrieval_search.v5"]
    material_kind: Literal["from_student", "reference"] = Field(
        description=(
            "from_student: what the student has and wants to discuss, such as the wording of a "
            "question, a rule in a lab guide or their own notes. What they sent in this conversation "
            "is searched first, and their other materials only if it has no match (own_material); "
            "shared books and the web never are. reference: definitions, theorems, worked solutions, derivations and "
            "figures, from shared books and the student's own materials together. A scope limits references only and is invalid with from_student."
        ),
    )

    @model_validator(mode="after")
    def _scope_is_for_references(self) -> RetrievalSearchV5Request:
        if self.material_kind == "from_student" and self.scope is not None:
            raise ValueError("a scope limits references, not what the student has")
        return self


class RetrievalSearchV5Response(BaseModel):
    """Text-search outcome and candidates; figure status is independent of this outcome.

    ``no_sources``: nothing matched. ``no_more_sources``: all that matched is in the request's
    ``exclude_chunk_ids``, so the same request again brings nothing new, though other words may; it is not
    sent when the search of a library failed.
    """

    model_config = ConfigDict(extra="forbid", json_schema_extra=_OUTCOME_CONSTRAINTS)

    schema_version: Literal["dt.retrieval_search.v5"]
    outcome: Literal["results", "weak", "unavailable"]
    reason_code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    notes: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=1000)]], Field(max_length=32)
    ]
    sources: list[RetrievalSourceItem]
    query: str | None = None
    requested_top_k: int | None = None
    returned_count: int | None = None
    figures: list[dict[str, Any]] | None = None
    figure_candidates_count: int | None = None
    scope_applied: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_boolean_scores(cls, value: Any) -> Any:
        # JSON Schema numbers exclude booleans; Pydantic's float coercion must not admit them.
        if isinstance(value, dict):
            for source in value.get("sources") or ():
                if isinstance(source, dict) and isinstance(source.get("score"), bool):
                    raise ValueError("a match score must be numeric, not boolean")
        return value

    @model_validator(mode="after")
    def _outcome_invariants(self) -> RetrievalSearchV5Response:
        if self.reason_code not in REASONS[self.outcome]:
            raise ValueError("reason_code does not belong to outcome")
        if (self.outcome == "results" or self.reason_code == "low_match") and not any(
            source.score is not None and math.isfinite(source.score) and 0 <= source.score <= 1
            for source in self.sources
        ):
            raise ValueError(
                "results and low_match require a returned source with a measured match"
            )
        if self.reason_code in {"no_sources", "no_more_sources"} and self.sources:
            raise ValueError("no_sources and no_more_sources require empty sources")
        if self.reason_code in {"low_match", "match_unmeasured"} and not self.sources:
            raise ValueError("low_match and match_unmeasured require returned candidates")
        if self.outcome == "unavailable" and self.sources:
            raise ValueError("unavailable cannot return text sources")
        if (
            self.outcome == "unavailable" or self.reason_code == "match_unmeasured"
        ) and not self.notes:
            raise ValueError("unavailable and match_unmeasured require a factual note")
        return self
