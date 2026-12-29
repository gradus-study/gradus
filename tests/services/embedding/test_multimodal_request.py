# Modified by the Gradus project, 2026.
"""Custom OpenAI-compatible embedding multimodal behavior."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from deeptutor.services.embedding.adapters.base import EmbeddingRequest
from deeptutor.services.embedding.adapters.openai_compatible import (
    OpenAICompatibleEmbeddingAdapter,
)


def test_request_dataclass_accepts_contents_field() -> None:
    request = EmbeddingRequest(
        texts=[],
        model="qwen3-vl-embedding",
        contents=[{"text": "hi"}, {"image": "https://example.test/image.png"}],
        enable_fusion=True,
    )
    assert request.contents == [{"text": "hi"}, {"image": "https://example.test/image.png"}]
    assert request.enable_fusion is True


@pytest.mark.asyncio
async def test_custom_embedding_endpoint_sends_multimodal_contents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        captured["json"] = kwargs.get("json")
        request = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json={"data": [{"embedding": [0.1, 0.2]}], "model": "qwen3-vl-embedding"},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    adapter = OpenAICompatibleEmbeddingAdapter(
        {
            "api_key": "test-key",
            "base_url": "https://embedding.example/v1/embeddings",
            "model": "qwen3-vl-embedding",
            "request_timeout": 5,
        }
    )
    contents = [{"text": "caption"}, {"image": "https://example.test/image.png"}]
    await adapter.embed(EmbeddingRequest(texts=[], model="qwen3-vl-embedding", contents=contents))
    assert captured["json"]["input"] == contents


@pytest.mark.asyncio
async def test_custom_embedding_endpoint_rejects_images_for_text_model() -> None:
    adapter = OpenAICompatibleEmbeddingAdapter(
        {
            "api_key": "test-key",
            "base_url": "https://embedding.example/v1/embeddings",
            "model": "text-embedding-3-small",
            "request_timeout": 5,
        }
    )
    with pytest.raises(ValueError, match="does not support multimodal"):
        await adapter.embed(
            EmbeddingRequest(
                texts=[],
                model="text-embedding-3-small",
                contents=[{"image": "data:image/png;base64,XXX"}],
            )
        )


def test_custom_embedding_model_info_is_model_specific() -> None:
    def info(model: str) -> dict:
        return OpenAICompatibleEmbeddingAdapter(
            {
                "api_key": "test-key",
                "base_url": "https://embedding.example/v1/embeddings",
                "model": model,
            }
        ).get_model_info()

    assert info("Qwen/Qwen3-Embedding-8B")["multimodal"] is False
    assert info("Qwen/Qwen3-VL-Embedding-8B")["multimodal"] is True
