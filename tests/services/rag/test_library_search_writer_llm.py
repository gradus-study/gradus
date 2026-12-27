# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.llm.exceptions import LLMTimeoutError
from deeptutor.services.rag.pipelines.library_search.writer_llm import (
    DeepSeekResponsesClient,
    WriterLLMError,
)


@contextmanager
def _task_scope(model: str | None):
    yield SimpleNamespace(model=model) if model is not None else None


@contextmanager
def _task_scope_with_key(model: str, api_key: str):
    yield SimpleNamespace(model=model, api_key=api_key)


def _patch_complete(monkeypatch: pytest.MonkeyPatch, reply) -> dict[str, Any]:  # noqa: ANN001
    seen: dict[str, Any] = {}

    async def complete(prompt: str, **kwargs: Any) -> str:
        seen["prompt"] = prompt
        seen.update(kwargs)
        sink = kwargs.get("usage_sink")
        if isinstance(sink, dict):
            sink.update({"prompt_tokens": 7, "completion_tokens": 3})
        return reply(kwargs) if callable(reply) else str(reply)

    monkeypatch.setattr("deeptutor.services.llm.complete", complete)
    return seen


def _patch_scope(monkeypatch: pytest.MonkeyPatch, model: str | None) -> None:
    import deeptutor.services.model_selection.tasks as tasks

    monkeypatch.setattr(tasks, "task_llm_scope", lambda _kind: _task_scope(model))


def test_task_slot_supplies_the_model_and_keeps_writer_parameters(monkeypatch) -> None:
    _patch_scope(monkeypatch, "task-model")
    seen = _patch_complete(monkeypatch, "ok")
    client = DeepSeekResponsesClient(
        "synthetic-key",
        base_url="https://writer.invalid",
        model="deepseek-flash",
        reasoning_effort="none",
        timeout=1.0,
    )

    text, usage = asyncio.run(
        client.complete_with_usage("question", model="ignored", max_output_tokens=300)
    )

    assert text == "ok"
    assert "model" not in seen
    assert seen["messages"] == [{"role": "user", "content": "question"}]
    # A pinned task model keeps its own profile's thinking level.
    assert "reasoning_effort" not in seen
    assert seen["max_tokens"] == 300
    assert seen["temperature"] == 1.0
    assert seen["timeout"] == 1.0
    assert usage == {"input_tokens": 7, "output_tokens": 3, "cost": None}


def test_without_a_task_slot_the_legacy_deepseek_fields_are_used(monkeypatch) -> None:
    _patch_scope(monkeypatch, None)
    seen = _patch_complete(monkeypatch, "ok")
    client = DeepSeekResponsesClient(
        "synthetic-key",
        base_url="https://writer.invalid",
        model="deepseek-flash",
    )

    assert asyncio.run(client.complete("question")) == "ok"
    assert seen["model"] == "deepseek-flash"
    assert seen["api_key"] == "synthetic-key"
    assert seen["base_url"] == "https://writer.invalid"
    assert seen["binding"] == "deepseek"
    assert seen["max_retries"] == 0
    assert seen["reasoning_effort"] == "none"


def test_deeptutor_fallback_keeps_the_main_model_configuration(monkeypatch) -> None:
    """``query_provider=deeptutor`` never named a model or key: it ran on the app's main LLM."""
    _patch_scope(monkeypatch, None)
    seen = _patch_complete(monkeypatch, "ok")
    client = DeepSeekResponsesClient(
        "synthetic-key",
        fallback="deeptutor",
        timeout=4.0,
    )

    assert asyncio.run(client.complete("question")) == "ok"
    for absent in ("model", "api_key", "base_url", "binding", "reasoning_effort"):
        assert absent not in seen
    assert seen["timeout"] == 4.0
    # LLMClient.complete(prompt) sent one prompt and let the factory choose the
    # system prompt and retry policy; neither is overridden here.
    assert seen["prompt"] == "question"
    for factory_default in ("messages", "system_prompt", "max_retries"):
        assert factory_default not in seen


def test_a_deeptutor_writer_still_sends_an_explicitly_asked_model(monkeypatch) -> None:
    _patch_scope(monkeypatch, None)
    seen = _patch_complete(monkeypatch, "ok")
    client = DeepSeekResponsesClient(fallback="deeptutor")

    assert asyncio.run(client.complete("question", model="pinned-model")) == "ok"
    assert seen["model"] == "pinned-model"
    assert "api_key" not in seen


def test_errors_are_redacted_and_empty_replies_fail(monkeypatch) -> None:
    secret = "writer-secret-that-must-not-leak"
    _patch_scope(monkeypatch, "task-model")
    _patch_complete(monkeypatch, lambda _kwargs: (_ for _ in ()).throw(RuntimeError(secret)))
    client = DeepSeekResponsesClient(secret)
    with pytest.raises(WriterLLMError) as error:
        asyncio.run(client.complete("question"))
    assert secret not in str(error.value)

    _patch_complete(monkeypatch, "   ")
    with pytest.raises(WriterLLMError, match="no text"):
        asyncio.run(client.complete("question"))


def test_the_pinned_models_key_is_redacted_too(monkeypatch) -> None:
    """The task slot's key never reaches the error text, even though the writer does not own it."""
    scoped_secret = "task-model-secret-that-must-not-leak"
    monkeypatch.setattr(
        "deeptutor.services.model_selection.tasks.task_llm_scope",
        lambda _kind: _task_scope_with_key("task-model", scoped_secret),
    )
    _patch_complete(monkeypatch, lambda _kwargs: (_ for _ in ()).throw(RuntimeError(scoped_secret)))
    client = DeepSeekResponsesClient()
    with pytest.raises(WriterLLMError) as error:
        asyncio.run(client.complete("question"))
    assert scoped_secret not in str(error.value)


def test_timeout_is_reported_as_a_writer_timeout(monkeypatch) -> None:
    _patch_scope(monkeypatch, "task-model")

    async def timeout(**_kwargs: Any) -> str:
        raise LLMTimeoutError()

    monkeypatch.setattr("deeptutor.services.llm.complete", timeout)
    client = DeepSeekResponsesClient("synthetic-key")
    with pytest.raises(WriterLLMError, match="timed out"):
        asyncio.run(client.complete("timeout"))


def test_writer_passes_system_message_only_when_non_empty(monkeypatch) -> None:
    _patch_scope(monkeypatch, "task-model")
    seen = _patch_complete(monkeypatch, "ok")
    client = DeepSeekResponsesClient("synthetic-key")

    asyncio.run(client.complete("question", system_prompt="You are a search query planner."))
    assert seen["messages"] == [
        {"role": "system", "content": "You are a search query planner."},
        {"role": "user", "content": "question"},
    ]
    assert seen["system_prompt"] == ""

    seen.clear()
    asyncio.run(client.complete("question", system_prompt="   "))
    assert seen["messages"] == [{"role": "user", "content": "question"}]


def test_lane_query_writer_reads_optional_system_prompt_slot(monkeypatch) -> None:
    from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
    from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter
    from deeptutor.services.rag.pipelines.library_search.language import QueryText
    from deeptutor.services.rag.pipelines.library_search.prompt_pack import LibrarySearchPrompts

    captured: list[dict[str, Any]] = []

    class _StubClient:
        async def complete(self, prompt: str, **kwargs: Any) -> str:
            captured.append({"prompt": prompt, "kwargs": kwargs})
            return '{"queries": ["eigenvalue"]}'

    base_pack = LibrarySearchPrompts.pack()
    with_system = {
        **base_pack,
        "lane_query_writer": {**base_pack["lane_query_writer"], "system": "System SP slot"},
    }
    monkeypatch.setattr(LibrarySearchPrompts, "pack", classmethod(lambda cls: with_system))

    writer = LLMLaneQueryWriter("en", LibrarySearchConfig(), _StubClient())
    proposal = asyncio.run(
        writer.propose(QueryText("eigenvalue"), round_no=1, used=(), feedback=None, limit=2)
    )
    assert list(proposal.queries) == ["eigenvalue"]
    assert captured[0]["kwargs"]["system_prompt"] == "System SP slot"
