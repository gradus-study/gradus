# Modified by the Gradus project, 2026.
"""Tests for the deprecated local-provider call shims."""

from __future__ import annotations

from _pytest.monkeypatch import MonkeyPatch
import pytest

from deeptutor.services.llm import local_provider


@pytest.mark.asyncio
async def test_stream_shim_forwards_to_factory(monkeypatch: MonkeyPatch) -> None:
    from deeptutor.services.llm import factory

    async def fake_stream(prompt: str, **kwargs: object):
        yield f"{prompt}:{kwargs['model']}"

    monkeypatch.setattr(factory, "stream", fake_stream)
    with pytest.warns(DeprecationWarning):
        chunks = [
            chunk
            async for chunk in local_provider.stream(
                "hello", model="local-test", base_url="http://localhost:8000/v1"
            )
        ]

    assert chunks == ["hello:local-test"]
