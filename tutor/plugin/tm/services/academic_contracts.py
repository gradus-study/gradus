"""Plugin-owned validation models for academic outputs, independent of HTTP.

The service re-exports these definitions when it publishes the ``practice_request`` and
``learning_event`` schemas, so plugin callers validate data without importing the HTTP edge.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Union, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator
from typing_extensions import Annotated

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
LEARNING_EVENT_SCHEMA = "tm.learning_event.v3"

# Identity and timing belong to the HTTP edge, not to pipe-produced event data.
PIPE_KEYS = ("event_type", "phase", "move", "move_subtype", "kp_id", "payload")
PAYLOAD_KEYS_BY_TYPE = {
    "move_executed": frozenset({"kind", "source", "difficulty"}),
    "validator_result": frozenset({
        "validator", "outcome", "passed", "attempt_index", "failure_codes", "candidate_moves", "kind", "source",
        "reason", "signal_source", "final_move",
    }),
    "hint_given": frozenset({"exercise_ids", "document_key", "chapter_key", "kind", "source",
                             "hint_level", "reason", "question_id"}),
    "notation_introduced": frozenset({
        "notation_kind", "symbol", "meaning", "term_zh", "term_en", "norm_key",
    }),
    #: Only turn_focus carries per-point reports and navigation.
    "turn_focus": frozenset({"points", "navigation"}),
}
PRACTICE_ANSWER_KEYS = frozenset(
    {"expected_answer", "answer", "answers", "accepted_answers", "explanation", "correct"}
)


def carries_practice_answer(value: Any) -> bool:
    """Reject answer-bearing keys at any nesting depth on the practice channel."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = str(key).strip().lower()
            if name in PRACTICE_ANSWER_KEYS or name.startswith("correct_"):
                return True
            if carries_practice_answer(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(carries_practice_answer(item) for item in value)
    return False


def learning_event_wire(
    data: Any, *, session_id: str, turn_id: str, course_id: str, seq: int, created_at: float,
) -> Dict[str, Any]:
    """Validate pipe data with edge-supplied identity; return the existing wire shape.

    Unknown data keys are ignored, as at the relay; callers needing data-only input
    must reject envelope keys before calling. No persistence or event emission.
    """
    if not isinstance(data, Mapping):
        raise ValueError("learning_event data must be an object")
    envelope: Dict[str, Any] = {
        "schema": LEARNING_EVENT_SCHEMA, "session_id": session_id, "turn_id": turn_id,
        "course_id": course_id, "seq": seq, "move_vocab_version": MOVE_VOCAB_VERSION,
        "created_at": created_at,
    }
    for key in PIPE_KEYS:
        # turn_focus.kp_id is required and its null is the explicit off-syllabus fact,
        # so unlike every other optional key it survives a None value.
        if key in data and (data[key] is not None
                            or (key == "kp_id" and data.get("event_type") == "turn_focus")):
            envelope[key] = data[key]
    payload = envelope.get("payload")
    if payload is not None:
        if not isinstance(payload, Mapping):
            raise ValueError("payload must be an object")
        allowed = PAYLOAD_KEYS_BY_TYPE.get(str(envelope.get("event_type")), PAYLOAD_KEYS_BY_TYPE["move_executed"])
        extra = sorted(str(k) for k in payload if k not in allowed)
        if extra:
            raise ValueError(f"payload keys not allowed: {extra}")
    model = LearningEvent.model_validate(envelope)
    if model.event_type == "move_executed" and not model.move:
        raise ValueError("move_executed needs a non-empty move")
    wire = model.model_dump(by_alias=True, exclude_none=True, exclude_unset=True)
    if model.event_type == "turn_focus":
        wire["kp_id"] = model.kp_id
    return wire


class PluginModules:
    """Dependency-free ``plugin/tm/services`` modules, loaded by path (importing the ``tm`` package would pull in
    the whole pipe)."""

    SERVICES = Path(__file__).resolve().parent

    @classmethod
    def load(cls, file_name: str, module_name: str) -> Any:
        path = cls.SERVICES / file_name
        spec = importlib.util.spec_from_file_location(module_name, path)
        assert spec is not None and spec.loader is not None, path
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # pydantic resolves forward references through ``sys.modules``
        spec.loader.exec_module(module)
        return module

    @classmethod
    def moves(cls) -> Any:
        """The teaching-move vocabulary module (``moves.py`` has no dependencies)."""
        return cls.load("moves.py", "_tm_moves_vocab")

    @classmethod
    def blueprint(cls) -> Any:
        """The ``tm.blueprint.v2`` models (``blueprint.py`` imports only pydantic)."""
        return cls.load("blueprint.py", "_tm_blueprint_models")


_MOVES = PluginModules.moves()
MOVE_VOCAB_VERSION: str = _MOVES.MOVE_VOCAB_VERSION
#: Published as ``x-move-vocab`` on ``LearningEvent``: an annotation only, never used for validation.
#: ``d44.v1`` stays next to the current ``d44.v2`` so consumers can still read stored events; new events
#: name ``MOVE_VOCAB_VERSION`` (``d44.v2``).
MOVE_VOCAB: Dict[str, Any] = {
    version: {
        "moves": dict(moves),
        "move_subtypes": {move: list(values) for move, values in _MOVES.MOVE_SUBTYPES.items()},
    }
    for version, moves in _MOVES.MOVE_VOCAB_VERSIONS.items()
}
#: Published as ``x-validator-codes`` on ``LearningEvent`` (annotation only): the d45.v2 failure codes.
VALIDATOR_CODES: Dict[str, Any] = {_MOVES.VALIDATOR_VERSION: {"codes": list(_MOVES.VALIDATOR_CODES)}}

# ---- learning_event: one report per knowledge point ----------------------------------------------------

#: The event types a stream may carry.
TmEventType = Literal[
    "move_executed",
    "validator_result",
    "hint_given",
    "notation_introduced",
    "turn_focus",
]
Phase = Literal["forethought", "performance", "reflection", ""]
TM_EVENT_TYPES = get_args(TmEventType)
PHASES = get_args(Phase)

#: Published as ``x-turn-focus`` for the receiver's constant comparison.
TURN_FOCUS_RELATIONS = ("teach", "qa")
TURN_FOCUS_COVERAGES = ("partial", "complete")
MAX_FOCUS_POINTS = 4
TURN_FOCUS_NAVIGATIONS = ("continue", "next", "return", "new_topic", "none")
TURN_FOCUS_MOVING_NAVIGATIONS = TURN_FOCUS_NAVIGATIONS[:-1]

MAX_EVENTS_PER_TURN = 64
MAX_PAYLOAD_BYTES = 8 * 1024
MAX_STRING_CHARS = 2000
MAX_MOVE_CHARS = 64
MAX_CODE_CHARS = 64
MAX_ID_CHARS = 128
#: Notation fields: free text, 200 code points; ``norm_key`` has 10 extra code points of headroom.
MAX_NOTATION_TEXT_CHARS = 200
MAX_NORM_KEY_CHARS = 210
#: TM sequence numbers live below this value; DT-produced events of a turn are numbered from it upwards.
DT_SEQ_BASE = 1_000_000
MIN_INT = -(2**31)
MAX_INT = 2**31 - 1
MAX_CODES = 16
#: ``exercise_ids``: question bank item ids an ``answer_shown`` event names.
MAX_EXERCISE_IDS = 32
CODE_PATTERN = r"^[A-Za-z0-9_:.\-/]{1,128}$"
MOVE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_:.\-/]*$"
#: Answer or assistant-text keys: never allowed in a payload (the receiving side drops them).
DENIED_PAYLOAD_KEY_PATTERN = (
    r"^(content|reply|assistant|answer|answers|accepted_answers|explanation|expected_answer|correct|correct_.*)$"
)

Code = Annotated[StrictStr, Field(pattern=CODE_PATTERN, max_length=MAX_CODE_CHARS)]
Ident = Annotated[StrictStr, Field(pattern=CODE_PATTERN, max_length=MAX_ID_CHARS)]
#: A knowledge-base document key: no whitespace or control characters, at most 256 characters.
DocumentKey = Annotated[StrictStr, Field(pattern=r"^[^\s\x00-\x1f\x7f]{1,256}$", max_length=256)]
NotationText = Annotated[StrictStr, Field(max_length=MAX_NOTATION_TEXT_CHARS)]
NotationKind = Literal["symbol", "term"]
Int32 = Annotated[StrictInt, Field(ge=MIN_INT, le=MAX_INT)]


POINTS_DESCRIPTION = (
    "Zero to four knowledge points; kp_id must be unique across items, even when other fields differ. "
    "Empty means off-syllabus. Property uniqueness requires semantic validation; uniqueItems alone only rejects identical objects."
)
SUMMARY_NOT = {"not": {"pattern": r"[\r\n\u0085\u2028\u2029]"}}


class TurnFocusPoint(BaseModel):
    """One knowledge point touched this turn. kp_id is one of this turn's snapshot candidates (including the current cursor id when the snapshot was truncated), never a name match. Coverage is judged against the point's learning objective through this turn, not learner mastery. Both summaries are plain single sentences in the learner's language, without Markdown or newlines."""

    model_config = ConfigDict(extra="forbid")
    kp_id: Ident
    relation: Literal["teach", "qa"]
    coverage: Literal["partial", "complete"]
    learner_said: StrictStr = Field(
        min_length=1, max_length=120, json_schema_extra=SUMMARY_NOT,
        description="What the learner said: one plain sentence in the learner's language.")
    taught: StrictStr = Field(
        min_length=1, max_length=200, json_schema_extra=SUMMARY_NOT,
        description="What was taught: one plain sentence in the learner's language.")

    @model_validator(mode="after")
    def _plain_summaries(self) -> "TurnFocusPoint":
        # Sentence/language/truthfulness are planner obligations, not punctuation heuristics.
        for text in (self.learner_said, self.taught):
            if not text.strip() or re.search(r"[\r\n\u0085\u2028\u2029]", text):
                raise ValueError("focus_summary_invalid")
        return self


FocusPoints = Annotated[List[TurnFocusPoint], Field(
    min_length=0, max_length=MAX_FOCUS_POINTS, description=POINTS_DESCRIPTION,
    json_schema_extra={"uniqueItems": True})]


class LearningEventPayload(BaseModel):
    """The payload whitelist: every key has a fixed value kind; other keys are dropped by the receiver."""

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "propertyNames": {"not": {"pattern": DENIED_PAYLOAD_KEY_PATTERN}},
            "description": (
                f"At most {MAX_PAYLOAD_BYTES} bytes of UTF-8 JSON. Only the keys of the event's own type are kept by the\n"
                "relay and the receiver; ``points`` and ``navigation`` are accepted only on ``turn_focus``.\n"
                "The per-item limits keep a four-item plain-text payload under this limit; the byte limit still applies."
            ),
        },
    )

    question_id: Optional[Ident] = None
    reason: Optional[Code] = None
    difficulty: Optional[Code] = None
    source: Optional[Code] = None
    kind: Optional[Code] = None
    signal_source: Optional[Code] = None
    #: Per-point content facts and learner navigation intent, only on turn_focus.
    points: Optional[FocusPoints] = None
    navigation: Optional[Literal["continue", "next", "return", "new_topic", "none"]] = None
    #: ``validator_result``: the production move the turn's last step uses when the mastery tier set one.
    final_move: Optional[Literal["complete_step", "near_transfer"]] = None
    #: ``notation_introduced``: a free string such as ``sym:A^{\mathrmH}`` (braces and
    #: backslashes are legal); the tutor computes it, the receiver recomputes and compares it.
    notation_kind: Optional[NotationKind] = None
    norm_key: Optional[Annotated[StrictStr, Field(max_length=MAX_NORM_KEY_CHARS)]] = None
    validator: Optional[Code] = None
    outcome: Optional[Code] = None
    symbol: Optional[NotationText] = None
    term_zh: Optional[NotationText] = None
    term_en: Optional[NotationText] = None
    meaning: Optional[NotationText] = None
    passed: Optional[StrictBool] = None
    hint_level: Optional[Int32] = None
    attempt_index: Optional[Int32] = None
    failure_codes: Optional[List[Code]] = Field(default=None, max_length=MAX_CODES)
    candidate_moves: Optional[List[Code]] = Field(default=None, max_length=MAX_CODES)
    #: ``hint_given`` with ``move_subtype`` ``answer_shown``: ``kind`` ``answer_shown`` names the bank
    #: ``item_id`` values whose answer was shown (not served again, later attempts not independent);
    #: ``kind`` ``chapter_answers_seen`` names a whole chapter (``document_key`` + ``chapter_key``: its items are
    #: not served again as new items, no scoring change).
    exercise_ids: Optional[List[Ident]] = Field(default=None, max_length=MAX_EXERCISE_IDS)
    document_key: Optional[DocumentKey] = None
    chapter_key: Optional[Ident] = None


#: Empty points require null kp_id and navigation none; nonempty reports require
#: a candidate id and moving navigation. Runtime also checks unique ids and envelope selection.
TURN_FOCUS_SCHEMA_RULE = {
    "if": {"properties": {"event_type": {"const": "turn_focus"}}},
    "then": {
        "allOf": [
            {"if": {"properties": {"payload": {"properties": {"points": {"maxItems": 0}}}}},
             "then": {"properties": {"kp_id": {"type": "null"},
                                     "payload": {"properties": {"navigation": {"const": "none"}}}}},
             "else": {"properties": {
                 "kp_id": {"maxLength": MAX_ID_CHARS, "pattern": CODE_PATTERN,
                           "title": "Kp Id", "type": "string"},
                 "payload": {"properties": {"navigation": {"enum": list(TURN_FOCUS_MOVING_NAVIGATIONS)}}}}}},
        ],
        "properties": {
            "kp_id": {"anyOf": [{"maxLength": MAX_ID_CHARS, "pattern": CODE_PATTERN, "title": "Kp Id", "type": "string"},
                                {"type": "null"}]},
            "payload": {
                "additionalProperties": False,
                "properties": {
                    "navigation": {"enum": list(TURN_FOCUS_NAVIGATIONS), "type": "string"},
                    "points": {"description": POINTS_DESCRIPTION,
                               "items": {"$ref": "#/$defs/TurnFocusPoint"}, "maxItems": 4,
                               "minItems": 0, "type": "array", "uniqueItems": True},
                },
                "required": ["points", "navigation"],
                "type": "object",
            },
        },
        "required": ["kp_id", "payload"],
    },
}


class LearningEvent(BaseModel):
    """One ``learning_event`` stream line's ``data``, emitted only when the request declared
    ``metadata.deeptutor.learning_ingest = {"schema": "tm.learning_event.v3"}``.

    Identity fields are compared by the receiver, never trusted. At most 64 valid events per turn. A
    ``move_executed`` event must carry a non-empty ``move``. Unknown envelope keys are dropped.

    ``turn_focus`` reports facts about zero to four knowledge points in ``payload.points`` and one
    ``payload.navigation`` per turn. Each point has a candidate ``kp_id``, relation teach | qa,
    coverage partial | complete against its learning objective through this turn, and two one-sentence
    plain summaries in the learner's language (learner_said 1-120 characters, taught 1-200 characters;
    no Markdown or newlines). Candidate ids come from this turn's snapshot, including the current
    cursor id when the snapshot was truncated. Point ids must be unique. Envelope ``kp_id`` equals
    the first teach item's id, else the first item's id, else explicit null. Empty points means
    off-syllabus: kp_id null and navigation none. Nonempty points take one of the moving
    navigations continue | next | return | new_topic. The per-item limits keep four plain-text items under the
    8192-byte UTF-8 JSON payload limit, which applies as well.

    At most one ``turn_focus`` per turn, emitted only after normal delivery, as the last buffered
    learning_event before ``done``. Failed, cancelled, command turns and turns without a navigation
    judgment emit none. How the academic side records these facts and moves its cursor is its own
    decision, not this contract's. Snapshot membership, unique point ids and envelope-id selection
    require semantic validation in addition to standard JSON Schema; x-turn-focus describes the rules.

    Absent and ``null`` are not equivalent on the receiver: an absent optional key takes its default,
    while a null value counts as a dropped field. Omit keys with no value, except turn_focus.kp_id:
    it is required and its explicit null is the off-syllabus fact, not a dropped field.
    """

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
        json_schema_extra={
            # Machine-readable receiver limits (the receiver compares its own constants with these).
            "x-limits": {
                "max_events_per_turn": MAX_EVENTS_PER_TURN,
                "max_payload_bytes": MAX_PAYLOAD_BYTES,
                "max_string_chars": MAX_STRING_CHARS,
                "dt_seq_base": DT_SEQ_BASE,
            },
            "x-move-vocab": MOVE_VOCAB,
            "x-validator-codes": VALIDATOR_CODES,
            "x-turn-focus": {
                "coverages": list(TURN_FOCUS_COVERAGES),
                "emission": "delivered_turns_only",
                "kp_selection": "first_teach_else_first_else_null",
                "kp_source": "this_turn_snapshot_candidates",
                "max_per_turn": 1,
                "max_points": MAX_FOCUS_POINTS,
                "navigations": list(TURN_FOCUS_NAVIGATIONS),
                "relations": list(TURN_FOCUS_RELATIONS),
                "unique_kp_ids": True,
            },
            "allOf": [
                {"if": {"properties": {"event_type": {"const": "move_executed"}}},
                 "then": {"properties": {"move": {"type": "string", "minLength": 1}}, "required": ["move"]}},
                TURN_FOCUS_SCHEMA_RULE,
            ],
        },
    )

    schema_: Annotated[StrictStr, Field(pattern=r"^tm\.learning_event\.v3(\.\d+)*$")] = Field(alias="schema")
    session_id: Annotated[StrictStr, Field(max_length=MAX_STRING_CHARS)]
    turn_id: Annotated[StrictStr, Field(max_length=MAX_STRING_CHARS)]
    course_id: Annotated[StrictStr, Field(max_length=MAX_STRING_CHARS)]
    seq: Annotated[StrictInt, Field(ge=0, lt=DT_SEQ_BASE)]
    event_type: TmEventType
    phase: Optional[Phase] = ""
    move: Optional[Annotated[StrictStr, Field(max_length=MAX_MOVE_CHARS, pattern=r"^(" + MOVE_PATTERN[1:-1] + r")?$")]] = ""
    move_subtype: Optional[Annotated[StrictStr, Field(max_length=MAX_CODE_CHARS, pattern=r"^(" + CODE_PATTERN[1:-1] + r")?$")]] = ""
    move_vocab_version: Optional[Annotated[StrictStr, Field(max_length=MAX_CODE_CHARS, pattern=r"^(" + CODE_PATTERN[1:-1] + r")?$")]] = ""
    kp_id: Optional[Annotated[StrictStr, Field(max_length=MAX_STRING_CHARS)]] = ""
    payload: Optional[LearningEventPayload] = None
    created_at: Optional[float] = None

    @model_validator(mode="before")
    @classmethod
    def _turn_focus_keys_are_present(cls, data: Any) -> Any:
        """On turn_focus the ``kp_id`` and ``payload`` keys are required, not defaulted.

        A missing kp_id must fail even though the envelope field has a default: absent and null are
        not equivalent, and only the explicit null means off-syllabus.
        """
        if isinstance(data, Mapping) and data.get("event_type") == "turn_focus":
            for key in ("kp_id", "payload"):
                if key not in data:
                    raise ValueError(f"turn_focus needs an explicit {key} (null kp_id means off_syllabus)")
            if data["payload"] is None:
                raise ValueError("turn_focus needs a payload")
            payload = data["payload"]
            if isinstance(payload, Mapping) and set(payload) != {"points", "navigation"}:
                raise ValueError("focus_payload_invalid")
        return data

    @model_validator(mode="after")
    def _turn_focus_closed_sets(self) -> "LearningEvent":
        """Enforce the contract's relation/kp/navigation cross rules at runtime."""
        if self.event_type != "turn_focus":
            return self
        payload = self.payload
        points = payload.points if payload is not None else None
        navigation = payload.navigation if payload is not None else None
        if points is None or navigation not in TURN_FOCUS_NAVIGATIONS:
            raise ValueError("focus_payload_invalid")
        ids = [p.kp_id for p in points]
        if len(ids) != len(set(ids)):
            raise ValueError("focus_duplicate_point")
        selected = next((p for p in points if p.relation == "teach"), points[0] if points else None)
        if self.kp_id != (selected.kp_id if selected else None):
            raise ValueError("focus_envelope_invalid")
        if not points:
            if self.kp_id is not None or navigation != "none":
                raise ValueError("off_syllabus turn_focus needs kp_id null and navigation none")
        else:
            if (not isinstance(self.kp_id, str) or not re.fullmatch(CODE_PATTERN, self.kp_id)
                    or navigation not in TURN_FOCUS_MOVING_NAVIGATIONS):
                raise ValueError("teach/qa turn_focus needs a candidate kp_id and a moving navigation")
        if len(json.dumps(payload.model_dump(exclude_none=True, exclude_unset=True),
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("focus_too_large")
        return self

    @model_validator(mode="after")
    def _notation_payload_is_well_formed(self) -> "LearningEvent":
        """A ``notation_introduced`` event needs a kind, its required names and a key."""
        if self.event_type != "notation_introduced":
            return self
        payload = self.payload
        if payload is None or payload.notation_kind not in ("symbol", "term"):
            raise ValueError("notation_introduced needs notation_kind symbol|term")
        if payload.notation_kind == "symbol":
            if not str(payload.symbol or "").strip():
                raise ValueError("notation_kind=symbol needs a non-empty symbol")
        elif not (str(payload.term_zh or "").strip() or str(payload.term_en or "").strip()):
            raise ValueError("notation_kind=term needs term_zh or term_en")
        if not str(payload.norm_key or "").strip():
            raise ValueError("notation_introduced needs a non-empty norm_key")
        return self

    def to_wire(self) -> Dict[str, Any]:
        """The JSON-ready envelope: the ``schema`` alias is used and ``None`` values are omitted,
        except ``turn_focus.kp_id`` whose null is the explicit off-syllabus fact."""
        wire = self.model_dump(by_alias=True, exclude_none=True)
        if self.event_type == "turn_focus":
            wire["kp_id"] = self.kp_id
        return wire


# ---- practice_request ----------------------------------------------------------------------------------


class PracticeSourceRef(BaseModel):
    """Where this turn's retrieval evidence came from; a location, never content."""

    model_config = ConfigDict(extra="forbid")

    document_key: StrictStr = Field(min_length=1, max_length=300)
    page: Union[StrictInt, Annotated[StrictStr, Field(max_length=64)], None] = None
    chunk: Optional[StrictStr] = Field(default=None, max_length=300)


class PracticeSourcePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_exam_questions: StrictBool = False


class PracticeRequestData(BaseModel):
    """The ``data`` of one ``practice_request`` event (at most one per turn). It never carries an answer:
    answer-bearing keys (expected_answer, answer, answers, accepted_answers, explanation, correct,
    correct_*) are a protocol error; ``extra="forbid"`` keeps them out of this schema.
    """

    model_config = ConfigDict(extra="forbid")

    knowledge_point: StrictStr = Field(min_length=1, max_length=200)
    knowledge_point_id: StrictStr = Field(default="", max_length=200)
    question_type: Literal["choice", "short", "group"]
    difficulty: Literal["", "easy", "medium", "hard"] = ""
    requirements: StrictStr = Field(min_length=1, max_length=4000)
    source_refs: List[PracticeSourceRef] = Field(default_factory=list, max_length=8)
    source_policy: PracticeSourcePolicy
    practice_only: StrictBool = False


