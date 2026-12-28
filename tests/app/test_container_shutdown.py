# Modified by the Gradus project, 2026.
"""Shutdown cancels active work while still awaiting its resource cleanup."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.app.container import ApplicationContainer, RuntimeRegistry
from deeptutor.services.session.turns.lifecycle import TurnLifecycle


@pytest.mark.asyncio
async def test_container_cancels_turn_and_waits_for_cleanup(monkeypatch):
    events = []
    ready = asyncio.Event()
    cleaning, finish_cleanup = asyncio.Event(), asyncio.Event()
    execution = SimpleNamespace(
        task=None,
        subscribers=[],
        shutdown_requested=False,
        cleanup_task=None,
        late_save_task=None,
    )

    async def run_turn():
        try:
            ready.set()
            await asyncio.Event().wait()
        finally:
            assert execution.shutdown_requested
            cleaning.set()
            await finish_cleanup.wait()
            events.append("turn cleaned")

    async def close_store():
        events.append("store closed")

    runtime = object.__new__(TurnLifecycle)
    runtime._lock = asyncio.Lock()
    runtime._reply_queues = {}
    runtime._inboxes = {}
    runtime.store = SimpleNamespace(close=close_store)
    execution.task = asyncio.create_task(run_turn())
    runtime._executions = {"turn": execution}
    registry = object.__new__(RuntimeRegistry)
    registry._runtimes = {"workspace": runtime}
    container = object.__new__(ApplicationContainer)
    container._started = True
    container.runtime_registry = registry
    container.coordinator = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr("deeptutor.runtime.memory_reclaim.cancel_idle_reclaim", lambda: None)
    monkeypatch.setattr("deeptutor.runtime.ts_engine.close_engine_clients", AsyncMock())

    await ready.wait()
    closing = asyncio.create_task(container.close())
    try:
        await asyncio.wait_for(cleaning.wait(), timeout=1)
        assert not closing.done()
        assert events == []
    finally:
        finish_cleanup.set()
        await asyncio.wait_for(closing, timeout=1)

    assert events == ["turn cleaned", "store closed"]
    assert execution.task.done()
    assert not container._started
    container.coordinator.close.assert_awaited_once()
