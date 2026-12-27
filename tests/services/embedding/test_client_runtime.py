# Modified by the Gradus project, 2026.
"""Tests for embedding client provider-backed execution path."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

import httpx
import pytest

from deeptutor.services.embedding.client import (
    EmbeddingClient,
    _resolve_adapter_class,
    get_embedding_client,
    reset_embedding_client,
)
from deeptutor.services.embedding.config import EmbeddingConfig


class _FakeAdapter:
    SUPPORTS_INPUT_TYPE = False

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.calls = []

    async def embed(self, request):
        self.calls.append(request)
        return type(
            "Resp",
            (),
            {
                "embeddings": [
                    [float(i)] * (request.dimensions or 2) for i, _ in enumerate(request.texts)
                ],
            },
        )()


def _build_config(
    binding: str,
    *,
    model: str = "text-embedding-3-small",
    base_url: str = "https://api.openai.com/v1/embeddings",
    send_dimensions: bool | None = None,
) -> EmbeddingConfig:
    return EmbeddingConfig(
        model=model,
        api_key="sk-test",
        base_url=base_url,
        effective_url=base_url,
        binding=binding,
        provider_name=binding,
        provider_mode="standard",
        dim=8,
        send_dimensions=send_dimensions,
        batch_size=2,
        request_timeout=30,
    )


def _vector(item: str | dict[str, str]) -> list[float]:
    """The provider's vector for a one-letter text, so a vector shows whose it is."""
    return [float(ord(item if isinstance(item, str) else item["text"]))] * 8


@pytest.fixture
def embedding_http(monkeypatch):
    requests: list[httpx.Request] = []
    response = None

    async def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if response is None:
            return httpx.Response(200, json={"data": []})
        return response(request)

    real_client = httpx.AsyncClient

    def client(**options):
        return real_client(transport=httpx.MockTransport(respond), **options)

    monkeypatch.setattr(httpx, "AsyncClient", client)

    def set_response(handler) -> None:
        nonlocal response
        response = handler

    def answer(request: httpx.Request) -> httpx.Response:
        items = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            json={
                "model": "jina-embeddings-v3",
                "data": [
                    {"index": index, "embedding": _vector(item)} for index, item in enumerate(items)
                ],
            },
        )

    return requests, set_response, answer


@pytest.mark.asyncio
async def test_embedding_client_batches_requests(embedding_http) -> None:
    requests, set_response, answer = embedding_http
    set_response(answer)
    client = EmbeddingClient(_build_config("openai"))
    vectors = await client.embed(["a", "b", "c"])
    assert vectors == [_vector("a"), _vector("b"), _vector("c")]
    assert [json.loads(request.content)["input"] for request in requests] == [["a", "b"], ["c"]]
    assert [json.loads(request.content)["dimensions"] for request in requests] == [8, 8]


@pytest.mark.asyncio
async def test_embedding_client_overlaps_calls_when_batch_delay_is_zero(
    monkeypatch,
) -> None:
    class _NonBlockingOnlyLock:
        def __init__(self) -> None:
            self._lock = threading.Lock()

        def acquire(self, blocking: bool = True) -> bool:
            if blocking:
                raise AssertionError("embedding spacing lock must not block the event loop")
            return self._lock.acquire(blocking=False)

        def release(self) -> None:
            self._lock.release()

    class _ConcurrentAdapter(_FakeAdapter):
        in_flight = 0
        max_in_flight = 0

        async def embed(self, request):
            type(self).in_flight += 1
            type(self).max_in_flight = max(type(self).max_in_flight, type(self).in_flight)
            try:
                await asyncio.sleep(0.02)
                return await super().embed(request)
            finally:
                type(self).in_flight -= 1

    monkeypatch.setattr(
        "deeptutor.services.embedding.client._resolve_adapter_class",
        lambda _b: _ConcurrentAdapter,
    )
    monkeypatch.setattr(EmbeddingClient, "_spacing_lock", _NonBlockingOnlyLock())
    monkeypatch.setattr(EmbeddingClient, "_last_request_monotonic", 0.0)
    _ConcurrentAdapter.in_flight = 0
    _ConcurrentAdapter.max_in_flight = 0
    client = EmbeddingClient(_build_config("openai"))

    heartbeat = asyncio.Event()

    async def mark_loop_responsive() -> None:
        await asyncio.sleep(0)
        heartbeat.set()

    first, second, _ = await asyncio.wait_for(
        asyncio.gather(
            client.embed(["first"]),
            client.embed(["second"]),
            mark_loop_responsive(),
        ),
        timeout=1.0,
    )

    assert heartbeat.is_set()
    assert len(first) == len(second) == 1
    # batch_delay is 0, so the spacing lock must not serialize the HTTP calls.
    assert _ConcurrentAdapter.max_in_flight == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("multimodal", [False, True])
async def test_embedding_requests_are_spaced_but_http_can_overlap(monkeypatch, multimodal):
    entered = asyncio.Event()
    release = asyncio.Event()
    starts = []

    class Adapter(_FakeAdapter):
        def get_model_info(self):
            return {"multimodal": True}

        async def embed(self, request):
            # The time the client gave this request. The clock here would add the work between that
            # moment and this call, which differs between the two requests.
            starts.append(EmbeddingClient._last_request_monotonic)
            if len(starts) == 2:
                entered.set()
            await release.wait()
            items = request.contents or request.texts
            return type("Resp", (), {"embeddings": [[0.1, 0.2] for _ in items]})()

    monkeypatch.setattr(
        "deeptutor.services.embedding.client._resolve_adapter_class", lambda _: Adapter
    )
    monkeypatch.setattr(EmbeddingClient, "_spacing_lock", None)
    monkeypatch.setattr(EmbeddingClient, "_last_request_monotonic", 0.0)
    config = _build_config("openai")
    config.batch_delay = 0.02
    first_client = EmbeddingClient(config)
    second_client = EmbeddingClient(config)
    first = asyncio.create_task(first_client.embed(["text"]))
    second = asyncio.create_task(
        second_client.embed_contents([{"image": "data:image/png;base64,test"}])
        if multimodal
        else second_client.embed(["other"])
    )
    try:
        # Both requests must start before either HTTP response is released.
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert starts[0] > 0  # a request that did not wait for its turn has no time
        # The event loop may wake a sleeper up to one clock tick early.
        assert starts[1] - starts[0] >= config.batch_delay - 0.0001
    finally:
        release.set()
        await asyncio.gather(first, second)


@pytest.mark.asyncio
async def test_cancelled_spacing_wait_releases_cross_thread_lock(monkeypatch):
    from time import monotonic

    monkeypatch.setattr(EmbeddingClient, "_spacing_lock", threading.Lock())
    monkeypatch.setattr(EmbeddingClient, "_last_request_monotonic", monotonic())
    client = EmbeddingClient(_build_config("openai"))
    client.config.batch_delay = 60
    waiting = asyncio.create_task(client._wait_for_request_slot())
    await asyncio.sleep(0)
    assert EmbeddingClient._spacing_lock.locked()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert not EmbeddingClient._spacing_lock.locked()


@pytest.mark.asyncio
async def test_embedding_client_sends_jina_task_for_every_batch(embedding_http) -> None:
    requests, set_response, answer = embedding_http
    set_response(answer)
    config = _build_config("jina", model="jina-embeddings-v3")
    config.batch_size = 2
    config.dim = 0
    client = EmbeddingClient(config)

    vectors = await client.embed(["a", "b", "c"], input_type="search_query")

    assert len(vectors) == 3
    assert [json.loads(request.content) for request in requests] == [
        {
            "input": ["a", "b"],
            "model": "jina-embeddings-v3",
            "task": "retrieval.query",
            "normalized": True,
        },
        {
            "input": ["c"],
            "model": "jina-embeddings-v3",
            "task": "retrieval.query",
            "normalized": True,
        },
    ]


@pytest.mark.asyncio
async def test_embedding_client_withholds_input_type_from_opted_out_adapters(
    embedding_http,
) -> None:
    """Sending a role to a backend that never received one changes the vectors
    it returns, which would invalidate every index already built with it."""
    requests, set_response, answer = embedding_http
    set_response(answer)
    client = EmbeddingClient(_build_config("openai"))

    await client.embed(["a"], input_type="search_document")

    assert json.loads(requests[0].content) == {
        "input": ["a"],
        "model": "text-embedding-3-small",
        "dimensions": 8,
    }


@pytest.mark.asyncio
async def test_embedding_client_rejects_null_vector_values(embedding_http) -> None:
    _, set_response, _ = embedding_http
    set_response(
        lambda _request: httpx.Response(200, json={"data": [{"embedding": [0.1, None, 0.3]}]})
    )
    client = EmbeddingClient(_build_config("openai"))

    with pytest.raises(ValueError, match="dimension 1 is null"):
        await client.embed(["bad"])


@pytest.mark.asyncio
async def test_embedding_client_rejects_dropped_vectors(embedding_http) -> None:
    _, set_response, _ = embedding_http
    set_response(lambda _request: httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]}))
    client = EmbeddingClient(_build_config("openai"))

    with pytest.raises(ValueError, match="expected 2, got 1"):
        await client.embed(["a", "b"])


@pytest.mark.asyncio
async def test_embedding_client_rejects_inconsistent_batch_dimensions(embedding_http) -> None:
    _, set_response, _ = embedding_http
    set_response(
        lambda _request: httpx.Response(
            200,
            json={"data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3]}]},
        )
    )
    client = EmbeddingClient(_build_config("openai"))

    with pytest.raises(ValueError, match="inconsistent vector dimensions"):
        await client.embed(["a", "b"])


def test_resolve_adapter_class_supports_canonical_providers() -> None:
    assert _resolve_adapter_class("openai").__name__ == "OpenAICompatibleEmbeddingAdapter"
    assert _resolve_adapter_class("custom").__name__ == "OpenAICompatibleEmbeddingAdapter"
    assert _resolve_adapter_class("azure_openai").__name__ == "OpenAICompatibleEmbeddingAdapter"
    assert _resolve_adapter_class("cohere").__name__ == "CohereEmbeddingAdapter"
    assert _resolve_adapter_class("jina").__name__ == "JinaEmbeddingAdapter"
    assert _resolve_adapter_class("ollama").__name__ == "OllamaEmbeddingAdapter"
    assert _resolve_adapter_class("vllm").__name__ == "OpenAICompatibleEmbeddingAdapter"
    assert _resolve_adapter_class("openrouter").__name__ == "OpenAICompatibleEmbeddingAdapter"
    assert _resolve_adapter_class("gemini").__name__ == "GeminiEmbeddingAdapter"


def test_resolve_adapter_class_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="Unknown embedding binding"):
        _resolve_adapter_class("huggingface")


def test_embedding_client_rejects_ollama_root_endpoint() -> None:
    cfg = EmbeddingConfig(
        model="nomic-embed-text",
        api_key="sk-no-key-required",
        base_url="http://localhost:11434",
        effective_url="http://localhost:11434",
        binding="ollama",
        provider_name="ollama",
        provider_mode="local",
    )

    with pytest.raises(ValueError, match="/api/embed"):
        EmbeddingClient(cfg)


def test_embedding_client_rejects_openrouter_base_endpoint() -> None:
    cfg = EmbeddingConfig(
        model="qwen/qwen3-embedding-8b",
        api_key="sk-or-test",
        base_url="https://openrouter.ai/api/v1",
        effective_url="https://openrouter.ai/api/v1",
        binding="openrouter",
        provider_name="openrouter",
        provider_mode="standard",
    )

    with pytest.raises(ValueError, match="/embeddings"):
        EmbeddingClient(cfg)


def test_embedding_client_redacts_endpoint_query_credentials_in_validation_error() -> None:
    cfg = _build_config(
        "gemini",
        model="gemini-embedding-2",
        base_url="https://proxy.example.com/not-embedding?key=secret",
    )

    with pytest.raises(ValueError) as caught:
        EmbeddingClient(cfg)

    rendered = str(caught.value)
    assert "secret" not in rendered
    assert "%5BREDACTED%5D" in rendered


@pytest.mark.asyncio
async def test_embedding_client_rejects_a_batch_of_another_dimension(embedding_http) -> None:
    requests, set_response, _ = embedding_http

    def respond(request: httpx.Request) -> httpx.Response:
        items = json.loads(request.content)["input"]
        size = 2 if len(requests) == 1 else 3
        return httpx.Response(200, json={"data": [{"embedding": [0.1] * size} for _ in items]})

    set_response(respond)
    client = EmbeddingClient(_build_config("openai"))

    with pytest.raises(ValueError, match="across batches"):
        await client.embed(["a", "b", "c"])


def test_get_embedding_client_refreshes_when_the_saved_model_changes() -> None:
    from deeptutor.services.config import get_model_catalog_service

    def choose(model: str) -> None:
        service = get_model_catalog_service()
        catalog = service.load()
        catalog["services"]["embedding"] = {
            "active_profile_id": "embedding",
            "active_model_id": "model",
            "profiles": [
                {
                    "id": "embedding",
                    "binding": "openai",
                    "base_url": "https://embedding.example/v1/embeddings",
                    "api_key": "synthetic-embedding-key",
                    "models": [{"id": "model", "model": model, "dimension": 8}],
                }
            ],
        }
        service.save(catalog)

    reset_embedding_client()
    try:
        choose("text-embedding-3-small")
        first_client = get_embedding_client()
        assert get_embedding_client() is first_client
        choose("text-embedding-new")
        second_client = get_embedding_client()

        assert second_client is not first_client
        assert second_client is get_embedding_client()
        assert first_client.config.model == "text-embedding-3-small"
        assert second_client.config.model == "text-embedding-new"
    finally:
        reset_embedding_client()


@pytest.mark.parametrize("flag", [True, False, None])
def test_embedding_client_propagates_send_dimensions_to_adapter(
    embedding_http, flag: bool | None
) -> None:
    requests, set_response, answer = embedding_http
    set_response(answer)
    # Left to itself, the adapter sends no dimension for a model it does not know.
    unknown = _build_config("openai", model="custom-embedding", send_dimensions=flag)
    asyncio.run(EmbeddingClient(unknown).embed(["a"]))
    assert json.loads(requests[0].content).get("dimensions") == (8 if flag else None)

    known = _build_config("openai", send_dimensions=flag)
    asyncio.run(EmbeddingClient(known).embed(["a"]))
    assert json.loads(requests[1].content).get("dimensions") == (None if flag is False else 8)


def test_every_registered_provider_has_adapter() -> None:
    """All EMBEDDING_PROVIDERS entries must resolve to a valid adapter class."""
    from deeptutor.services.config.provider_runtime import EMBEDDING_PROVIDERS

    for name in EMBEDDING_PROVIDERS:
        cls = _resolve_adapter_class(name)
        assert cls is not None, f"Provider '{name}' has no adapter"


def test_embedding_client_multimodal_detection_uses_model_level_metadata() -> None:
    text_model = EmbeddingClient(
        _build_config(
            "siliconflow",
            model="Qwen/Qwen3-Embedding-8B",
            base_url="https://api.siliconflow.cn/v1/embeddings",
        )
    )
    vision_model = EmbeddingClient(
        _build_config(
            "siliconflow",
            model="Qwen/Qwen3-VL-Embedding-8B",
            base_url="https://api.siliconflow.cn/v1/embeddings",
        )
    )
    cohere_v3 = EmbeddingClient(
        _build_config(
            "cohere",
            model="embed-multilingual-v3.0",
            base_url="https://api.cohere.com/v2/embed",
        )
    )

    assert text_model.supports_multimodal_contents() is False
    assert vision_model.supports_multimodal_contents() is True
    assert cohere_v3.supports_multimodal_contents() is False


@pytest.mark.asyncio
async def test_embed_progress_callback_failure_logged_and_not_fatal(caplog, embedding_http) -> None:
    """A failing progress callback must not break embedding, but the failure
    cannot stay silent — swallowed errors make KB index progress untrustworthy."""

    def _broken_callback(completed: int, total: int) -> None:
        raise RuntimeError("progress sink offline")

    requests, set_response, answer = embedding_http
    set_response(answer)
    client = EmbeddingClient(_build_config("openai"))

    with caplog.at_level(logging.WARNING, logger="deeptutor.services.embedding.client"):
        vectors = await client.embed(["a", "b", "c"], progress_callback=_broken_callback)

    assert len(vectors) == 3
    assert [json.loads(request.content)["input"] for request in requests] == [
        ["a", "b"],
        ["c"],
    ]
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("progress callback" in r.getMessage() for r in warnings)
    assert any("progress sink offline" in r.getMessage() for r in warnings)


@pytest.mark.asyncio
async def test_embed_contents_progress_callback_failure_logged_and_not_fatal(
    caplog, embedding_http
) -> None:
    def _broken_callback(completed: int, total: int) -> None:
        raise RuntimeError("progress sink offline")

    requests, set_response, answer = embedding_http
    set_response(answer)
    config = _build_config(
        "openai",
        model="Qwen/Qwen3-VL-Embedding-8B",
        base_url="https://api.openai.com/v1/embeddings",
    )
    client = EmbeddingClient(config)

    with caplog.at_level(logging.WARNING, logger="deeptutor.services.embedding.client"):
        vectors = await client.embed_contents(
            [{"text": "a"}, {"text": "b"}, {"text": "c"}],
            progress_callback=_broken_callback,
        )

    assert vectors == [_vector("a"), _vector("b"), _vector("c")]
    assert [json.loads(request.content)["input"] for request in requests] == [
        [{"text": "a"}, {"text": "b"}],
        [{"text": "c"}],
    ]
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("progress callback" in r.getMessage() for r in warnings)
    assert any("progress sink offline" in r.getMessage() for r in warnings)


def test_embedding_spacing_shared_across_thread_event_loops(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic

    starts = []
    requests_started = threading.Event()
    starts_guard = threading.Lock()

    class Adapter(_FakeAdapter):
        async def embed(self, request):
            with starts_guard:
                starts.append(monotonic())
                if len(starts) == 2:
                    requests_started.set()
            deadline = monotonic() + 2
            while not requests_started.is_set():
                assert monotonic() < deadline, "HTTP calls serialized across thread loops"
                await asyncio.sleep(0.005)
            return await super().embed(request)

    monkeypatch.setattr(
        "deeptutor.services.embedding.client._resolve_adapter_class", lambda _: Adapter
    )
    monkeypatch.setattr(EmbeddingClient, "_spacing_lock", None)
    monkeypatch.setattr(EmbeddingClient, "_last_request_monotonic", 0.0)
    config = _build_config("openai")
    config.batch_delay = 0.02
    clients = [EmbeddingClient(config), EmbeddingClient(config)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(asyncio.run, client.embed(["text"])) for client in clients]
        assert all(len(future.result(timeout=3)) == 1 for future in futures)
    assert starts[1] - starts[0] >= config.batch_delay
