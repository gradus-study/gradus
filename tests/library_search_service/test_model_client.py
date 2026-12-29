"""Model transport behavior at its HTTP boundary."""

from __future__ import annotations

import asyncio

import httpx
import numpy as np
import pytest

from library_search_service.model_client import (
    ModelClient,
    ModelSettings,
    ModelUnavailable,
    normalized,
    retry_after,
)


def settings(**values) -> ModelSettings:
    configured = {
        "embed_url": "https://models.invalid/embeddings",
        "rerank_url": "https://models.invalid/rerank",
        "embed_model": "synthetic",
        "rerank_model": "synthetic",
        "key_env": "",
        "attempts": 1,
    }
    configured.update(values)
    return ModelSettings(**configured)


@pytest.mark.asyncio
async def test_embedding_is_normalized_and_rerank_validates_complete_permutation() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("embeddings"):
            vector = [0.0] * 1024
            vector[0:2] = [3.0, 4.0]
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": vector}]})
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.8},
                    {"index": 0, "relevance_score": 0.2},
                ]
            },
        )

    client = ModelClient(settings(), transport=httpx.MockTransport(handle))
    embedding = await client.embed(["question"])
    assert embedding.shape == (1, 1024)
    assert embedding[0, :2] == pytest.approx([0.6, 0.8])
    with pytest.raises(ModelUnavailable, match="embedding_invalid"):
        normalized([[0.0, 0.0]])

    rows = [{"content": "first"}, {"content": "second"}]
    assert [row["score"] for row in await client.rerank("question", rows)] == [0.8, 0.2]


@pytest.mark.asyncio
async def test_retry_admission_and_secret_header_stay_inside_transport() -> None:
    attempts, waits, authorization = 0, [], []

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        authorization.append(request.headers.get("Authorization"))
        if attempts == 1:
            return httpx.Response(503, headers={"Retry-After": "0.25"})
        return httpx.Response(200, json={"ok": True})

    async def no_wait(seconds: float) -> None:
        waits.append(seconds)

    config = settings(attempts=2, key_env="SYNTHETIC_MODEL_KEY")
    client = ModelClient(config, transport=httpx.MockTransport(handle), sleep=no_wait)
    with pytest.raises(ModelUnavailable, match="hybrid_key_absent"):
        await client.post(client.endpoint("rerank"), {})
    import os

    os.environ["SYNTHETIC_MODEL_KEY"] = "synthetic-secret"
    try:
        result = await client.post(client.endpoint("rerank"), {})
    finally:
        os.environ.pop("SYNTHETIC_MODEL_KEY", None)
    assert result == {"ok": True}
    assert attempts == 2
    assert waits and waits[0] >= 0.25
    assert authorization == ["Bearer synthetic-secret", "Bearer synthetic-secret"]
    assert client.admitted == 0


@pytest.mark.asyncio
async def test_queue_full_nonretryable_status_and_empty_rerank() -> None:
    client = ModelClient(
        settings(queue_size=0),
        transport=httpx.MockTransport(lambda _request: httpx.Response(400)),
    )
    client.admitted = client.config.concurrency
    with pytest.raises(ModelUnavailable, match="hybrid_queue_full"):
        await client.post(client.endpoint("rerank"), {})
    client.admitted = 0
    with pytest.raises(ModelUnavailable, match="hybrid_request_failed"):
        await client.post(client.endpoint("rerank"), {})
    assert client.admitted == 0
    assert await client.rerank("question", []) == []


def test_endpoint_and_retry_after_validation() -> None:
    client = ModelClient(settings(embed_url="http://user:pass@models.invalid/path"))
    with pytest.raises(ModelUnavailable, match="embed_url_invalid"):
        client.endpoint("embed")
    with pytest.raises(ModelUnavailable, match="rerank_url_invalid"):
        ModelClient(settings(rerank_url="")).check_available()
    assert retry_after(httpx.Response(200, headers={"Retry-After": "2.5"})) == 2.5
    assert retry_after(httpx.Response(200, headers={"Retry-After": "invalid"})) == 0


def test_availability_checks_only_the_requested_operation() -> None:
    rerank_only = ModelClient(settings(embed_url=""))
    rerank_only.check_available("rerank")
    with pytest.raises(ModelUnavailable, match="embed_url_invalid"):
        rerank_only.check_available("embed")


@pytest.mark.asyncio
async def test_retry_after_wait_is_limited_by_the_total_call_budget() -> None:
    now = 0.0
    waits = []

    def clock() -> float:
        return now

    async def advance(seconds: float) -> None:
        nonlocal now
        waits.append(seconds)
        now += seconds

    client = ModelClient(
        settings(attempts=3, timeout=2.0),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, headers={"Retry-After": "999"})
        ),
        sleep=advance,
        clock=clock,
    )
    with pytest.raises(ModelUnavailable, match="hybrid_request_failed"):
        await client.post(client.endpoint("rerank"), {})
    assert waits == [2.0]
    assert client.admitted == 0


@pytest.mark.asyncio
async def test_waiting_for_a_model_slot_counts_against_the_call_budget() -> None:
    times = iter([0.0, 5.0])
    called = []
    client = ModelClient(
        settings(concurrency=1, queue_size=1, timeout=2.0),
        transport=httpx.MockTransport(
            lambda request: called.append(request) or httpx.Response(200)
        ),
        clock=lambda: next(times),
    )
    await client.semaphore.acquire()  # another call holds the only slot past the deadline
    with pytest.raises(ModelUnavailable, match="hybrid_queue_full"):
        await client.post(client.endpoint("rerank"), {})
    assert called == []
    assert client.admitted == 0
    client.semaphore.release()


@pytest.mark.asyncio
async def test_a_reply_that_never_finishes_is_cut_off_at_the_call_budget() -> None:
    async def handle(_request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()  # the reply never completes
        return httpx.Response(200)

    client = ModelClient(settings(timeout=0.05), transport=httpx.MockTransport(handle))
    with pytest.raises(ModelUnavailable):
        await asyncio.wait_for(client.post(client.endpoint("rerank"), {}), timeout=5)
    assert client.admitted == 0


def test_environment_values_use_documented_names_and_safe_defaults(monkeypatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_API_KEY_ENV", "SYNTHETIC_KEY")
    monkeypatch.setenv("LIBRARY_SEARCH_CONCURRENCY", "not-an-integer")
    monkeypatch.setenv("LIBRARY_SEARCH_QUEUE_SIZE", "99999")
    monkeypatch.setenv("LIBRARY_SEARCH_TIMEOUT", "2.5")
    config = ModelSettings.from_environment()
    assert config.key_env == "SYNTHETIC_KEY"
    assert config.concurrency == 2
    assert config.queue_size == 64
    assert config.timeout == 2.5


@pytest.mark.asyncio
async def test_invalid_embedding_shape_and_missing_or_duplicate_indices() -> None:
    replies = iter(
        [
            {"data": [{"index": 1, "embedding": [1] * 1024}]},
            {"data": [{"index": 0, "embedding": [1] * 1024}]},
        ]
    )

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=next(replies))

    client = ModelClient(settings(), transport=httpx.MockTransport(handle))
    with pytest.raises(ModelUnavailable, match="embedding_invalid"):
        await client.embed(["first", "second"])
    with pytest.raises(ModelUnavailable, match="embedding_invalid"):
        await client.embed(["first", "second"])


@pytest.mark.asyncio
async def test_non_object_transport_reply_and_overflowed_embedding_are_rejected() -> None:
    client = ModelClient(
        settings(),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=[])),
    )
    with pytest.raises(ModelUnavailable, match="hybrid_request_failed"):
        await client.post(client.endpoint("rerank"), {})
    with pytest.raises(ModelUnavailable, match="embedding_invalid"):
        normalized([[3.0e38, 3.0e38]], dimensions=2)


@pytest.mark.asyncio
async def test_rerank_requires_a_complete_index_permutation() -> None:
    client = ModelClient(
        settings(),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"results": [{"index": 0, "relevance_score": 0.5}]},
            )
        ),
    )
    with pytest.raises(ModelUnavailable, match="rerank_invalid"):
        await client.rerank("question", [{"content": "first"}, {"content": "second"}])


@pytest.mark.asyncio
async def test_cancelled_retry_wait_releases_queue_admission() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_sleep(_seconds: float) -> None:
        entered.set()
        await release.wait()

    client = ModelClient(
        settings(attempts=2),
        transport=httpx.MockTransport(lambda _request: httpx.Response(503)),
        sleep=blocked_sleep,
    )
    task = asyncio.create_task(client.post(client.endpoint("rerank"), {}))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.admitted == 0


@pytest.mark.asyncio
async def test_invalid_rerank_scores_and_non_json_replies_are_degraded() -> None:
    replies = iter(
        [
            httpx.Response(200, json={"results": [{"index": 0, "relevance_score": "nan"}]}),
            httpx.Response(200, content=b"not-json"),
        ]
    )
    client = ModelClient(settings(), transport=httpx.MockTransport(lambda _request: next(replies)))
    with pytest.raises(ModelUnavailable, match="rerank_invalid"):
        await client.rerank("question", [{"content": "passage"}])
    with pytest.raises(ModelUnavailable, match="hybrid_request_failed"):
        await client.post(client.endpoint("rerank"), {})


@pytest.mark.asyncio
async def test_multiple_requests_reuse_async_client_and_aclose_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[httpx.AsyncClient] = []
    real_async_client = httpx.AsyncClient

    def tracking_client(*args, **kwargs):
        instance = real_async_client(*args, **kwargs)
        created.append(instance)
        return instance

    monkeypatch.setattr(httpx, "AsyncClient", tracking_client)
    client = ModelClient(
        settings(),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": True})),
    )
    assert await client.post(client.endpoint("rerank"), {}) == {"ok": True}
    assert await client.post(client.endpoint("rerank"), {}) == {"ok": True}
    assert len(created) == 1
    first = created[0]
    assert not first.is_closed

    await client.aclose()
    assert first.is_closed
    await client.aclose()
    assert first.is_closed

    assert await client.post(client.endpoint("rerank"), {}) == {"ok": True}
    assert len(created) == 2
    assert created[1] is not first
    await client.aclose()
    assert created[1].is_closed
