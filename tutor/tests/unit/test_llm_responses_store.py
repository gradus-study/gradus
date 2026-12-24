"""Responses API requests must opt out of server-side response storage."""

from __future__ import annotations

import asyncio
import json

import httpx2

from tm.infra.model_gateway import ModelGateway

MESSAGES = [{"role": "user", "content": "hello"}]


def _capture(stream: bool) -> dict:
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content.decode("utf-8"))
        if stream:
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b'data: {"type":"response.completed","response":{"usage":{}}}\n\n',
            )
        return httpx2.Response(200, json={"status": "completed", "output": []})

    gateway = ModelGateway(transport=httpx2.MockTransport(handler))
    asyncio.run(gateway.responses("http://x/v1", "k", "m", MESSAGES, 16, 0.0, 5, stream=stream))
    return seen


def test_sync_sends_store_false() -> None:
    seen = _capture(stream=False)
    assert seen["url"].endswith("/responses")
    assert seen["body"]["store"] is False


def test_stream_sends_store_false() -> None:
    seen = _capture(stream=True)
    assert seen["url"].endswith("/responses")
    assert seen["body"]["store"] is False
