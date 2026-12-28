"""Closing the runtime must finish cleanup even between a task and its callback."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests._support.timing import HANG_GUARD_S, ObservedCoordinator
from tests.services.session.runtime_test_helpers import new_store


@pytest.mark.asyncio
@pytest.mark.parametrize("close_at", ["before_completion", "before_callback", "after_callback"])
async def test_close_waits_for_cancelled_turn_cleanup(tmp_path, close_at):
    store = new_store(tmp_path / "shutdown.db")
    coordinator = ObservedCoordinator()
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    ready = asyncio.Event()
    close_now = asyncio.Event()
    execution = None

    async def close():
        ready.set()
        await close_now.wait()
        if close_at == "before_callback":
            assert execution.task.done()
            assert execution.cleanup_task is None
        await runtime.close()

    closing = asyncio.create_task(close())
    await asyncio.wait_for(ready.wait(), HANG_GUARD_S)
    try:
        session, turn = await runtime.start_turn({"content": "hello", "capability": "chat"})
        execution = runtime._executions[turn["id"]]
        heartbeat = execution.lease_heartbeat
        # Event wakeups and task callbacks are queued in order. The runner has
        # not taken its first step, so cancellation needs the completion callback.
        if close_at == "before_completion":
            await runtime.close()
            close_now.set()
        else:
            execution.task.cancel()
        if close_at == "after_callback":
            await asyncio.gather(execution.task, return_exceptions=True)
            assert execution.cleanup_task is not None
        if close_at != "before_completion":
            close_now.set()
        await asyncio.wait_for(closing, HANG_GUARD_S)

        saved = await store.get_turn(turn["id"])
        expected_status = "failed" if close_at == "before_completion" else "cancelled"
        assert saved["status"] == expected_status, "close returned before terminal cleanup"
        assert saved["failure_code"] == (
            "server_shutdown" if close_at == "before_completion" else ""
        )
        events = await store.get_turn_events(turn["id"])
        assert events[-1]["type"] == "done"
        assert events[-1]["metadata"]["status"] == expected_status
        assert await store.get_active_turn(session["id"]) is None
        assert await coordinator.get_lease(turn["id"]) is None
        assert not heartbeat._thread.is_alive()
    finally:
        close_now.set()
        await asyncio.gather(closing, return_exceptions=True)
        if execution is not None:
            if execution.cleanup_task is not None:
                await execution.cleanup_task
            if execution.lease_heartbeat is not None:
                await execution.lease_heartbeat.close()
        await runtime.close()
        await coordinator.close()
