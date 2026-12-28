# Modified by the Gradus project, 2026.
"""Rejected admissions must leave the session free for another request."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.runtime.coordination.recovery import TurnRecoveryService
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests._support.timing import HANG_GUARD_S, ObservedCoordinator


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["selection", "preferences", "begin"])
async def test_rejected_admission_releases_coordinator_lease(tmp_path, monkeypatch, failure):
    """Validate rejection using a real store and the production coordinator."""
    store = SQLiteSessionStore(tmp_path / "admission.db")
    coordinator = MemoryCoordinator()
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    session = await store.create_session()
    payload = {
        "type": "start_turn",
        "session_id": session["id"],
        "capability": "chat",
        "content": "hello",
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
    }
    if failure == "selection":
        payload["config"] = {"selection_tutor_context": {"selected_text": " "}}
        expected = "needs selected text or the conversation"
    else:

        async def reject(*args, **kwargs):
            raise RuntimeError("admission storage failure")

        method = "update_session_preferences" if failure == "preferences" else "begin_turn"
        monkeypatch.setattr(store, method, reject)
        expected = "admission storage failure"
    try:
        for _ in range(2):
            with pytest.raises(RuntimeError, match=expected):
                await runtime.start_turn(payload)
            assert await store.get_active_turn(session["id"]) is None
            lease = await coordinator.acquire_turn(
                "probe", f"{runtime._coordination_scope}:{session['id']}", "probe-worker"
            )
            assert lease is not None
            assert await coordinator.release_turn(lease)
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat_cancel", [False, True])
async def test_cancelled_committed_admission_waits_for_worker_and_remains_recoverable(
    tmp_path, monkeypatch, repeat_cancel
):
    coordinator = ObservedCoordinator()
    # Use Redis's index-only recovery; released IDs must not remain discoverable.
    coordinator.mode = "redis"
    store = SQLiteSessionStore(tmp_path / "cancelled-admission.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    session = await store.create_session()
    committed = asyncio.Event()
    release_worker = threading.Event()
    worker_finished = threading.Event()
    loop = asyncio.get_running_loop()
    original_begin = store._begin_turn_sync

    def commit_then_block(*args, **kwargs):
        turn = original_begin(*args, **kwargs)
        loop.call_soon_threadsafe(committed.set)
        try:
            assert release_worker.wait(HANG_GUARD_S), "Admission worker was not released"
            return turn
        finally:
            worker_finished.set()

    monkeypatch.setattr(store, "_begin_turn_sync", commit_then_block)
    task = asyncio.create_task(
        runtime.start_turn({"session_id": session["id"], "content": "hello", "capability": "chat"})
    )
    try:
        await asyncio.wait_for(committed.wait(), HANG_GUARD_S)
        # The admission coroutine still holds the store's async lock. Read the
        # committed row on a separate connection, as another worker would.
        turn = await asyncio.to_thread(store._get_active_turn_sync, session["id"])
        execution = runtime._executions[turn["id"]]
        heartbeat = execution.lease_heartbeat
        task.cancel()
        await asyncio.sleep(0)
        if repeat_cancel:
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        assert not worker_finished.is_set()
        assert await coordinator.get_lease(turn["id"]) is not None
        assert heartbeat._thread.is_alive()
        release_worker.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, HANG_GUARD_S)
        assert worker_finished.is_set()
        assert not runtime._executions
        assert not heartbeat._thread.is_alive()
        assert (await store.get_turn(turn["id"]))["status"] == "running"
        assert turn["id"] in coordinator._known_turns
        coordinator.expire_leases()
        assert await coordinator.list_expired_turn_ids() == [turn["id"]]
        assert await TurnRecoveryService(coordinator, store).recover_once() == 1
        assert (await store.get_turn(turn["id"]))["failure_code"] == "worker_lost"
        assert await coordinator.list_expired_turn_ids() == []
        assert (await store.begin_turn(session["id"]))["id"] != turn["id"]
        successor = await coordinator.acquire_turn(
            "successor", execution.lease.session_id, "next-worker"
        )
        assert successor is not None
        assert await coordinator.release_turn(successor)
        assert await coordinator.list_expired_turn_ids() == []
    finally:
        release_worker.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled", "cancel_before_start"])
async def test_real_runner_stops_admission_heartbeat(tmp_path, monkeypatch, outcome):
    coordinator = ObservedCoordinator()
    store = SQLiteSessionStore(tmp_path / "runner.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    entered = asyncio.Event()

    async def build(**kwargs):
        return SimpleNamespace(
            conversation_history=[],
            conversation_summary="",
            context_text="",
            token_count=0,
            budget=0,
        )

    async def execute(context):
        entered.set()
        if outcome == "cancelled":
            await asyncio.Event().wait()
        if outcome == "failed":
            raise RuntimeError("synthetic engine failure")
        yield StreamEvent(type=StreamEventType.CONTENT, source="chat", content="answer")
        yield StreamEvent(type=StreamEventType.DONE, source="chat")

    async def noop(**kwargs):
        pass

    monkeypatch.setattr(
        runtime, "_create_context_builder", lambda **kwargs: SimpleNamespace(build=build)
    )
    monkeypatch.setattr(runtime.turn_engine, "execute", execute)
    monkeypatch.setattr(runtime, "_maybe_generate_session_title", noop)
    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    try:
        _, turn = await runtime.start_turn(
            {"content": "hello", "capability": "chat", "language": "en"}
        )
        execution = runtime._executions[turn["id"]]
        heartbeat = execution.lease_heartbeat
        if outcome != "cancel_before_start":
            await asyncio.wait_for(entered.wait(), HANG_GUARD_S)
        if outcome in {"cancelled", "cancel_before_start"}:
            assert await runtime.cancel_turn(turn["id"])
        else:
            await execution.task
        expected = "cancelled" if outcome == "cancel_before_start" else outcome
        assert (await store.get_turn(turn["id"]))["status"] == expected
        assert execution.coordination_task.done()
        assert not heartbeat._thread.is_alive()
        assert execution.lease_heartbeat is None
        assert await coordinator.get_lease(turn["id"]) is None
        assert not runtime._executions
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
async def test_lease_release_that_fails_before_done_is_retried_after_teardown(
    tmp_path, monkeypatch
):
    coordinator = MemoryCoordinator()
    store = SQLiteSessionStore(tmp_path / "retry.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")

    async def build(**kwargs):
        return SimpleNamespace(
            conversation_history=[],
            conversation_summary="",
            context_text="",
            token_count=0,
            budget=0,
        )

    async def execute(context):
        yield StreamEvent(type=StreamEventType.CONTENT, source="chat", content="answer")
        yield StreamEvent(type=StreamEventType.DONE, source="chat")

    async def noop(**kwargs):
        pass

    release_turn = coordinator.release_turn
    attempts = []

    async def release_once_unavailable(lease):
        attempts.append(lease.turn_id)
        if len(attempts) == 1:
            raise ConnectionError("coordinator briefly unavailable")
        return await release_turn(lease)

    monkeypatch.setattr(coordinator, "release_turn", release_once_unavailable)
    monkeypatch.setattr(
        runtime, "_create_context_builder", lambda **kwargs: SimpleNamespace(build=build)
    )
    monkeypatch.setattr(runtime.turn_engine, "execute", execute)
    monkeypatch.setattr(runtime, "_maybe_generate_session_title", noop)
    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    try:
        _, turn = await runtime.start_turn(
            {"content": "hello", "capability": "chat", "language": "en"}
        )
        execution = runtime._executions[turn["id"]]
        await execution.task
        await asyncio.sleep(0)
        assert execution.cleanup_task is not None
        await asyncio.wait_for(execution.cleanup_task, HANG_GUARD_S)
        assert (await store.get_turn(turn["id"]))["status"] == "completed"
        assert attempts == [turn["id"], turn["id"]]
        assert await coordinator.get_lease(turn["id"]) is None
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["cancel_before_start", "cancelled", "failed", "completed", "preparation"]
)
async def test_locked_terminal_write_preserves_redis_recovery(
    tmp_path, monkeypatch, caplog, outcome
):
    coordinator = ObservedCoordinator()
    coordinator.mode = "redis"
    store = SQLiteSessionStore(tmp_path / "locked-finalization.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    entered = asyncio.Event()
    proceed = asyncio.Event()
    captured = []
    original_connect = store._connect

    @contextmanager
    def impatient_connection():
        with original_connect() as connection:
            if locked.is_set():
                connection.execute("PRAGMA busy_timeout = 1")
            yield connection

    locked = threading.Event()
    monkeypatch.setattr(store, "_connect", impatient_connection)

    async def build(**kwargs):
        return SimpleNamespace(
            conversation_history=[],
            conversation_summary="",
            context_text="",
            token_count=0,
            budget=0,
        )

    async def execute(context):
        entered.set()
        await proceed.wait()
        if outcome == "failed":
            raise RuntimeError("engine failure")
        yield StreamEvent(type=StreamEventType.DONE, source="chat")

    async def prepare(*args, turn_id, **kwargs):
        captured.append(runtime._executions[turn_id])
        entered.set()
        await proceed.wait()
        raise RuntimeError("preparation failure")

    monkeypatch.setattr(
        runtime, "_create_context_builder", lambda **kwargs: SimpleNamespace(build=build)
    )
    monkeypatch.setattr(runtime.turn_engine, "execute", execute)
    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    blocker = sqlite3.connect(store.db_path, timeout=HANG_GUARD_S)
    start_task = None
    try:
        if outcome == "preparation":
            session = await store.create_session()
            monkeypatch.setattr(runtime, "_course_context", prepare)
            start_task = asyncio.create_task(runtime.start_turn(payload_for(session["id"])))
            await asyncio.wait_for(entered.wait(), HANG_GUARD_S)
            execution = captured[0]
        else:
            _, turn = await runtime.start_turn({"content": "hello", "capability": "chat"})
            execution = runtime._executions[turn["id"]]
            if outcome != "cancel_before_start":
                await asyncio.wait_for(entered.wait(), HANG_GUARD_S)
        heartbeat = execution.lease_heartbeat
        # Another real SQLite writer owns the transaction throughout finalization.
        blocker.execute("BEGIN IMMEDIATE")
        locked.set()
        if outcome in {"cancel_before_start", "cancelled"}:
            execution.task.cancel()
        else:
            proceed.set()
        task = start_task or execution.task
        results = await asyncio.gather(task, return_exceptions=True)
        if execution.cleanup_task is not None:
            results += await asyncio.gather(execution.cleanup_task, return_exceptions=True)
        blocker.rollback()
        locked.clear()
        if outcome != "preparation":
            assert any(isinstance(result, sqlite3.OperationalError) for result in results) or (
                outcome == "cancelled" and task.cancelled()
            )
        assert (await store.get_turn(execution.turn_id))["status"] == "running"
        assert execution.lease_lost
        assert not execution.lease_released
        assert execution.turn_id in coordinator._known_turns
        assert not heartbeat._thread.is_alive()
        assert execution.coordination_task.done()
        assert not runtime._executions
        assert "terminal persistence" in caplog.text
        coordinator.expire_leases()
        assert await coordinator.list_expired_turn_ids() == [execution.turn_id]
        assert await TurnRecoveryService(coordinator, store).recover_once() == 1
        assert (await store.get_turn(execution.turn_id))["failure_code"] == "worker_lost"
        assert await coordinator.list_expired_turn_ids() == []
    finally:
        blocker.close()
        proceed.set()
        if start_task is not None:
            await asyncio.gather(start_task, return_exceptions=True)
        await runtime.close()
        await coordinator.close()


def payload_for(session_id, **extra):
    return {
        "session_id": session_id,
        "capability": "chat",
        "content": "hello",
        "language": "en",
        "workspace_mode": "mastery_path",
        **extra,
    }


@pytest.mark.asyncio
async def test_fake_clock_preparation_outlives_ttl_without_recovery(tmp_path, monkeypatch):
    coordinator = ObservedCoordinator()
    started_at = coordinator.now
    store = SQLiteSessionStore(tmp_path / "prepare.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    session = await store.create_session()
    captured = []

    async def prepare(*args, turn_id, **kwargs):
        execution = runtime._executions[turn_id]
        captured.append(execution)
        assert execution.task is None
        assert execution.lease_heartbeat._thread.is_alive()
        recovery = TurnRecoveryService(coordinator, store)
        for _ in range(5):
            coordinator.advance(0.05)
            # Block the main loop while the real heartbeat thread renews in
            # fake lease time. Preparation spans more than the entire TTL.
            coordinator.wait_until_renewed(turn_id)
            assert await coordinator.get_lease(turn_id) is not None
            assert await recovery.recover_once() == 0
        assert coordinator.now - started_at > coordinator.lease_ttl_seconds
        raise RuntimeError("prepared rejection")

    monkeypatch.setattr(runtime, "_course_context", prepare)
    try:
        with pytest.raises(RuntimeError, match="prepared rejection"):
            await runtime.start_turn(payload_for(session["id"]))
        execution = captured[0]
        assert execution.coordination_task.done()
        assert execution.lease_heartbeat is None
        assert await coordinator.get_lease(execution.turn_id) is None
        assert not runtime._executions
        assert all(not thread.is_alive() for thread in coordinator.renewal_threads)
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
async def test_lost_lease_during_blocked_preparation_preserves_recovery(tmp_path, monkeypatch):
    coordinator = ObservedCoordinator()
    # Redis recovery depends on the coordinator's expiry index, without a
    # durable scan. Exercise that path using the socket-free memory adapter.
    coordinator.mode = "redis"
    preparing = threading.Event()
    renew = coordinator._renew_turn
    # Ownership is lost only once preparation runs, however late that starts.
    monkeypatch.setattr(
        coordinator, "_renew_turn", lambda lease: None if preparing.is_set() else renew(lease)
    )
    store = SQLiteSessionStore(tmp_path / "lost.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    session = await store.create_session()
    captured = []
    noticed = []

    async def prepare(*args, turn_id, **kwargs):
        execution = runtime._executions[turn_id]
        captured.append(execution)
        preparing.set()
        noticed.append(execution.lease_heartbeat.lost.wait(HANG_GUARD_S))
        assert noticed == [True]
        return None

    async def must_not_open(*args, **kwargs):
        pytest.fail("An unproven lease must not open a course or launch execution")

    monkeypatch.setattr(runtime, "_course_context", prepare)
    monkeypatch.setattr(runtime, "_open_course", must_not_open)
    monkeypatch.setattr(runtime, "_run_turn", must_not_open)
    try:
        with pytest.raises(asyncio.CancelledError):
            await runtime.start_turn(payload_for(session["id"]))
        execution = captured[0]
        assert noticed == [True]
        assert execution.lease_lost
        assert execution.lease_heartbeat is None
        assert not runtime._executions
        assert execution.turn_id in coordinator._known_turns
        assert (await store.get_turn(execution.turn_id))["status"] == "running"
        coordinator.expire_leases()
        assert await TurnRecoveryService(coordinator, store).recover_once() == 1
        assert (await store.get_turn(execution.turn_id))["failure_code"] == "worker_lost"
        assert all(not thread.is_alive() for thread in coordinator.renewal_threads)
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exit_kind", ["cancel", "shutdown", "void", "storage_cancel", "storage_shutdown"]
)
async def test_preparation_cleanup_on_every_early_exit(tmp_path, monkeypatch, exit_kind):
    coordinator = ObservedCoordinator()
    store = SQLiteSessionStore(tmp_path / "exits.db")
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    session = await store.create_session()
    preparing = asyncio.Event()

    async def prepare(*args, **kwargs):
        preparing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "_course_context", prepare)
    payload = payload_for(session["id"])
    if exit_kind == "void":
        from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

        lifecycle = compose_turn_changes(store)

        def reject_void(*args, **kwargs):
            raise RuntimeError("void delivery failure")

        monkeypatch.setattr(lifecycle, "void", reject_void)
        payload["regenerate"] = True
    elif exit_kind in {"storage_cancel", "storage_shutdown"}:

        async def cancel_storage(*args, **kwargs):
            preparing.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(store, "update_session_preferences", cancel_storage)

    task = asyncio.create_task(runtime.start_turn(payload))
    try:
        if exit_kind in {"cancel", "shutdown", "storage_cancel", "storage_shutdown"}:
            await asyncio.wait_for(preparing.wait(), HANG_GUARD_S)
            if exit_kind in {"shutdown", "storage_shutdown"}:
                await runtime.close()
            else:
                task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(RuntimeError):
                await task
        assert not runtime._executions
        assert not coordinator._turn_leases
        assert all(not thread.is_alive() for thread in coordinator.renewal_threads)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await runtime.close()
        await coordinator.close()
