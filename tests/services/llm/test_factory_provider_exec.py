# Modified by the Gradus project, 2026.
"""Provider-backed factory behavior through real config and HTTP boundaries."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio

from deeptutor.services.llm.config import LLMConfig, clear_llm_config_cache
from deeptutor.services.llm.exceptions import LLMAPIError
from deeptutor.services.llm.factory import complete, complete_with_config, stream
from deeptutor.services.llm.provider_core.base import LLMResponse
from deeptutor.services.llm.provider_factory import close_runtime_provider_pool


@pytest.fixture
def publish_llm_profile(casdoor_models):
    def publish(
        *,
        binding: str = "custom",
        model: str = "gpt-4o-mini",
        headers: dict[str, str] | None = None,
        reasoning_effort: str | None = None,
        api_format: str = "auto",
    ) -> None:
        casdoor_models(
            {
                "version": 1,
                "services": {
                    "llm": {
                        "active_profile_id": "profile",
                        "active_model_id": "model",
                        "profiles": [
                            {
                                "id": "profile",
                                "name": "Synthetic profile",
                                "binding": binding,
                                "api_key": "synthetic-key",
                                "base_url": "https://models.example.test/v1",
                                "api_format": api_format,
                                "extra_headers": headers or {},
                                "models": [
                                    {
                                        "id": "model",
                                        "name": model,
                                        "model": model,
                                        "reasoning_effort": reasoning_effort,
                                    }
                                ],
                            }
                        ],
                    }
                },
            }
        )
        clear_llm_config_cache()

    return publish


@pytest.fixture
def http_boundary(monkeypatch):
    requests: list[Any] = []
    clients: list[Any] = []
    queued: list[httpx.Response] = []
    responses: dict[str, Any] = {
        "stream": (
            'data: {"choices":[{"delta":{"reasoning_content":"scratchpad"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        ),
        "json": {
            "choices": [
                {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
            ]
        },
        "anthropic": {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-4-20250514",
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
        "response_type": httpx.Response,
    }

    def respond(request: Any):
        requests.append(request)
        if queued:
            return queued.pop(0)
        response_type = responses["response_type"]
        if json.loads(request.content).get("stream"):
            return response_type(
                200, text=responses["stream"], headers={"content-type": "text/event-stream"}
            )
        if request.url.path.endswith("/messages"):
            body = responses["anthropic"]
        else:
            body = responses["json"]
        return response_type(200, json=body)

    from openai import AsyncOpenAI

    import deeptutor.services.llm.provider_core.openai_compat_provider as openai_provider

    native_openai = AsyncOpenAI
    anthropic_prepared = False

    def openai_client(**kwargs: Any):
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        clients.append(client)
        kwargs["http_client"] = client
        return native_openai(**kwargs)

    def prepare_anthropic() -> None:
        nonlocal anthropic_prepared
        import anthropic
        import httpx2

        responses["response_type"] = httpx2.Response
        if anthropic_prepared:
            return
        native_anthropic = anthropic.AsyncAnthropic

        def make_anthropic(**kwargs: Any):
            client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
            clients.append(client)
            kwargs["http_client"] = client
            return native_anthropic(**kwargs)

        monkeypatch.setattr(anthropic, "AsyncAnthropic", make_anthropic)
        anthropic_prepared = True

    monkeypatch.setattr(openai_provider, "AsyncOpenAI", openai_client)
    return requests, clients, queued, responses, prepare_anthropic


@pytest_asyncio.fixture(autouse=True)
async def close_provider_pool():
    yield
    await close_runtime_provider_pool()


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_sends_profile_and_caller_headers(publish_llm_profile, http_boundary):
    publish_llm_profile(headers={"X-Config": "configured"})
    requests, _, _, _, _ = http_boundary

    assert await complete("hello", extra_headers={"X-Caller": "supplied"}) == "ok"
    request = requests[0]
    assert request.url == "https://models.example.test/v1/chat/completions"
    assert request.headers["x-config"] == "configured"
    assert request.headers["x-caller"] == "supplied"
    assert json.loads(request.content)["model"] == "gpt-4o-mini"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_disables_image_fallback_for_explicit_override(
    publish_llm_profile, http_boundary
):
    publish_llm_profile(binding="custom", model="unknown-model")
    requests, _, queued, _, _ = http_boundary
    queued.append(httpx.Response(400, json={"error": {"message": "image rejected"}}))

    with pytest.raises(LLMAPIError, match="image rejected"):
        await complete(
            "hello",
            image_data="abc123",
            allow_image_fallback=False,
            retry_delay=0,
        )
    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert payload["model"] == "unknown-model"
    assert payload["messages"][1]["content"][1]["type"] == "image_url"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_stream_sends_profile_and_caller_headers(publish_llm_profile, http_boundary):
    publish_llm_profile(headers={"X-Config": "cfg"})
    requests, _, _, _, _ = http_boundary

    chunks = [chunk async for chunk in stream("hello", extra_headers={"X-Caller": "clr"})]

    assert chunks == ["<think>", "scratchpad", "</think>", "Hello"]
    assert requests[0].url == "https://models.example.test/v1/chat/completions"
    assert requests[0].headers["x-config"] == "cfg"
    assert requests[0].headers["x-caller"] == "clr"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_explicit_call_inherits_profile_reasoning_and_headers(
    publish_llm_profile, http_boundary
):
    publish_llm_profile(headers={"User-Agent": "DeepTutor-Test"}, reasoning_effort="minimal")
    requests, _, _, _, _ = http_boundary

    assert (
        await complete(
            "hello",
            model="gpt-4o-mini",
            api_key="synthetic-key",
            base_url="https://models.example.test/v1",
            binding="custom",
        )
        == "ok"
    )
    assert requests[0].headers["user-agent"] == "DeepTutor-Test"
    assert json.loads(requests[0].content)["reasoning_effort"] == "minimal"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_with_config_uses_snapshot_without_global_resolution(
    publish_llm_profile, http_boundary
):
    publish_llm_profile(headers={"X-Global": "must-not-merge"}, reasoning_effort="high")
    requests, clients, _, _, _ = http_boundary
    snapshot = LLMConfig(
        model="snapshot-model",
        api_key="snapshot-key",
        base_url="https://snapshot.example.test/v1",
        binding="custom",
        provider_name="custom",
        extra_headers={},
    )

    first_new_client = len(clients)
    assert await complete_with_config(snapshot, "hello") == "ok"
    assert requests[0].url == "https://snapshot.example.test/v1/chat/completions"
    payload = json.loads(requests[0].content)
    assert payload["model"] == "snapshot-model"
    assert "reasoning_effort" not in payload
    assert "x-global" not in requests[0].headers
    assert clients[first_new_client].is_closed


@pytest.mark.asyncio
async def test_complete_with_config_rejects_identity_overrides(http_boundary):
    snapshot = LLMConfig(model="snapshot-model", api_key="synthetic-key")

    with pytest.raises(TypeError, match="reasoning_effort"):
        await complete_with_config(snapshot, "hello", reasoning_effort="high")
    requests, _, _, _, _ = http_boundary
    assert requests == []


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_stream_keeps_reasoning_inside_think_markers(publish_llm_profile, http_boundary):
    publish_llm_profile()
    requests, _, _, responses, _ = http_boundary
    responses["stream"] = (
        'data: {"choices":[{"delta":{"reasoning_content":"scratchpad"}}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        "data: [DONE]\n\n"
    )
    chunks = [chunk async for chunk in stream("hello", stream_coalesce_seconds=0)]

    assert chunks == ["<think>", "scratchpad", "</think>"]
    assert requests[0].url.path == "/v1/chat/completions"


@pytest.mark.asyncio
async def test_stream_does_not_replay_reasoning_as_final_content(monkeypatch):
    class _ReasoningOnlyProvider:
        async def chat_stream_with_retry(self, **kwargs: Any) -> LLMResponse:
            await kwargs["on_reasoning_delta"]("scratchpad")
            return LLMResponse(content="scratchpad", reasoning_content="scratchpad")

    config = LLMConfig(
        model="synthetic-model",
        api_key="synthetic-key",
        base_url="https://models.example.test/v1",
        binding="custom",
        provider_name="custom",
        extra_headers={},
    )
    provider = _ReasoningOnlyProvider()
    monkeypatch.setattr("deeptutor.services.llm.factory.get_llm_config", lambda: config)
    monkeypatch.setattr(
        "deeptutor.services.llm.factory.get_runtime_provider",
        lambda _config: provider,
    )

    # The HTTP boundary cannot produce a provider's synthesized terminal response.
    chunks = [chunk async for chunk in stream("hello", stream_coalesce_seconds=0)]

    assert chunks == ["<think>", "scratchpad", "</think>"]


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_hides_content_duplicated_from_reasoning(publish_llm_profile, http_boundary):
    publish_llm_profile(binding="custom", model="claude-sonnet-4-20250514", api_format="anthropic")
    requests, clients, _, responses, prepare_anthropic = http_boundary
    prepare_anthropic()
    same_trace = "Let me draft ~320 words."
    responses["anthropic"]["content"] = [
        {"type": "thinking", "thinking": same_trace},
        {"type": "text", "text": same_trace},
    ]

    assert await complete("hello") == ""
    assert requests[0].url.path == "/v1/messages"
    assert clients


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_injects_openai_image_parts(publish_llm_profile, http_boundary):
    publish_llm_profile()
    requests, _, _, _, _ = http_boundary

    assert (
        await complete("ignored", messages=[{"role": "user", "content": "hi"}], image_data="abc123")
        == "ok"
    )
    content = json.loads(requests[0].content)["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "hi"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == "data:image/png;base64,abc123"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_injects_anthropic_image_parts(publish_llm_profile, http_boundary):
    publish_llm_profile(binding="custom", model="claude-sonnet-4-20250514", api_format="anthropic")
    requests, _, _, _, prepare_anthropic = http_boundary
    prepare_anthropic()

    assert (
        await complete("ignored", messages=[{"role": "user", "content": "hi"}], image_data="abc123")
        == "ok"
    )
    content = json.loads(requests[0].content)["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "hi"}
    assert content[1]["type"] == "image"
    assert content[1]["source"] == {"type": "base64", "media_type": "image/png", "data": "abc123"}


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_injects_custom_anthropic_image_parts(publish_llm_profile, http_boundary):
    publish_llm_profile(binding="custom", model="claude-sonnet-4-20250514", api_format="anthropic")
    requests, _, _, _, prepare_anthropic = http_boundary
    prepare_anthropic()

    assert (
        await complete("ignored", messages=[{"role": "user", "content": "hi"}], image_data="abc123")
        == "ok"
    )
    content = json.loads(requests[0].content)["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "hi"}
    assert content[1]["type"] == "image"
    assert content[1]["source"]["data"] == "abc123"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_omits_unsupported_deepseek_response_format(
    publish_llm_profile, http_boundary
):
    publish_llm_profile(binding="custom", model="deepseek-reasoner")
    requests, _, _, _, _ = http_boundary

    assert await complete("hello", response_format={"type": "json_object"}) == "ok"
    payload = json.loads(requests[0].content)
    assert payload["model"] == "deepseek-reasoner"
    assert "response_format" not in payload


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_complete_retries_using_exponential_delays(
    publish_llm_profile, http_boundary, monkeypatch
):
    publish_llm_profile()
    requests, _, queued, _, _ = http_boundary
    queued.extend(
        [
            httpx.Response(500, json={"error": {"message": "server error"}}),
            httpx.Response(502, json={"error": {"message": "server error"}}),
            httpx.Response(503, json={"error": {"message": "server error"}}),
        ]
    )
    delays: list[float] = []

    async def capture_delay(delay: float) -> None:
        delays.append(delay)

    from deeptutor.services.llm.provider_core import base

    monkeypatch.setattr(
        base,
        "asyncio",
        SimpleNamespace(sleep=capture_delay, CancelledError=asyncio.CancelledError),
    )

    assert await complete("hello", max_retries=3, retry_delay=0.5) == "ok"
    assert len(requests) == 4
    assert delays == [0.5, 1.0, 2.0]


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_stream_raises_before_any_output_when_provider_fails(
    publish_llm_profile, http_boundary
):
    publish_llm_profile()
    requests, _, queued, _, _ = http_boundary
    queued.append(httpx.Response(500, json={"error": {"message": "boom"}}))

    chunks: list[str] = []
    with pytest.raises(LLMAPIError, match="boom"):
        async for chunk in stream("hello", max_retries=0, stream_coalesce_seconds=0):
            chunks.append(chunk)

    assert chunks == []
    assert requests[0].url.path == "/v1/chat/completions"


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_stream_keeps_delivered_output_on_late_provider_error(
    publish_llm_profile, http_boundary
):
    publish_llm_profile()
    requests, _, _, responses, _ = http_boundary
    responses["stream"] = (
        'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"error"}]}\n\n'
        "data: [DONE]\n\n"
    )

    chunks = [chunk async for chunk in stream("hello", stream_coalesce_seconds=0)]

    assert chunks == ["Hello"]
    assert requests[0].url.path == "/v1/chat/completions"
