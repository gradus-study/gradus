"""Turn event and usage guarantees through the real runtime entry."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.services.llm.metrics import CallMeasurement, current_usage
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests._support.timing import HANG_GUARD_S, eventually
from tests.services.session.runtime_test_helpers import (
    HeldTutor,
    new_store,
    scripted_runtime,
    turn_application_service,
)

pytestmark = pytest.mark.usefixtures("turns_offline")


@pytest.mark.asyncio
async def test_terminal_error_cannot_complete_a_turn(tmp_path) -> None:
    async def tutor(_context, stream) -> None:
        await stream.emit(
            StreamEvent(
                type=StreamEventType.ERROR,
                content="provider rejected the request",
                metadata={"turn_terminal": True, "status": "completed"},
            )
        )
        await stream.emit(StreamEvent(type=StreamEventType.DONE, metadata={"status": "completed"}))

    store = new_store(tmp_path / "terminal-error.db")
    runtime = scripted_runtime(store, tutor)
    session, turn = await runtime.start_turn({"content": "Question"})
    events = [event async for event in turn_application_service(runtime).subscribe_turn(turn["id"])]

    persisted = await store.get_turn(turn["id"])
    assert persisted is not None
    assert (persisted["status"], persisted["error"]) == (
        "failed",
        "provider rejected the request",
    )
    assert [event["type"] for event in events[-2:]] == ["error", "done"]
    assert events[-1]["metadata"]["status"] == "failed"
    assert events[-1]["session_id"] == session["id"]


@pytest.mark.asyncio
async def test_usage_is_reset_before_the_post_turn_title_call(tmp_path, monkeypatch) -> None:
    from deeptutor.services import llm

    title_collectors = []

    async def title_model(**_kwargs):
        title_collectors.append(current_usage.get())
        yield "A concise title"

    monkeypatch.setattr(llm, "stream", title_model)

    async def tutor(_context, stream) -> None:
        collector = current_usage.get()
        assert collector is not None
        CallMeasurement(model="test", provider="test").finish(
            SimpleNamespace(usage={"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6})
        )
        await stream.content("Answer", source="chat")

    store = new_store(tmp_path / "usage-reset.db")
    runtime = scripted_runtime(store, tutor)
    _session, turn = await runtime.start_turn({"content": "Question"})
    events = [event async for event in turn_application_service(runtime).subscribe_turn(turn["id"])]

    done = next(event for event in events if event["type"] == "done")
    assert done["metadata"]["usage_summary"]["total_tokens"] == 6
    assert title_collectors == [None]


@pytest.mark.asyncio
async def test_done_is_not_delivered_before_the_assistant_message_is_saved(tmp_path) -> None:
    async def tutor(_context, stream) -> None:
        await stream.content("Saved answer", source="chat")

    store = new_store(tmp_path / "done-persistence.db")
    runtime = scripted_runtime(store, tutor)
    session, turn = await runtime.start_turn({"content": "Question"})
    service = turn_application_service(runtime)
    async for event in service.subscribe_turn(turn["id"]):
        if event["type"] == "done":
            messages = await store.get_messages(session["id"])
            assert [(row["role"], row["content"]) for row in messages] == [
                ("user", "Question"),
                ("assistant", "Saved answer"),
            ]
            assert (await store.get_turn(turn["id"]))["status"] == "completed"
            break
    else:
        pytest.fail("the real turn stream ended without DONE")


@pytest.mark.asyncio
async def test_cancelling_after_done_keeps_the_completed_turn(tmp_path) -> None:
    async def tutor(_context, stream) -> None:
        await stream.content("Finished answer", source="chat")

    store = new_store(tmp_path / "cancel-finished.db")
    runtime = scripted_runtime(store, tutor)
    _session, turn = await runtime.start_turn({"content": "Question"})
    events = [event async for event in turn_application_service(runtime).subscribe_turn(turn["id"])]
    await eventually(lambda: turn["id"] not in runtime._executions)

    persisted = await store.get_turn(turn["id"])
    assert persisted is not None
    assert persisted["status"] == "completed"
    assert await runtime.cancel_turn(turn["id"]) is False
    assert [event["type"] for event in events].count("done") == 1
    done = next(event for event in events if event["type"] == "done")
    assert done["metadata"]["status"] == "completed"


@pytest.mark.asyncio
async def test_live_subscription_delivers_each_turn_event_once(tmp_path) -> None:
    store = new_store(tmp_path / "live-dedupe.db")
    coordinator = MemoryCoordinator()
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor, coordinator=coordinator, owner_id="turn-owner")
    _session, turn = await runtime.start_turn({"content": "Question"})
    await asyncio.wait_for(tutor.started.wait(), HANG_GUARD_S)
    subscription = turn_application_service(runtime).subscribe_turn(turn["id"])
    events = [await anext(subscription)]
    assert events[0]["type"] == "session"
    try:
        tutor.say("One visible answer")
        content = await asyncio.wait_for(anext(subscription), HANG_GUARD_S)
        events.append(content)
        assert content["type"] == "content"
        published = next(
            event
            for event in await coordinator.read_events(turn["id"], after_seq=0)
            if event["type"] == "content"
        )
        await coordinator.publish_event(turn["id"], published)
        live_rows = await coordinator.read_events(turn["id"], after_seq=0)
        assert [event["seq"] for event in live_rows if event["type"] == "content"] == [
            content["seq"]
        ]

        tutor.finish()
        events.extend([event async for event in subscription])
    finally:
        await subscription.aclose()
        await runtime.close()

    sequences = [event["seq"] for event in events]
    assert len(sequences) == len(set(sequences))
    assert [event["type"] for event in events].count("done") == 1
    assert [event["content"] for event in events if event["type"] == "content"] == [
        "One visible answer"
    ]


@pytest.mark.asyncio
async def test_departed_subscriber_is_removed_from_event_waiters(tmp_path) -> None:
    store = new_store(tmp_path / "departed-subscriber.db")
    coordinator = MemoryCoordinator()
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor, coordinator=coordinator, owner_id="turn-owner")
    _session, turn = await runtime.start_turn({"content": "Question"})
    subscription = turn_application_service(runtime).subscribe_turn(turn["id"])
    first = await anext(subscription)
    assert first["type"] == "session"
    waiting = asyncio.create_task(anext(subscription))
    try:
        await asyncio.wait_for(eventually(lambda: bool(coordinator._event_waiters)), HANG_GUARD_S)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        await subscription.aclose()
        assert coordinator._event_waiters == {}
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await subscription.aclose()
        await runtime.cancel_turn(turn["id"])


@pytest.mark.asyncio
async def test_closed_event_queue_does_not_hide_the_turn_done(tmp_path) -> None:
    store = new_store(tmp_path / "closed-event-queue.db")
    coordinator = MemoryCoordinator()
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor, coordinator=coordinator, owner_id="turn-owner")
    _session, turn = await runtime.start_turn({"content": "Question"})
    await asyncio.wait_for(tutor.started.wait(), HANG_GUARD_S)
    execution = runtime._executions[turn["id"]]
    service = turn_application_service(runtime)
    received = []

    async def collect() -> None:
        async for event in service.subscribe_turn(turn["id"]):
            received.append(event)

    subscriber = asyncio.create_task(collect())
    try:
        await asyncio.wait_for(eventually(lambda: bool(coordinator._event_waiters)), HANG_GUARD_S)
        assert await store.transition_turn(
            turn["id"],
            "completed",
            expected_status="running",
            fencing_token=execution.lease.fencing_token,
        )
        await coordinator.close()
        assert await runtime.cancel_turn(turn["id"])
        await coordinator.release_turn(execution.lease)
        await asyncio.wait_for(subscriber, HANG_GUARD_S)
    finally:
        if not subscriber.done():
            subscriber.cancel()
        await asyncio.gather(subscriber, return_exceptions=True)
        await runtime.close()

    terminal = [event for event in received if event["type"] == "done"]
    assert len(terminal) == 1
    assert terminal[0]["metadata"]["status"] == "completed"
    assert terminal[0]["metadata"]["synthesized"] is True
    assert (await store.get_turn(turn["id"]))["status"] == "completed"
