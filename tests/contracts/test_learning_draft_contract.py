"""Learning draft contract boundary: schemas and Pydantic reject the same invalid payloads."""

from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.learning_draft_contract import (
    LearningRecordRequest,
    LearningRecordResponse,
    MasterySnapshotV3,
)
from tests.contracts.helpers import CONTRACTS, errors, load_schema
from tests.contracts.learning_draft_examples import build_learning_draft_examples

SNAPSHOT = "deeptutor.mastery_snapshot.v3"
RECORD = "dt.learning_record.v1"
EXAMPLES = build_learning_draft_examples()
MODELS = {
    (SNAPSHOT, "snapshot"): MasterySnapshotV3,
    (RECORD, "request"): LearningRecordRequest,
    (RECORD, "response"): LearningRecordResponse,
}


def _snapshot() -> dict[str, Any]:
    return deepcopy(EXAMPLES[f"{SNAPSHOT}/snapshot.mid_course.json"])


def _response() -> dict[str, Any]:
    return deepcopy(EXAMPLES[f"{RECORD}/response.mixed.json"])


def _reject(schema: str, role: str, payload: dict[str, Any]) -> None:
    assert errors(CONTRACTS / f"{schema}.json", role, payload)
    with pytest.raises(ValidationError):
        MODELS[schema, role].model_validate(payload)


@pytest.mark.parametrize("name,payload", EXAMPLES.items())
def test_examples_validate_in_both_validators(name: str, payload: dict[str, Any]) -> None:
    schema, filename = name.split("/")
    role = filename.split(".")[0]
    assert errors(CONTRACTS / f"{schema}.json", role, payload) == []
    MODELS[schema, role].model_validate(payload)
    assert json.loads((CONTRACTS / "examples" / name).read_text("utf-8")) == payload


@pytest.mark.parametrize("collection,count", [("recent_turns", 6), ("prerequisites", 9)])
def test_snapshot_collection_limits(collection: str, count: int) -> None:
    payload = _snapshot()
    target = payload["current"] if collection == "recent_turns" else payload
    target[collection] = [deepcopy(target[collection][0]) for _ in range(count)]
    _reject(SNAPSHOT, "snapshot", payload)


def test_snapshot_collection_maxima_are_accepted() -> None:
    payload = _snapshot()
    payload["current"]["recent_turns"] = payload["current"]["recent_turns"][:1] * 5
    payload["prerequisites"] = payload["prerequisites"][:1] * 8
    assert errors(CONTRACTS / f"{SNAPSHOT}.json", "snapshot", payload) == []
    MasterySnapshotV3.model_validate(payload)


@pytest.mark.parametrize("location", ["current", "previous", "record"])
def test_turn_relation_is_closed(location: str) -> None:
    if location == "record":
        payload = _response()
        payload["entries"][1]["relation"] = "off_syllabus"
        _reject(RECORD, "response", payload)
    else:
        payload = _snapshot()
        turn = (
            payload["current"]["recent_turns"][0]
            if location == "current"
            else payload["previous"]["last_turn"]
        )
        turn["relation"] = "off_syllabus"
        _reject(SNAPSHOT, "snapshot", payload)


@pytest.mark.parametrize("location", ["current", "prerequisite"])
@pytest.mark.parametrize("level", [1.2, -0.1, True, "0.5"])
def test_mastery_level_is_a_nullable_probability(location: str, level: Any) -> None:
    payload = _snapshot()
    point = payload["current"] if location == "current" else payload["prerequisites"][0]
    point["mastery"]["level"] = level
    _reject(SNAPSHOT, "snapshot", payload)


def test_unknown_entry_kind_is_rejected() -> None:
    payload = _response()
    payload["entries"][0]["kind"] = "progress"
    _reject(RECORD, "response", payload)


@pytest.mark.parametrize("limit", [0, 51, True, 1.5, "20"])
def test_record_limit_is_strict_and_bounded(limit: Any) -> None:
    payload = deepcopy(EXAMPLES[f"{RECORD}/request.basic.json"])
    payload["limit"] = limit
    _reject(RECORD, "request", payload)


def test_record_limit_defaults_to_twenty() -> None:
    payload = deepcopy(EXAMPLES[f"{RECORD}/request.basic.json"])
    del payload["limit"]
    assert LearningRecordRequest.model_validate(payload).limit == 20
    assert errors(CONTRACTS / f"{RECORD}.json", "request", payload) == []


@pytest.mark.parametrize("field", ["current", "prerequisites", "previous"])
def test_ready_view_is_explicit(field: str) -> None:
    payload = _snapshot()
    del payload[field]
    _reject(SNAPSHOT, "snapshot", payload)


@pytest.mark.parametrize(
    "field",
    [
        "knowledge_points",
        "tier",
        "threshold",
        "theta",
        "display_mastery",
        "qualitative_mastery",
        "truncated",
        "mastery_levels",
        "name",
    ],
)
def test_snapshot_rejects_removed_fields(field: str) -> None:
    payload = _snapshot()
    payload[field] = []
    _reject(SNAPSHOT, "snapshot", payload)


def test_point_fields_are_exact_and_closed() -> None:
    definitions = load_schema(CONTRACTS / f"{SNAPSHOT}.json")["$defs"]
    facts = {"kp_id", "name", "learning_objective", "explanation_state", "mastery"}
    expected = {
        "SnapshotCurrent": facts | {"recent_turns"},
        "SnapshotPrerequisite": facts,
        "SnapshotPrevious": {"kp_id", "name", "learning_objective", "last_turn"},
        "MasteryFact": {"level", "status"},
        "LearningRecordTurn": {
            "turn_id",
            "session_id",
            "at",
            "relation",
            "coverage",
            "learner_said",
            "taught",
        },
    }
    for name, fields in expected.items():
        assert set(definitions[name]["properties"]) == fields
        assert set(definitions[name]["required"]) == fields
        assert definitions[name]["additionalProperties"] is False
    payload = _snapshot()
    payload["prerequisites"][0]["recent_turns"] = []
    _reject(SNAPSHOT, "snapshot", payload)


def test_snapshot_envelope_and_record_objects_have_no_compatibility_fields() -> None:
    snapshot = load_schema(CONTRACTS / f"{SNAPSHOT}.json")["$defs"]["MasterySnapshotV3"]
    assert set(snapshot["properties"]) == {
        "schema",
        "path_id",
        "path_revision",
        "status",
        "current",
        "prerequisites",
        "previous",
        "module_id",
        "module_title",
        "notation",
        "open_question",
        "last_attempt",
        "review_due",
    }
    assert snapshot["additionalProperties"] is False
    definitions = load_schema(CONTRACTS / f"{RECORD}.json")["$defs"]
    expected = {
        "LearningRecordRequest": {"schema_version", "grant", "kp_id", "limit"},
        "LearningRecordResponse": {"schema_version", "kp_id", "entries"},
        "LearningRecordExplanationTurn": {
            "kind",
            "turn_id",
            "session_id",
            "at",
            "relation",
            "coverage",
            "learner_said",
            "taught",
        },
        "LearningRecordAttempt": {
            "kind",
            "turn_id",
            "session_id",
            "at",
            "question_id",
            "result",
            "scored",
        },
    }
    assert set(definitions) == set(expected)
    for name, fields in expected.items():
        assert set(definitions[name]["properties"]) == fields
        assert definitions[name]["additionalProperties"] is False


@pytest.mark.parametrize("field,value", [("coverage", "all"), ("at", "yesterday")])
def test_explanation_turn_fields_are_typed(field: str, value: Any) -> None:
    payload = _snapshot()
    payload["current"]["recent_turns"][0][field] = value
    _reject(SNAPSHOT, "snapshot", payload)


@pytest.mark.parametrize("field,value", [("result", "passed"), ("scored", "true")])
def test_attempt_fields_are_typed(field: str, value: Any) -> None:
    payload = _response()
    payload["entries"][0][field] = value
    _reject(RECORD, "response", payload)


def test_synthetic_examples_show_required_boundaries_and_ordering() -> None:
    payload = _snapshot()
    turns = payload["current"]["recent_turns"]
    assert len(turns) == 3 and len(payload["prerequisites"]) == 2
    assert [turn["at"] for turn in turns] == sorted(turn["at"] for turn in turns)
    entries = _response()["entries"]
    assert {entry["kind"] for entry in entries} == {"explanation_turn", "attempt"}
    assert [entry["at"] for entry in entries] == sorted(
        (entry["at"] for entry in entries), reverse=True
    )
    assert EXAMPLES[f"{SNAPSHOT}/snapshot.first_point.json"]["previous"] is None
    assert EXAMPLES[f"{SNAPSHOT}/snapshot.off_cursor.json"]["current"] is None
