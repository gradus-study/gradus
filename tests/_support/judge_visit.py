# MIT-licensed project file (not derived from DeepTutor sources).
"""A browser page's connection to the quiz judge, which can break at a chosen frame."""

from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI

from deeptutor.access.account import get_current_user
from deeptutor.api.routers import quiz_judge


class Visit:
    """One connection to the judge, seen from the network end of the socket.

    ``request`` is what the page sends: a payload, a raw text, or None when it leaves without a
    word. Text frame number ``breaks_at`` fails with ``breaks_with``; ``close_fails`` breaks the
    closing handshake.
    """

    def __init__(
        self,
        request: dict | str | None,
        token: str | None,
        *,
        breaks_at: int | None = None,
        breaks_with: Exception | None = None,
        close_fails: bool = False,
    ) -> None:
        self._headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
        self._inbox: list[dict] = [{"type": "websocket.connect"}]
        if request is not None:
            text = request if isinstance(request, str) else json.dumps(request)
            self._inbox.append({"type": "websocket.receive", "text": text})
        self._breaks_at = breaks_at
        self._breaks_with = breaks_with
        self._close_fails = close_fails
        self.accepted = False
        self.frames: list[dict] = []
        #: The close code, once the server has closed the socket.
        self.closed: int | None = None
        #: The account in effect for the code that ran the connection, after it ended.
        self.account_afterwards = ""

    async def _receive(self) -> dict:
        return self._inbox.pop(0) if self._inbox else {"type": "websocket.disconnect", "code": 1001}

    async def _send(self, message: dict) -> None:
        if message["type"] == "websocket.accept":
            self.accepted = True
        elif message["type"] == "websocket.close":
            if self._close_fails:
                raise RuntimeError("socket already closed")
            self.closed = message["code"]
        elif len(self.frames) + 1 == self._breaks_at:
            raise self._breaks_with
        else:
            self.frames.append(json.loads(message["text"]))

    async def run(self) -> Visit:
        app = FastAPI()
        app.include_router(quiz_judge.router, prefix="/ws")
        path = "/ws/questions/judge"
        scope = {"type": "websocket", "path": path, "headers": self._headers, "query_string": b""}
        async with asyncio.timeout(10):
            await app(scope, self._receive, self._send)
        self.account_afterwards = get_current_user().id
        return self
