# MIT-licensed project file (not derived from DeepTutor sources).
"""What the pages connected to /ws receive of a turn when they drop, return, leave or stop it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import pytest
import pytest_asyncio

from deeptutor.api.contracts.turn_protocol import PROTOCOL_VERSION
from deeptutor.api.routers import auth, unified_ws
from deeptutor.app.service import TurnApplicationService
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.services.session.conftest import turns_offline as turns_offline
from tests.services.session.runtime_test_helpers import HeldTutor, new_store, scripted_runtime

pytestmark = pytest.mark.usefixtures("turns_offline")

Frame = dict[str, Any]


class Page:
    """One browser page connected to /ws. Unlike Starlette's client, its waits time out."""

    def __init__(self, app: FastAPI) -> None:
        self.frames: list[Frame] = []
        self._changed = asyncio.Event()
        self._inbox: asyncio.Queue[Frame] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        scope = {"type": "websocket", "path": "/ws", "headers": [], "query_string": b""}
        self._connection = asyncio.create_task(app(scope, self._inbox.get, self._receive))

    async def _receive(self, message: Frame) -> None:
        if message["type"] == "websocket.send":
            self.frames.append(json.loads(message["text"]))
            self._changed.set()

    def send(self, command: str, **fields: Any) -> None:
        text = json.dumps({"type": command, "protocol_version": PROTOCOL_VERSION, **fields})
        self._inbox.put_nowait({"type": "websocket.receive", "text": text})

    async def until(self, wanted: Callable[[Frame], bool]) -> Frame:
        async with asyncio.timeout(10):
            while True:
                if found := next(filter(wanted, self.frames), None):
                    return found
                self._changed.clear()
                await self._changed.wait()

    async def until_type(self, frame_type: str) -> Frame:
        return await self.until(lambda frame: frame["type"] == frame_type)

    async def until_said(self, line: str) -> Frame:
        return await self.until(lambda frame: frame.get("content") == line)

    async def leave(self) -> None:
        """The connection drops; returns once the server is through with it."""
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1001})
        await asyncio.wait_for(self._connection, timeout=10)


class _HeldDoneStore(SQLiteSessionStore):
    """Storage that is slow to save the end of a turn when a test asks for it."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.may_save_done = asyncio.Event()
        self.may_save_done.set()

    async def append_events(self, turn_id: str, events: list[Frame], **kwargs: Any):
        if any(event["type"] == "done" for event in events):
            await self.may_save_done.wait()
        return await super().append_events(turn_id, events, **kwargs)


class Site:
    """The server, with a tutor that speaks when told to, and the pages opened on it."""

    def __init__(self, path) -> None:
        self.path = path
        self.store = new_store(path, _HeldDoneStore)
        self.tutor = HeldTutor()
        self.coordinator = MemoryCoordinator()
        self.runtime = scripted_runtime(
            self.store, self.tutor, coordinator=self.coordinator, owner_id="worker"
        )
        turns = TurnApplicationService(
            SimpleNamespace(get=lambda: self.store),
            SimpleNamespace(get=lambda _store: self.runtime),
            self.coordinator,
        )
        self.app = FastAPI()
        self.app.state.application_container = SimpleNamespace(turns=turns)
        self.app.include_router(unified_ws.router)
        self.pages: list[Page] = []

    def open_page(self) -> Page:
        self.pages.append(Page(self.app))
        return self.pages[-1]

    async def ask(self) -> tuple[Page, str]:
        """A page that asked a question and has read the first line of the answer."""
        page = self.open_page()
        page.send("start_turn", content="Why?", capability="chat", tools=[])
        self.tutor.say("one")
        return page, (await page.until_said("one"))["turn_id"]


@pytest_asyncio.fixture
async def site(tmp_path, monkeypatch):
    async def signed_in(_ws):
        return None

    monkeypatch.setattr(auth, "ws_require_auth", signed_in)
    site = Site(tmp_path / "chat.db")
    yield site
    site.store.may_save_done.set()
    for page in site.pages:
        await page.leave()
    await site.runtime.close()


def _lines(frames: list[Frame]) -> list[str]:
    return [frame["content"] for frame in frames if frame["type"] == "content"]


#: The commands with which a page asks for the events after one it has.
RETURNS = [("resume_from", "seq"), ("subscribe_turn", "after_seq")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("command", "cursor"), RETURNS)
async def test_a_page_that_returns_during_the_answer_gets_what_it_missed_once(
    site: Site, command: str, cursor: str
) -> None:
    page, turn_id = await site.ask()
    last_seen = page.frames[-1]["seq"]
    await page.leave()
    site.tutor.say("two")
    site.tutor.say("three")

    returned = site.open_page()
    returned.send(command, turn_id=turn_id, **{cursor: last_seen})
    await returned.until_said("three")
    site.tutor.say("four")
    await returned.until_said("four")
    site.tutor.finish()
    done = await returned.until_type("done")

    received = returned.frames[: returned.frames.index(done) + 1]
    assert _lines(received) == ["two", "three", "four"]
    assert [frame["seq"] for frame in received] == list(
        range(last_seen + 1, last_seen + 1 + len(received))
    )
    assert done["metadata"]["status"] == "completed"
    assert "synthesized" not in done["metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("command", "cursor"), RETURNS)
async def test_a_page_that_returns_after_the_answer_gets_what_it_missed_once(
    site: Site, command: str, cursor: str
) -> None:
    page, turn_id = await site.ask()
    last_seen = page.frames[-1]["seq"]
    await page.leave()
    watching = site.open_page()
    watching.send("subscribe_turn", turn_id=turn_id)
    site.tutor.say("two")
    site.tutor.say("three")
    site.tutor.finish()
    await watching.until_type("done")
    async with asyncio.timeout(10):
        while await site.runtime.has_live_execution(turn_id):
            await asyncio.sleep(0.01)

    returned = site.open_page()
    returned.send(command, turn_id=turn_id, **{cursor: last_seen})
    done = await returned.until_type("done")

    received = returned.frames[: returned.frames.index(done) + 1]
    assert _lines(received) == ["two", "three"]
    assert [frame["seq"] for frame in received] == list(
        range(last_seen + 1, last_seen + 1 + len(received))
    )
    assert "synthesized" not in done["metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["closes", "unsubscribes"])
async def test_a_page_that_leaves_does_not_end_the_answer_for_the_other(
    site: Site, how: str
) -> None:
    leaving, turn_id = await site.ask()
    staying = site.open_page()
    staying.send("subscribe_turn", turn_id=turn_id)
    await staying.until_said("one")

    if how == "closes":
        await leaving.leave()
    else:
        leaving.send("unsubscribe", turn_id=turn_id)
        leaving.send("ping")
        await leaving.until_type("pong")
    seen_by_leaving = list(leaving.frames)
    # A stop would only be queued here and take effect later.
    assert await site.coordinator.read_commands(turn_id) == []
    site.tutor.say("two")
    await staying.until_said("two")
    site.tutor.finish()
    done = await staying.until_type("done")

    assert _lines(staying.frames) == ["one", "two"]
    assert done["metadata"]["status"] == "completed"
    assert leaving.frames == seen_by_leaving


@pytest.mark.asyncio
async def test_nothing_runs_on_the_server_for_a_page_that_left(site: Site) -> None:
    _, turn_id = await site.ask()
    before = asyncio.all_tasks()
    page = site.open_page()
    page.send("subscribe_turn", turn_id=turn_id)
    await page.until_said("one")
    assert asyncio.all_tasks() - before

    await page.leave()

    assert asyncio.all_tasks() - before == set()


@pytest.mark.asyncio
async def test_stopping_an_answer_that_has_ended_changes_nothing(site: Site) -> None:
    page, turn_id = await site.ask()
    site.tutor.finish()
    await page.until_type("done")

    page.send("cancel_turn", turn_id=turn_id, command_id="stop-1")
    ack = await page.until_type("command_ack")

    assert (ack["accepted"], ack["error_code"]) == (False, "turn_not_active")
    turn = await site.store.get_turn(turn_id)
    assert turn is not None
    assert (turn["status"], turn["error"]) == ("completed", "")
    assert [f["type"] for f in page.frames if f["type"] in {"error", "done"}] == ["done"]


@pytest.mark.asyncio
async def test_the_answer_is_saved_before_a_page_is_told_that_it_ended(site: Site) -> None:
    """A page reloads the conversation on ``done``. Only that event itself may be saved later."""
    site.store.may_save_done.clear()
    page, turn_id = await site.ask()
    site.tutor.say("two")
    site.tutor.finish()
    done = await page.until_type("done")

    reopened = SQLiteSessionStore(site.path)
    turn = await reopened.get_turn(turn_id)
    assert turn is not None
    assert turn["status"] == "completed"
    answer = (await reopened.get_messages(turn["session_id"]))[-1]
    assert (answer["id"], answer["content"]) == (done["metadata"]["assistant_message_id"], "onetwo")
    shown = page.frames[: page.frames.index(done)]
    saved = await reopened.get_turn_events(turn_id)
    assert [event["seq"] for event in saved] == [frame["seq"] for frame in shown]
