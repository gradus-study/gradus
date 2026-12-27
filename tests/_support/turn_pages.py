# MIT-licensed project file (not derived from DeepTutor sources).
"""The server's /ws route over a given turn runtime, and the browser pages connected to it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI

from deeptutor.api.contracts.turn_protocol import PROTOCOL_VERSION
from deeptutor.api.routers import unified_ws
from deeptutor.app.service import TurnApplicationService
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager

Frame = dict[str, Any]


class Page:
    """One browser page connected to /ws. Unlike Starlette's client, its waits time out."""

    def __init__(self, app: FastAPI, token: str = "") -> None:
        self.frames: list[Frame] = []
        self._changed = asyncio.Event()
        self._inbox: asyncio.Queue[Frame] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
        scope = {"type": "websocket", "path": "/ws", "headers": headers, "query_string": b""}
        self._connection = asyncio.create_task(app(scope, self._inbox.get, self._receive))

    async def _receive(self, message: Frame) -> None:
        if message["type"] == "websocket.send":
            self.frames.append(json.loads(message["text"]))
            self._changed.set()

    def send(self, command: str, **fields: Any) -> None:
        text = json.dumps({"type": command, "protocol_version": PROTOCOL_VERSION, **fields})
        self._inbox.put_nowait({"type": "websocket.receive", "text": text})

    async def until(self, wanted: Callable[[Frame], bool], start: int = 0) -> Frame:
        async with asyncio.timeout(10):
            while True:
                if found := next(filter(wanted, self.frames[start:]), None):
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


class PageServer:
    """/ws and the application service over a store, a runtime and their coordinator."""

    def __init__(
        self,
        store: SQLiteSessionStore,
        runtime: TurnRuntimeManager,
        coordinator: MemoryCoordinator,
        token: str = "",
    ) -> None:
        self.store = store
        self.runtime = runtime
        self.coordinator = coordinator
        self._token = token
        turns = TurnApplicationService(
            SimpleNamespace(get=lambda: store),
            SimpleNamespace(get=lambda _store: runtime),
            coordinator,
        )
        self.app = FastAPI()
        self.app.state.application_container = SimpleNamespace(turns=turns)
        self.app.include_router(unified_ws.router)
        self.pages: list[Page] = []

    def open_page(self) -> Page:
        self.pages.append(Page(self.app, self._token))
        return self.pages[-1]

    async def close(self) -> None:
        for page in self.pages:
            await page.leave()
        await self.runtime.close()
