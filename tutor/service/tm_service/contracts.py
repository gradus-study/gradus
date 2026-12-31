"""HTTP schema export and compatibility names for plugin-owned academic models.

The learning-event model lives in ``plugin/tm/services/academic_contracts.py``.
The edge loads that dependency-free module by path, as it already does for moves
and blueprint, without importing the Pipe package.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictStr, model_validator
from pydantic.json_schema import models_json_schema

from .schemas import SourcesEventData, StreamEvent, TurnPointsData, TurnRequest

_path = Path(__file__).resolve().parents[2] / "plugin/tm/services/academic_contracts.py"
_spec = importlib.util.spec_from_file_location("_tm_academic_contracts", _path)
assert _spec is not None and _spec.loader is not None, _path
_models = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _models
_spec.loader.exec_module(_models)

PluginModules = _models.PluginModules
JSON_SCHEMA_DIALECT = _models.JSON_SCHEMA_DIALECT
LEARNING_EVENT_SCHEMA = _models.LEARNING_EVENT_SCHEMA
MAX_EVENTS_PER_TURN = _models.MAX_EVENTS_PER_TURN
MOVE_VOCAB_VERSION = _models.MOVE_VOCAB_VERSION
LearningEvent = _models.LearningEvent
_BLUEPRINT = PluginModules.blueprint()


def __getattr__(name: str) -> Any:
    """Preserve the edge's existing public type/constant imports without copies."""
    if not name.startswith("_"):
        return getattr(_models, name)
    raise AttributeError(name)


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class StatusData(_Open):
    description: str
    stage: Literal["progress_review", "planning", "retrieval", "writing", "review", "output"]
    done: bool = False


class ContentData(_Open):
    content: str


class ErrorData(_Open):
    code: str
    message: str


class DoneData(_Open):
    session_id: str
    turn_id: str


class HandoffData(BaseModel):
    """What the student asks for, in the tutor's words. It is reference for academic affairs, not an
    instruction: the conversation itself decides. No kind of task is named.
    """

    model_config = ConfigDict(extra="forbid")

    request: StrictStr = Field(min_length=1, max_length=800, pattern=r"\S")


_DATA_MODEL_FOR_TYPE = {
    "status": "StatusData",
    "content": "ContentData",
    "error": "ErrorData",
    "done": "DoneData",
    "learning_event": "LearningEvent",
    "sources": "SourcesEventData",
    "turn_points": "TurnPointsData",
    "handoff": "HandoffData",
}


class StreamEventEnvelope(StreamEvent):
    """One NDJSON line of the ``POST /v1/turns`` response: ``{"type", "data"}``; ``data`` is typed per ``type``."""

    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"type": {"const": kind}}, "required": ["type"]},
                    "then": {"properties": {"data": {"$ref": f"#/$defs/{model}"}}},
                }
                for kind, model in _DATA_MODEL_FOR_TYPE.items()
            ]
        }
    )


#: What a turn may still report before it is handed over. The other stages speak of writing an
#: explanation, which this turn will not contain.
HANDOFF_STAGES = ("progress_review", "planning", "retrieval")


def _type_is(kind: str) -> Dict[str, Any]:
    return {"type": "object", "properties": {"type": {"const": kind}}, "required": ["type"]}


class TurnEvents(RootModel[List[StreamEventEnvelope]]):
    """All lines of one finished response, in order. Only a turn with a ``handoff`` is restricted here:
    status lines, then one ``handoff``, then ``done`` as the last line, and nothing else.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "if": {"contains": _type_is("handoff")},
            "then": {
                "allOf": [
                    {"contains": _type_is(kind), "minContains": 1, "maxContains": 1}
                    for kind in ("handoff", "done")
                ],
                "items": {
                    "properties": {"type": {"enum": ["status", "handoff", "done"]}},
                    "if": _type_is("status"),
                    "then": {
                        "properties": {
                            "data": {"properties": {"stage": {"enum": list(HANDOFF_STAGES)}}}
                        }
                    },
                },
            },
        }
    )

    @model_validator(mode="after")
    def _only_a_handoff(self) -> "TurnEvents":
        types = [event.type for event in self.root]
        if "handoff" not in types:
            return self
        if types[-2:] != ["handoff", "done"] or set(types[:-2]) - {"status"}:
            raise ValueError("a handed-over turn is status lines, one handoff, then done")
        if any(
            StatusData.model_validate(event.data).stage not in HANDOFF_STAGES
            for event in self.root[:-2]
        ):
            raise ValueError("a handed-over turn reports no stage of writing an explanation")
        HandoffData.model_validate(self.root[-2].data)
        DoneData.model_validate(self.root[-1].data)
        return self


def _schema_document(
    name: str, title: str, models: Dict[str, type], extra_defs: Optional[List[type]] = None
) -> Dict[str, Any]:
    """``$defs`` document for ``models`` (``{role: model}``) and any ``extra_defs`` models."""
    members = list(models.values()) + list(extra_defs or [])
    _, defs = models_json_schema(
        [(m, "validation") for m in members], ref_template="#/$defs/{model}"
    )
    document: Dict[str, Any] = {
        "$schema": JSON_SCHEMA_DIALECT,
        "$id": f"urn:gradus:contract:{name}",
        "title": title,
        "x-roles": {role: model.__name__ for role, model in models.items()},
    }
    document.update(defs)
    # Annotations that schema keywords cannot express; status lives in CONTRACTS.md.
    comments = {
        "tm.turn_request.v10": "Saved learner information includes the per-turn learner_record summary; it is planner-only. Uniqueness and order of attachments and earlier_turns, and what reply_index names, require producer/receiver validation.",
        "tm.learning_event.v6": "Standard JSON Schema cannot compare arbitrary instance values: x-turn-focus semantic rules require producer/receiver validation. See CONTRACTS.md.",
        "tm.stream_event.v11": "Embeds tm.learning_event.v6 verbatim; status.stage is required, because receivers never infer it from the description; content event text follows tm.presentation.v2. turn_points is for storage only and must never reach the student; its size limit of 32 KiB requires producer/receiver validation. Role turn holds the rules for a turn that is handed to academic affairs; JSON Schema cannot express the order of its lines, which requires producer/receiver validation. See CONTRACTS.md.",
    }
    if name in comments:
        document["$comment"] = comments[name]
    return document


def build_schema_documents() -> Dict[str, Dict[str, Any]]:
    """``{file name: schema document}`` for every contract the tutor provides."""
    return {
        "tm.turn_request.v10.json": _schema_document(
            "tm.turn_request.v10", "Turn request", {"request": TurnRequest}
        ),
        "tm.blueprint.v2.json": _schema_document(
            "tm.blueprint.v2", "Single-turn planner blueprint", {"blueprint": _BLUEPRINT.Blueprint}
        ),
        "tm.stream_event.v11.json": _schema_document(
            "tm.stream_event.v11",
            "Stream event envelope",
            {"event": StreamEventEnvelope, "turn": TurnEvents},
            [
                StatusData,
                ContentData,
                ErrorData,
                DoneData,
                LearningEvent,
                SourcesEventData,
                TurnPointsData,
                HandoffData,
            ],
        ),
        "tm.learning_event.v6.json": _schema_document(
            LEARNING_EVENT_SCHEMA, "learning_event data", {"event": LearningEvent}
        ),
    }


def canonical_schema(value: Any) -> Any:
    """Canonical form for drift checks: ``title`` strings (a pydantic generator cosmetic) are removed.

    JSON objects compare equal regardless of key order, so comparing the canonical values is enough.
    """
    if isinstance(value, dict):
        return {
            k: canonical_schema(v)
            for k, v in value.items()
            if not (k == "title" and isinstance(v, str))
        }
    if isinstance(value, list):
        return [canonical_schema(v) for v in value]
    return value


def render_schema(document: Dict[str, Any]) -> str:
    """The exact text of a schema file."""
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
