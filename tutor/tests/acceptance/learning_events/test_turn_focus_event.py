"""turn_focus over the service wire, with and without a bound course."""

from __future__ import annotations

import course_harness as H
import dialogue_tool_protocol
import learning_harness as L
import pytest

import teaching_pipe
from tm.services.moves import MOVE_VOCAB_VERSION

#: A turn_focus as the pipe hands it to the relay (identity fields are the relay's job).
PIPE_FOCUS_EVENT = {
    "event_type": "turn_focus",
    "kp_id": "kp-linear-1",
    "payload": {"points": [{"kp_id": "kp-linear-1", "relation": "teach", "coverage": "partial",
                           "learner_said": "请讲解这个知识点。", "taught": "知识点的定义与一个例子。"}],
                "navigation": "continue"},
}


def _turn(rig: H.Rig, course="bound", *, content: str = H.UNBOUND_TEXT, snapshot: bool = True, **ingest) -> list:
    if course == "bound":
        course = H.course_block("bound")
    return L.run(rig, content=content, tm_params=None, deeptutor=L.ingest_block(course, snapshot=snapshot, **ingest))


def _lines(events: list) -> list:
    return [e["data"] for e in L.learning_events(events)]


def test_delivered_turn_emits_one_turn_focus_last_before_done(make_rig) -> None:
    """The planner's report of the turn, with the identity of the request, after everything the student sees."""
    events = _turn(make_rig(), H.course_block("bound"))
    types = [e["type"] for e in events]
    assert "error" not in types and types[-2:] == ["learning_event", "done"], types
    (focus,) = _lines(events)
    assert L.schema_errors(L.LEARNING_SCHEMA, "event", focus) == []
    assert L.schema_errors(L.STREAM_SCHEMA, "event", {"type": "learning_event", "data": focus}) == []
    assert isinstance(focus.pop("created_at"), (int, float))
    assert focus == {"schema": "tm.learning_event.v5", "session_id": "p302-session", "turn_id": "turn-1",
                     "course_id": H.CID_LINEAR, "seq": 0, "move_vocab_version": MOVE_VOCAB_VERSION,
                     **PIPE_FOCUS_EVENT}


@pytest.mark.parametrize("course", ["pending", None])
def test_without_a_bound_course_reports_an_empty_focus_with_null_course_id(make_rig, course) -> None:
    """A pending or absent course reports the delivered turn without claiming any course point."""
    events = _turn(make_rig(), course and H.course_block(course), snapshot=False)
    (focus,) = _lines(events)
    assert H.content_text(events)
    assert focus["course_id"] is None and focus["kp_id"] is None
    assert focus["payload"] == {"points": [], "navigation": "none"}
    assert L.schema_errors(L.LEARNING_SCHEMA, "event", focus) == []
    assert L.schema_errors(L.STREAM_SCHEMA, "event", {"type": "learning_event", "data": focus}) == []


def test_identical_requests_yield_identical_events_apart_from_the_timestamp(make_rig) -> None:
    first, second = ([{**line, "created_at": 0} for line in _lines(_turn(make_rig(name)))] for name in ("a", "b"))
    assert first == second and len(first) == 1


@pytest.mark.parametrize("course", ["bound", None])
def test_turn_without_snapshot_emits_empty_focus_and_preserves_course_identity(make_rig, course) -> None:
    """Missing course points produce an empty report, not a missing turn or a lost course binding."""
    events = _turn(make_rig(), course, snapshot=False)
    (focus,) = _lines(events)
    assert H.content_text(events)
    assert [e["type"] for e in events][-2:] == ["learning_event", "done"]
    assert focus["course_id"] == (H.CID_LINEAR if course == "bound" else None)
    assert focus["kp_id"] is None
    assert focus["payload"] == {"points": [], "navigation": "none"}
    assert L.schema_errors(L.LEARNING_SCHEMA, "event", focus) == []


def test_only_a_declared_receiver_with_the_valve_on_gets_the_event(make_rig) -> None:
    """Switching the event off, by the request or by the valve, changes nothing the student sees."""
    assert teaching_pipe.Pipe.Valves.model_fields["emit_learning_events"].default is True
    assert L.service_valves().get("emit_learning_events", True) is True
    control = _turn(make_rig("control"))
    assert len(L.learning_events(control)) == 1 and H.content_text(control)

    other = {**L.ingest_block(H.course_block("bound"), snapshot=True),
             "learning_ingest": {"schema": "tm.learning_event.v0"}}
    silent = {
        "undeclared": _turn(make_rig("undeclared"), declared=False),
        "other_schema": L.run(make_rig("other"), content=H.UNBOUND_TEXT, tm_params=None, deeptutor=other),
        "valve_off": _turn(make_rig("off", valves={"emit_learning_events": False})),
    }
    for name, events in silent.items():
        assert L.learning_events(events) == [], name
        assert events[-1]["type"] == "done", name
        assert H.content_text(events) == H.content_text(control), name


def test_off_syllabus_focus_keeps_the_null_kp_on_the_wire(make_rig, monkeypatch) -> None:
    """An explicit empty planner report reaches the receiver as kp_id null and points []."""
    monkeypatch.setattr(dialogue_tool_protocol, "FOCUS", {"points": [], "navigation": "stay"})
    (focus,) = _lines(_turn(make_rig()))
    assert focus["course_id"] == H.CID_LINEAR
    assert focus["kp_id"] is None
    assert focus["payload"] == {"points": [], "navigation": "none"}
    assert L.schema_errors(L.LEARNING_SCHEMA, "event", focus) == []
    assert L.null_paths(focus) == ["kp_id"], "null is the explicit off-syllabus fact, nothing else"


@pytest.mark.parametrize("script,code", [
    ([("event", PIPE_FOCUS_EVENT), ("event", L.PIPE_MOVE_EVENT)], "empty_response"),
    ([("event", PIPE_FOCUS_EVENT), ("raise", RuntimeError("cut"))], "pipeline_error"),
], ids=["empty", "raised"])
def test_undelivered_turns_emit_no_learning_event(make_rig, monkeypatch, script, code) -> None:
    """A buffered event dies with a turn that ends empty or by an exception."""
    L.install_scripted_pipe(monkeypatch, script)
    events = _turn(make_rig())
    assert L.error_codes(events) == [code], events
    assert L.learning_events(events) == [] and events[-1]["type"] == "done"


def test_a_failed_reply_emits_no_turn_focus(make_rig, monkeypatch) -> None:
    monkeypatch.setattr(dialogue_tool_protocol, "REPLY", "")
    events = _turn(make_rig())
    assert len(L.error_codes(events)) == 1 and H.content_text(events) == ""
    assert L.learning_events(events) == [] and events[-1]["type"] == "done"


def test_a_command_turn_emits_no_learning_event(make_rig) -> None:
    events = _turn(make_rig(), content="/tm-course")
    assert "课程由 DeepTutor 管理" in H.content_text(events), events
    assert L.learning_events(events) == [] and events[-1]["type"] == "done"
