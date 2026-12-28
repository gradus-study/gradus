# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from deeptutor.runtime import memory_reclaim
from tests._support.timing import HANG_GUARD_S, HeldAsyncioTimers


@pytest.mark.asyncio
async def test_scheduled_reclaims_are_coalesced(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def _release() -> tuple[int, bool]:
        nonlocal calls
        calls += 1
        return 3, True

    monkeypatch.setattr(memory_reclaim, "release_unused_memory", _release)

    first = memory_reclaim.schedule_memory_reclaim()
    second = memory_reclaim.schedule_memory_reclaim()

    assert first is second
    assert first is not None
    assert await first == (3, True)
    await asyncio.sleep(0)
    assert calls == 1


@pytest.mark.asyncio
async def test_interactive_turns_collect_only_after_quiet_time(monkeypatch):
    memory_reclaim.cancel_idle_reclaim()
    monkeypatch.setattr(memory_reclaim, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(memory_reclaim, "_last_idle_collection", 0.0)
    timers = HeldAsyncioTimers(monkeypatch, memory_reclaim._IDLE_SECONDS)
    released = threading.Event()
    calls = []

    def release():
        calls.append(1)
        released.set()
        return 0, False

    monkeypatch.setattr(memory_reclaim, "release_unused_memory", release)
    try:
        with memory_reclaim.interactive_memory_scope():
            with memory_reclaim.interactive_memory_scope():
                await asyncio.sleep(0)
                assert timers.pending.empty()
            await asyncio.sleep(0)
            assert timers.pending.empty()
            assert calls == []
        idle_timer = await timers.next()
        timers.fire(idle_timer)
        assert await asyncio.to_thread(released.wait, HANG_GUARD_S) is True
        assert calls == [1]
    finally:
        memory_reclaim.cancel_idle_reclaim()


@pytest.mark.asyncio
async def test_new_turn_invalidates_pending_collection_and_reschedules(monkeypatch):
    memory_reclaim.cancel_idle_reclaim()
    monkeypatch.setattr(memory_reclaim, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(memory_reclaim, "_last_idle_collection", 0.0)
    timers = HeldAsyncioTimers(monkeypatch, memory_reclaim._IDLE_SECONDS)
    released = threading.Event()
    calls = []

    def release():
        calls.append(1)
        released.set()
        return 0, False

    monkeypatch.setattr(memory_reclaim, "release_unused_memory", release)
    try:
        with memory_reclaim.interactive_memory_scope():
            pass
        stale_timer = await timers.next()
        with memory_reclaim.interactive_memory_scope():
            timers.fire(stale_timer)
            await asyncio.sleep(0)
            assert calls == []
        idle_timer = await timers.next()
        timers.fire(idle_timer)
        assert await asyncio.to_thread(released.wait, HANG_GUARD_S) is True
        assert calls == [1]
    finally:
        memory_reclaim.cancel_idle_reclaim()


@pytest.mark.asyncio
async def test_queued_idle_work_rechecks_activity_and_collection_is_rate_limited(monkeypatch):
    memory_reclaim.cancel_idle_reclaim()
    now = [1000.0]
    monkeypatch.setattr(memory_reclaim, "time", SimpleNamespace(monotonic=lambda: now[0]))
    timers = HeldAsyncioTimers(monkeypatch, memory_reclaim._MIN_IDLE_COLLECTION_INTERVAL)
    calls = []
    monkeypatch.setattr(memory_reclaim, "_last_idle_collection", now[0])
    monkeypatch.setattr(
        memory_reclaim, "release_unused_memory", lambda: (calls.append(1) or 0, False)
    )
    generation = memory_reclaim._activity_generation
    try:
        with memory_reclaim.interactive_memory_scope():
            assert memory_reclaim._release_if_idle(generation) == (0, False)
        idle_timer = await timers.next()
        assert idle_timer.when() - asyncio.get_running_loop().time() == pytest.approx(
            memory_reclaim._MIN_IDLE_COLLECTION_INTERVAL, abs=0.1
        )
        assert calls == []
    finally:
        memory_reclaim.cancel_idle_reclaim()
