"""Supplementary commit-hook checks with the real learning database."""

import asyncio
import json
import threading

import pytest

from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.models import TopicMetadata
from deeptutor.learning.service import LearningService
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured
from tests.learning.test_point_learning_record import request
from tests.learning.test_point_learning_record import world as world

pytestmark = pytest.mark.real_llm_resolver


def finish():
    jobs = ConditionJobs.shared()
    with jobs._lock:
        pending = tuple(jobs._pending)
    for future in pending:
        future.result(timeout=10)


def test_committed_focus_writes_once_and_keeps_its_conditions_version(world, configured):
    app, course, _ = world
    app.put_topic(TopicMetadata(path_id=course.path_id, goal="能处理含负数的列表"), [])
    script, calls = configured
    script({"conditions": CONDITIONS}, PASS)
    assert app.ingest(request(world)).status == "ok"
    finish()
    point = app.load(course.path_id).modules[0].knowledge_points[0]
    assert point.objective_conditions == CONDITIONS
    assert point.objective_conditions_version
    assert app.ingest(request(world, turn="second")).status == "ok"
    finish()
    second = app.load(course.path_id).modules[0].knowledge_points[0]
    assert second.objective_conditions_version == point.objective_conditions_version
    assert len(calls) == 2
    assert "<course_goal>\n能处理含负数的列表\n" in calls[0][1]["prompt"]
    assert "<book_excerpt>\n\n</book_excerpt>" in calls[0][1]["prompt"]


@pytest.mark.parametrize("failure", ["timeout", "needs_rewrite"])
def test_failed_or_needs_rewrite_conditions_are_retried_after_next_commit(
    world, configured, failure
):
    app, course, _ = world
    script, _ = configured
    script(
        *(
            [TimeoutError("synthetic timeout")]
            if failure == "timeout"
            else [{"conditions": ["写出循环。"]} for _ in range(4)]
        )
    )
    assert app.ingest(request(world)).status == "ok"
    finish()
    before = app.load(course.path_id).modules[0].knowledge_points[0]
    assert before.objective_conditions_status == (None if failure == "timeout" else "needs_rewrite")
    script({"conditions": CONDITIONS}, PASS)
    assert app.ingest(request(world, turn="second")).status == "ok"
    finish()
    assert (
        app.load(course.path_id).modules[0].knowledge_points[0].objective_conditions == CONDITIONS
    )


def test_a_rewrite_before_the_worker_starts_invalidates_the_original_turn(world, configured):
    app, course, _ = world
    _, calls = configured
    progress = app.load(course.path_id)
    LearningService(app._learning).replace_modules_for_path(course.path_id, progress.modules)
    asyncio.run(app._write_point_conditions(course.path_id, "kp-0", None))
    assert calls == []
    assert app.load(course.path_id).modules[0].knowledge_points[0].objective_conditions == []


@pytest.mark.parametrize("change", ["rewrite", "remove", "disable"])
def test_in_flight_result_is_discarded_after_outline_changes(
    world, configured, monkeypatch, change
):
    from deeptutor.learning import objective_conditions
    from deeptutor.services.config.runtime_settings import get_runtime_settings_service

    app, course, _ = world
    started, release = threading.Event(), threading.Event()
    calls = []

    async def complete(_config, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            started.set()
            assert release.wait(10)
            return json.dumps({"conditions": CONDITIONS})
        return json.dumps(PASS)

    monkeypatch.setattr(objective_conditions, "complete_with_config", complete)
    try:
        assert app.ingest(request(world)).status == "ok"
        assert started.wait(5)
        assert app.ingest(request(world, turn="second")).status == "ok"
        assert len(calls) == 1
        if change == "disable":
            get_runtime_settings_service().save_system({"student_model_enabled": False})
        else:
            modules = app.load(course.path_id).modules
            if change == "remove":
                modules[0].knowledge_points.pop(0)
            LearningService(app._learning).replace_modules_for_path(course.path_id, modules)
    finally:
        release.set()
        finish()
    progress = app.load(course.path_id)
    if change == "remove":
        assert "kp-0" not in [p.id for m in progress.modules for p in m.knowledge_points]
    else:
        assert progress.modules[0].knowledge_points[0].objective_conditions == []


def test_missing_path_or_point_does_not_start_a_condition_model(world, configured):
    app, course, _ = world
    _, calls = configured
    asyncio.run(app._write_point_conditions("missing-path", "kp-0", None))
    asyncio.run(app._write_point_conditions(course.path_id, "missing-point", None))
    assert calls == []


def test_background_scheduling_failure_does_not_undo_teaching_records(world, configured):
    app, course, _ = world
    _, calls = configured
    (app._root / ".condition-locks").write_text("synthetic blocked directory")
    assert app.ingest(request(world)).status == "ok"
    assert app.load(course.path_id)._point_records[0]["taught"] == "A fact was taught"
    assert calls == []
