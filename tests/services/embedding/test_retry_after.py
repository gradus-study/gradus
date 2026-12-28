# Modified by the Gradus project, 2026.
"""Rate-limit retry coverage for OpenAI-compatible embeddings."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest

from deeptutor.services.embedding.adapters import openai_compatible
from deeptutor.services.embedding.adapters.base import EmbeddingProviderError, EmbeddingRequest
from deeptutor.services.embedding.adapters.openai_compatible import (
    OpenAICompatibleEmbeddingAdapter,
)
from deeptutor.services.llm import error_mapping
from tests.services.search.conftest import FakeTimeLoop

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def retry_time(monkeypatch):
    monkeypatch.setattr(error_mapping, "datetime", SimpleNamespace(now=lambda _: NOW))
    with asyncio.Runner(loop_factory=FakeTimeLoop) as runner:
        yield runner


class _RateLimitedTransport(httpx.AsyncBaseTransport):
    """Return rate limits before an optional successful embedding response."""

    def __init__(self, retry_after: str, *, succeed_after: int | None) -> None:
        self.retry_after = retry_after
        self.succeed_after = succeed_after
        self.calls = 0
        self.starts = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.starts.append(asyncio.get_running_loop().time())
        if self.succeed_after is None or self.calls <= self.succeed_after:
            return httpx.Response(
                429,
                headers={"Retry-After": self.retry_after},
                request=request,
            )
        return httpx.Response(
            200,
            json={"data": [{"embedding": [0.1, 0.2]}], "model": "test-model"},
            request=request,
        )


def _install_transport(
    monkeypatch: pytest.MonkeyPatch,
    transport: httpx.AsyncBaseTransport,
) -> None:
    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        return real_client(*args, transport=transport, **kwargs)

    monkeypatch.setattr(
        openai_compatible, "httpx", SimpleNamespace(**{**vars(httpx), "AsyncClient": client})
    )


def _make_adapter() -> OpenAICompatibleEmbeddingAdapter:
    return OpenAICompatibleEmbeddingAdapter(
        {
            "api_key": "sk-test",
            "base_url": "https://api.example.test/v1/embeddings",
            "model": "test-model",
            "request_timeout": 5,
        }
    )


def test_http_date_retry_after_retries_without_value_error(
    monkeypatch: pytest.MonkeyPatch,
    retry_time,
) -> None:
    retry_at = format_datetime(
        NOW + timedelta(minutes=5),
        usegmt=True,
    )
    transport = _RateLimitedTransport(retry_at, succeed_after=1)
    _install_transport(monkeypatch, transport)
    result = retry_time.run(
        _make_adapter().embed(EmbeddingRequest(texts=["hello"], model="test-model"))
    )

    assert result.embeddings == [[0.1, 0.2]]
    assert transport.calls == 2
    assert transport.starts == [0.0, 300.0]


def test_malformed_retry_after_uses_existing_minimum_wait(
    monkeypatch: pytest.MonkeyPatch,
    retry_time,
) -> None:
    transport = _RateLimitedTransport("not-a-delay", succeed_after=1)
    _install_transport(monkeypatch, transport)
    retry_time.run(_make_adapter().embed(EmbeddingRequest(texts=["hello"], model="test-model")))

    assert transport.starts == [0.0, 60.0]


def test_http_date_survives_terminal_rate_limit_error(
    monkeypatch: pytest.MonkeyPatch,
    retry_time,
) -> None:
    retry_at = format_datetime(
        NOW + timedelta(minutes=5),
        usegmt=True,
    )
    transport = _RateLimitedTransport(retry_at, succeed_after=None)
    _install_transport(monkeypatch, transport)

    with pytest.raises(EmbeddingProviderError, match="Retry-After"):
        retry_time.run(_make_adapter().embed(EmbeddingRequest(texts=["hello"], model="test-model")))

    assert transport.calls == 9
    assert transport.starts == [300.0 * index for index in range(9)]
