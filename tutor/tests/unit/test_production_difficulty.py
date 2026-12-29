"""Production-move difficulty label and practice difficulty from the v3 mastery value.

Synthetic snapshots only. No learner data, question bank data, network or model calls.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import snapshot_v3 as V3

from plugin.tm.services.learning_moves import LearningMoveEmitter
from plugin.tm.services.practice import (
    MasteryDifficulty,
    MasterySnapshotView,
    PracticeCardPlanner,
)
from service.tm_service.learning import LearningEventRelay
from service.tm_service.schemas import TurnRequest


class _Owner:
    def __init__(self, focus_point=None) -> None:
        self.valves = SimpleNamespace(enable_practice_cards=True, emit_learning_events=True,
                                      move_engine="off")
        self.logs: list = []
        # The turn's JEV-chosen focus point (a stub here; the real decider is gated in
        # tests/unit/test_turn_focus.py). Practice and the move difficulty both attach to it.
        self._turn_focus = SimpleNamespace(point=lambda: focus_point)

    def _log(self, level, code, **kv) -> None:
        self.logs.append((level, code, kv))


def _metadata(level: float | None = 0.5, *, prereq_level: float | None = None) -> dict:
    """Current point ``kp`` (合成知识点) and, when ``prereq_level`` is given, prerequisite ``kp-p``."""
    prereqs = [V3.prerequisite("kp-p", "合成前置", level=prereq_level)] if prereq_level is not None else []
    return V3.metadata(V3.snapshot(V3.current("kp", "合成知识点", level=level), prereqs))


def _focus(meta: dict, kp_id: str = "kp") -> dict:
    return MasterySnapshotView.from_metadata(meta).point_by_id(kp_id)


def _emitter(metadata: dict, focus_point=None) -> tuple[LearningMoveEmitter, PracticeCardPlanner]:
    if focus_point is None:
        focus_point = _focus(metadata)
    owner = _Owner(focus_point)
    planner = PracticeCardPlanner(owner)
    owner._practice = planner
    planner.begin_turn(metadata)
    emitter = LearningMoveEmitter(owner)
    emitter.begin_turn(metadata)
    return emitter, planner


def _relay() -> LearningEventRelay:
    turn = TurnRequest.model_validate({
        "schema_version": "tm.turn_request.v9", "handoff_allowed": False, "attachments": [], "earlier_turns": [], "style_card": {"description": "", "example": ""},
        "session_id": "s", "turn_id": "t", "user": {"id": "u"}, "messages": [{"role": "user", "content": "x"}],
        "metadata": {"deeptutor": {"learning_ingest": {"schema": "tm.learning_event.v3"}, "course_id": "c"}}})
    return LearningEventRelay(turn)


@pytest.mark.parametrize("level, expected", [(0.39, "2"), (0.4, "3"), (0.79, "3"), (0.8, "4")])
def test_production_move_records_the_mastery_value_difficulty(level, expected) -> None:
    emitter, _ = _emitter(_metadata(level))
    data = emitter.event_data("self_explain", "planner")
    assert data["move"] == "self_explain"
    assert data["payload"]["difficulty"] == expected


def test_non_production_move_has_no_difficulty_label() -> None:
    emitter, _ = _emitter(_metadata(0.5))
    data = emitter.event_data("think_aloud_demo", "planner")
    assert data["move"] == "think_aloud_demo"
    assert "difficulty" not in data["payload"]


def test_final_production_move_gets_the_difficulty_label() -> None:
    emitter, _ = _emitter(_metadata(0.5))
    data = emitter.event_data("complete_step", "planner")
    assert data["move"] == "complete_step"
    assert data["payload"]["difficulty"] == "3"


def test_an_untested_point_has_no_target_level() -> None:
    emitter, _ = _emitter(_metadata(None))
    assert "difficulty" not in emitter.event_data("self_explain", "planner")["payload"]
    assert MasteryDifficulty.target_level(_focus(_metadata(None))) == ""


def test_theta_and_tiers_are_not_read() -> None:
    """v3 has no θ; a stray key on a hand-built point never changes the label."""
    point = {**_focus(_metadata(0.1)), "theta": 1700, "tier": "high"}
    assert MasteryDifficulty.target_level(point) == "2"
    assert PracticeCardPlanner._difficulty(point) == "easy"


def test_the_practice_request_point_is_the_one_labelled_on_the_move_event() -> None:
    meta = _metadata(0.2, prereq_level=0.85)
    # JEV picked the prerequisite kp-p (not the current point, and not by name).
    emitter, planner = _emitter(meta, focus_point=_focus(meta, "kp-p"))
    request = planner.plan("practice", {"topic": "合成前置"})
    assert request["knowledge_point_id"] == "kp-p"
    assert emitter.event_data("self_explain", "planner")["payload"]["difficulty"] == "4"


def test_no_ready_snapshot_omits_the_difficulty_label() -> None:
    owner = _Owner()
    planner = PracticeCardPlanner(owner)
    owner._practice = planner
    planner.begin_turn(V3.metadata(V3.unavailable()))
    emitter = LearningMoveEmitter(owner)
    emitter.begin_turn(V3.metadata(V3.unavailable()))
    assert "difficulty" not in emitter.event_data("self_explain", "planner")["payload"]


def test_the_relay_accepts_difficulty_on_a_move_executed_event() -> None:
    emitter, _ = _emitter(_metadata(0.5))
    data = emitter.event_data("self_explain", "planner")
    relay = _relay()
    assert relay.add({"type": "learning_event", "data": data}) is True
    (wire,) = relay.flush()
    assert wire.data["payload"]["difficulty"] == "3"


def test_practice_plan_uses_the_mastery_value_difficulty() -> None:
    meta = _metadata(0.9)
    planner = PracticeCardPlanner(_Owner(_focus(meta)))
    planner.begin_turn(meta)
    request = planner.plan("practice", {"topic": "合成知识点"})
    assert request["difficulty"] == "hard"


@pytest.mark.parametrize("level, expected", [(0.39, "easy"), (0.4, "medium"), (0.74, "medium"), (0.75, "hard"),
                                             (None, "medium")])
def test_practice_difficulty_bands(level, expected) -> None:
    assert PracticeCardPlanner._difficulty(_focus(_metadata(level))) == expected


def test_practice_writer_note_points_at_book_exercises() -> None:
    assert "书上的习题" in PracticeCardPlanner.WRITER_NOTE
    assert "题库" not in PracticeCardPlanner.WRITER_NOTE
    assert "不要写练习题" in PracticeCardPlanner.WRITER_NOTE
