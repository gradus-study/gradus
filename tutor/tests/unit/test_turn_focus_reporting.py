"""The arc planner's explicit per-point focus reports, up to the learning-event relay."""

import copy
from types import SimpleNamespace

import pytest

from tm.services.academic_contracts import MAX_PAYLOAD_BYTES, LearningEvent, TurnFocusPoint
from tm.services.turn_focus_reporting import focus_candidates, focus_event, payload_size

CANDIDATES = {
    "kp_0": {"id": "kp-chain", "name": "Chain rule", "current": True},
    "kp_1": {"id": "kp-mean", "name": "Multivariable mean-value theorem", "current": False},
}


def wire_point(**changes):
    return TurnFocusPoint(
        kp_id="kp-chain",
        relation="teach",
        coverage="partial",
        learner_said="Asked to continue.",
        taught="A composition.",
        **changes,
    ).model_dump()


@pytest.mark.parametrize("key", ["learner_said", "taught"])
@pytest.mark.parametrize("newline", ["\r", "\n", "\x85", "\u2028", "\u2029"])
def test_newlines_are_rejected_by_the_wire_model(key, newline):
    point = wire_point()
    point[key] = "Text" + newline
    with pytest.raises(ValueError):
        TurnFocusPoint.model_validate(point)


def test_unicode_lengths_and_size_limits_without_truncating():
    point = {**wire_point(), "learner_said": "😀" * 120, "taught": "😀" * 200}
    assert TurnFocusPoint.model_validate(point).model_dump() == point
    four = [{**point, "kp_id": str(i) * 128} for i in range(4)]
    assert payload_size(four, "new_topic") < MAX_PAYLOAD_BYTES
    # Control characters expand in JSON even though the Unicode lengths are legal.
    oversized = [{**p, "learner_said": "\x00" * 120, "taught": "\x00" * 200} for p in four]
    assert payload_size(oversized, "continue") > MAX_PAYLOAD_BYTES
    assert (
        focus_event(oversized, "continue", candidate_ids=frozenset(p["kp_id"] for p in oversized))
        is None
    )


def test_relay_preserves_last_focus_and_rejects_duplicates_immediate_and_old_ingest(caplog):
    import test_tm_service as svc

    from service.tm_service.learning import LearningEventRelay
    from service.tm_service.schemas import TurnRequest

    harness = svc.TmServiceTests()
    declared = harness._bound_course_block()
    declared["learning_ingest"] = {"schema": "tm.learning_event.v6"}
    request = harness._request(deeptutor=declared)
    relay = LearningEventRelay(TurnRequest.model_validate(request))
    focus = {
        "type": "learning_event",
        "data": {
            "event_type": "turn_focus",
            "kp_id": None,
            "payload": {"points": [], "navigation": "none"},
        },
    }
    assert relay.add_now(focus) is None
    assert relay.add(focus)
    assert not relay.add(focus)
    move = {
        "type": "learning_event",
        "data": {
            "event_type": "move_executed",
            "phase": "performance",
            "move": "explain_concept",
            "payload": {},
        },
    }
    assert relay.add(move)
    events = relay.flush()
    assert [e.data["event_type"] for e in events] == ["move_executed", "turn_focus"]
    assert [e.data["seq"] for e in events] == [0, 1]
    assert relay.flush() == []
    invalid = copy.deepcopy(focus)
    invalid["data"]["payload"]["points"] = [{**wire_point(), "taught": "PRIVATE\n"}]
    invalid["data"]["kp_id"] = "kp-chain"
    other = LearningEventRelay(TurnRequest.model_validate(request))
    assert not other.add(invalid)
    assert "invalid_event" in caplog.text and "PRIVATE" not in caplog.text
    declared["learning_ingest"] = {"schema": "tm.learning_event.v2"}
    old = LearningEventRelay(TurnRequest.model_validate(harness._request(deeptutor=declared)))
    assert not old.enabled and not old.add(focus)


def test_candidate_adapter_freezes_the_v4_points_with_objectives_and_current_conditions():
    import snapshot_v4 as V3

    from tm.services.snapshot_view import MasterySnapshotView

    candidates = focus_candidates(MasterySnapshotView(V3.example("mid_course")))
    assert candidates == {
        "kp_0": {
            "id": "SYNTH-kp-1",
            "name": "Sample space",
            "current": False,
            "objective": "List the outcomes of a finite random experiment.",
            "conditions": [],
        },
        "kp_1": {
            "id": "SYNTH-kp-2",
            "name": "Event intersection",
            "current": False,
            "objective": None,
            "conditions": [],
        },
        "kp_2": {
            "id": "SYNTH-kp-3",
            "name": "Conditional probability",
            "current": True,
            "objective": "Calculate a conditional probability by restricting the sample space.",
            "conditions": [{
                "condition_id": "cond-1",
                "text": "Count outcomes meeting both events.",
                "attainment": "met_with_help",
                "evidence_count": 2,
                "last_date": "2026-12-20",
            }],
        },
    }
    assert focus_candidates(MasterySnapshotView(V3.example("unavailable"))) == {}
    view = SimpleNamespace(active=True, points=lambda: [{"id": "a"}, {"id": "a"}])
    assert focus_candidates(view) == {}


def test_qa_before_teach_selector_mixed_coverage_and_envelope_validator():
    rows = [
        {**wire_point(), "relation": "qa", "coverage": "complete"},
        {**wire_point(), "kp_id": "kp-mean"},
    ]
    event = focus_event(
        rows, "continue", candidate_ids=frozenset(r["id"] for r in CANDIDATES.values())
    )
    assert [(p["relation"], p["coverage"]) for p in event["payload"]["points"]] == [
        ("qa", "complete"),
        ("teach", "partial"),
    ]
    assert event["kp_id"] == "kp-mean"
    envelope = dict(
        schema="tm.learning_event.v6", session_id="s", turn_id="t", course_id="course-1", seq=1, **event
    )
    LearningEvent.model_validate(envelope)
    with pytest.raises(ValueError):
        LearningEvent.model_validate({**envelope, "kp_id": "kp-chain"})
    duplicate = copy.deepcopy(envelope)
    duplicate["payload"]["points"].append({**rows[0], "taught": "A different summary."})
    with pytest.raises(ValueError):
        LearningEvent.model_validate(duplicate)
