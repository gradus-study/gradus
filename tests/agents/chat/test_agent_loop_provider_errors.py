# Modified by the Gradus project, 2026.
"""How the agent loop answers when a model provider fails or refuses part of a request."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.agents.loop import agent_loop as agent_loop_mod
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.llm import LLMProviderTransportError
from deeptutor.services.llm.capabilities import MODEL_OVERRIDES
from tests._support.agent_loop import (  # noqa: F401 - fixtures
    _answer_text,
    _async_llm_stream,
    _collect_bus_events,
    _contents,
    _isolated_runtime,
    _llm_chunk,
    _Registry,
    _result,
    _run,
    _ScriptedChatClient,
    loop_catalog,
    loop_libraries,
    no_sandbox,
    registered_test_tools,
)
from tests._support.timing import HANG_GUARD_S, HeldAsyncioTimers

pytestmark = pytest.mark.real_llm_resolver


@pytest.mark.asyncio
async def test_rejected_forced_choice_keeps_schemas_for_all_later_rounds(monkeypatch):
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[{"id": "a", "name": "web_search", "arguments": '{"query":"test"}'}],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Answer", finish_reason="stop")],
        ]
    )
    accepted_create = client.chat.completions.create
    attempts = []

    async def create(**kwargs):
        attempts.append(dict(kwargs))
        if isinstance(kwargs.get("tool_choice"), dict):
            raise RuntimeError("thinking mode does not support this tool_choice")
        return await accepted_create(**kwargs)

    client.chat.completions.create = create
    pipeline = AgenticChatPipeline(language="en", initial_tool_choice="web_search")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(session_id="s", user_message="Search", enabled_tools=["web_search"])
    events = await _run(pipeline, context)
    assert _answer_text(events) == "Answer"
    assert len(attempts) == 3
    assert all(call["tools"] == attempts[0]["tools"] for call in attempts)
    assert attempts[1]["tool_choice"] == "auto"
    assert context.runtime.model_turn["tools"] == attempts[-1]["tools"]


@pytest.mark.asyncio
async def test_non_streaming_endpoint_is_served_through_one_chunk(
    monkeypatch: pytest.MonkeyPatch, casdoor_models
) -> None:
    """A provider declared non-streaming answers instead of failing the turn.

    ``supports_streaming`` was declared for every binding and read by nobody:
    the loop asked for SSE regardless, so an endpoint without it lost the turn.
    """
    requested: list[Any] = []

    class _NonStreamingClient:
        def __init__(self) -> None:
            parent = self

            class _Completions:
                async def create(self, **kwargs):
                    requested.append(kwargs.get("stream"))
                    if kwargs.get("stream"):
                        raise AssertionError("this endpoint cannot stream")
                    return SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content="one whole answer",
                                    tool_calls=None,
                                ),
                                finish_reason="stop",
                            )
                        ],
                        usage=None,
                    )

            self.chat = SimpleNamespace(completions=_Completions())
            _ = parent

    monkeypatch.setitem(MODEL_OVERRIDES, "one-piece", {"supports_streaming": False})
    casdoor_models(loop_catalog("one-piece-model"))
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", _NonStreamingClient)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Answer"))

    assert requested == [False]
    assert _answer_text(events) == "one whole answer"
    assert _result(events).metadata["response"] == "one whole answer"


class _DsmlPausingRegistry(_Registry):
    async def execute(self, name: str, **kwargs):
        self.executed.append({"name": name, "kwargs": kwargs})
        return ToolResult(
            content="Asked the user.",
            success=True,
            pause_for_user={"questions": kwargs["questions"]},
        )


@pytest.mark.asyncio
async def test_dsml_round_keeps_clean_prose_visible_and_decodes_container_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A DSML call may share a content stream with tutor feedback.

    Only the call markup is hidden; prose on both sides stays in ``content``.
    The completion marker narrowly opts that cleaned prose out of the normal
    narration demotion, and schema-declared arrays reach the tool as arrays.
    """

    registry = _DsmlPausingRegistry()
    dsml = (
        "Feedback before. "
        '<｜｜DSML｜｜tool_calls><｜｜DSML｜｜invoke name="ask_user">'
        '<｜｜DSML｜｜parameter name="questions" string="true">'
        '[{"id":"q1","prompt":"Continue?"}]'
        "</｜｜DSML｜｜parameter></｜｜DSML｜｜invoke>"
        "</｜｜DSML｜｜tool_calls> Feedback after."
    )
    # Split inside special tokens, tag names, and the JSON parameter value.
    dsml_chunks = [dsml[index : index + 5] for index in range(0, len(dsml), 5)]
    client = _ScriptedChatClient([[_llm_chunk(content=piece) for piece in dsml_chunks]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Teach me", enabled_tools=["ask_user"]),
    )

    assert registry.executed[0]["name"] == "ask_user"
    assert registry.executed[0]["kwargs"]["questions"] == [{"id": "q1", "prompt": "Continue?"}]
    round_content = "".join(
        event.content
        for event in events
        if event.type == StreamEventType.CONTENT
        and event.metadata.get("call_kind") == "agent_loop_round"
    )
    assert round_content == "Feedback before.  Feedback after."
    assert "DSML" not in round_content
    thinking = "".join(event.content for event in events if event.type == StreamEventType.THINKING)
    assert "DSML" not in thinking

    markers = [
        event.metadata
        for event in events
        if event.type == StreamEventType.PROGRESS
        and event.metadata.get("call_state") == "complete"
        and "call_role" in event.metadata
    ]
    assert markers[0]["call_role"] == "narration"
    assert markers[0]["answer_visible"] is True
    result = _result(events)
    assert client.call_count == 1
    assert result.metadata["completed"] is False
    assert result.metadata["response"] == ""


class _DsmlFallbackClient:
    def __init__(self, scripted: list[list[SimpleNamespace]]) -> None:
        self.scripted = list(scripted)
        self.calls: list[dict[str, Any]] = []

        class _Completions:
            def __init__(self, parent: _DsmlFallbackClient) -> None:
                self.parent = parent

            async def create(self, **kwargs):
                self.parent.calls.append(kwargs)
                if kwargs.get("tools"):
                    raise RuntimeError("tool_choice is invalid")
                return _async_llm_stream(self.parent.scripted.pop(0))

        self.chat = SimpleNamespace(completions=_Completions(self))


class _DsmlFallbackRegistry(_Registry):
    async def execute(self, name: str, **kwargs):
        self.executed.append({"name": name, "kwargs": kwargs})
        if name == "ask_user":
            return ToolResult(
                content="Asked the user.",
                success=True,
                pause_for_user={"questions": kwargs["questions"]},
            )
        return ToolResult(content="search result", success=True)


@pytest.mark.asyncio
async def test_dsml_container_schema_survives_native_tool_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = (
        '<｜DSML｜invoke name="web_search">'
        '<｜DSML｜parameter name="query" string="true">topic'
        "</｜DSML｜parameter></｜DSML｜invoke>"
    )
    second = (
        '<｜DSML｜invoke name="ask_user">'
        '<｜DSML｜parameter name="questions" string="true">'
        '[{"id":"q1","prompt":"Continue?"}]'
        "</｜DSML｜parameter></｜DSML｜invoke>"
    )
    client = _DsmlFallbackClient([[_llm_chunk(content=first)], [_llm_chunk(content=second)]])
    registry = _DsmlFallbackRegistry()
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Teach me",
            enabled_tools=["web_search", "ask_user"],
        ),
    )

    assert [item["name"] for item in registry.executed] == ["web_search", "ask_user"]
    assert registry.executed[-1]["kwargs"]["questions"] == [{"id": "q1", "prompt": "Continue?"}]
    assert "tools" in client.calls[0]
    assert all("tools" not in call for call in client.calls[1:])


class _FailingThenFinishClient:
    def __init__(self) -> None:
        self.call_count = 0
        self.calls: list[dict[str, Any]] = []
        parent = self

        class _Completions:
            async def create(self, **kwargs):
                parent.call_count += 1
                parent.calls.append({**kwargs, "messages": list(kwargs.get("messages") or [])})
                if parent.call_count == 1:
                    return _async_llm_stream(
                        [
                            _llm_chunk(content="Searching."),
                            _llm_chunk(
                                tool_calls=[
                                    {
                                        "id": "call-1",
                                        "name": "web_search",
                                        "arguments": json.dumps({"query": "q"}),
                                    }
                                ]
                            ),
                        ]
                    )
                if parent.call_count == 2:
                    raise TimeoutError("Request timed out.")
                return _async_llm_stream([_llm_chunk(content="Best-effort answer.")])

        class _Chat:
            def __init__(self) -> None:
                self.completions = _Completions()

        self.chat = _Chat()


@pytest.mark.asyncio
async def test_midloop_transport_failure_retries_current_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transport failure before the next round emits output retries that
    round without discarding the useful tool work already in context."""

    registry = get_tool_registry()
    client = _FailingThenFinishClient()
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Look up", enabled_tools=["web_search"]),
    )

    # 1 tool round + 1 failed attempt + 1 retry = 3 create() calls.
    assert client.call_count == 3
    # The turn produced an answer instead of failing.
    result = _result(events)
    assert result.metadata["response"] == "Best-effort answer."
    # The retry is explicit in the trace, and no forced-finish path was needed.
    progress = [
        e.content
        for e in events
        if e.type == StreamEventType.PROGRESS
        and e.metadata.get("error_code") == "provider_transport"
    ]
    assert progress == ["The model provider connection was interrupted; retrying."]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["connect", "stream", "partial_stream"])
async def test_cold_start_stalled_provider_settles_with_bounded_retries(monkeypatch, phase):
    """A provider that never raises its own timeout cannot hold discovery forever."""
    attempts = []
    stopped = []
    stalled = asyncio.Queue()
    timers = HeldAsyncioTimers(monkeypatch, agent_loop_mod._STREAM_IDLE_TIMEOUT_SECONDS)

    async def stalled_stream():
        try:
            if phase == "partial_stream":
                yield _llm_chunk(content="Partial answer.")
            stalled.put_nowait(True)
            await asyncio.Event().wait()
            yield _llm_chunk(content="unreachable")
        finally:
            stopped.append(True)

    async def create(**_kwargs):
        attempts.append(True)
        if phase == "connect":
            stalled.put_nowait(True)
            await asyncio.Event().wait()
        return stalled_stream()

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(agent_loop_mod, "_PROVIDER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    bus = StreamBus()
    events, consumer = await _collect_bus_events(bus)

    run = asyncio.create_task(
        pipeline.run(UnifiedContext(session_id="cold", user_message="Hello"), bus)
    )
    try:
        for _ in range(1 if phase == "partial_stream" else 3):
            await asyncio.wait_for(stalled.get(), HANG_GUARD_S)
            timers.fire(await asyncio.wait_for(timers.next(), HANG_GUARD_S))
        with pytest.raises(LLMProviderTransportError) as failure:
            await asyncio.wait_for(run, HANG_GUARD_S)
        assert failure.value.retryable
        assert len(attempts) == (1 if phase == "partial_stream" else 3)
        assert failure.value.partial_response is (phase == "partial_stream")
        if phase != "connect":
            assert len(stopped) == len(attempts)
    finally:
        await bus.close()
        await consumer
    assert sum(event.metadata.get("error_code") == "provider_transport" for event in events) >= 1


@pytest.mark.asyncio
async def test_first_round_transport_failure_retries_then_becomes_structured_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable provider gets bounded retries and a safe UI error."""

    class _AlwaysFailClient:
        def __init__(self) -> None:
            self.call_count = 0
            parent = self

            class _Completions:
                async def create(self, **kwargs):
                    parent.call_count += 1
                    raise TimeoutError("Request timed out.")

            class _Chat:
                def __init__(self) -> None:
                    self.completions = _Completions()

            self.chat = _Chat()

    client = _AlwaysFailClient()
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(agent_loop_mod, "_PROVIDER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    bus = StreamBus()
    _events, consumer = await _collect_bus_events(bus)
    with pytest.raises(LLMProviderTransportError) as raised:
        await pipeline.run(
            UnifiedContext(session_id="s1", user_message="x", enabled_tools=["web_search"]),
            bus,
        )
    await bus.close()
    await consumer

    assert client.call_count == 3
    assert raised.value.error_code == "provider_transport"
    assert raised.value.retryable is True
    assert raised.value.partial_response is False
    assert str(raised.value) == "Unable to reach the model provider. Please retry."


@pytest.mark.asyncio
async def test_transport_failure_before_output_recovers_without_duplicate_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _RecoveringClient:
        def __init__(self) -> None:
            self.call_count = 0
            parent = self

            class _Completions:
                async def create(self, **kwargs):
                    parent.call_count += 1
                    if parent.call_count == 1:
                        raise httpx.ConnectTimeout("provider handshake timed out")
                    return _async_llm_stream([_llm_chunk(content="Recovered.")])

            self.chat = SimpleNamespace(completions=_Completions())

    client = _RecoveringClient()
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(agent_loop_mod, "_PROVIDER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Hi"))

    assert client.call_count == 2
    assert _contents(events) == ["Recovered."]
    retry_events = [
        event
        for event in events
        if event.type == StreamEventType.PROGRESS
        and event.metadata.get("error_code") == "provider_transport"
    ]
    assert len(retry_events) == 1
    assert retry_events[0].metadata["retry_attempt"] == 1


@pytest.mark.asyncio
async def test_midstream_transport_failure_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _interrupted_stream():
        yield _llm_chunk(content="Partial answer.")
        raise httpx.ReadError("peer closed the SSE stream")

    class _InterruptedClient:
        def __init__(self) -> None:
            self.call_count = 0
            parent = self

            class _Completions:
                async def create(self, **kwargs):
                    parent.call_count += 1
                    return _interrupted_stream()

            self.chat = SimpleNamespace(completions=_Completions())

    client = _InterruptedClient()
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(agent_loop_mod, "_PROVIDER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    bus = StreamBus()
    events, consumer = await _collect_bus_events(bus)
    context = UnifiedContext(session_id="s1", user_message="Hi")
    with pytest.raises(LLMProviderTransportError) as raised:
        await pipeline.run(context, bus)
    await bus.close()
    await consumer

    assert client.call_count == 1
    assert _contents(events) == ["Partial answer."]
    assert context.runtime.model_turn["messages"][-1] == {
        "role": "assistant",
        "content": "Partial answer.",
    }
    assert raised.value.partial_response is True
    failed_call = next(
        event
        for event in events
        if event.type == StreamEventType.PROGRESS and event.metadata.get("call_state") == "failed"
    )
    assert failed_call.metadata["error_code"] == "provider_transport"
    assert failed_call.metadata["partial_response"] is True


@pytest.mark.asyncio
async def test_later_round_midstream_transport_failure_is_not_forced_finished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Visible output after a tool round must not be mixed with a replay."""

    async def _interrupted_stream():
        yield _llm_chunk(content="Partial final answer.")
        raise httpx.ReadError("peer closed the SSE stream")

    class _ToolThenInterruptedClient:
        def __init__(self) -> None:
            self.call_count = 0
            parent = self

            class _Completions:
                async def create(self, **kwargs):
                    parent.call_count += 1
                    if parent.call_count == 1:
                        return _async_llm_stream(
                            [
                                _llm_chunk(
                                    tool_calls=[
                                        {
                                            "id": "call-1",
                                            "name": "web_search",
                                            "arguments": json.dumps({"query": "q"}),
                                        }
                                    ]
                                )
                            ]
                        )
                    return _interrupted_stream()

            self.chat = SimpleNamespace(completions=_Completions())

    client = _ToolThenInterruptedClient()
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(agent_loop_mod, "_PROVIDER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    bus = StreamBus()
    events, consumer = await _collect_bus_events(bus)
    with pytest.raises(LLMProviderTransportError) as raised:
        await pipeline.run(
            UnifiedContext(session_id="s1", user_message="Look up", enabled_tools=["web_search"]),
            bus,
        )
    await bus.close()
    await consumer

    assert client.call_count == 2
    assert _contents(events).count("Partial final answer.") == 1
    assert raised.value.partial_response is True


@pytest.mark.asyncio
async def test_forced_finish_transport_failure_remains_structured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed salvage request must stay retryable instead of completing."""

    class _ToolThenFailingClient:
        def __init__(self) -> None:
            self.call_count = 0
            parent = self

            class _Completions:
                async def create(self, **kwargs):
                    parent.call_count += 1
                    if parent.call_count == 1:
                        return _async_llm_stream(
                            [
                                _llm_chunk(
                                    tool_calls=[
                                        {
                                            "id": "call-1",
                                            "name": "web_search",
                                            "arguments": json.dumps({"query": "q"}),
                                        }
                                    ]
                                )
                            ]
                        )
                    if parent.call_count == 2:
                        raise RuntimeError("mid-loop application failure")
                    raise TimeoutError("provider unavailable during forced finish")

            self.chat = SimpleNamespace(completions=_Completions())

    client = _ToolThenFailingClient()
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(agent_loop_mod, "_PROVIDER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    bus = StreamBus()
    _events, consumer = await _collect_bus_events(bus)
    with pytest.raises(LLMProviderTransportError) as raised:
        await pipeline.run(
            UnifiedContext(session_id="s1", user_message="Look up", enabled_tools=["web_search"]),
            bus,
        )
    await bus.close()
    await consumer

    # Tool round + failed ordinary round + three bounded finish attempts.
    assert client.call_count == 5
    assert raised.value.error_code == "provider_transport"
    assert raised.value.retryable is True
    assert raised.value.partial_response is False


@pytest.mark.asyncio
async def test_a_failed_later_round_names_the_kind_of_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.services.llm.exceptions import LLMAPIError

    class _Client(_ScriptedChatClient):
        def __init__(self) -> None:
            super().__init__([])
            rounds = [
                _async_llm_stream(
                    [
                        _llm_chunk(
                            tool_calls=[
                                {
                                    "id": "call-1",
                                    "name": "web_search",
                                    "arguments": json.dumps({"query": "q"}),
                                }
                            ]
                        )
                    ]
                ),
                LLMAPIError("rate limit at http://10.0.0.7:8080", status_code=429),
                _async_llm_stream([_llm_chunk(content="Answer from what is known.")]),
            ]

            class _Completions:
                async def create(self, **kwargs):
                    outcome = rounds.pop(0)
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

            self.chat = SimpleNamespace(completions=_Completions())

    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", _Client)

    bus = StreamBus()
    events, consumer = await _collect_bus_events(bus)
    await pipeline.run(
        UnifiedContext(session_id="s1", user_message="查一下", enabled_tools=["web_search"]), bus
    )
    await bus.close()
    await consumer

    notices = [event.content for event in events if "某一步执行失败" in event.content]
    assert len(notices) == 1
    assert "模型服务正在限制请求频率" in notices[0]
    assert not any("10.0.0.7" in f"{event.content} {event.metadata}" for event in events)
    assert "Answer from what is known." in _contents(events)
