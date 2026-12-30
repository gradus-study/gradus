"""Condition-write races after real teaching turns commit."""

import asyncio
import json

import pytest

from deeptutor.learning.service import LearningService
from tests.learning.test_condition_turns import (
    learning_turn as learning_turn,
)
from tests.learning.test_condition_turns import (
    wait_for_conditions,
)
from tests.learning.test_judgement_turns import rows
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured

pytestmark = pytest.mark.real_llm_resolver


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rewrite", "remove", "disable"])
async def test_in_flight_result_is_discarded_after_outline_changes(
    learning_turn, monkeypatch, change
):
    from deeptutor.learning import objective_conditions
    from deeptutor.services.config.runtime_settings import get_runtime_settings_service

    store, course, send, _ = learning_turn
    loop = asyncio.get_running_loop()
    started = loop.create_future()
    gate = None
    calls = []

    async def complete(_config, **kwargs):
        nonlocal gate
        calls.append(kwargs)
        if len(calls) == 1:
            gate = asyncio.get_running_loop().create_future()
            loop.call_soon_threadsafe(started.set_result, None)
            await gate
            return json.dumps({"conditions": CONDITIONS})
        return json.dumps(PASS)

    monkeypatch.setattr(objective_conditions, "complete_with_config", complete)
    try:
        await send()
        await started
        if change == "disable":
            get_runtime_settings_service().save_system({"student_model_enabled": False})
        else:
            modules = store.load(course.path_id).modules
            if change == "remove":
                modules[0].knowledge_points.pop(0)
            LearningService(store).replace_modules_for_path(course.path_id, modules)
    finally:
        if gate is not None:
            gate.get_loop().call_soon_threadsafe(gate.set_result, None)
        await wait_for_conditions()
    progress = store.load(course.path_id)
    if change == "remove":
        assert "loops" not in [p.id for m in progress.modules for p in m.knowledge_points]
    else:
        assert progress.modules[0].knowledge_points[0].objective_conditions == []
    assert send.judgements == []


@pytest.mark.asyncio
async def test_background_scheduling_failure_does_not_undo_teaching_records(learning_turn):
    store, course, send, (_, calls) = learning_turn
    (store._root / ".condition-locks").write_text("synthetic blocked directory")
    await send()
    assert store.load(course.path_id)._point_records[0]["taught"] == "从列表首项开始比较。"
    assert rows(store, "mastery_judgement_queue")[0]["status"] == "pending"
    assert calls == send.judgements == []
