# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.app.service import TurnApplicationService
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.workspace.activity import data_activity
from tests.services.workspace.test_data_scope import account as account

# Each test owns its maintenance-lock database as well as its session database.
pytestmark = pytest.mark.usefixtures("account")


class _ContextBuilder:
    def __init__(self, *_args, **_kwargs) -> None:
        pass

    async def build(self, **_kwargs):
        return SimpleNamespace(
            conversation_history=[],
            conversation_summary="",
            context_text="",
            token_count=0,
            budget=0,
        )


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
async def test_remote_worker_subscribes_and_cancels_owner_turn(monkeypatch, tmp_path) -> None:
    hold = asyncio.Event()

    class Engine:
        async def execute(self, _context):
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                content="owner output",
            )
            await hold.wait()

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", _ContextBuilder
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
    received: list[dict] = []

    async def collect() -> None:
        async for event in app_b.subscribe_turn(turn["id"]):
            received.append(event)

    subscriber = asyncio.create_task(collect())
    for _ in range(100):
        if any(event["type"] == "content" for event in received):
            break
        await asyncio.sleep(0.01)
    assert await app_b.cancel_turn(turn["id"], command_id="cancel-from-b") is True
    await asyncio.wait_for(subscriber, timeout=3)

    assert [event["seq"] for event in received] == sorted({event["seq"] for event in received})
    assert [event["type"] for event in received][-2:] == ["error", "done"]
    persisted = await store_b.get_turn(turn["id"])
    assert persisted is not None
    assert persisted["status"] == "cancelled"
    await runtime_a.close()
    await runtime_b.close()


class _Title:
    """The model that names a conversation: it answers when the test lets it."""

    def __init__(self, monkeypatch) -> None:
        self.asked = asyncio.Event()
        self.answer = asyncio.Event()
        self.error: Exception | None = None

        async def stream(**_kwargs):
            self.asked.set()
            await self.answer.wait()
            if self.error is not None:
                raise self.error
            yield "Cell membrane"

        monkeypatch.setattr("deeptutor.services.llm.stream", stream)


class _AnswerEngine:
    async def execute(self, _context):
        yield StreamEvent(
            type=StreamEventType.CONTENT,
            source="chat",
            content="An answer.",
            metadata={"call_kind": "llm_final_response"},
        )


@pytest_asyncio.fixture
async def two_workers(monkeypatch, tmp_path):
    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", _ContextBuilder
    )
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
        a=apps[0], b=apps[1], runtime=runtimes[0], coordinator=coordinator, path=path
    )
    for runtime in runtimes:
        await runtime.close()


def _collect(app, turn_id: str, after_seq: int = 0) -> tuple[list[dict], asyncio.Task[None]]:
    received: list[dict] = []

    async def run() -> None:
        async for event in app.subscribe_turn(turn_id, after_seq):
            received.append(event)

    return received, asyncio.create_task(run())


def _types_from_done(events: list[dict]) -> list[str]:
    types = [event["type"] for event in events]
    return types[types.index("done") :]


@pytest.mark.asyncio
async def test_a_late_title_reaches_every_subscriber(monkeypatch, two_workers) -> None:
    title = _Title(monkeypatch)
    _session, turn = await two_workers.a.start_turn(_payload())
    subscribers = [_collect(app, turn["id"]) for app in (two_workers.a, two_workers.b)]
    await asyncio.wait_for(title.asked.wait(), timeout=3)
    # Longer than a subscriber waits between two looks at the turn.
    await asyncio.sleep(0.7)
    for received, _task in subscribers:
        assert _types_from_done(received) == ["done"]
    done_seq = subscribers[0][0][-1]["seq"]
    # A page that lost its connection after DONE and is back before the title.
    subscribers.append(_collect(two_workers.b, turn["id"], done_seq))
    await asyncio.sleep(0.05)
    title.answer.set()

    await asyncio.wait_for(asyncio.gather(*(task for _, task in subscribers)), timeout=2)
    for received, _task in subscribers:
        late = next(event for event in received if event["seq"] > done_seq)
        assert late["seq"] == done_seq + 1
        assert late["type"] == "session_meta"
        assert late["metadata"]["title"] == "Cell membrane"
    for received, _task in subscribers[:2]:
        assert _types_from_done(received) == ["done", "session_meta"]


@pytest.mark.asyncio
async def test_the_tail_of_a_lost_worker_closes_by_itself(monkeypatch, two_workers) -> None:
    two_workers.coordinator.tail_ttl_seconds = 0.6
    title = _Title(monkeypatch)
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(title.asked.wait(), timeout=3)
    # Nobody closes it.
    await asyncio.wait_for(subscriber, timeout=2)
    assert _types_from_done(received) == ["done"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["failed", "cancelled"])
async def test_an_unfinished_answer_reports_its_end_once(monkeypatch, two_workers, ends) -> None:
    running = asyncio.Event()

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
        # Longer than a subscriber waits between two looks at the turn.
        await asyncio.sleep(0.7)
        return released

    monkeypatch.setattr(two_workers.coordinator, "release_turn", slow_release)
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(running.wait(), timeout=3)
    task = two_workers.runtime._executions[turn["id"]].task
    if ends == "cancelled":
        assert await two_workers.a.cancel_turn(turn["id"]) is True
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

    monkeypatch.setattr(coordinator, "open_tail", interrupted)
    _session, turn = await two_workers.a.start_turn(_payload())
    await asyncio.wait_for(opened.wait(), timeout=3)
    task = two_workers.runtime._executions[turn["id"]].task
    task.cancel()
    await asyncio.wait({task}, timeout=3)
    assert not await coordinator.is_tail_open(turn["id"])


@pytest.mark.asyncio
async def test_the_next_question_does_not_wait_for_the_title(monkeypatch, two_workers) -> None:
    title = _Title(monkeypatch)
    session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(title.asked.wait(), timeout=3)

    assert await two_workers.coordinator.get_lease(turn["id"]) is None
    _session, following = await two_workers.b.start_turn(
        {**_payload(), "session_id": session["id"]}
    )
    assert following["id"] != turn["id"]
    assert not subscriber.done()

    title.answer.set()
    await asyncio.wait_for(subscriber, timeout=2)
    assert _types_from_done(received) == ["done", "session_meta"]


@pytest.mark.asyncio
async def test_the_stream_ends_at_once_when_no_title_comes(monkeypatch, two_workers) -> None:
    title = _Title(monkeypatch)
    title.answer.set()
    session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(subscriber, timeout=3)
    assert _types_from_done(received) == ["done", "session_meta"]

    # It has its title.
    _session, turn = await two_workers.a.start_turn({**_payload(), "session_id": session["id"]})
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(subscriber, timeout=3)
    assert _types_from_done(received) == ["done"]

    async def broken(**_kwargs):
        raise RuntimeError("no title")

    monkeypatch.setattr(two_workers.runtime, "_maybe_generate_session_title", broken)
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(subscriber, timeout=3)
    assert _types_from_done(received) == ["done"]


@pytest.mark.asyncio
async def test_the_stream_ends_when_the_process_stops_before_the_title(
    monkeypatch, two_workers
) -> None:
    title = _Title(monkeypatch)
    _session, turn = await two_workers.a.start_turn(_payload())
    received, subscriber = _collect(two_workers.b, turn["id"])
    await asyncio.wait_for(title.asked.wait(), timeout=3)

    # A new process knows only what is stored: nobody is left to write a title.
    restarted = _application(SQLiteSessionStore(two_workers.path), None, MemoryCoordinator())
    replayed, replay = _collect(restarted, turn["id"])
    await asyncio.wait_for(replay, timeout=1)
    assert _types_from_done(replayed) == ["done"]

    await two_workers.runtime.close()
    await asyncio.wait_for(subscriber, timeout=2)
    assert _types_from_done(received) == ["done"]


@pytest.mark.asyncio
async def test_remote_worker_reply_reaches_owner_waiter(monkeypatch, tmp_path) -> None:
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

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", _ContextBuilder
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

    title = _Title(monkeypatch)
    app_a = _application(store_a, runtime_a, coordinator)
    app_b = _application(store_b, runtime_b, coordinator)

    _session, turn = await app_a.start_turn(_payload())
    await asyncio.wait_for(waiting.wait(), timeout=2)
    for _ in range(100):
        active = await app_b.check_active_turn(turn["session_id"])
        if active and active["status"] == "waiting_input":
            break
        await asyncio.sleep(0.01)
    assert active is not None
    assert active["status"] == "waiting_input"

    received: list[dict] = []

    async def collect() -> None:
        async for event in app_b.subscribe_turn(turn["id"]):
            received.append(event)

    subscriber = asyncio.create_task(collect())
    for _ in range(100):
        if any(event["type"] == "wait_for_input" for event in received):
            break
        await asyncio.sleep(0.01)
    assert any(event["type"] == "wait_for_input" for event in received)
    assert await app_b.submit_user_reply(turn["id"], "yes", command_id="reply-from-b") is True
    await asyncio.wait_for(title.asked.wait(), timeout=3)
    title.answer.set()
    await asyncio.wait_for(subscriber, timeout=3)

    assert any(event.get("content") == "reply:yes" for event in received)
    assert _types_from_done(received) == ["done", "session_meta"]
    assert [event["seq"] for event in received] == list(range(1, len(received) + 1))
    await runtime_a.close()
    await runtime_b.close()


@pytest.mark.asyncio
async def test_remote_cancel_waits_for_waiting_turn_teardown(monkeypatch, tmp_path) -> None:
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

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", _ContextBuilder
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

    async def _noop_title(**_kwargs):
        return None

    monkeypatch.setattr(runtime_a, "_maybe_generate_session_title", _noop_title)
    app_a = _application(store_a, runtime_a, coordinator)
    app_b = _application(store_b, runtime_b, coordinator)

    _session, turn = await app_a.start_turn(_payload())
    await asyncio.wait_for(waiting.wait(), timeout=2)
    for _ in range(100):
        active = await app_b.check_active_turn(turn["session_id"])
        if active and active["status"] == "waiting_input":
            break
        await asyncio.sleep(0.01)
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
