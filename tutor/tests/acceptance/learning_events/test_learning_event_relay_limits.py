"""The service relay drops invalid or excess learning events without failing the turn."""

from __future__ import annotations

import copy

import course_harness as H
import learning_harness as L

from service.tm_service.learning import LearningEventRelay

INVALID_PIPE_EVENTS = (
    {"event_type": "attempt_graded", "phase": "performance", "move": "think_aloud_demo"},
    {"event_type": "move_executed", "phase": "performance", "move": ""},
    {"event_type": "move_executed", "phase": "performance", "move": "think_aloud_demo",
     "payload": {"content": "assistant text must never travel in a payload"}},
)


def _envelope(data: dict) -> dict:
    return {"schema": "tm.learning_event.v5", "session_id": "s", "turn_id": "t", "course_id": H.CID_LINEAR,
            "seq": 0, **data}


def test_invalid_pipe_events_are_dropped_and_the_turn_still_completes(make_rig, monkeypatch) -> None:
    """Events that fail validation are dropped, the turn still streams content and ends with done, and no error is sent."""
    assert callable(LearningEventRelay)
    for data in INVALID_PIPE_EVENTS:
        assert L.schema_errors(L.LEARNING_SCHEMA, "event", _envelope(data)), (
            "the invalid fixtures must be invalid under the schema", data)

    script = [("event", data) for data in INVALID_PIPE_EVENTS] + [
        ("event", L.PIPE_MOVE_EVENT), ("text", "正文一段。")]
    L.install_scripted_pipe(monkeypatch, script)
    events = L.run(make_rig(), content=H.UNBOUND_TEXT, tm_params=None,
                   deeptutor=L.ingest_block(H.course_block("bound")))

    assert L.error_codes(events) == [], events
    assert H.content_text(events) == "正文一段。"
    assert events[-1]["type"] == "done"
    moves = L.learning_events(events)
    assert len(moves) == 1, [e["data"] for e in moves]
    assert moves[0]["data"]["seq"] == 0
    assert moves[0]["data"]["move"] == "think_aloud_demo"
    assert moves[0]["data"]["course_id"] == H.CID_LINEAR


def test_at_most_sixty_four_events_per_turn_with_contiguous_sequence(make_rig, monkeypatch) -> None:
    """A turn carries at most 64 learning events, the 65th valid event is dropped, and seq runs 0..63 with no gaps."""
    script = [("event", copy.deepcopy(data)) for data in INVALID_PIPE_EVENTS]
    script += [("event", copy.deepcopy(L.PIPE_MOVE_EVENT)) for _ in range(65)]
    script += [("text", "正文一段。")]
    L.install_scripted_pipe(monkeypatch, script)
    events = L.run(make_rig(), content=H.UNBOUND_TEXT, tm_params=None,
                   deeptutor=L.ingest_block(H.course_block("bound")))

    assert L.error_codes(events) == [], events
    assert events[-1]["type"] == "done"
    moves = L.learning_events(events)
    assert len(moves) == 64, len(moves)
    assert [m["data"]["seq"] for m in moves] == list(range(64))
    for event in moves:
        assert event["data"]["course_id"] == H.CID_LINEAR
        assert L.schema_errors(L.LEARNING_SCHEMA, "event", event["data"]) == []
