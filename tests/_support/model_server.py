# MIT-licensed project file (not derived from DeepTutor sources).
"""A model provider that answers the product's own HTTP requests from memory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from typing import Any

import httpx
from openai import AsyncOpenAI
import pytest


def _line(delta: dict[str, Any], finish: str | None = None) -> bytes:
    chunk = {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(chunk)}\n\n".encode()


class ModelServer:
    """Streams ``answer`` to every request, and keeps what it was asked.

    While ``may_finish`` is cleared, an answer stops after its text and stays open.
    """

    def __init__(self) -> None:
        self.answer = "ok"
        self.reasoning = ""
        self.may_finish = asyncio.Event()
        self.may_finish.set()
        #: Set by the first request.
        self.asked = asyncio.Event()
        #: Whether the caller hung up before the end of an answer.
        self.hung_up = False
        self.urls: list[str] = []
        self.unserved: list[str] = []
        self.requests: list[dict[str, Any]] = []

    @property
    def prompt(self) -> str:
        """All text of the newest request."""
        return prompt_text(self.requests[-1])

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/chat/completions"):
            # The caller may hide this failure, so ``open_chat`` checks the list as well.
            self.unserved.append(str(request.url))
            raise AssertionError(f"not served here: {request.url}")
        self.urls.append(str(request.url))
        self.requests.append(json.loads(request.content))
        self.asked.set()
        headers = {"content-type": "text/event-stream"}
        return httpx.Response(200, headers=headers, content=self._stream())

    async def _stream(self) -> AsyncIterator[bytes]:
        if self.reasoning:
            yield _line({"reasoning_content": self.reasoning})
        yield _line({"content": self.answer})
        try:
            await self.may_finish.wait()
        except asyncio.CancelledError:
            self.hung_up = True
            raise
        yield _line({}, finish="stop")
        yield b"data: [DONE]\n\n"

    def client(self, **options: Any) -> AsyncOpenAI:
        options["http_client"] = httpx.AsyncClient(transport=httpx.MockTransport(self._respond))
        return AsyncOpenAI(**options)


def prompt_text(request: dict[str, Any]) -> str:
    """The text of a request's messages, without the encoded pictures."""
    texts: list[str] = []
    for message in request["messages"]:
        content = message.get("content") or ""
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
        texts += [part["text"] for part in parts if part["type"] == "text"]
    return "\n\n".join(texts)


def serve_models(monkeypatch: pytest.MonkeyPatch) -> tuple[ModelServer, ModelServer]:
    """The models that answer and that name conversations, in place of the providers' servers."""
    tutor, titles = ModelServer(), ModelServer()
    titles.answer = "A short title"
    monkeypatch.setattr("deeptutor.runtime.agentic.client.AsyncOpenAI", tutor.client)
    monkeypatch.setattr(
        "deeptutor.services.llm.provider_core.openai_compat_provider.AsyncOpenAI", titles.client
    )
    return tutor, titles
