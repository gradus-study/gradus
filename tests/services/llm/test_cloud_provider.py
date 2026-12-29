# Modified by the Gradus project, 2026.
"""Tests for HTTP probe helpers and the deprecated call shims."""

from __future__ import annotations

import importlib

from _pytest.monkeypatch import MonkeyPatch
import pytest

cloud_provider = importlib.import_module("deeptutor.services.llm.cloud_provider")


def test_ssl_connector(monkeypatch: MonkeyPatch) -> None:
    """The aiohttp connector only appears when TLS verification is disabled."""
    monkeypatch.delenv("DISABLE_SSL_VERIFY", raising=False)
    assert cloud_provider._get_aiohttp_connector() is None

    class _FakeConnector:
        pass

    monkeypatch.setenv("DISABLE_SSL_VERIFY", "1")
    monkeypatch.setitem(cloud_provider.__dict__, "_ssl_warning_logged", False)
    monkeypatch.setattr(cloud_provider.aiohttp, "TCPConnector", lambda **_kw: _FakeConnector())
    assert cloud_provider._get_aiohttp_connector() is not None


@pytest.mark.asyncio
async def test_complete_shim_forwards_to_factory(monkeypatch: MonkeyPatch) -> None:
    """The retired aiohttp path now forwards to the one real LLM entry point."""
    from deeptutor.services.llm import factory

    captured: dict[str, object] = {}

    async def fake_complete(prompt: str, **kwargs: object) -> str:
        captured["prompt"] = prompt
        captured.update(kwargs)
        return "ok"

    monkeypatch.setattr(factory, "complete", fake_complete)
    with pytest.warns(DeprecationWarning):
        result = await cloud_provider.complete("hello", model="gpt-test", binding="custom")

    assert result == "ok"
    assert captured == {"prompt": "hello", "model": "gpt-test", "binding": "custom"}
