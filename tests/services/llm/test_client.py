# Modified by the Gradus project, 2026.
"""Tests for the LLM client wrapper."""

from __future__ import annotations

from _pytest.monkeypatch import MonkeyPatch
import pytest

from deeptutor.services.llm.client import LLMClient
from deeptutor.services.llm.config import LLMConfig


@pytest.mark.asyncio
async def test_client_complete_uses_factory(monkeypatch: MonkeyPatch) -> None:
    config = LLMConfig(model="model", api_key="key", base_url="https://example.com")
    client = LLMClient(config)

    async def _fake_complete(**_kwargs: object) -> str:
        return "ok"

    monkeypatch.setattr("deeptutor.services.llm.factory.complete", _fake_complete)

    assert await client.complete("hello") == "ok"


def test_client_complete_sync(monkeypatch: MonkeyPatch) -> None:
    config = LLMConfig(model="model", api_key="key", base_url="https://example.com")
    client = LLMClient(config)

    async def _fake_complete(
        _prompt: str,
        _system_prompt: str | None = None,
        _history: list[dict[str, str]] | None = None,
        **_kwargs: object,
    ) -> str:
        return "ok"

    monkeypatch.setattr(client, "complete", _fake_complete)

    assert client.complete_sync("hello") == "ok"


@pytest.mark.asyncio
async def test_client_complete_sync_rejects_running_loop() -> None:
    client = LLMClient(
        LLMConfig(model="model", api_key="key", base_url="https://example.com")
    )

    with pytest.raises(RuntimeError, match="running event loop"):
        client.complete_sync("hello")
