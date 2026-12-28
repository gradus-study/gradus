# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.app.service import TurnApplicationService
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.llm.config import clear_llm_config_cache
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.session.turns import executor
from deeptutor.services.workspace.activity import data_activity
from tests._support.chat import model_catalog
from tests._support.model_server import serve_models
from tests._support.timing import HeldAsyncioTimers
from tests.services.workspace.test_data_scope import account as account

# Each test owns its maintenance-lock database as well as its session database.
pytestmark = pytest.mark.usefixtures("account")


@pytest.fixture(autouse=True)
def titles(monkeypatch, casdoor_models):
    """The model that names a conversation. The answers come from the engines below."""
    casdoor_models(model_catalog())
    clear_llm_config_cache()
    answers, titles = serve_models(monkeypatch)
    titles.answer = "Cell membrane"
    yield titles
    titles.may_finish.set()
    clear_llm_config_cache()
    assert answers.requests + answers.unserved + titles.unserved == []


@pytest.fixture
def held_title(titles):
    """The same model, answering only when the test lets it."""
    titles.may_finish.clear()
    return titles


def _application(store, runtime, coordinator) -> TurnApplicationService:
    return TurnApplicationService(
        SimpleNamespace(get=lambda: store),
        SimpleNamespace(get=lambda _store: runtime),
        coordinator,
    )


def _payload() -> dict:
    return {
        "content": "hello",
        "capability": "chat",
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
    }


@pytest.mark.asyncio
async def test_remote_worker_subscribes_and_cancels_owner_turn(tmp_path) -> None:
    hold = asyncio.Event()

    class Engine:
        async def execute(self, _context):
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                content="owner output",
            )
            await hold.wait()

    coordinator = MemoryCoordinator(lease_ttl_seconds=5)
    path = tmp_path / "shared.sqlite3"
    store_a = SQLiteSessionStore(path)
    store_b = SQLiteSessionStore(path)
    runtime_a = TurnRuntimeManager(
        store_a, coordinator=coordinator, owner_id="worker-a", turn_engine=Engine()
    )
    runtime_b = TurnRuntimeManager(
        store_b, coordinator=coordinator, owner_id="worker-b", turn_engine=Engine()
    )
    app_a = _application(store_a, runtime_a, coordinator)
    app_b = _application(store_b, runtime_b, coordinator)

    _session, turn = await app_a.start_turn(_payload())
    received: list[dict] = []

    async def collect() -> None:
        async for event in app_b.subscribe_turn(turn["id"]):
            received.append(event)

    subscriber = asyncio.create_task(collect())
    async with asyncio.timeout(10):
        while not any(event["type"] == "content" for event in received):
            await asyncio.sleep(0)
    assert await app_b.cancel_turn(turn["id"], command_id="cancel-from-b") is True
    await asyncio.wait_for(subscriber, timeout=3)

    assert [event["seq"] for event in received] == sorted({event["seq"] for event in received})
    assert [event["type"] for event in received][-2:] == ["error", "done"]
    persisted = await store_b.get_turn(turn["id"])
    assert persisted is not None
    assert persisted["status"] == "cancelled"
    await runtime_a.close()
    await runtime_b.close()


class _AnswerEngine:
    def __init__(self) -> None:
        self.histories: list[list[dict]] = []

    async def execute(self, context):
        self.histories.append(context.conversation_history)
        yield StreamEvent(
            type=StreamEventType.CONTENT,
            source="chat",
            content="An answer.",
            metadata={"call_kind": "llm_final_response"},
        )


@pytest_asyncio.fixture
async def two_workers(tmp_path):
    coordinator = MemoryCoordinator(lease_ttl_seconds=5)
    path = tmp_path / "shared.sqlite3"
    apps, runtimes = [], []
    for owner in ("worker-a", "worker-b"):
        store = SQLiteSessionStore(path)
        runtime = TurnRuntimeManager(
            store, coordinator=coordinator, owner_id=owner, turn_engine=_AnswerEngine()
        )
        runtimes.append(runtime)
        apps.append(_application(store, runtime, coordinator))
    yield SimpleNamespace(
        a=apps[0],
        b=apps[1],
        runtime=runtimes[0],
        other=runtimes[1],
        coordinator=coordinator,
        path=path,
    )
    for runtime in runtimes:
        await runtime.close()


class _TailHeldCoordinator(MemoryCoordinator):
    """A coordinator whose tail close waits until the test lets it finish."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.tail_closing = asyncio.Event()
        self.allow_tail_close = asyncio.Event()
        self.allow_tail_close.set()

    async def close_tail(self, turn_id: str) -> None:
        self.tail_closing.set()
        await self.allow_tail_close.wait()
        await super().close_tail(turn_id)


class _ReleaseOnceUnavailableCoordinator(MemoryCoordinator):
    """A coordinator that is briefly unreachable the first time a lease is released."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.release_attempts: list[str] = []
        self.released = asyncio.Event()

    async def release_turn(self, lease):
        self.release_attempts.append(lease.turn_id)
        if len(self.release_attempts) == 1:
            raise ConnectionError("coordinator briefly unavailable")
        released = await super().release_turn(lease)
        self.released.set()
        return released


def _collect(
    app,
    turn_id: str,
    after_seq: int = 0,
    *,
    done_received: asyncio.Event | None = None,
) -> tuple[list[dict], asyncio.Task[None]]:
    received: list[dict] = []

    async def run() -> None:
        async for event in app.subscribe_turn(turn_id, after_seq):
            received.append(event)
            if event["type"] == "done" and done_received is not None:
                done_received.set()

    return received, asyncio.create_task(run())


def _types_from_done(events: list[dict]) -> list[str]:
    types = [event["type"] for event in events]
    return types[types.index("done") :]


def _observe_done_wait(
    coordinator, monkeypatch, received: list[list[dict]], count: int, *, require_done=True
):
    waiting = asyncio.Event()
    original = coordinator.wait_for_events
    observed = 0

    async def wait_for_events(turn_id, after_seq, *, timeout=1.0):
        nonlocal observed
        if observed < count and (
            not require_done
            or all(any(event.get("type") == "done" for event in events) for events in received)
        ):
            observed += 1
            if observed == count:
                waiting.set()
        await original(turn_id, after_seq, timeout=timeout)

    monkeypatch.setattr(coordinator, "wait_for_events", wait_for_events)
    return waiting


@pytest.mark.asyncio
async def test_a_late_title_reaches_every_subscriber(two_workers, held_title, monkeypatch) -> None:
    _session, turn = await two_workers.a.start_turn(_payload())
    received_lists: list[list[dict]] = []
    waiting = _observe_done_wait(two_workers.coordinator, monkeypatch, received_lists, 2)
    subscribers = [_collect(app, turn["id"]) for app in (two_workers.a, two_workers.b)]
    received_lists.extend(received for received, _task in subscribers)
    await asyncio.wait_for(held_title.asked.wait(), timeout=3)
    await asyncio.wait_for(waiting.wait(), timeout=3)
    for received, _task in subscribers:
        assert _types_from_done(received) == ["done"]
    done_seq = subscribers[0][0][-1]["seq"]
    # A page that lost its connection after DONE and is back before the title.
    reconnect_lists: list[list[dict]] = [[]]
    reconnect_waiting = _observe_done_wait(
        two_workers.coordinator, monkeypatch, reconnect_lists, 1, require_done=False
    )
    reconnect = _collect(two_workers.b, turn["id"], done_seq)
    reconnect_lists[0] = reconnect[0]
    subscribers.append(reconnect)
    await asyncio.wait_for(reconnect_waiting.wait(), timeout=3)
    held_title.may_finish.set()

    await asyncio.wait_for(asyncio.gather(*(task for _, task in subscribers)), timeout=2)
    for received, _task in subscribers:
        late = next(event for event in received if event["seq"] > done_seq)
        assert late["seq"] == done_seq + 1
        assert late["type"] == "session_meta"
        assert late["metadata"]["title"] == "Cell membrane"
    for received, _task in subscribers[:2]:
        assert _types_from_done(received) == ["done", "session_meta"]


@pytest.mark.asyncio
async def test_the_tail_of_a_lost_worker_closes_by_itself(
    two_workers, held_title, monkeypatch
) -> None:
    from deeptutor.app import service as application_service
    from deeptutor.runtime.coordination import memory

    now = [100.0]
    fake_time = SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])
    monkeypatch.setattr(memory, "time", fake_time)
    monkeypatch.setattr(
        application_service,
        "time",
        SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0]),
    )
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    original_wait = two_workers.coordinator.wait_for_events

    async def advance_past_tail(turn_id, after_seq, *, timeout=1.0):
        if any(event.get("type") == "done" for event in received):
            now[0] += memory.MemoryCoordinator.tail_ttl_seconds + 1
            return
        await original_wait(turn_id, after_seq, timeout=timeout)

    monkeypatch.setattr(two_workers.coordinator, "wait_for_events", advance_past_tail)
    await asyncio.wait_for(held_title.asked.wait(), timeout=3)
    # Nobody closes it.
    await asyncio.wait_for(subscriber, timeout=2)
    assert _types_from_done(received) == ["done"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["failed", "cancelled"])
async def test_an_unfinished_answer_reports_its_end_once(monkeypatch, two_workers, ends) -> None:
    running = asyncio.Event()
    released_event = asyncio.Event()
    inspected = asyncio.Event()
    from deeptutor.app import service as application_service

    async def observe_terminal_wait(_delay):
        inspected.set()
        await asyncio.sleep(0)

    monkeypatch.setattr(
        application_service,
        "asyncio",
        SimpleNamespace(**{**vars(asyncio), "sleep": observe_terminal_wait}),
    )

    class Engine:
        async def execute(self, _context):
            running.set()
            if ends == "failed":
                raise RuntimeError("model unavailable")
            await asyncio.Event().wait()
            yield

    two_workers.runtime.turn_engine = Engine()
    release = two_workers.coordinator.release_turn

    async def slow_release(lease):
        released = await release(lease)
        released_event.set()
        await inspected.wait()
        return released

    # A coordinator that answers slowly; the one in memory answers at once.
    monkeypatch.setattr(two_workers.coordinator, "release_turn", slow_release)
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(running.wait(), timeout=3)
    task = two_workers.runtime._executions[turn["id"]].task
    if ends == "cancelled":
        assert await two_workers.a.cancel_turn(turn["id"]) is True
    await asyncio.wait_for(released_event.wait(), timeout=3)
    await asyncio.wait_for(subscriber, timeout=4)

    assert [event["type"] for event in received].count("error") == 1
    assert _types_from_done(received) == ["done"]
    assert received[-1]["metadata"]["user_message_id"]
    # A subscriber leaves with DONE; the turn closes its tail right after.
    await asyncio.wait({task}, timeout=3)
    assert not await two_workers.coordinator.is_tail_open(turn["id"])


@pytest.mark.asyncio
async def test_a_tail_is_closed_when_opening_it_was_interrupted(monkeypatch, two_workers) -> None:
    coordinator = two_workers.coordinator
    opened = asyncio.Event()
    open_tail = coordinator.open_tail

    async def interrupted(turn_id):
        await open_tail(turn_id)
        opened.set()
        await asyncio.Event().wait()

    # The interruption must fall inside this one step.
    monkeypatch.setattr(coordinator, "open_tail", interrupted)
    # What hangs here must not hold up the end of the task either.
    monkeypatch.setattr(f"{_EXECUTOR}._FINISH_GRACE_SECONDS", 0.1)
    session, turn = await two_workers.a.start_turn(_payload())
    await asyncio.wait_for(opened.wait(), timeout=3)
    task = two_workers.runtime._executions[turn["id"]].task
    task.cancel()
    await asyncio.wait({task}, timeout=3)
    assert task.done()
    assert not await coordinator.is_tail_open(turn["id"])
    messages, stored, events = await _stored(two_workers, session["id"], turn["id"])
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert stored["status"] == "completed"
    assert not [event for event in events if event["type"] in {"error", "done"}]


@pytest.mark.asyncio
async def test_the_next_question_does_not_wait_for_the_title(two_workers, held_title) -> None:
    session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(held_title.asked.wait(), timeout=3)

    assert await two_workers.coordinator.get_lease(turn["id"]) is None
    _session, following = await two_workers.b.start_turn(
        {**_payload(), "session_id": session["id"]}
    )
    assert following["id"] != turn["id"]
    assert not subscriber.done()
    _received, answered = _collect(two_workers.b, following["id"])
    held_title.may_finish.set()
    await asyncio.wait_for(answered, timeout=3)
    # The other worker knows the conversation only from the database.
    [history] = two_workers.other.turn_engine.histories
    assert [(row["role"], row["content"]) for row in history] == [
        ("user", "hello"),
        ("assistant", "An answer."),
    ]
    await asyncio.wait_for(subscriber, timeout=2)
    assert _types_from_done(received) == ["done", "session_meta"]


@pytest.mark.asyncio
async def test_the_stream_ends_at_once_when_no_title_comes(two_workers) -> None:
    session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(subscriber, timeout=3)
    assert _types_from_done(received) == ["done", "session_meta"]

    # It has its title.
    _session, turn = await two_workers.a.start_turn({**_payload(), "session_id": session["id"]})
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(subscriber, timeout=3)
    assert _types_from_done(received) == ["done"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["saving", "sending"])
async def test_the_stream_ends_at_once_when_the_title_is_lost(
    monkeypatch, two_workers, fails, titles
) -> None:
    runtime = two_workers.runtime
    publish = runtime._publish_live_event

    # The database or the stream fails only for the title; no outside boundary tells it apart.
    async def lost_title(*_args, **_kwargs):
        raise RuntimeError("no title")

    async def lost_event(execution, event):
        if event.type == StreamEventType.SESSION_META:
            raise RuntimeError("no title")
        return await publish(execution, event)

    if fails == "saving":
        monkeypatch.setattr(runtime.store, "update_session_title", lost_title)
    else:
        monkeypatch.setattr(runtime, "_publish_live_event", lost_event)
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(subscriber, timeout=3)
    assert titles.asked.is_set()
    assert _types_from_done(received) == ["done"]
    assert received[-1]["metadata"]["status"] == "completed"


@pytest.mark.asyncio
async def test_the_stream_ends_when_the_process_stops_before_the_title(
    two_workers, held_title
) -> None:
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(held_title.asked.wait(), timeout=3)

    # A new process knows only what is stored: nobody is left to write a title.
    restarted = _application(SQLiteSessionStore(two_workers.path), None, MemoryCoordinator())
    replayed, replay = _collect(restarted, turn["id"])
    await asyncio.wait_for(replay, timeout=1)
    assert _types_from_done(replayed) == ["done"]

    await two_workers.runtime.close()
    await asyncio.wait_for(subscriber, timeout=2)
    assert _types_from_done(received) == ["done"]


@pytest.mark.asyncio
async def test_remote_worker_reply_reaches_owner_waiter(tmp_path, held_title) -> None:
    waiting = asyncio.Event()

    class Engine:
        async def execute(self, context):
            yield StreamEvent(
                type=StreamEventType.WAIT_FOR_INPUT,
                source="chat",
                content="Continue?",
            )
            waiting.set()
            reply = await context.runtime.wait_for_user_reply()
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                content=f"reply:{reply['text']}",
            )

    coordinator = MemoryCoordinator(lease_ttl_seconds=5)
    path = tmp_path / "shared.sqlite3"
    store_a = SQLiteSessionStore(path)
    store_b = SQLiteSessionStore(path)
    runtime_a = TurnRuntimeManager(
        store_a, coordinator=coordinator, owner_id="worker-a", turn_engine=Engine()
    )
    runtime_b = TurnRuntimeManager(
        store_b, coordinator=coordinator, owner_id="worker-b", turn_engine=Engine()
    )

    app_a = _application(store_a, runtime_a, coordinator)
    app_b = _application(store_b, runtime_b, coordinator)

    _session, turn = await app_a.start_turn(_payload())
    await asyncio.wait_for(waiting.wait(), timeout=10)
    async with asyncio.timeout(10):
        while True:
            active = await app_b.check_active_turn(turn["session_id"])
            if active and active["status"] == "waiting_input":
                break
            await asyncio.sleep(0)
    assert active is not None
    assert active["status"] == "waiting_input"

    received: list[dict] = []

    async def collect() -> None:
        async for event in app_b.subscribe_turn(turn["id"]):
            received.append(event)

    subscriber = asyncio.create_task(collect())
    async with asyncio.timeout(10):
        while not any(event["type"] == "wait_for_input" for event in received):
            await asyncio.sleep(0)
    assert any(event["type"] == "wait_for_input" for event in received)
    assert await app_b.submit_user_reply(turn["id"], "yes", command_id="reply-from-b") is True
    await asyncio.wait_for(held_title.asked.wait(), timeout=3)
    held_title.may_finish.set()
    await asyncio.wait_for(subscriber, timeout=3)

    assert any(event.get("content") == "reply:yes" for event in received)
    assert _types_from_done(received) == ["done", "session_meta"]
    assert [event["seq"] for event in received] == list(range(1, len(received) + 1))
    await runtime_a.close()
    await runtime_b.close()


@pytest.mark.asyncio
async def test_remote_cancel_waits_for_waiting_turn_teardown(tmp_path) -> None:
    waiting = asyncio.Event()

    class Engine:
        async def execute(self, context):
            yield StreamEvent(
                type=StreamEventType.WAIT_FOR_INPUT,
                source="chat",
                content="Continue?",
            )
            waiting.set()
            await context.runtime.wait_for_user_reply()

    coordinator = MemoryCoordinator(lease_ttl_seconds=5)
    path = tmp_path / "shared.sqlite3"
    store_a = SQLiteSessionStore(path)
    store_b = SQLiteSessionStore(path)
    runtime_a = TurnRuntimeManager(
        store_a, coordinator=coordinator, owner_id="worker-a", turn_engine=Engine()
    )
    runtime_b = TurnRuntimeManager(
        store_b, coordinator=coordinator, owner_id="worker-b", turn_engine=Engine()
    )

    app_a = _application(store_a, runtime_a, coordinator)
    app_b = _application(store_b, runtime_b, coordinator)

    _session, turn = await app_a.start_turn(_payload())
    await asyncio.wait_for(waiting.wait(), timeout=10)
    async with asyncio.timeout(10):
        while True:
            active = await app_b.check_active_turn(turn["session_id"])
            if active and active["status"] == "waiting_input":
                break
            await asyncio.sleep(0)
    assert active is not None
    assert active["status"] == "waiting_input"

    assert await app_b.cancel_turn_and_wait(
        turn["id"], command_id="cancel-waiting-from-b", timeout_seconds=3
    )

    persisted = await store_b.get_turn(turn["id"])
    assert persisted is not None
    assert persisted["status"] == "cancelled"
    assert await coordinator.get_lease(turn["id"]) is None
    assert turn["id"] not in runtime_a._executions
    with data_activity(exclusive=True):
        pass
    await runtime_a.close()
    await runtime_b.close()


@pytest.mark.asyncio
async def test_remote_cancel_returns_only_after_owner_teardown(tmp_path) -> None:
    waiting = asyncio.Event()

    class Engine:
        async def execute(self, context):
            yield StreamEvent(
                type=StreamEventType.WAIT_FOR_INPUT,
                source="chat",
                content="Continue?",
            )
            waiting.set()
            await context.runtime.wait_for_user_reply()

    coordinator = _TailHeldCoordinator(lease_ttl_seconds=5)
    path = tmp_path / "shared.sqlite3"
    store_a = SQLiteSessionStore(path)
    store_b = SQLiteSessionStore(path)
    runtime_a = TurnRuntimeManager(
        store_a, coordinator=coordinator, owner_id="worker-a", turn_engine=Engine()
    )
    runtime_b = TurnRuntimeManager(
        store_b, coordinator=coordinator, owner_id="worker-b", turn_engine=Engine()
    )
    app_a = _application(store_a, runtime_a, coordinator)
    app_b = _application(store_b, runtime_b, coordinator)

    _session, turn = await app_a.start_turn(_payload())
    await asyncio.wait_for(waiting.wait(), timeout=10)

    # Hold the owner in its teardown, after DONE, so the old order (lease
    # released before DONE) shows up every run instead of by chance.
    coordinator.allow_tail_close.clear()
    cancel = asyncio.create_task(
        app_b.cancel_turn_and_wait(
            turn["id"], command_id="cancel-held-teardown-from-b", timeout_seconds=3
        )
    )
    await asyncio.wait_for(coordinator.tail_closing.wait(), timeout=3)
    persisted = await store_b.get_turn(turn["id"])
    assert persisted is not None
    assert persisted["status"] == "cancelled"
    assert await coordinator.get_lease(turn["id"]) is not None
    assert turn["id"] in runtime_a._executions
    assert not cancel.done()

    coordinator.allow_tail_close.set()
    assert await cancel
    assert turn["id"] not in runtime_a._executions
    assert await coordinator.get_lease(turn["id"]) is None
    await runtime_a.close()
    await runtime_b.close()


@pytest.mark.asyncio
async def test_a_lease_release_that_fails_before_done_is_retried_after_teardown(
    tmp_path,
) -> None:
    coordinator = _ReleaseOnceUnavailableCoordinator(lease_ttl_seconds=5)
    store = SQLiteSessionStore(tmp_path / "shared.sqlite3")
    runtime = TurnRuntimeManager(
        store, coordinator=coordinator, owner_id="worker-a", turn_engine=_AnswerEngine()
    )
    app = _application(store, runtime, coordinator)
    try:
        session, turn = await app.start_turn(_payload())
        await asyncio.wait_for(coordinator.released.wait(), timeout=10)

        assert coordinator.release_attempts == [turn["id"], turn["id"]]
        assert await coordinator.get_lease(turn["id"]) is None
        assert (await store.get_turn(turn["id"]))["status"] == "completed"
        # The session is free again: the next message is admitted.
        _session, next_turn = await app.start_turn({**_payload(), "session_id": session["id"]})
        assert next_turn["id"] != turn["id"]
    finally:
        await runtime.close()


async def _interrupt(two_workers, turn_id: str, ends: str) -> None:
    task = two_workers.runtime._executions[turn_id].task
    if ends == "shutdown":
        await two_workers.runtime.close()
    else:
        task.cancel()
        await asyncio.wait({task}, timeout=3)
    assert task.done()


async def _stored(two_workers, session_id: str, turn_id: str):
    """The conversation's messages, its turn and the turn's events, as a new process sees them."""
    store = SQLiteSessionStore(two_workers.path)
    return (
        await store.get_messages(session_id),
        await store.get_turn(turn_id),
        await store.get_turn_events(turn_id),
    )


def _assert_finished_once(messages, turn, events) -> None:
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert messages[-1]["content"] == "An answer."
    assert turn["status"] == "completed"
    ends = [event for event in events if event["type"] in {"error", "done"}]
    assert [event["type"] for event in ends] == ["done"]
    assert ends[0]["metadata"]["status"] == "completed"
    assert ends[0]["metadata"]["assistant_message_id"] == messages[-1]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["shutdown", "cancelled"])
async def test_an_answer_is_stored_once_when_its_title_is_interrupted(
    two_workers, ends, held_title
) -> None:
    session, turn = await two_workers.a.start_turn(_payload())
    _received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(held_title.asked.wait(), timeout=3)
    await _interrupt(two_workers, turn["id"], ends)
    await asyncio.wait_for(subscriber, timeout=2)

    _assert_finished_once(*await _stored(two_workers, session["id"], turn["id"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["shutdown", "cancelled"])
@pytest.mark.parametrize("step", ["add_message", "link_turn_message", "transition_turn", "done"])
@pytest.mark.parametrize("moment", ["before", "after"])
async def test_a_complete_answer_is_finished_when_its_saving_is_interrupted(
    monkeypatch, two_workers, ends, step, moment
) -> None:
    reached, go_on = asyncio.Event(), asyncio.Event()
    if step == "done":
        owner, name = two_workers.runtime, "_publish_live_event"
    else:
        owner, name = two_workers.runtime.store, step
    original = getattr(owner, name)

    async def held(*args, **kwargs):
        if step == "add_message":
            wanted = kwargs.get("role") == "assistant"
        elif step == "transition_turn":
            wanted = args[1] == "completed"
        else:
            wanted = step != "done" or args[1].type == StreamEventType.DONE
        if not wanted or reached.is_set():
            return await original(*args, **kwargs)
        if moment == "after":
            result = await original(*args, **kwargs)
        reached.set()
        await go_on.wait()
        return result if moment == "after" else await original(*args, **kwargs)

    # The interruption must fall just before or after this one step.
    monkeypatch.setattr(owner, name, held)
    session, turn = await two_workers.a.start_turn(_payload())
    await asyncio.wait_for(reached.wait(), timeout=3)
    interrupting = asyncio.Event()

    async def interrupt() -> None:
        interrupting.set()
        await _interrupt(two_workers, turn["id"], ends)

    interruption = asyncio.create_task(interrupt())
    await asyncio.wait_for(interrupting.wait(), timeout=3)
    go_on.set()
    await asyncio.wait_for(interruption, timeout=3)

    _assert_finished_once(*await _stored(two_workers, session["id"], turn["id"]))
    assert await two_workers.coordinator.get_lease(turn["id"]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["shutdown", "cancelled"])
async def test_an_unfinished_answer_is_stored_as_far_as_it_got(
    monkeypatch, two_workers, ends
) -> None:
    written = asyncio.Event()

    class Engine(_AnswerEngine):
        async def execute(self, context):
            async for event in super().execute(context):
                yield event
            written.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(two_workers.runtime, "turn_engine", Engine())
    session, turn = await two_workers.a.start_turn(_payload())
    await asyncio.wait_for(written.wait(), timeout=3)
    await _interrupt(two_workers, turn["id"], ends)

    messages, stored, events = await _stored(two_workers, session["id"], turn["id"])
    status = "failed" if ends == "shutdown" else "cancelled"
    assert [row["content"] for row in messages] == ["hello", "An answer."]
    assert stored["status"] == status
    assert [event["type"] for event in events][-2:] == ["error", "done"]
    assert events[-1]["metadata"]["status"] == status
    assert events[-1]["metadata"]["assistant_message_id"] == messages[-1]["id"]


_EXECUTOR = "deeptutor.services.session.turns.executor"


def _hold_answer(monkeypatch, store):
    """Keep the store busy with the answer; returns when it started and what lets it go on."""
    started, go_on, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()
    add_message = store.add_message

    async def held(*args, **kwargs):
        if kwargs.get("role") == "assistant":
            started.set()
            await go_on.wait()
        result = await add_message(*args, **kwargs)
        if kwargs.get("role") == "assistant":
            saved.set()
        return result

    # A database that is slow at exactly this write.
    monkeypatch.setattr(store, "add_message", held)
    return started, go_on, saved


@pytest.mark.asyncio
@pytest.mark.parametrize("moment", ["while_saving", "once_saved"])
async def test_a_turn_that_lost_its_lease_writes_nothing_more(
    monkeypatch, two_workers, moment
) -> None:
    runtime = two_workers.runtime
    store = runtime.store
    reached, written = asyncio.Event(), []
    add_message = store.add_message

    async def add(*args, **kwargs):
        if kwargs.get("role") != "assistant":
            return await add_message(*args, **kwargs)
        if moment == "while_saving":
            reached.set()
            await asyncio.Event().wait()
        saved = await add_message(*args, **kwargs)
        # The heartbeat noticed, but its cancellation has not arrived yet.
        next(iter(runtime._executions.values())).lease_heartbeat.lost.set()
        reached.set()
        return saved

    def record(name):
        original = getattr(store, name)

        async def recorded(*args, **kwargs):
            if reached.is_set():
                written.append(name)
            return await original(*args, **kwargs)

        monkeypatch.setattr(store, name, recorded)

    # The lease is lost while the answer is written, which no outside boundary can time.
    monkeypatch.setattr(store, "add_message", add)
    for name in ("link_turn_message", "append_events", "transition_turn"):
        record(name)
    _session, turn = await two_workers.a.start_turn(_payload())
    execution = runtime._executions[turn["id"]]
    await asyncio.wait_for(reached.wait(), timeout=3)
    if moment == "while_saving":
        execution.lease_lost = True
        execution.task.cancel()
    # Well before the time a cancelled turn that still owns its lease would get.
    await asyncio.wait({execution.task}, timeout=2)

    assert execution.task.done()
    assert written == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "moment",
    ["before_save", "during_save_within_grace", "during_save_after_grace", "after_save"],
)
async def test_stopping_reports_the_message_actually_stored(
    monkeypatch, two_workers, moment
) -> None:
    started, go_on, saved = (
        _hold_answer(monkeypatch, two_workers.runtime.store)
        if moment != "before_save"
        else (asyncio.Event(), asyncio.Event(), asyncio.Event())
    )
    model_ready, model_release = asyncio.Event(), asyncio.Event()
    linked, allow_link = asyncio.Event(), asyncio.Event()
    loop_clock = [asyncio.get_running_loop().time()]
    two_workers.runtime._clock = lambda: loop_clock[0]
    timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_GRACE_SECONDS)
    cancel_timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_CANCEL_INTERVAL_SECONDS)

    class Engine(_AnswerEngine):
        async def execute(self, context):
            async for event in super().execute(context):
                yield event
            model_ready.set()
            await model_release.wait()

    monkeypatch.setattr(two_workers.runtime, "turn_engine", Engine())
    if moment == "after_save":
        link = two_workers.runtime.store.link_turn_message

        async def held_link(*args, **kwargs):
            linked.set()
            await allow_link.wait()
            return await link(*args, **kwargs)

        monkeypatch.setattr(two_workers.runtime.store, "link_turn_message", held_link)
    session, turn = await two_workers.a.start_turn(_payload())
    done_received = asyncio.Event()
    received, subscriber = _collect(two_workers.b, turn["id"], done_received=done_received)
    try:
        await asyncio.wait_for(model_ready.wait(), timeout=30)
        if moment != "before_save":
            model_release.set()
            await asyncio.wait_for(started.wait(), timeout=30)
            if moment == "after_save":
                go_on.set()
        if moment == "after_save":
            await asyncio.wait_for(linked.wait(), timeout=30)
            interruption = asyncio.create_task(_interrupt(two_workers, turn["id"], "cancelled"))
            allow_link.set()
        elif moment.startswith("during_save"):
            interruption = asyncio.create_task(_interrupt(two_workers, turn["id"], "cancelled"))
            timer = await timers.next()
            loop_clock[0] += executor._FINISH_GRACE_SECONDS
            timers.fire(timer)
            cancel_timer = await cancel_timers.next()
            cancel_timers.fire(cancel_timer)
            timer = await timers.next()
            if moment == "during_save_within_grace":
                go_on.set()
                await asyncio.wait_for(saved.wait(), timeout=30)
            else:
                loop_clock[0] += executor._FINISH_GRACE_SECONDS
                timers.fire(timer)
        else:
            interruption = asyncio.create_task(_interrupt(two_workers, turn["id"], "cancelled"))

        await asyncio.wait_for(interruption, timeout=3)
        if moment == "during_save_after_grace":
            await asyncio.wait_for(done_received.wait(), timeout=30)
            done_event = next(event for event in received if event["type"] == "done")
            assert done_event["metadata"]["assistant_message_pending"] is True
            assert "assistant_message_id" not in done_event["metadata"]
            # The late save is still running, yet the session is free for the
            # student's next message.
            execution = two_workers.runtime._executions[turn["id"]]
            assert execution.late_save_task is not None
            assert not execution.late_save_task.done()
            assert execution.cleanup_task is not None
            await asyncio.wait_for(execution.cleanup_task, timeout=3)
            assert await two_workers.coordinator.get_lease(turn["id"]) is None
            go_on.set()
            await asyncio.wait_for(saved.wait(), timeout=30)
        await asyncio.wait_for(subscriber, timeout=30)
    finally:
        model_release.set()
        go_on.set()
        allow_link.set()

    messages, stored, events = await _stored(two_workers, session["id"], turn["id"])
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert [row["content"] for row in messages] == ["hello", "An answer."]
    assert stored["status"] == ("completed" if moment == "after_save" else "cancelled")
    done_event = next(event for event in reversed(events) if event["type"] == "done")
    received_done = next(event for event in reversed(received) if event["type"] == "done")
    if moment == "during_save_after_grace":
        saved_event = next(
            event
            for event in received
            if event["type"] == "session_meta"
            and event["metadata"].get("assistant_message_id") is not None
        )
        assert saved_event["metadata"]["assistant_message_id"] == messages[-1]["id"]
        stored_saved_event = next(
            event
            for event in events
            if event["type"] == "session_meta"
            and event["metadata"].get("assistant_message_id") is not None
        )
        assert stored_saved_event["metadata"]["assistant_message_id"] == messages[-1]["id"]
        assert done_event["metadata"]["assistant_message_pending"] is True
        assert "assistant_message_id" not in done_event["metadata"]
        assert received_done["metadata"]["assistant_message_pending"] is True
    else:
        assert done_event["metadata"]["assistant_message_id"] == messages[-1]["id"]
        assert received_done["metadata"]["assistant_message_id"] == messages[-1]["id"]


@pytest.mark.asyncio
async def test_stopping_finishes_when_the_assistant_save_never_completes(
    monkeypatch, two_workers
) -> None:
    started, go_on, saved = _hold_answer(monkeypatch, two_workers.runtime.store)
    loop_clock = [asyncio.get_running_loop().time()]
    two_workers.runtime._clock = lambda: loop_clock[0]
    timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_GRACE_SECONDS)
    cancel_timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_CANCEL_INTERVAL_SECONDS)
    session, turn = await two_workers.a.start_turn(_payload())
    done_received = asyncio.Event()
    received, subscriber = _collect(two_workers.b, turn["id"], done_received=done_received)
    try:
        await asyncio.wait_for(started.wait(), timeout=30)
        interruption = asyncio.create_task(_interrupt(two_workers, turn["id"], "cancelled"))
        timer = await timers.next()
        loop_clock[0] += executor._FINISH_GRACE_SECONDS
        timers.fire(timer)
        cancel_timer = await cancel_timers.next()
        cancel_timers.fire(cancel_timer)
        timer = await timers.next()
        loop_clock[0] += executor._FINISH_GRACE_SECONDS
        timers.fire(timer)
        await asyncio.wait_for(interruption, timeout=3)
        await asyncio.wait_for(done_received.wait(), timeout=30)
        done_event = next(event for event in received if event["type"] == "done")
        assert done_event["metadata"]["status"] == "cancelled"
        assert done_event["metadata"]["assistant_message_pending"] is True
        timer = await timers.next()
        assert await two_workers.coordinator.is_tail_open(turn["id"])
        closing = asyncio.create_task(two_workers.runtime.close())
        await asyncio.sleep(0)
        loop_clock[0] += executor._FINISH_GRACE_SECONDS
        timers.fire(timer)
        await asyncio.wait_for(closing, timeout=3)
        assert not await two_workers.coordinator.is_tail_open(turn["id"])
    finally:
        go_on.set()
        await asyncio.wait_for(saved.wait(), timeout=30)
        subscriber.cancel()
        await asyncio.gather(subscriber, return_exceptions=True)

    messages, stored, _events = await _stored(two_workers, session["id"], turn["id"])
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert stored["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["save", "announce"])
async def test_a_failed_late_save_closes_the_tail_and_drops_the_execution(
    monkeypatch, two_workers, failure, caplog
) -> None:
    started, go_on, saved = _hold_answer(monkeypatch, two_workers.runtime.store)
    if failure == "save":
        add_message = two_workers.runtime.store.add_message

        async def broken_save(*args, **kwargs):
            if kwargs.get("role") == "assistant":
                started.set()
                await go_on.wait()
                raise RuntimeError("assistant write failed")
            return await add_message(*args, **kwargs)

        monkeypatch.setattr(two_workers.runtime.store, "add_message", broken_save)
    else:
        publish = two_workers.runtime._publish_live_event

        async def broken_announcement(execution, event):
            if (
                event.type == StreamEventType.SESSION_META
                and event.metadata.get("assistant_message_id") is not None
            ):
                raise RuntimeError("announcement failed")
            return await publish(execution, event)

        monkeypatch.setattr(two_workers.runtime, "_publish_live_event", broken_announcement)

    model_ready, model_release = asyncio.Event(), asyncio.Event()
    loop_clock = [asyncio.get_running_loop().time()]
    two_workers.runtime._clock = lambda: loop_clock[0]
    timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_GRACE_SECONDS)
    cancel_timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_CANCEL_INTERVAL_SECONDS)

    class Engine(_AnswerEngine):
        async def execute(self, context):
            async for event in super().execute(context):
                yield event
            model_ready.set()
            await model_release.wait()

    monkeypatch.setattr(two_workers.runtime, "turn_engine", Engine())
    session, turn = await two_workers.a.start_turn(_payload())
    done_received = asyncio.Event()
    received, subscriber = _collect(two_workers.b, turn["id"], done_received=done_received)
    await asyncio.wait_for(model_ready.wait(), timeout=30)
    model_release.set()
    await asyncio.wait_for(started.wait(), timeout=30)
    execution = two_workers.runtime._executions[turn["id"]]
    interruption = asyncio.create_task(_interrupt(two_workers, turn["id"], "cancelled"))
    timer = await timers.next()
    loop_clock[0] += executor._FINISH_GRACE_SECONDS
    timers.fire(timer)
    cancel_timer = await cancel_timers.next()
    cancel_timers.fire(cancel_timer)
    timer = await timers.next()
    loop_clock[0] += executor._FINISH_GRACE_SECONDS
    timers.fire(timer)
    await asyncio.wait_for(interruption, timeout=3)
    await asyncio.wait_for(done_received.wait(), timeout=30)

    late_save = execution.late_save_task
    assert late_save is not None
    go_on.set()
    await asyncio.wait_for(late_save, timeout=3)
    await asyncio.wait_for(subscriber, timeout=3)
    messages, stored, events = await _stored(two_workers, session["id"], turn["id"])

    assert stored["status"] == "cancelled"
    assert [event["type"] for event in received][-2:] == ["error", "done"]
    assert "session_meta" not in [event["type"] for event in received]
    if failure == "save":
        assert [row["role"] for row in messages] == ["user"]
        assert "Late assistant save failed" in caplog.text
    else:
        assert [row["role"] for row in messages] == ["user", "assistant"]
        assert not any(
            event["type"] == "session_meta" and event["metadata"].get("assistant_message_id")
            for event in events
        )
    assert not await two_workers.coordinator.is_tail_open(turn["id"])
    assert turn["id"] not in two_workers.runtime._executions


@pytest.mark.asyncio
async def test_a_late_save_finishes_after_cancellation_without_done(
    monkeypatch, two_workers
) -> None:
    started, go_on, saved = _hold_answer(monkeypatch, two_workers.runtime.store)
    model_ready, model_release = asyncio.Event(), asyncio.Event()
    loop_clock = [asyncio.get_running_loop().time()]
    two_workers.runtime._clock = lambda: loop_clock[0]
    timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_GRACE_SECONDS)
    cancel_timers = HeldAsyncioTimers(monkeypatch, executor._FINISH_CANCEL_INTERVAL_SECONDS)

    class Engine(_AnswerEngine):
        async def execute(self, context):
            async for event in super().execute(context):
                yield event
            model_ready.set()
            await model_release.wait()

    monkeypatch.setattr(two_workers.runtime, "turn_engine", Engine())
    session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(model_ready.wait(), timeout=30)
    model_release.set()
    await asyncio.wait_for(started.wait(), timeout=30)
    execution = two_workers.runtime._executions[turn["id"]]
    assert execution.lease is not None
    await two_workers.coordinator.open_tail(turn["id"])
    execution.tail_opened = True
    assert await two_workers.runtime.store.transition_turn(
        turn["id"],
        "cancelled",
        expected_status="running",
        fencing_token=execution.lease.fencing_token,
        error="Turn cancelled",
    )
    interruption = asyncio.create_task(_interrupt(two_workers, turn["id"], "cancelled"))
    timer = await timers.next()
    loop_clock[0] += executor._FINISH_GRACE_SECONDS
    timers.fire(timer)
    cancel_timer = await cancel_timers.next()
    cancel_timers.fire(cancel_timer)
    timer = await timers.next()
    loop_clock[0] += executor._FINISH_GRACE_SECONDS
    timers.fire(timer)
    await asyncio.wait_for(interruption, timeout=3)

    late_save = execution.late_save_task
    assert late_save is not None
    go_on.set()
    await asyncio.wait_for(saved.wait(), timeout=30)
    await asyncio.wait_for(late_save, timeout=3)
    messages, stored, events = await _stored(two_workers, session["id"], turn["id"])

    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert stored["status"] == "cancelled"
    assert [event["type"] for event in received] == ["session", "content"]
    assert not [event for event in received if event["type"] == "done"]
    assert not [event for event in events if event["type"] == "done"]
    assert not await two_workers.coordinator.is_tail_open(turn["id"])
    assert turn["id"] not in two_workers.runtime._executions
    subscriber.cancel()
    await asyncio.gather(subscriber, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_step_that_lets_a_cancellation_pass_is_cancelled_again(
    monkeypatch, two_workers
) -> None:
    monkeypatch.setattr(f"{_EXECUTOR}._FINISH_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(f"{_EXECUTOR}._FINISH_CANCEL_INTERVAL_SECONDS", 0.05)
    opened = asyncio.Event()

    async def stubborn(_turn_id):
        opened.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.Event().wait()

    # A step that swallows its first cancellation.
    monkeypatch.setattr(two_workers.coordinator, "open_tail", stubborn)
    _session, turn = await two_workers.a.start_turn(_payload())
    await asyncio.wait_for(opened.wait(), timeout=3)
    await _interrupt(two_workers, turn["id"], "cancelled")


@pytest.mark.asyncio
async def test_a_finished_turn_is_not_reported_as_failed_when_its_end_is_not_sent(
    monkeypatch, two_workers
) -> None:
    publish = two_workers.runtime._publish_live_event

    async def broken(execution, event):
        if event.type == StreamEventType.DONE:
            raise RuntimeError("stream unavailable")
        return await publish(execution, event)

    # The stream fails only for the last event.
    monkeypatch.setattr(two_workers.runtime, "_publish_live_event", broken)
    session, turn = await two_workers.a.start_turn(_payload())
    subscribers = [_collect(app, turn["id"]) for app in (two_workers.a, two_workers.b)]
    for received, subscriber in subscribers:
        await asyncio.wait_for(subscriber, timeout=5)
        assert _types_from_done(received) == ["done"]
        assert received[-1]["metadata"]["status"] == "completed"
        assert "error" not in [event["type"] for event in received]
    messages, stored, _events = await _stored(two_workers, session["id"], turn["id"])
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert stored["status"] == "completed"
