# Modified by the Gradus project, 2026.
"""What a page subscribed to a turn receives: live, reconnected, or from another process."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.services.llm.metrics import CallMeasurement, current_usage
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import (
    TurnRuntimeManager,
    resolve_turn_failure_metadata,
    resolve_turn_outcome,
)
from deeptutor.services.session.turns import lifecycle as lifecycle_module
from tests.services.session.runtime_test_helpers import (
    HeldTutor,
    LiveReader,
    new_store,
    read_turn,
    scripted_runtime,
)

pytestmark = pytest.mark.usefixtures("turns_offline")


def _question(session_id: str | None = None, **fields) -> dict:
    return {
        "type": "start_turn",
        "session_id": session_id,
        "capability": "chat",
        "content": "hello",
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
        **fields,
    }


async def _watched_turn(runtime: TurnRuntimeManager, tutor: HeldTutor) -> tuple[LiveReader, str]:
    """A turn still being answered, and a page that receives its events as they happen."""
    _, turn = await runtime.start_turn(_question())
    reader = LiveReader(runtime, turn["id"])
    # Its first event tells that the page has read what was stored before; the next one
    # can only reach it live.
    await reader.until("session")
    tutor.say("So far.")
    await reader.until("content")
    return reader, turn["id"]


def test_terminal_error_marks_turn_failed() -> None:
    error_message = "provider authentication failed"
    status, error = resolve_turn_outcome(
        [
            {
                "type": "error",
                "content": error_message,
                "metadata": {"turn_terminal": True, "status": "failed"},
            }
        ],
        StreamEvent(
            type=StreamEventType.DONE,
            source="chat",
            metadata={"status": "failed"},
        ),
    )

    assert status == "failed"
    assert error == error_message


def test_non_terminal_error_keeps_completed_done_status() -> None:
    status, error = resolve_turn_outcome(
        [
            {
                "type": "error",
                "content": "recoverable tool error",
                "metadata": {},
            }
        ],
        StreamEvent(
            type=StreamEventType.DONE,
            source="chat",
            metadata={"status": "completed"},
        ),
    )

    assert status == "completed"
    assert error == ""


def test_terminal_error_metadata_resolves_retry_contract() -> None:
    code, retryable = resolve_turn_failure_metadata(
        [
            {
                "type": "error",
                "content": "The model exhausted its output budget.",
                "metadata": {
                    "turn_terminal": True,
                    "error_code": "reasoning_budget_exhausted",
                    "retryable": True,
                },
            }
        ]
    )

    assert code == "reasoning_budget_exhausted"
    assert retryable is True


class _SlowStore(SQLiteSessionStore):
    """Storage that stops at the first read of a conversation until it is released."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.reading = asyncio.Event()
        self.released = asyncio.Event()

    async def get_messages(self, session_id: str):
        self.reading.set()
        await self.released.wait()
        return await super().get_messages(session_id)


@pytest.mark.asyncio
async def test_a_turn_counts_as_live_from_its_preparation_to_its_end(tmp_path) -> None:
    """An update must not stop the server between admission and the first word either."""
    store = new_store(tmp_path / "chat_history.db", _SlowStore)
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor)
    assert await runtime.has_live_executions() is False

    starting = asyncio.create_task(runtime.start_turn(_question(parent_message_id=None)))
    await asyncio.wait_for(store.reading.wait(), timeout=10)
    assert await runtime.has_live_executions() is True
    assert not tutor.started.is_set()

    store.released.set()
    _, turn = await starting
    await asyncio.wait_for(tutor.started.wait(), timeout=10)
    assert await runtime.has_live_executions() is True

    tutor.finish()
    await read_turn(runtime, turn["id"])
    assert await runtime.has_live_executions() is False


class _StoreAskingWhoIsLive(SQLiteSessionStore):
    """Storage that notes, while the end of a turn is saved, whether any turn is live."""

    runtime: TurnRuntimeManager

    async def transition_turn(self, *args, **kwargs):
        self.live_while_saving = await self.runtime.has_live_executions()
        return await super().transition_turn(*args, **kwargs)


@pytest.mark.asyncio
async def test_a_turn_stopped_before_its_first_step_is_not_live_while_its_end_is_saved(
    tmp_path,
) -> None:
    store = new_store(tmp_path / "chat_history.db", _StoreAskingWhoIsLive)
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor, coordinator=MemoryCoordinator(), owner_id="worker")
    store.runtime = runtime

    _, turn = await runtime.start_turn(_question())
    # Nothing is awaited in between, so the turn cannot take its first step.
    assert await runtime.cancel_turn(turn["id"]) is True

    assert store.live_while_saving is False
    assert not tutor.started.is_set()
    stopped = await store.get_turn(turn["id"])
    assert stopped is not None
    assert stopped["status"] == "cancelled"


@pytest.mark.asyncio
async def test_subscribe_turn_does_not_synthesize_done_for_running_turn(tmp_path) -> None:
    """A subscription ended by the server must not make the UI think the turn ended.

    A shutdown that lets running turns finish lets go of their pages first.
    """
    path = tmp_path / "chat_history.db"
    store = new_store(path)
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor)
    reader, turn_id = await _watched_turn(runtime, tutor)

    closing = asyncio.create_task(runtime.close(drain_timeout_seconds=10))
    await reader.finished()

    assert reader.types == ["session", "content"]
    persisted = await store.get_turn(turn_id)
    assert persisted is not None
    assert persisted["status"] == "running"

    tutor.finish()
    await closing
    finished = await SQLiteSessionStore(path).get_turn(turn_id)
    assert finished is not None
    assert finished["status"] == "completed"


@pytest.mark.asyncio
async def test_replacing_subscription_does_not_synthesize_duplicate_done(tmp_path) -> None:
    """Cancelling an old replay subscription must leave termination to its replacement."""

    store = new_store(tmp_path / "chat_history.db")
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor)
    reader, turn_id = await _watched_turn(runtime, tutor)

    assert await store.update_turn_status(turn_id, "completed") is True
    reader.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader.task

    assert reader.types == ["session", "content"]
    await runtime.cancel_turn(turn_id)


@pytest.mark.asyncio
async def test_a_page_on_another_process_follows_the_turn_without_ending_it(
    tmp_path, monkeypatch
) -> None:
    """A subscriber may be on a different worker from the turn owner."""

    monkeypatch.setattr(lifecycle_module, "_SUBSCRIPTION_POLL_SECONDS", 0.01)
    path = tmp_path / "chat_history.db"
    tutor = HeldTutor()
    owner = scripted_runtime(new_store(path), tutor)
    other_store = SQLiteSessionStore(path)
    other = TurnRuntimeManager(other_store)
    _, turn = await owner.start_turn(_question())

    reader = LiveReader(other, turn["id"])
    tutor.say("So far.")
    await reader.until("content")

    assert await other.has_live_execution(turn["id"]) is False
    persisted = await other_store.get_turn(turn["id"])
    assert persisted is not None
    assert (persisted["status"], persisted["error"]) == ("running", "")
    assert reader.types == ["session", "content"]

    tutor.finish()
    await reader.finished()
    # The new title may or may not be stored by the time the turn is seen to end.
    terminal = [event for event in reader.events[2:] if event["type"] != "session_meta"]
    assert [event["type"] for event in terminal] == ["done"]
    assert terminal[0]["metadata"]["status"] == "completed"


@pytest.mark.asyncio
async def test_a_remote_turn_that_ends_without_a_done_event_still_ends_for_the_page(
    tmp_path, monkeypatch
) -> None:
    """The row is all that is left of a turn whose worker ended it and stored no event."""

    monkeypatch.setattr(lifecycle_module, "_SUBSCRIPTION_POLL_SECONDS", 0.01)
    store = new_store(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")

    events: list[dict] = []

    async def _collect() -> None:
        async for event in runtime.subscribe_turn(turn["id"], after_seq=0):
            events.append(event)

    task = asyncio.create_task(_collect())
    await asyncio.sleep(0.04)

    persisted = await store.get_turn(turn["id"])
    assert persisted is not None
    assert persisted["status"] == "running"
    assert persisted["error"] == ""
    assert events == []
    assert await store.update_turn_status(turn["id"], "completed") is True
    await asyncio.wait_for(task, timeout=1)
    assert [event["type"] for event in events] == ["done"]


@pytest.mark.asyncio
async def test_worker_lost_unblocks_a_stale_local_subscriber(tmp_path, monkeypatch) -> None:
    """Recovery's durable terminal state reaches an abandoned live queue."""

    monkeypatch.setattr(lifecycle_module, "_SUBSCRIPTION_POLL_SECONDS", 0.01)
    path = tmp_path / "chat_history.db"
    tutor = HeldTutor()
    runtime = scripted_runtime(new_store(path), tutor)
    reader, turn_id = await _watched_turn(runtime, tutor)

    recovery = SQLiteSessionStore(path)
    assert await recovery.transition_turn(
        turn_id, "failed", error="Worker lost", failure_code="worker_lost", retryable=True
    )
    await reader.finished()

    assert reader.types == ["session", "content", "error", "done"]
    error, done = reader.events[-2:]
    assert error["metadata"]["error_code"] == "worker_lost"
    assert done["metadata"]["status"] == "failed"
    await runtime.cancel_turn(turn_id)


@pytest.mark.asyncio
async def test_subscribe_terminal_turn_synthesizes_protocol_valid_done(tmp_path) -> None:
    """A recovered terminal turn must emit a consumable monotonic DONE."""

    store = new_store(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    assert await store.update_turn_status(turn["id"], "completed") is True

    events = [event async for event in runtime.subscribe_turn(turn["id"], after_seq=0)]

    assert len(events) == 1
    done = events[0]
    assert done["type"] == "done"
    assert done["turn_id"] == turn["id"]
    assert done["session_id"] == session["id"]
    assert done["seq"] == 1
    assert isinstance(done["timestamp"], float)
    assert done["metadata"] == {"status": "completed", "synthesized": True}


@pytest.mark.asyncio
async def test_subscribe_failed_turn_synthesizes_ordered_error_and_done(tmp_path) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    assert (
        await store.transition_turn(
            turn["id"],
            "failed",
            error="provider failed",
            failure_code="reasoning_budget_exhausted",
            retryable=True,
        )
        is True
    )

    events = [event async for event in runtime.subscribe_turn(turn["id"], after_seq=0)]

    assert [event["type"] for event in events] == ["error", "done"]
    assert [event["seq"] for event in events] == [1, 2]
    assert events[0]["metadata"]["turn_terminal"] is True
    assert events[0]["metadata"]["error_code"] == "reasoning_budget_exhausted"
    assert events[0]["metadata"]["retryable"] is True
    assert events[1]["metadata"]["status"] == "failed"
    assert events[1]["metadata"]["error_code"] == "reasoning_budget_exhausted"
    assert events[1]["metadata"]["retryable"] is True


@pytest.mark.asyncio
async def test_close_cancels_local_turns_and_wakes_subscribers(tmp_path) -> None:
    path = tmp_path / "chat_history.db"
    tutor = HeldTutor()
    runtime = scripted_runtime(new_store(path), tutor)
    reader, turn_id = await _watched_turn(runtime, tutor)

    await runtime.close()
    await reader.finished()

    assert tutor.cancelled
    assert reader.types == ["session", "content"]
    assert await runtime.has_live_executions() is False
    stopped = await SQLiteSessionStore(path).get_turn(turn_id)
    assert stopped is not None
    assert (stopped["status"], stopped["failure_code"]) == ("failed", "server_shutdown")


@pytest.mark.asyncio
async def test_start_turn_does_not_mutate_apparently_orphaned_turn(tmp_path) -> None:
    """Only the recovery service may resolve a persisted active turn."""

    store = new_store(tmp_path / "chat_history.db")
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor)
    session = await store.ensure_session(None)
    stale = await store.create_turn(session["id"], capability="chat")

    with pytest.raises(RuntimeError, match="active turn"):
        await runtime.start_turn(_question(session["id"]))

    persisted = await store.get_turn(stale["id"])
    assert persisted is not None
    assert persisted["status"] == "running"
    assert await runtime.has_live_executions() is False
    assert not tutor.started.is_set()


def _spend(prompt_tokens: int, completion_tokens: int, **usage) -> None:
    """Record one finished model call the way the model clients do."""
    meter = CallMeasurement(model="test", provider="test")
    meter.finish(
        SimpleNamespace(
            usage={
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
                **usage,
            }
        )
    )


@pytest.mark.asyncio
async def test_reconnect_after_turn_completion_still_carries_message_ids(tmp_path) -> None:
    """A client that (re)subscribes after the turn already finished and its
    in-process execution was cleaned up must still get the persisted-id
    metadata on DONE, not just the bare status.

    This is the ``resume_from`` path: the WS drops mid-turn (network blip,
    backgrounded tab) and reconnects after the turn has already completed
    server-side. Without persisted ids on DONE, the reconnecting client can
    never run its optimistic-id reconcile swap for that turn -- the
    assistant reply stays a real, correctly-persisted row, but the client's
    local tree treats it as unreachable until a full session reload.
    """

    async def tutor(_context, stream) -> None:
        _spend(100, 20, prompt_tokens_details={"cached_tokens": 75})
        await stream.emit(
            StreamEvent(
                type=StreamEventType.CONTENT,
                stage="responding",
                content="hello there",
                metadata={"call_kind": "llm_final_response"},
            )
        )

    store = new_store(tmp_path / "reconnect.db")
    runtime = scripted_runtime(store, tutor)
    session, turn = await runtime.start_turn(_question(content="what is 2+2?"))

    # No one ever subscribed while the turn ran.
    async with asyncio.timeout(10):
        while await runtime.has_live_execution(turn["id"]):
            await asyncio.sleep(0.01)

    messages = await store.get_messages(session["id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    saved_usage = next(
        e["metadata"]["usage_summary"] for e in messages[1]["events"] if e["type"] == "done"
    )
    assert saved_usage["total_tokens"] == 120
    assert saved_usage["cache_hit_rate"] == 0.75

    # The client reconnects now and asks to catch up from the start.
    events = [event async for event in runtime.subscribe_turn(turn["id"], after_seq=0)]
    done_events = [e for e in events if e["type"] == "done"]
    assert len(done_events) == 1
    assert done_events[0]["metadata"].get("assistant_message_id") == messages[1]["id"]
    assert done_events[0]["metadata"]["usage_summary"] == saved_usage


class _StoreRefusingSummaries(SQLiteSessionStore):
    """Storage that fails after the summary of the conversation was paid for."""

    async def update_summary(self, *_args, **_kwargs):
        raise RuntimeError("Preparation unavailable")


@pytest.mark.asyncio
@pytest.mark.parametrize("preparation_fails", [False, True])
async def test_context_preparation_usage_is_included_in_durable_turn_total(
    monkeypatch, tmp_path, casdoor_models, preparation_fails
) -> None:
    """#1920/#1926: summary work is paid before the capability starts."""

    async def summary_model(**_kwargs):
        _spend(100, 1)
        yield "SUMMARY OF THE OLD PART"

    summaries = []

    async def tutor(context, stream) -> None:
        summaries.append(context.metadata["conversation_summary"])
        _spend(20, 1)
        await stream.content("The answer", source="chat")

    # A small window, so the stored conversation has to be summarized first.
    model = {"id": "small", "model": "test-model", "context_window": 1000}
    profile = {"id": "p", "binding": "openai", "api_key": "synthetic-key", "models": [model]}
    active = {"active_profile_id": "p", "active_model_id": "small"}
    casdoor_models({"services": {"llm": {**active, "profiles": [profile]}}})
    monkeypatch.setattr("deeptutor.agents.base_agent.llm_stream", summary_model)
    # The runtime home is read once at import, too early for an environment variable.
    monkeypatch.setattr("deeptutor.services.config.loader.PROJECT_ROOT", tmp_path)
    settings = tmp_path / "data" / "user" / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "agents.yaml").write_text("{}\n", encoding="utf-8")
    store_type = _StoreRefusingSummaries if preparation_fails else SQLiteSessionStore
    store = new_store(tmp_path / "usage.db", store_type)
    runtime = scripted_runtime(store, tutor)
    session = await store.ensure_session(None)
    for role, content in (("user", "old " * 400), ("assistant", "older reply " * 400)) * 2:
        await store.add_message(session["id"], role, content)

    _, turn = await runtime.start_turn(_question(session["id"], content="Continue"))
    events = await read_turn(runtime, turn["id"])

    done = next(e for e in events if e["type"] == "done")
    assert done["metadata"]["usage_summary"]["prompt_tokens"] == (100 if preparation_fails else 120)
    assert done["metadata"]["usage_summary"]["total_calls"] == (1 if preparation_fails else 2)
    assert current_usage.get() is None
    if preparation_fails:
        assert done["metadata"]["status"] == "failed"
        assert summaries == []
        return
    assert summaries == ["SUMMARY OF THE OLD PART"]
    messages = await store.get_messages(session["id"])
    stored = next(e for e in messages[-1]["events"] if e["type"] == "done")
    assert stored["metadata"]["usage_summary"] == done["metadata"]["usage_summary"]


@pytest.mark.asyncio
async def test_a_raw_failure_stored_by_an_older_version_is_not_replayed(tmp_path) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")
    raw = "refused http://10.0.0.7:8080"
    assert await store.transition_turn(
        turn["id"], "failed", error=raw, failure_code="internal_error"
    )

    events = [event async for event in runtime.subscribe_turn(turn["id"], after_seq=0)]

    assert [event["type"] for event in events] == ["error", "done"]
    assert "10.0.0.7" not in str(events)
    assert events[0]["content"] == events[1]["metadata"]["error"] != ""


class _EndsWhileLookedAt(SQLiteSessionStore):
    """The turn ends, by another process, right after its row was read as running."""

    ending = False

    async def get_turn(self, turn_id: str):
        turn = await super().get_turn(turn_id)
        if self.ending:
            self.ending = False
            await super().transition_turn(turn_id, "completed")
        return turn


@pytest.mark.asyncio
async def test_stopping_a_turn_keeps_an_end_it_already_has(tmp_path) -> None:
    store = new_store(tmp_path / "chat.db", _EndsWhileLookedAt)
    runtime = scripted_runtime(store, HeldTutor())
    session = await store.ensure_session(None)
    turn = await store.create_turn(session["id"], capability="chat")

    store.ending = True
    await runtime.cancel_turn(turn["id"])
    assert await runtime.cancel_turn(turn["id"]) is False

    ended = await store.get_turn(turn["id"])
    assert ended is not None
    assert (ended["status"], ended["error"]) == ("completed", "")
