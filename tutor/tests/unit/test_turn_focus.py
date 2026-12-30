"""The turn's snapshot points and its one turn_focus event, up to the wire the receiver sees."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from contracts_helpers import CONTRACTS, errors
import pytest
import snapshot_v4 as V3

from plugin.tm.services.turn_focus import TurnFocus
from plugin.tm.services.turn_focus_reporting import focus_event
from service.tm_service.learning import LearningEventRelay

LEARNING = CONTRACTS / "tm.learning_event.v4.json"
STREAM = CONTRACTS / "tm.stream_event.v8.json"
POINTS = [
    {"id": "kp-a", "name": "甲", "taught": True},
    {"id": "kp-b", "name": "乙"},
    {"id": "kp-c", "name": "丙"},
]
CURRENT = {"kp_id": "kp-b", "kp_name": "乙"}
OFF_SYLLABUS = {
    "event_type": "turn_focus",
    "kp_id": None,
    "payload": {"points": [], "navigation": "none"},
}


def _snapshot(
    points: list[dict[str, Any]], current: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A v3 snapshot: ``current`` (``kp_id``/``kp_name``) is the current point, the other points prerequisites."""
    cid = current["kp_id"] if current else None
    prereqs = [
        V3.prerequisite(
            p["id"],
            p["name"],
            state="explained" if p.get("taught") else "not_started",
            level=p.get("mastery_level"),
        )
        for p in points
        if p["id"] != cid
    ]
    point = next((p for p in points if p["id"] == cid), {})
    name = current.get("kp_name") or point.get("name") or cid if current else None
    cur = V3.current(cid, name, level=point.get("mastery_level")) if current else None
    return V3.metadata(V3.snapshot(cur, prereqs))


def _owner() -> SimpleNamespace:
    logs: list[tuple[str, str]] = []
    return SimpleNamespace(
        valves=SimpleNamespace(emit_learning_events=True),
        _log=lambda level, code, **kv: logs.append((level, code)),
        logs=logs,
    )


def _focus(metadata: Any) -> TurnFocus:
    focus = TurnFocus(_owner())
    focus.begin_turn(metadata)
    return focus


def _points(kp, relation="teach"):
    return (
        []
        if kp is None
        else [
            {
                "kp_id": kp,
                "relation": relation,
                "coverage": "partial",
                "learner_said": "Asked about this point.",
                "taught": "The point's defining property.",
            }
        ]
    )


def _event(focus, kp, action, relation="teach"):
    return focus_event(
        _points(kp, relation),
        action,
        candidate_ids=frozenset(row["id"] for row in focus.candidates.values()),
    )


def _emit(focus, data, sent):
    async def emitter(event):
        sent.append(event)

    return asyncio.run(focus.emit_data(emitter, data))


def _wire(data: dict[str, Any], seq: int = 0) -> dict[str, Any]:
    """One pipe event through the real service relay: the exact wire the receiver sees."""
    turn = SimpleNamespace(
        session_id="s1",
        turn_id="t1",
        metadata={"deeptutor": {"learning_ingest": {"schema": "tm.learning_event.v4"}}},
    )
    relay = LearningEventRelay(turn)
    assert relay.add({"type": "learning_event", "data": data}) is True
    flushed = relay.flush()
    assert len(flushed) == 1
    return flushed[0].data


@pytest.mark.parametrize(
    "action, relation, navigation, kp_id",
    [
        ("continue", "teach", "continue", "kp-b"),
        ("next", "teach", "next", "kp-b"),
        ("return", "teach", "return", "kp-a"),
        ("new_topic", "teach", "new_topic", "kp-c"),
        ("continue", "qa", "continue", "kp-b"),
        ("none", "teach", "none", None),
    ],
)
def test_the_event_validates_against_the_contract(action, relation, navigation, kp_id) -> None:
    data = _event(_focus(_snapshot(POINTS, CURRENT)), kp_id, action, relation)
    assert data == {
        "event_type": "turn_focus",
        "kp_id": kp_id,
        "payload": {"points": _points(kp_id, relation), "navigation": navigation},
    }
    wire = _wire(data)
    assert wire["course_id"] == "crs-synthetic"
    assert errors(LEARNING, "event", wire) == []
    assert errors(STREAM, "event", {"type": "learning_event", "data": wire}) == []
    # null is the explicit off-syllabus fact and must survive the wire.
    assert "kp_id" in wire and wire["kp_id"] == kp_id


@pytest.mark.parametrize("identity", [{}, {"course_id": ""}, {"course_id": None}],
                         ids=["missing", "empty", "null"])
def test_without_a_course_the_relay_only_delivers_an_empty_focus(identity) -> None:
    turn = SimpleNamespace(session_id="s1", turn_id="t1", metadata={"deeptutor": {
        **identity, "learning_ingest": {"schema": "tm.learning_event.v5"}}})
    relay = LearningEventRelay(turn)
    point = _event(_focus(_snapshot(POINTS, CURRENT)), "kp-b", "continue")
    assert relay.add({"type": "learning_event", "data": point}) is False
    assert relay.add({"type": "learning_event", "data": {
        "event_type": "validator_result", "payload": {}}}) is False
    assert relay.add({"type": "learning_event", "data": OFF_SYLLABUS}) is True
    (event,) = relay.flush()
    assert event.data["course_id"] is None and event.data["kp_id"] is None
    assert event.data["payload"] == {"points": [], "navigation": "none"}
    assert event.data["seq"] == 0
    assert errors(LEARNING, "event", event.data) == []
    assert errors(STREAM, "event", {"type": "learning_event", "data": event.data}) == []


def test_a_point_outside_the_snapshot_gets_no_event() -> None:
    assert _event(_focus(_snapshot(POINTS, CURRENT)), "kp-elsewhere", "continue") is None
    assert _event(_focus({}), "kp-b", "continue") is None


def test_a_turn_reports_at_most_one_focus_and_the_next_turn_may_report_again() -> None:
    metadata = _snapshot(POINTS, CURRENT)
    focus, sent = _focus(metadata), []
    assert _emit(focus, OFF_SYLLABUS, sent) is True and _emit(focus, OFF_SYLLABUS, sent) is False
    assert sent == [{"type": "learning_event", "data": OFF_SYLLABUS}]
    assert ("info", "focus_suppressed:duplicate_report") in focus._p.logs
    focus.begin_turn(metadata)
    assert _emit(focus, OFF_SYLLABUS, sent) is True


def test_a_failed_emitter_or_the_valve_off_sends_nothing_and_does_not_raise() -> None:
    focus = _focus(_snapshot(POINTS, CURRENT))

    async def broken(_event):
        raise RuntimeError("emitter down")

    assert asyncio.run(focus.emit_data(broken, OFF_SYLLABUS)) is False
    assert ("warning", "turn_focus_emit_failed") in focus._p.logs
    off, sent = _focus(_snapshot(POINTS, CURRENT)), []
    off._p.valves.emit_learning_events = False
    assert _emit(off, OFF_SYLLABUS, sent) is False and sent == []
