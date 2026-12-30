"""Consumer side of the tutor's contracts: request and parsers."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import math
import re
from typing import Any

from pydantic import ValidationError
import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service import client as tm_client
from deeptutor.adapters.tm_service.capability import build_turn_request
from deeptutor.adapters.tm_service.contracts import TmTurnRequest
from deeptutor.adapters.tm_service.errors import TmServiceError
from deeptutor.adapters.tm_service.turn_points import TurnPoints
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.learning_ingest import (
    IngestRequest,
    LearningEventValidator,
    LearningIngestLimits,
    LearningPayloadFilter,
)
from deeptutor.learning.notation import NotationKey, NotationPayload
from tests.adapters.test_tm_retrieval_grant import SYNTHETIC_RETRIEVAL_SECRET, _user
from tests.contracts.helpers import CONTRACTS, errors, example, load_schema

TURN = CONTRACTS / "tm.turn_request.v10.json"
STREAM = CONTRACTS / "tm.stream_event.v8.json"
LEARNING = CONTRACTS / "tm.learning_event.v4.json"


# ---- I1 request ---------------------------------------------------------------------------------------------


def _context(**overrides: Any) -> UnifiedContext:
    values: dict[str, Any] = dict(
        session_id="session-grant",
        user_message="Explain the mean value theorem",
        conversation_history=[{"role": "assistant", "content": "Hello", "extra": "dropped"}],
        active_capability="tm_mastery",
        knowledge_bases=["calculus"],
        language="en",
        runtime=TurnRuntimeContext(turn_id="turn-grant"),
    )
    values.update(overrides)
    return UnifiedContext(**values)


def _build(
    monkeypatch: pytest.MonkeyPatch, *, configured: bool, **overrides: Any
) -> dict[str, Any]:
    if configured:
        monkeypatch.setenv("TM_RETRIEVAL_SECRET", SYNTHETIC_RETRIEVAL_SECRET)
        monkeypatch.setenv("TM_RETRIEVAL_TOKEN", "synthetic-retrieval-bearer-0123456789")
        monkeypatch.setenv("TM_SERVICE_TOKEN", "synthetic-service-token-0123456789")
        monkeypatch.setenv("TM_SERVICE_URL", "http://127.0.0.1:1")
    else:
        monkeypatch.delenv("TM_RETRIEVAL_SECRET", raising=False)
        monkeypatch.delenv("TM_RETRIEVAL_TOKEN", raising=False)
    token = set_current_user(_user())
    try:
        return build_turn_request(_context(**overrides), [])
    finally:
        reset_current_user(token)


@pytest.mark.parametrize("configured", [False, True])
def test_turn_request_matches_the_published_schema_and_carries_the_version(
    monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    payload = _build(monkeypatch, configured=configured)
    assert payload["schema_version"] == "tm.turn_request.v10"
    assert payload["style_card"] == {"description": "", "example": ""}
    assert payload["attachments"] == []
    assert payload["earlier_turns"] == []
    assert "explanation_prefs" not in payload["metadata"]
    assert "mastery_tier" not in payload["metadata"]
    assert errors(TURN, "request", payload) == []
    assert ("retrieval_grant" in payload) is configured
    assert payload["messages"][0] == {"role": "assistant", "content": "Hello"}


def test_turn_request_model_covers_exactly_the_schema_fields() -> None:
    schema = load_schema(TURN)["$defs"]["TurnRequest"]
    assert set(TmTurnRequest.model_fields) == set(schema["properties"])
    assert set(schema["required"]) <= set(TmTurnRequest.model_fields)


PHOTO = {
    "attachment_id": "a",
    "kind": "image",
    "filename": "a.jpg",
    "mime_type": "image/jpeg",
    "turns_ago": 0,
}


def test_turn_request_model_refuses_what_only_the_receiver_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tutor answers these with 422, although its JSON Schema cannot state them."""
    good = _build(monkeypatch, configured=False)
    older = {**PHOTO, "attachment_id": "b", "turns_ago": 2}
    TmTurnRequest(**{**good, "attachments": [PHOTO, older]})
    for attachments in ([PHOTO, {**PHOTO, "turns_ago": 1}], [older, PHOTO]):
        body = {**good, "attachments": attachments}
        assert errors(TURN, "request", body) == []
        with pytest.raises(ValueError, match="unique and newest first"):
            TmTurnRequest(**body)


EARLIER = {
    "turns_ago": 1,
    "archive_id": "hs-tutor-2",
    "reply_index": 0,
    "student": "",
    "points": {},
}


@pytest.mark.parametrize(
    "rows",
    [
        [EARLIER, {**EARLIER, "turns_ago": 2}],
        [EARLIER, EARLIER],
        [{**EARLIER, "reply_index": 1}],
        [{**EARLIER, "reply_index": 9}],
        [{**EARLIER, "student": "quoted although the message is there"}],
    ],
)
def test_turn_request_model_refuses_earlier_turns_that_name_no_reply(
    monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]
) -> None:
    good = _build(monkeypatch, configured=False)
    TmTurnRequest(**{**good, "earlier_turns": [{**EARLIER, "turns_ago": 2}]})
    body = {**good, "earlier_turns": rows}
    assert errors(TURN, "request", body) == []
    with pytest.raises(ValueError, match="earlier turn"):
        TmTurnRequest(**body)


def test_turn_request_model_rejects_shapes_the_schema_rejects() -> None:
    good = {
        "session_id": "s",
        "turn_id": "t",
        "handoff_allowed": False,
        "user": {"id": "u"},
        "messages": [{"role": "user", "content": "hi"}],
        "style_card": {"description": "", "example": ""},
        "metadata": {},
        "attachments": [],
        "earlier_turns": [],
    }
    assert (
        errors(
            TURN,
            "request",
            {**good, "schema_version": "tm.turn_request.v10", "handoff_allowed": False},
        )
        == []
    )
    TmTurnRequest(**good)
    for field, bad in (
        ("messages", {**good, "messages": []}),
        ("turn_id", {**good, "turn_id": ""}),
        ("schema_version", {**good, "schema_version": "tm.turn_request.v8"}),
        ("schema_version", {**good, "schema_version": "tm.turn_request.v9"}),
        ("schema_version", {**good, "schema_version": "tm.turn_request.v1"}),
        ("schema_version", {**good, "schema_version": "tm.turn_request.v5"}),
        ("schema_version", {**good, "schema_version": "tm.turn_request.v7"}),
        ("unknown_root", {**good, "unknown_root": "private-value"}),
        ("metadata", {**good, "metadata": {"unknown_metadata": "private-value"}}),
        ("user", {k: v for k, v in good.items() if k != "user"}),
        ("style_card", {k: v for k, v in good.items() if k != "style_card"}),
        ("attachments", {k: v for k, v in good.items() if k != "attachments"}),
        ("attachments", {**good, "attachments": [{**PHOTO, "attachment_id": ""}]}),
        ("attachments", {**good, "attachments": [{**PHOTO, "kind": "video"}]}),
        ("attachments", {**good, "attachments": [{**PHOTO, "turns_ago": -1}]}),
        ("attachments", {**good, "attachments": [{**PHOTO, "url": "/files/a"}]}),
        (
            "attachments",
            {**good, "attachments": [{**PHOTO, "attachment_id": f"a{i}"} for i in range(21)]},
        ),
        ("style_card", {**good, "style_card": {**good["style_card"], "address": ""}}),
    ):
        assert errors(TURN, "request", bad)
        with pytest.raises(ValidationError) as caught:
            TmTurnRequest(**bad)
        assert {error["loc"][0] for error in caught.value.errors()} == {field}


def test_a_request_that_breaks_the_contract_is_an_input_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.adapters.tm_service.errors import TmServiceError

    with pytest.raises(TmServiceError) as caught:
        _build(monkeypatch, configured=False, knowledge_bases=[1, 2])
    assert caught.value.error_code == "tm_service_input"


# ---- stream events ------------------------------------------------------------------------------------------


def test_stream_envelope_types_are_the_clients_known_types_plus_declared_ones() -> None:
    """``learning_event`` is known to the client only when the request declared it."""
    enum = load_schema(STREAM)["$defs"]["StreamEventEnvelope"]["properties"]["type"]["enum"]
    assert set(enum) == set(tm_client._ALLOWED_EVENT_TYPES) | {"learning_event"}


def test_status_content_error_done_samples_match_the_envelope() -> None:
    for event in (
        {
            "type": "status",
            "data": {"stage": "planning", "description": "① 选科 → math", "done": False},
        },
        {"type": "content", "data": {"content": "二次函数"}},
        {"type": "error", "data": {"code": "pipeline_error", "message": "boom"}},
        {"type": "done", "data": {"session_id": "s", "turn_id": "t"}},
    ):
        assert errors(STREAM, "event", event) == [], event
    assert errors(STREAM, "event", {"type": "content", "data": {}})
    assert errors(STREAM, "event", {"type": "unknown", "data": {}})


@pytest.mark.parametrize("stage", [None, "", "tm_service", "future", 1, [], {}])
def test_status_requires_a_known_stage(stage: Any) -> None:
    data = {"description": "Any language", "done": False}
    if stage is not None:
        data["stage"] = stage
    assert errors(STREAM, "event", {"type": "status", "data": data})


# ---- learning_event: DeepTutor keeps a copy of the definition ---------------------------------------


def _properties(name: str) -> dict[str, Any]:
    return load_schema(LEARNING)["$defs"][name]["properties"]


def test_deeptutor_vocabulary_and_limits_equal_the_schema() -> None:
    event = _properties("LearningEvent")
    assert tuple(event["event_type"]["enum"]) == LearningDataVocabulary.TM_EVENT_TYPES
    assert not set(event["event_type"]["enum"]) & set(LearningDataVocabulary.DT_EVENT_TYPES)
    phase = next(b for b in event["phase"]["anyOf"] if "enum" in b)
    assert tuple(phase["enum"]) == LearningDataVocabulary.PHASES
    assert set(event) == LearningEventValidator.ENVELOPE_KEYS
    assert set(_properties("LearningEventPayload")) == LearningPayloadFilter.ALLOWED_KEYS
    assert event["seq"]["exclusiveMaximum"] == LearningIngestLimits.DT_SEQ_BASE
    assert LearningDataVocabulary.ENVELOPE_SCHEMA == "tm.learning_event.v5"
    assert load_schema(LEARNING)["$id"].endswith(LearningDataVocabulary.ENVELOPE_SCHEMA)
    # The turn_focus closed sets and emission rule are copied from x-turn-focus.
    focus = load_schema(LEARNING)["$defs"]["LearningEvent"]["x-turn-focus"]
    assert tuple(focus["relations"]) == LearningDataVocabulary.TURN_FOCUS_RELATIONS
    assert tuple(focus["navigations"]) == LearningDataVocabulary.TURN_FOCUS_NAVIGATIONS
    assert focus["max_per_turn"] == 1
    assert focus["emission"] == "delivered_turns_only"
    assert focus["kp_source"] == "this_turn_snapshot_candidates"
    # The removed v1 types stay readable as storage history, never as wire types.
    assert not set(LearningDataVocabulary.LEGACY_TM_EVENT_TYPES) & set(event["event_type"]["enum"])
    assert set(LearningDataVocabulary.LEGACY_TM_EVENT_TYPES) <= set(
        LearningDataVocabulary.stored_event_types()
    )


def _learning_sample() -> dict[str, Any]:
    return {
        "schema": "tm.learning_event.v5",
        "session_id": "s1",
        "turn_id": "t1",
        "course_id": "course-synthetic",
        "seq": 1,
        "event_type": "move_executed",
        "phase": "performance",
        "move": "explain_concept",
        "move_subtype": "",
        "move_vocab_version": "d44.v1",
        "kp_id": "kp-1",
        "payload": {
            "hint_level": 1,
            "failure_codes": ["sign_error"],
            "passed": False,
        },
        "created_at": 1_800_000_000.5,
    }


#: The payload only ``notation_introduced`` may carry.
_NOTATION_SAMPLE = {
    "notation_kind": "term",
    "term_zh": "特征值",
    "term_en": "Eigenvalue",
    "meaning": "方阵在某个方向上的伸缩倍数",
    "norm_key": "term:eigenvalue",
}


def _validate(events: list[dict[str, Any]]) -> Any:
    request = IngestRequest(
        session_id="s1",
        turn_id="t1",
        course_id="course-synthetic",
        learner_message="我觉得是对的，但不确定",
        user_id="u1",
        workspace_id="ws",
        events=events,
        candidate_kp_ids=frozenset({"kp-1"}),
    )
    return LearningEventValidator(request, frozenset({"kp-1"})).validate()


def test_every_schema_valid_event_type_is_accepted_without_drops() -> None:
    events = []
    for seq, event_type in enumerate(LearningDataVocabulary.TM_EVENT_TYPES):
        event = {**_learning_sample(), "seq": seq, "event_type": event_type}
        if event_type == NotationPayload.EVENT_TYPE:
            # This event type carries the notation payload, not a generic one.
            event["payload"] = {**_NOTATION_SAMPLE}
        if event_type == "turn_focus":
            # The focus carries its required closed-set facts.
            event["payload"] = {
                "points": [
                    {
                        "kp_id": "kp-1",
                        "relation": "teach",
                        "coverage": "partial",
                        "learner_said": "A synthetic question",
                        "taught": "A synthetic explanation",
                    }
                ],
                "navigation": "continue",
            }
        assert errors(LEARNING, "event", event) == []
        assert errors(STREAM, "event", {"type": "learning_event", "data": event}) == []
        events.append(event)
    batch = _validate(events)
    assert batch.error == ""
    assert batch.rejected == 0
    assert len(batch.rows) == len(events)
    assert [write.definition.norm_key for write in batch.notation] == ["term:eigenvalue"]


def test_schema_invalid_events_are_not_stored() -> None:
    cases = {
        "dt type": {"event_type": "attempt_graded"},
        "seq in DT range": {"seq": LearningIngestLimits.DT_SEQ_BASE},
        "move_executed without move": {"move": ""},
    }
    for label, change in cases.items():
        event = {**_learning_sample(), **change}
        assert errors(LEARNING, "event", event), label
        assert _validate([event]).rows == [], label
    event = {**_learning_sample(), "schema": "tm.learning_event.v1"}
    assert errors(LEARNING, "event", event)
    assert _validate([event]).error == "unknown_schema"


def test_payload_answer_keys_are_outside_the_schema_and_dropped_by_the_receiver() -> None:
    event = _learning_sample()
    event["payload"] = {**event["payload"], "expected_answer": "x"}
    assert errors(LEARNING, "event", event)
    batch = _validate([event])
    assert "expected_answer" not in batch.rows[0]["payload_json"]
    assert batch.rejected >= 1


def test_numbers_in_the_schema_are_finite_json_numbers() -> None:
    event = _learning_sample()
    assert math.isfinite(event["created_at"])


# ---- the tutor's examples parsed by DeepTutor's real code ---------------------------------------------


def test_turn_request_examples_are_accepted_by_the_sender_model() -> None:
    names = {path.name for path in (CONTRACTS / "examples" / "tm.turn_request.v10").glob("*.json")}
    assert {
        "request.photo_only.json",
        "request.photo_follow_up.json",
        "request.earlier_turns.json",
    } <= names
    for name in sorted(names):
        body = example("tm.turn_request.v10", name)
        assert errors(TURN, "request", body) == []
        model = TmTurnRequest(**body)
        assert model.schema_version == "tm.turn_request.v10"
        assert model.to_wire()["session_id"] == body["session_id"]
        assert model.to_wire()["attachments"] == body["attachments"]
        assert model.to_wire()["earlier_turns"] == body["earlier_turns"]


def test_stream_event_examples_are_parsed_by_the_client() -> None:
    import json as _json
    from types import SimpleNamespace

    client = tm_client.TmServiceClient(
        SimpleNamespace(), extra_event_types=frozenset({"learning_event"})
    )
    seen = set()
    for path in sorted((CONTRACTS / "examples" / "tm.stream_event.v9").glob("event.*.json")):
        raw = path.read_bytes()
        event = client._parse_line(raw, event_count=0, max_events=10, partial_response=False)
        assert event == _json.loads(raw)
        seen.add(event["type"])
    assert seen == {
        "status",
        "content",
        "error",
        "done",
        "learning_event",
        "sources",
        "turn_points",
        "handoff",
    }
    undeclared = tm_client.TmServiceClient(SimpleNamespace())
    with pytest.raises(TmServiceError, match="unknown tm-service event type"):
        undeclared._parse_line(
            (CONTRACTS / "examples/tm.stream_event.v9/event.learning_event.json").read_bytes(),
            event_count=0,
            max_events=10,
            partial_response=False,
        )


def test_turn_points_example_is_kept_unchanged() -> None:
    data = example("tm.stream_event.v9", "event.turn_points.json")["data"]
    points = TurnPoints()
    points.accept(data)
    assert points.record == data


def test_learning_event_example_is_ingested_without_any_drop() -> None:
    event = example("tm.learning_event.v5", "event.move_executed.json")
    assert event["schema"] == "tm.learning_event.v5"
    assert example("tm.stream_event.v9", "event.learning_event.json")["data"] == event
    request = IngestRequest(
        session_id=event["session_id"],
        turn_id=event["turn_id"],
        course_id=event["course_id"],
        learner_message="well, maybe",
        user_id="u1",
        workspace_id="ws",
        events=[event],
    )
    batch = LearningEventValidator(request, frozenset({event.get("kp_id", "")})).validate()
    assert batch.error == "" and batch.rejected == 0
    row = batch.rows[0]
    assert (
        row["seq"],
        row["event_type"],
        row["move"],
        row["phase"],
        row["move_vocab_version"],
    ) == (
        event["seq"],
        event["event_type"],
        event["move"],
        event["phase"],
        event["move_vocab_version"],
    )
    assert json.loads(row["payload_json"]) == event["payload"]


@pytest.mark.parametrize(
    "name",
    [
        "event.turn_focus_teach_complete.json",
        "event.turn_focus_teach_partial_qa.json",
        "event.turn_focus_qa.json",
        "event.turn_focus_off_syllabus.json",
    ],
)
def test_turn_focus_examples_are_ingested_without_any_drop(name: str) -> None:
    """The published focus facts pass the receiver with no dropped field (kp null is a fact)."""
    event = example("tm.learning_event.v5", name)
    assert errors(LEARNING, "event", event) == []
    request = IngestRequest(
        session_id=event["session_id"],
        turn_id=event["turn_id"],
        course_id=event["course_id"],
        learner_message="m",
        user_id="u1",
        workspace_id="ws",
        events=[event],
        candidate_kp_ids=frozenset(p["kp_id"] for p in event["payload"]["points"]),
    )
    kp = event.get("kp_id")
    batch = LearningEventValidator(request, frozenset({kp} if kp else frozenset())).validate()
    assert (batch.error, batch.rejected, len(batch.rows)) == ("", 0, 1)
    assert json.loads(batch.rows[0]["payload_json"]) == event["payload"]
    assert batch.rows[0]["kp_id"] == kp


def test_turn_focus_cross_rules_are_schema_enforced() -> None:
    teach = example("tm.learning_event.v5", "event.turn_focus_teach_complete.json")
    assert errors(LEARNING, "event", {**teach, "kp_id": None})
    assert errors(
        LEARNING, "event", {**teach, "payload": {"relation": "teach", "navigation": "none"}}
    )
    off = example("tm.learning_event.v4", "event.turn_focus_off_syllabus.json")
    assert errors(LEARNING, "event", {**off, "kp_id": "kp-synthetic"})
    assert errors(
        LEARNING, "event", {**off, "payload": {"relation": "off_syllabus", "navigation": "next"}}
    )
    missing = {k: v for k, v in teach.items() if k != "kp_id"}
    assert errors(LEARNING, "event", missing)


def test_null_course_id_is_only_valid_for_the_empty_off_course_focus() -> None:
    event = example("tm.learning_event.v5", "event.turn_focus_no_course.json")
    assert event["course_id"] is None
    assert event["event_type"] == "turn_focus"
    assert event["kp_id"] is None
    assert event["payload"] == {"points": [], "navigation": "none"}
    assert errors(LEARNING, "event", event) == []
    request = IngestRequest(
        session_id=event["session_id"],
        turn_id=event["turn_id"],
        course_id=None,
        learner_message="m",
        user_id="u1",
        workspace_id="ws",
        events=[event],
    )
    batch = LearningEventValidator(request, None).validate()
    assert (batch.error, batch.rejected, batch.rows) == ("identity_mismatch", 1, [])

    assert errors(LEARNING, "event", {
        **event, "payload": {"points": [{"kp_id": "kp-x", "relation": "qa", "coverage": "partial",
                                         "learner_said": "Asked a synthetic question.",
                                         "taught": "A synthetic explanation."}],
                             "navigation": "none"},
    })
    assert errors(LEARNING, "event", {**event, "event_type": "move_executed", "move": "explain_concept"})


def test_move_executed_example_uses_the_vocabulary_declared_by_the_schema() -> None:
    """The move and its vocabulary version are checked against the published schema, not a copy in DT."""
    event = example("tm.learning_event.v5", "event.move_executed.json")
    vocab = load_schema(LEARNING)["$defs"]["LearningEvent"]["x-move-vocab"]
    assert event["event_type"] == "move_executed"
    assert event["move_vocab_version"] in vocab
    declared = vocab[event["move_vocab_version"]]
    assert event["move_vocab_version"] == "d44.v2"
    assert event["move"] in declared["moves"]
    if event.get("move_subtype"):
        assert event["move_subtype"] in declared["move_subtypes"][event["move"]]
    assert errors(LEARNING, "event", event) == []
    assert errors(STREAM, "event", example("tm.stream_event.v9", "event.learning_event.json")) == []


def test_move_vocabulary_v2_adds_production_moves_and_keeps_v1_valid() -> None:
    """The receiver reads both versions from the published schema and stores the declared phase."""
    vocab = load_schema(LEARNING)["$defs"]["LearningEvent"]["x-move-vocab"]
    assert {"d44.v1", "d44.v2"} <= set(vocab)
    v1_moves = vocab["d44.v1"]["moves"]
    v2_moves = vocab["d44.v2"]["moves"]
    # A d44.v1 event keeps validating: every v1 move survives v2 with the same phase.
    assert {move: v2_moves.get(move) for move in v1_moves} == v1_moves
    assert {move: v2_moves.get(move) for move in ("complete_step", "near_transfer")} == {
        "complete_step": "performance",
        "near_transfer": "performance",
    }
    for version in ("d44.v1", "d44.v2"):
        for move, phase in sorted(vocab[version]["moves"].items()):
            event = {
                **_learning_sample(),
                "seq": 0,
                "move": move,
                "move_subtype": "",
                "move_vocab_version": version,
                "phase": phase,
            }
            batch = _validate([event])
            assert (batch.error, batch.rejected, len(batch.rows)) == ("", 0, 1), (version, move)
            stored = batch.rows[0]
            assert (stored["move"], stored["phase"], stored["move_vocab_version"]) == (
                move,
                phase,
                version,
            )


# ---- Payload keys and limits against the published schema -----------------------------------------------


def _branch(spec: dict[str, Any]) -> dict[str, Any]:
    """The non-null branch of an optional property."""
    return next(b for b in spec["anyOf"] if b.get("type") != "null") if "anyOf" in spec else spec


def _values(spec: dict[str, Any], defs: dict[str, Any]) -> list[Any]:
    """Schema-valid values built only from the schema's own constraints: a typical one and the boundaries."""
    spec = _branch(spec)
    if "$ref" in spec:
        return [v for v in _item_values(defs[spec["$ref"].rsplit("/", 1)[1]], defs)]
    if "enum" in spec:
        return list(spec["enum"])
    kind = spec["type"]
    if kind == "boolean":
        return [True, False]
    if kind == "number":
        return [0.5]
    if kind == "integer":
        return [v for v in (0, spec.get("minimum"), spec.get("maximum")) if v is not None]
    if kind == "string":
        pattern = re.compile(spec.get("pattern", "^.*$"))
        low, high = spec.get("minLength", 1), spec.get("maxLength", 64)
        out = []
        for base in ("a", "term_1", "a1"):
            for length in sorted({max(low, len(base)), high}):
                candidate = (base * length)[:length] if len(base) < length else base[:length]
                if low <= len(candidate) <= high and pattern.search(candidate):
                    out.append(candidate)
        assert out, spec
        return out
    if kind == "array":
        item = _values(spec["items"], defs)[0]
        counts = sorted({1, spec.get("maxItems", 1)})
        return [[item] * n for n in counts]
    raise AssertionError(f"unsupported schema {spec}")


def _item_values(definition: dict[str, Any], defs: dict[str, Any]) -> list[Any]:
    assert definition["type"] == "object"
    sample = {}
    for name, prop in definition["properties"].items():
        sample[name] = _values(prop, defs)[0]
    return [sample]


_LEARNING = load_schema(LEARNING)
_PAYLOAD = _LEARNING["$defs"]["LearningEventPayload"]["properties"]


@pytest.mark.parametrize("key", sorted(_PAYLOAD))
def test_every_schema_valid_payload_value_is_kept_by_the_filter(key: str) -> None:
    values = _values(_PAYLOAD[key], _LEARNING["$defs"])
    assert values
    for value in values:
        payload = {key: value}
        event = example("tm.learning_event.v5", "event.move_executed.json")
        if key == "points":
            value = [{**point, "kp_id": f"kp-{i}"} for i, point in enumerate(value)]
            payload[key] = value
            event.update(event_type="turn_focus", kp_id=value[0]["kp_id"] if value else None)
            payload["navigation"] = "continue" if value else "none"
        assert errors(LEARNING, "event", {**event, "payload": payload}) == [], payload
        payload_filter = LearningPayloadFilter()
        kept = payload_filter.apply(payload)
        if key in NotationPayload.FIELDS:
            # The notation fields are stripped from every other event type, so the filter keeps
            # their value while the event-level rule removes it.
            assert kept == payload, (key, value)
            assert payload_filter.dropped == 0, (key, value)
            assert NotationPayload.strip(payload) == ({}, 1), key
            continue
        assert kept == payload, (key, value)
        assert payload_filter.dropped == 0, (key, value)


def test_payload_keys_and_kinds_equal_the_filter_table() -> None:
    assert set(_PAYLOAD) == LearningPayloadFilter.ALLOWED_KEYS
    kinds = {
        "id": "string",
        "code": "string",
        "bool": "boolean",
        "int": "integer",
        "codes": "array",
        "ids": "array",
        "document": "string",
        "notation_text": "string",
        "notation_key": "string",
        "notation_kind": "string",
        "points": "array",
        "navigation": "string",
    }
    for key, kind in LearningPayloadFilter.KEY_KINDS.items():
        assert _branch(_PAYLOAD[key])["type"] == kinds[kind], key


def test_removed_move_difficulty_is_dropped_by_the_learning_receiver() -> None:
    payload_filter = LearningPayloadFilter()
    assert payload_filter.apply({"difficulty": "3"}) == {}
    assert payload_filter.dropped == 1


def test_deeptutor_limits_equal_the_schema_limits() -> None:
    limits = _LEARNING["$defs"]["LearningEvent"]["x-limits"]
    assert limits["max_events_per_turn"] == LearningIngestLimits.MAX_EVENTS_PER_TURN
    assert limits["max_payload_bytes"] == LearningIngestLimits.MAX_PAYLOAD_BYTES
    assert limits["max_string_chars"] == LearningIngestLimits.MAX_STRING_CHARS
    assert limits["dt_seq_base"] == LearningIngestLimits.DT_SEQ_BASE
    event = _LEARNING["$defs"]["LearningEvent"]["properties"]
    assert _branch(event["move"])["maxLength"] == LearningIngestLimits.MAX_MOVE_CHARS
    assert _branch(event["move_subtype"])["maxLength"] == LearningIngestLimits.MAX_CODE_CHARS
    assert event["seq"]["exclusiveMaximum"] == LearningIngestLimits.DT_SEQ_BASE
    payload = _PAYLOAD
    assert _branch(payload["question_id"])["maxLength"] == LearningIngestLimits.MAX_ID_CHARS
    assert _branch(payload["reason"])["maxLength"] == LearningIngestLimits.MAX_CODE_CHARS
    for key in NotationPayload.TEXT_FIELDS:
        assert _branch(payload[key])["maxLength"] == NotationPayload.MAX_TEXT_CHARS, key
        assert LearningPayloadFilter.KEY_KINDS[key] == "notation_text", key
    assert _branch(payload["norm_key"])["maxLength"] == NotationPayload.MAX_NORM_KEY_CHARS
    assert LearningPayloadFilter.KEY_KINDS["norm_key"] == "notation_key"
    assert _branch(payload[NotationPayload.KIND_FIELD])["enum"] == list(NotationKey.KINDS)
    assert LearningPayloadFilter.KEY_KINDS[NotationPayload.KIND_FIELD] == "notation_kind"
    assert NotationKey.MAX_KEY_CHARS == 200  # The cap covers the whole key, prefix included
    assert _branch(payload["failure_codes"])["maxItems"] == LearningPayloadFilter.MAX_CODES
    assert _branch(payload["exercise_ids"])["maxItems"] == LearningPayloadFilter.MAX_IDS == 32
    assert (
        _branch(payload["exercise_ids"])["items"]["maxLength"] == LearningIngestLimits.MAX_ID_CHARS
    )
    assert (
        _branch(payload["exercise_ids"])["items"]["pattern"]
        == LearningIngestLimits.CODE_PATTERN.pattern
    )
    assert _branch(payload["chapter_key"])["maxLength"] == LearningIngestLimits.MAX_ID_CHARS
    assert _branch(payload["chapter_key"])["pattern"] == LearningIngestLimits.CODE_PATTERN.pattern
    assert (
        _branch(payload["document_key"])["maxLength"] == LearningIngestLimits.MAX_DOCUMENT_KEY_CHARS
    )
    assert LearningIngestLimits.CODE_PATTERN.pattern == _branch(payload["reason"])["pattern"]
    # The turn_focus kp is an Ident-pattern candidate id (or the explicit null).
    focus_then = next(
        clause["then"]
        for clause in load_schema(LEARNING)["$defs"]["LearningEvent"]["allOf"]
        if clause.get("if", {}).get("properties", {}).get("event_type", {}).get("const")
        == "turn_focus"
    )
    focus_branch = next(
        b for b in focus_then["properties"]["kp_id"]["anyOf"] if b.get("type") == "string"
    )
    assert focus_branch["maxLength"] == LearningIngestLimits.MAX_ID_CHARS
    assert focus_branch["pattern"] == LearningIngestLimits.CODE_PATTERN.pattern


def test_values_beyond_the_schema_limits_are_not_kept() -> None:
    assert LearningPayloadFilter().apply({"reason": "x" * 65}) == {}
    symbol_cap = _branch(_PAYLOAD["symbol"])["maxLength"]
    assert LearningPayloadFilter().apply({"symbol": "x" * symbol_cap}) == {
        "symbol": "x" * symbol_cap
    }
    assert LearningPayloadFilter().apply({"symbol": "x" * (symbol_cap + 1)}) == {}
    too_many = [f"code_{i}" for i in range(LearningPayloadFilter.MAX_CODES + 1)]
    kept = LearningPayloadFilter().apply({"failure_codes": too_many})
    assert kept == {"failure_codes": too_many[: LearningPayloadFilter.MAX_CODES]}
    event = example("tm.learning_event.v5", "event.move_executed.json")
    event["payload"] = {"hint_level": 1, "note": "x" * (LearningIngestLimits.MAX_PAYLOAD_BYTES + 1)}
    request = IngestRequest(
        session_id=event["session_id"],
        turn_id=event["turn_id"],
        course_id=event["course_id"],
        learner_message="m",
        user_id="u",
        workspace_id="w",
        events=[event],
    )
    assert LearningEventValidator(request, frozenset({"kp-1"})).validate().rows == []


# ---- The published answer-exposure examples, ingested by DeepTutor's real code ----------------


def _ingest_example(tmp_path: Any, name: str) -> tuple[Any, Any]:
    from deeptutor.access.account import get_current_user
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.storage import LearningStore

    event = example("tm.learning_event.v5", name)
    assert errors(LEARNING, "event", event) == []
    store = LearningStore(root=tmp_path / "learning")
    result = LearningDataStore(store).ingest(
        IngestRequest(
            session_id=event["session_id"],
            turn_id=event["turn_id"],
            course_id=event["course_id"],
            learner_message="synthetic request",
            user_id=get_current_user().id,
            workspace_id="",
            events=[event],
        )
    )
    assert (result.status, result.events_count, result.rejected_count) == ("ok", 1, 0), result
    return store, event


def test_published_answer_shown_example_is_stored_as_an_exposure(tmp_path: Any) -> None:
    from deeptutor.access.account import get_current_user
    from deeptutor.learning.learning_data import AttemptRecord, LearningDataStore
    from deeptutor.learning.service import LearningService

    store, event = _ingest_example(tmp_path, "event.hint_given_answer_shown.json")
    ids = set(event["payload"]["exercise_ids"])
    seen, _chapters = LearningService(store).seen_exercises(path_id="any-path")
    assert ids and seen == ids
    LearningDataStore(store).record_attempts(
        session_id="session-2",
        turn_id="turn-2",
        path_id="path-1",
        attempts=[
            AttemptRecord(
                question_id="q",
                interaction_id="i",
                kp_id="kp1",
                result="correct",
                exercise_id=sorted(ids)[0],
            )
        ],
        user_id=get_current_user().id,
        workspace_id="",
    )
    with store._connect() as conn:
        assert conn.execute("SELECT independent FROM tm_attempt_meta").fetchone()[0] == 0


def test_published_chapter_answers_seen_example_excludes_that_chapter_only(tmp_path: Any) -> None:
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.service import LearningService

    store, event = _ingest_example(tmp_path, "event.hint_given_chapter_answers_seen.json")
    payload = event["payload"]
    with store._connect() as conn:
        assert LearningDataStore.answers_seen_chapters(conn) == {
            (payload["document_key"], payload["chapter_key"])
        }
        assert LearningDataStore.answer_shown_exercise_ids(conn) == set()  # no scoring change

    seen, chapters = LearningService(store).seen_exercises(path_id="any-path")
    assert seen == set()
    assert chapters == {(payload["document_key"], payload["chapter_key"])}


def test_exercise_ids_limit_is_32_on_both_sides() -> None:
    base = example("tm.learning_event.v5", "event.hint_given_answer_shown.json")
    ids = [f"item-synthetic-{i}" for i in range(33)]
    at_limit = {**base, "payload": {**base["payload"], "exercise_ids": ids[:32]}}
    over = {**base, "payload": {**base["payload"], "exercise_ids": ids}}
    assert errors(LEARNING, "event", at_limit) == []
    assert errors(LEARNING, "event", over) != []
    payload_filter = LearningPayloadFilter()
    assert payload_filter.apply({"exercise_ids": ids[:32]}) == {"exercise_ids": ids[:32]}
    assert payload_filter.dropped == 0
    payload_filter = LearningPayloadFilter()
    assert payload_filter.apply({"exercise_ids": ids}) == {"exercise_ids": ids[:32]}
    assert payload_filter.dropped == 1
