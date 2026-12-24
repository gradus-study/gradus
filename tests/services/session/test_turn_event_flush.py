# Modified by the Gradus project, 2026.
"""Turn-event batching, prefix durability.

Live prefixes persist in bounded batches; terminal and post-turn metadata are
flushed before teardown. Concurrent writers share one persistence attempt.
"""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager, _TurnExecution

pytestmark = pytest.mark.asyncio

def _buffered(session_id: str, turn_id: str, count: int) -> list[dict]:
    return [
        {
            "type": "content",
            "source": "chat",
            "stage": "",
            "content": f"chunk-{i}",
            "metadata": {},
            "session_id": session_id,
            "turn_id": turn_id,
            "seq": i + 1,
            "timestamp": 1000.0 + i,
        }
        for i in range(count)
    ]


# ---------------------------------------------------------------------------
# SQLite path: one canonical database copy
# ---------------------------------------------------------------------------


async def test_flush_persists_the_whole_batch_once(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    execution = _TurnExecution(
        turn_id=turn["id"],
        session_id=session["id"],
        capability="chat",
        payload={},
    )
    execution.events = _buffered(session["id"], turn["id"], 5)

    await runtime._flush_buffered_events(execution)

    persisted = await store.get_turn_events(turn["id"])
    assert [event["content"] for event in persisted] == [f"chunk-{i}" for i in range(5)]


async def test_flush_is_idempotent_per_execution(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    execution = _TurnExecution(
        turn_id=turn["id"],
        session_id=session["id"],
        capability="chat",
        payload={},
    )
    execution.events = _buffered(session["id"], turn["id"], 3)

    await runtime._flush_buffered_events(execution)
    await runtime._flush_buffered_events(execution)

    persisted = await store.get_turn_events(turn["id"])
    assert len(persisted) == 3


async def test_concurrent_flush_callers_share_one_persistence_attempt(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    execution = _TurnExecution(
        turn_id=turn["id"],
        session_id=session["id"],
        capability="chat",
        payload={},
    )
    execution.events = _buffered(session["id"], turn["id"], 4)

    await asyncio.gather(
        runtime._flush_buffered_events(execution),
        runtime._flush_buffered_events(execution),
    )

    assert len(await store.get_turn_events(turn["id"])) == 4


async def test_non_batch_flush_retry_continues_after_committed_prefix(
    tmp_path, monkeypatch
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    execution = _TurnExecution(
        turn_id=turn["id"],
        session_id=session["id"],
        capability="chat",
        payload={},
    )
    execution.events = _buffered(session["id"], turn["id"], 3)

    async def real_append(turn_id, payload):
        return (await store._run(store._append_turn_events_sync, turn_id, [payload], None))[0]

    calls = 0

    async def flaky_append(turn_id, payload):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("transient persistence failure")
        return await real_append(turn_id, payload)

    monkeypatch.setattr(store, "append_turn_events", None)
    monkeypatch.setattr(store, "append_events", None)
    monkeypatch.setattr(store, "append_turn_event", flaky_append)

    with pytest.raises(RuntimeError, match="transient persistence failure"):
        await runtime._flush_buffered_events(execution)
    await runtime._flush_buffered_events(execution)

    persisted = await store.get_turn_events(turn["id"])
    assert [event["content"] for event in persisted] == ["chunk-0", "chunk-1", "chunk-2"]


async def test_flush_survives_turn_deleted_mid_drain(tmp_path) -> None:
    """Deleting the session mid-flush must not raise out of the turn task."""
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    execution = _TurnExecution(
        turn_id=turn["id"],
        session_id=session["id"],
        capability="chat",
        payload={},
    )
    execution.events = _buffered(session["id"], turn["id"], 2)
    await store.delete_session(session["id"])

    await runtime._flush_buffered_events(execution)  # must not raise
