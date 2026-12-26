"""Course binding on live turns.

Uses the course identity harness (read only) for an offline turn runtime, scripted JEV and REST client.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env, proposals_of

pytestmark = pytest.mark.asyncio


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    course_env = build_env(monkeypatch, tmp_path)
    from deeptutor.learning.course_binding import CourseBindingService

    # REST preference updates go to the same session store the turns use.
    monkeypatch.setattr(
        CourseBindingService, "session_store_provider", staticmethod(lambda: course_env.turns.store)
    )
    return course_env


def _seed_legacy(path_id: str, session_id: str) -> None:
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
    )
    from deeptutor.learning.storage import LearningStore

    store = LearningStore()
    progress = LearningProgress(book_id=path_id, name="旧教案")
    progress.modules = [
        LearningModule(
            id="m1",
            name="第一章",
            order=0,
            knowledge_points=[
                KnowledgePoint(id="k", name="向量", type=KnowledgeType.MEMORY, module_id="m1")
            ],
        )
    ]
    store.save(progress)
    store.bind_session(path_id, session_id)


async def test_accepting_an_upgrade_card_from_its_conversation(env: CourseEnv) -> None:
    """Item 1: adopt with the requesting member conversation and its upgrade proposal."""
    plain = await env.turns.send(None, "旧对话", capability="chat", workspace_mode="")
    sid = plain.session_id
    _seed_legacy("legacy-path", sid)
    jev_before = len(env.jev.bodies)
    turn = await env.turns.send(sid, "继续学习", mastery_path_id="legacy-path")
    proposals = proposals_of(turn.events)
    assert [p["kind"] for p in proposals] == ["upgrade"]
    assert len(env.jev.bodies) == jev_before, "an upgrade proposal makes no JEV call"
    response = await env.api.post(
        "/api/courses",
        json={
            "discipline": "math",
            "canonical_name": "旧教案",
            "adopt_path_id": "legacy-path",
            "session_id": sid,
            "proposal_id": proposals[0]["proposal_id"],
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["binding"]["state"] == "bound" and body["binding"]["session_id"] == sid
    view = await env.session_view(sid)
    assert [p["status"] for p in view["proposals"]] == ["accepted"]
    assert env.turn_record(turn.turn_id)["path_id"] == "legacy-path"


async def test_binding_wins_over_a_stale_requested_path(env: CourseEnv) -> None:
    """Item 2: a bound chat sending another path id runs on its course path (no mismatch error)."""
    linalg = await env.create_course("线性代数", "math")
    other = await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    second = await env.turns.send(first.session_id, "继续", mastery_path_id=other["path_id"])
    assert env.turn_record(second.turn_id) is None, "no learning event means no academic record"
    assert second.course["course_id"] == linalg["course_id"]


async def test_rest_change_updates_the_preference(env: CourseEnv) -> None:
    """Item 2: correct moves the session's mastery_path_id preference to the new course path."""
    await env.create_course("线性代数", "math")
    other = await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    response = await env.api.put(
        f"/api/courses/sessions/{first.session_id}",
        json={"course_id": other["course_id"], "mode": "correct"},
    )
    assert response.status_code == 200, response.text
    session = await env.turns.store.get_session(first.session_id)
    assert session["preferences"]["mastery_path_id"] == other["path_id"]


async def test_a_later_topic_entry_leaves_a_pending_binding_to_the_cards(env: CourseEnv) -> None:
    """After the first turn the binding changes only through cards and REST."""
    linalg = await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5}
    first = await env.turns.send(None, "线性代数和概率论")
    assert (await env.binding(first.session_id))["state"] == "pending"
    rows_before = env.binding_rows(first.session_id)
    second = await env.turns.send(first.session_id, "开始", mastery_path_id=linalg["path_id"])
    assert env.binding_rows(first.session_id) == rows_before
    assert second.course["status"] == "pending"
    response = await env.api.put(
        f"/api/courses/sessions/{first.session_id}",
        json={"course_id": linalg["course_id"], "mode": "resolve"},
    )
    assert response.status_code == 200, response.text
    assert (await env.binding(first.session_id))["state"] == "bound"


async def test_unbound_turn_keeps_the_remembered_path(env: CourseEnv) -> None:
    """Item 6: an unbound teaching turn does not blank the mastery_path_id preference."""
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.1}
    first = await env.turns.send(None, "随便问问")
    await env.turns.store.update_session_preferences(first.session_id, {"mastery_path_id": "kept"})
    await env.turns.send(first.session_id, "再问")
    session = await env.turns.store.get_session(first.session_id)
    assert session["preferences"]["mastery_path_id"] == "kept"


async def test_course_cards_survive_reload(env: CourseEnv) -> None:
    """Item 3: the proposal and session meta are in the persisted message events."""
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    turn = await env.turns.send(None, "线性代数的特征值")
    messages = await env.turns.store.get_messages(turn.session_id)
    assistant = [m for m in messages if m["role"] == "assistant"][-1]
    metas = [e.get("metadata") or {} for e in assistant["events"]]
    assert any("tm_course_proposal" in meta for meta in metas), assistant["events"]
    assert any("tm_course" in meta for meta in metas)


async def test_failed_course_match_keeps_committed_regeneration_void(
    env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing academic side cannot roll back the void; the replacement runs unbound."""
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    before = env.binding_rows(first.session_id)
    proposals_before = env.proposal_rows(first.session_id)

    from deeptutor.learning.application import LearningApplication

    def refuse(_self, **_kwargs):
        raise RuntimeError("match refused")

    monkeypatch.setattr(LearningApplication, "commit_turn", refuse)
    monkeypatch.setattr(LearningApplication, "existing_turn_commit", refuse)
    _session, turn = await env.turns.runtime.regenerate_last_turn(first.session_id)
    await env.turns.drain(turn["id"])
    regenerated = env.turns.result(first.session_id, turn["id"])
    assert regenerated.course["status"] == "none"
    assert env.turn_record(first.turn_id)["status"] == "superseded"
    assert env.binding_rows(first.session_id) == before, "the binding stays"
    assert env.proposal_rows(first.session_id) == proposals_before
    total = (
        sqlite3.connect(env.db_path).execute("SELECT COUNT(*) FROM tm_turn_records").fetchone()[0]
    )
    assert total == 1


async def test_dismissed_shift_card_does_not_return(env: CourseEnv) -> None:
    """Item 5: after dismissing a shift to Y, a later shift to Y is not raised again."""
    await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.95, "概率论": 0.02}
    first = await env.turns.send(None, "线性代数的特征值")
    env.jev.probs = {"线性代数": 0.1, "概率论": 0.99}
    second = await env.turns.send(first.session_id, "贝叶斯公式")
    shift = [p for p in proposals_of(second.events) if p["kind"] == "shift"][0]
    dismissed = await env.api.post(
        f"/api/courses/sessions/{first.session_id}/proposals/{shift['proposal_id']}/dismiss"
    )
    assert dismissed.status_code == 200
    third = await env.turns.send(first.session_id, "再问贝叶斯")
    assert [p for p in proposals_of(third.events) if p["kind"] == "shift"] == []


async def test_storage_failure_runs_the_turn_unbound(
    env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 8: a failing commit leaves an unbound course block and the turn completes."""
    from deeptutor.learning.application import LearningApplication
    from deeptutor.learning.course_store import CourseStore

    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}

    def broken(self, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(LearningApplication, "commit_turn", broken)
    turn = await env.turns.send(None, "线性代数的特征值")
    assert turn.course["status"] == "none" and turn.course["course_id"] == ""
    assert proposals_of(turn.events) == []
    assert getattr(turn.events[-1].type, "value", "") == "done"

    def broken_read(self, _session_id):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(CourseStore, "open_binding", broken_read)
    second = await env.turns.send(None, "再来")
    assert second.course["status"] == "none"


async def test_correct_settles_the_old_cards(env: CourseEnv) -> None:
    """Item 9: after correct, the attach notice naming the old course is no longer open."""
    await env.create_course("线性代数", "math")
    other = await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    await env.api.put(
        f"/api/courses/sessions/{first.session_id}",
        json={"course_id": other["course_id"], "mode": "correct"},
    )
    view = await env.session_view(first.session_id)
    assert all(p["status"] != "open" for p in view["proposals"]), view["proposals"]


async def test_validation_errors_use_the_frozen_body(env: CourseEnv) -> None:
    """Item 13: a malformed body is 422 with {"detail": {"code", "message"}}."""
    response = await env.api.post("/api/courses", json={"canonical_name": 3})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_request" and detail["message"]


async def test_coordinator_matches_once_and_again_after_a_void(env: CourseEnv) -> None:
    """match_course replays without JEV; voiding the first turn withdraws its candidates."""
    from deeptutor.access.account import current_principal
    from deeptutor.learning.course_binding import CourseTurnCoordinator
    from deeptutor.learning.storage import LearningStore
    from deeptutor.learning.turn_hooks import CourseMatchRequest
    from deeptutor.services.session.events import TurnVoided
    from deeptutor.services.workspace.context import current_workspace_id

    await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5}
    coordinator = CourseTurnCoordinator()
    request = CourseMatchRequest(session_id="s-direct", turn_id="t-1", content="线性代数和概率论")
    plan = await coordinator.match_course(request)
    assert plan.status == "pending" and plan.proposal.kind == "candidates"
    assert plan.proposal.turn_id == "t-1"
    jev_calls = len(env.jev.bodies)
    replay = await coordinator.match_course(request)
    assert len(env.jev.bodies) == jev_calls, "a repeated match makes no JEV call"
    assert replay.proposal.proposal_id == plan.proposal.proposal_id
    LearningStore()._application.void_turn(
        TurnVoided(
            event_id="void-1",
            user_id=current_principal().user_id,
            workspace_id=current_workspace_id(),
            session_id="s-direct",
            occurred_at=1.0,
            turn_ids=("t-1",),
            message_ids=(),
        )
    )
    assert [row["status"] for row in env.proposal_rows("s-direct")] == ["superseded"]
    assert (await env.binding("s-direct")) is None
    again = await coordinator.match_course(
        CourseMatchRequest(session_id="s-direct", turn_id="t-2", content="线性代数和概率论")
    )
    assert len(env.jev.bodies) > jev_calls, "the next turn matches again"
    assert again.proposal.turn_id == "t-2"
    assert json.loads(env.proposal_rows("s-direct")[-1]["payload_json"])["turn_id"] == "t-2"


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("cancel_kind", ["cancel", "shutdown", "lost"])
async def test_unstarted_runner_finishes_academic_turn(
    env: CourseEnv, monkeypatch, bound, cancel_kind
) -> None:
    from deeptutor.learning.course_binding import CourseTurnCoordinator
    from deeptutor.runtime.coordination.memory import MemoryCoordinator
    from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

    runtime = env.turns.runtime
    coordinator = MemoryCoordinator()
    coordinator.mode = "redis"
    runtime.coordinator = coordinator
    runtime.owner_id = "worker"
    session = await env.turns.store.create_session()
    if bound:
        await env.create_course("Synthetic algebra", session_id=session["id"])
    academic = compose_turn_changes(env.turns.store).hooks.coordinator
    finish_calls = []
    original_finish = academic.finish
    shift_entered = asyncio.Event()
    shift_stopped = asyncio.Event()

    async def finish(turn_id, **kwargs):
        finish_calls.append((turn_id, kwargs["status"]))
        await original_finish(turn_id, **kwargs)
        # Verify that finish awaits cancellation, including asynchronous teardown.
        if bound:
            assert shift_stopped.is_set()

    async def shift(plan):
        shift_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            shift_stopped.set()

    monkeypatch.setattr(academic, "finish", finish)
    monkeypatch.setattr(academic, "_shift", shift)
    try:
        _, turn = await runtime.start_turn(env.turns.payload(session["id"], "continue"))
        execution = runtime._executions[turn["id"]]
        # No await between scheduling and cancellation: the runner cannot start.
        if cancel_kind == "lost":
            execution.lease_lost = True
        if cancel_kind == "shutdown":
            execution.shutdown_requested = True
        execution.task.cancel()
        plan = CourseTurnCoordinator._plans[turn["id"]]
        assert plan.tasks_started
        if bound:
            assert plan.shift_task is not None
            await asyncio.wait_for(shift_entered.wait(), 2)
        async with asyncio.timeout(2):
            # gather() returns at once for a task that has ended, before its callback starts the cleanup.
            while execution.cleanup_task is None:
                await asyncio.sleep(0)
        await execution.cleanup_task
        expected = "failed" if cancel_kind == "shutdown" else "cancelled"
        assert finish_calls == [(turn["id"], expected)]
        assert turn["id"] not in CourseTurnCoordinator._plans
        assert not runtime._executions
        if bound:
            assert plan.shift_task.done()
            assert shift_stopped.is_set()
            assert plan.shift_task not in CourseTurnCoordinator._background
        else:
            record = env.turn_record(turn["id"])
            assert record["finished_at"] is not None
            assert record["status"] == expected
        if cancel_kind == "lost":
            assert turn["id"] in coordinator._known_turns
        else:
            assert turn["id"] not in coordinator._known_turns
            assert await coordinator.get_lease(turn["id"]) is None
        assert env.turns.entered == 0
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.parametrize("bound", [False, True])
async def test_lost_lease_after_course_opening_finishes_academic_turn(
    env: CourseEnv, monkeypatch, bound
) -> None:
    from deeptutor.learning.course_binding import CourseTurnCoordinator
    from deeptutor.runtime.coordination.memory import MemoryCoordinator
    from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

    runtime = env.turns.runtime
    coordinator = MemoryCoordinator()
    coordinator.mode = "redis"
    runtime.coordinator = coordinator
    runtime.owner_id = "worker"
    session = await env.turns.store.create_session()
    if bound:
        await env.create_course("Synthetic algebra", session_id=session["id"])
    academic = compose_turn_changes(env.turns.store).hooks.coordinator
    original_finish = academic.finish
    original_open = runtime._open_course
    finish_calls = []
    executions = []
    opened = asyncio.Event()
    shift_entered = asyncio.Event()
    shift_stopped = asyncio.Event()

    async def finish(turn_id, **kwargs):
        finish_calls.append((turn_id, kwargs["status"]))
        await original_finish(turn_id, **kwargs)
        if bound:
            assert shift_stopped.is_set()

    async def shift(plan):
        shift_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            shift_stopped.set()

    async def open_then_block(execution, *args, **kwargs):
        executions.append(execution)
        await original_open(execution, *args, **kwargs)
        if bound:
            await asyncio.wait_for(shift_entered.wait(), 2)
        else:
            assert env.turn_record(execution.turn_id)["finished_at"] is None
        opened.set()
        await asyncio.Event().wait()

    async def failed_command_poll(*args, **kwargs):
        await opened.wait()
        raise RuntimeError("command polling lost ownership")

    monkeypatch.setattr(academic, "finish", finish)
    monkeypatch.setattr(academic, "_shift", shift)
    monkeypatch.setattr(runtime, "_open_course", open_then_block)
    monkeypatch.setattr(coordinator, "read_commands", failed_command_poll)
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(
                runtime.start_turn(env.turns.payload(session["id"], "continue")), 2
            )
        assert opened.is_set()
        execution = executions[0]
        assert execution.lease_lost
        assert execution.task is None
        assert execution.preparation_task is None
        assert execution.lease_heartbeat is None
        assert finish_calls == [(execution.turn_id, "failed")]
        assert execution.turn_id not in CourseTurnCoordinator._plans
        assert not runtime._executions
        if bound:
            assert shift_stopped.is_set()
            assert not CourseTurnCoordinator._background
        else:
            record = env.turn_record(execution.turn_id)
            assert record["finished_at"] is not None
            assert record["status"] == "failed"
        assert not execution.terminal_persisted
        assert not execution.lease_released
        assert (await env.turns.store.get_turn(execution.turn_id))["status"] == "running"
        assert execution.turn_id in coordinator._known_turns
        assert await coordinator.get_lease(execution.turn_id) is not None
        assert env.turns.entered == 0
    finally:
        for execution in executions:
            if execution.turn_id in CourseTurnCoordinator._plans:
                await original_finish(execution.turn_id, status="failed")
        await runtime.close()
        await coordinator.close()
