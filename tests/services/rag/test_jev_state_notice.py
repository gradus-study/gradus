"""The JEV transport adds the shared state notice to retained callers."""

from __future__ import annotations

import asyncio
import json

import httpx

from deeptutor.services.jev.client import JevClient
from deeptutor.services.rag.pipelines.library_search.prompt_pack import LibrarySearchPrompts


class _Capture:
    def __init__(self) -> None:
        self.content = b""

    async def post(self, url: str, headers: dict, content: bytes) -> httpx.Response:
        self.content = content
        return httpx.Response(200, json={"answers": {}})


def _client(capture: _Capture) -> JevClient:
    client = JevClient("https://example.test/decisions", "synthetic-key", timeout=1.0)
    client._client = capture  # type: ignore[attr-defined]
    return client


def test_post_prepends_the_prompt_pack_notice_once_and_does_not_mutate_the_body() -> None:
    capture = _Capture()
    body = {"state": "题目：x", "questions": {}}
    asyncio.run(_client(capture).post(body))
    notice = LibrarySearchPrompts.state_notice()
    sent = json.loads(capture.content)
    assert sent["state"] == f"{notice}\n题目：x"
    assert body["state"] == "题目：x"


def test_post_leaves_a_body_without_state_alone() -> None:
    capture = _Capture()
    body = {"questions": {}}
    asyncio.run(_client(capture).post(body))
    assert json.loads(capture.content) == body
