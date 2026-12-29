# Modified by the Gradus project, 2026.
"""Verify every embedding adapter posts to ``base_url`` VERBATIM.

This guards the v1.3.0 contract: what the user types in the Settings UI is
what hits the wire. No automatic ``/embeddings`` / ``/api/embed`` /
``/{api_version}/embed`` appending. Adapters get the URL once and use it.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from deeptutor.services.embedding.adapters.base import EmbeddingRequest
from deeptutor.services.embedding.adapters.openai_compatible import (
    OpenAICompatibleEmbeddingAdapter,
)

CUSTOM_URL = "https://internal-gateway.test/v999/foo/embeddings-bar"


def _capture_url(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Patch ``httpx.AsyncClient.post`` to record the URL it was called with."""
    captured: dict[str, Any] = {}

    real_init = httpx.AsyncClient.__init__

    def fake_init(self: httpx.AsyncClient, **kwargs: Any) -> None:  # noqa: ANN001
        real_init(self, **kwargs)

    async def fake_post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["headers"] = kwargs.get("headers")
        request = httpx.Request("POST", url)
        # Different adapters expect different response shapes.
        return httpx.Response(
            status_code=200,
            json={
                "data": [{"embedding": [0.1, 0.2, 0.3]}],
                "embeddings": [[0.1, 0.2, 0.3]],
                "model": "test-model",
            },
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "__init__", fake_init)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return captured


@pytest.mark.asyncio
async def test_openai_compat_url_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _capture_url(monkeypatch)
    adapter = OpenAICompatibleEmbeddingAdapter(
        {
            "api_key": "sk-test",
            "base_url": CUSTOM_URL,
            "model": "test-model",
            "dimensions": 0,
            "send_dimensions": False,
            "request_timeout": 5,
        }
    )
    await adapter.embed(EmbeddingRequest(texts=["hello"], model="test-model"))
    assert captured["url"] == CUSTOM_URL


@pytest.mark.asyncio
async def test_openai_compat_forwards_real_authorization_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_url(monkeypatch)
    adapter = OpenAICompatibleEmbeddingAdapter(
        {
            "api_key": "sk-real",
            "base_url": CUSTOM_URL,
            "model": "test-model",
            "dimensions": 0,
            "send_dimensions": False,
            "request_timeout": 5,
        }
    )
    await adapter.embed(EmbeddingRequest(texts=["hello"], model="test-model"))
    assert captured["headers"]["Authorization"] == "Bearer sk-real"


@pytest.mark.asyncio
async def test_openai_compat_suppresses_no_key_placeholder_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_url(monkeypatch)
    adapter = OpenAICompatibleEmbeddingAdapter(
        {
            "api_key": "sk-no-key-required",
            "base_url": CUSTOM_URL,
            "model": "test-model",
            "dimensions": 0,
            "send_dimensions": False,
            "request_timeout": 5,
        }
    )
    await adapter.embed(EmbeddingRequest(texts=["hello"], model="test-model"))
    assert "Authorization" not in captured["headers"]
    assert "api-key" not in captured["headers"]

