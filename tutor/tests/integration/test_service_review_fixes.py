"""A practice card that is not planned logs why."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tm.services.practice import PracticeCardPlanner


def _planner(enabled=True, active=True, snapshot=None):
    logs = []
    host = SimpleNamespace()
    owner = SimpleNamespace(_host=host, valves=SimpleNamespace(enable_practice_cards=enabled),
                            _log=lambda level, code, **kv: logs.append((code, kv)))
    p = PracticeCardPlanner(owner)
    p.view = SimpleNamespace(active=active, snapshot=snapshot or {})
    return p, logs


@pytest.mark.parametrize("kwargs,action,reason", [
    ({}, "none", "no_practice_handoff"),
    ({"enabled": False}, "practice", "disabled"),
    ({"active": False}, "practice", "snapshot_not_ready"),
    ({"snapshot": {"open_question": {"q": 1}}}, "practice", "open_question_exists"),
    ({}, "practice", "no_turn_focus"),
])
def test_plan_skip_logs_reason(kwargs, action, reason):
    p, logs = _planner(**kwargs)
    assert p.plan(action, {"topic": "x"}) is None
    assert logs[-1][0] == "practice_plan_skip" and logs[-1][1]["reason"] == reason
