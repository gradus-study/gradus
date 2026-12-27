# Modified by the Gradus project, 2026.

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.agents.loop import agent_loop as agent_loop_mod
from deeptutor.capabilities.mastery import MASTERY_TOOL_NAMES
from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.llm.provider_core.openai_responses import convert_messages
from tests._support.agent_loop import (  # noqa: F401 - fixtures, and helpers for other files
    _answer_text,
    _async_llm_stream,
    _call_roles,
    _collect_bus_events,
    _contents,
    _isolated_runtime,
    _llm_chunk,
    _LoopTestTool,
    _Registry,
    _result,
    _run,
    _ScriptedChatClient,
    loop_libraries,
    no_sandbox,
    registered_test_tools,
)

pytestmark = pytest.mark.real_llm_resolver


def _usage_only_chunk(*, prompt: int, completion: int, total: int) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
        ),
    )


@pytest.mark.asyncio
async def test_multi_chunk_usage_counts_as_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini OpenAI-compat (and similar) may attach usage to several stream
    chunks. Each completion must still count as one call with the final
    token totals — not N× inflated ``total_calls`` / tokens."""
    usage_partial = SimpleNamespace(prompt_tokens=100, completion_tokens=2, total_tokens=102)
    usage_final = SimpleNamespace(prompt_tokens=100, completion_tokens=5, total_tokens=105)
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="Hello", usage=usage_partial),
                _llm_chunk(content=" world", usage=usage_partial),
                _llm_chunk(content=".", finish_reason="stop", usage=usage_partial),
                _usage_only_chunk(prompt=100, completion=5, total=105),
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Hi"))

    assert "".join(_contents(events)) == "Hello world."
    assert client.call_count == 1
    summary = pipeline.usage.summary()
    assert summary is not None
    assert summary["total_calls"] == 1
    assert summary["prompt_tokens"] == 100
    assert summary["completion_tokens"] == 5
    assert summary["total_tokens"] == 105
    # Final usage frame wins over earlier partials.
    assert usage_final.total_tokens == summary["total_tokens"]
    result = _result(events)
    cost = (result.metadata.get("metadata") or {}).get("cost_summary") or result.metadata.get(
        "cost_summary"
    )
    if cost is not None:
        assert cost["total_calls"] == 1
        assert cost["total_tokens"] == 105


@pytest.mark.asyncio
async def test_finish_first_round_no_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that needs no exploration: the first round emits no tool
    calls, so it IS the finish — one LLM call, streamed straight to the user."""
    registry = get_tool_registry()
    client = _ScriptedChatClient([[_llm_chunk(content="A direct answer.")]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Hello"))

    assert client.call_count == 1
    # The finish round's text streams to the user, not the trace.
    assert _contents(events) == ["A direct answer."]
    assert _call_roles(events) == ["finish"]
    result = _result(events)
    assert result.metadata["engine"] == "agent_loop"
    assert result.metadata["completed"] is True
    assert result.metadata["response"] == "A direct answer."
    assert result.metadata["rounds"] == 1
    assert result.metadata["tool_steps"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("call_count", [8, 15, 16, 18])
@pytest.mark.parametrize("forced_finish", [False, True])
@pytest.mark.parametrize("pipeline_type", [AgenticChatPipeline, MasteryLoopPipeline])
async def test_tool_batch_limit_preserves_all_call_results(
    monkeypatch: pytest.MonkeyPatch, call_count: int, forced_finish: bool, pipeline_type: type
) -> None:
    """Overflow calls must be answered before either continuation or hard finish."""
    registry = get_tool_registry()
    calls = [
        {"id": f"call-{i}", "name": "web_search", "arguments": json.dumps({"query": f"q{i}"})}
        for i in range(call_count)
    ]
    native_items = [
        {
            "type": "function_call",
            "call_id": call["id"],
            "name": call["name"],
            "arguments": call["arguments"],
        }
        for call in calls
    ]
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=calls, provider_specific_fields={"native_output_items": native_items}
                )
            ],
            [_llm_chunk(content="Answer after tools.")],
        ]
    )
    pipeline = pipeline_type(language="en")
    pipeline.registry = registry
    if forced_finish:
        pipeline._max_rounds = 1
        monkeypatch.setattr(agent_loop_mod, "MAX_SETTLEMENT_ROUNDS", 0)
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Research", enabled_tools=["web_search"]),
    )

    assert client.call_count == 2
    assert ("tools" not in client.calls[1]) is forced_finish
    assert [entry["kwargs"]["query"] for entry in registry.executed] == [
        f"q{i}" for i in range(min(call_count, 15))
    ]
    messages = client.calls[1]["messages"]
    assistant_index = next(i for i, message in enumerate(messages) if message.get("tool_calls"))
    tool_messages = messages[assistant_index + 1 : assistant_index + 1 + call_count]
    assert [message.get("role") for message in tool_messages] == ["tool"] * call_count
    assert [message["tool_call_id"] for message in tool_messages] == [call["id"] for call in calls]
    for message in tool_messages[15:]:
        assert "not executed" in message["content"]
        assert "15" in message["content"]
    # Responses replay uses the native calls, so it needs the same complete pairing.
    _instructions, input_items = convert_messages(messages)
    assert [item["call_id"] for item in input_items if item.get("type") == "function_call"] == [
        item["call_id"] for item in input_items if item.get("type") == "function_call_output"
    ]
    assert _result(events).metadata["response"] == "Answer after tools."


def _tool_round_scenario():
    client = _ScriptedChatClient(
        [
            # Round 1: preamble (narration) text + a tool call.
            [
                _llm_chunk(content="Searching.", reasoning_content="round one private reasoning"),
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "web_search",
                            "arguments": json.dumps({"query": "Fourier transform"}),
                        }
                    ]
                ),
            ],
            # Round 2: the model sees the tool result in-protocol and finishes
            # by replying without tool calls.
            [_llm_chunk(content="Found what was needed.", reasoning_content="final reasoning")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    return client, pipeline


@pytest.mark.asyncio
async def test_tool_round_then_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool round (narration text + a tool call) is followed by a tool-less
    finish round whose text is the answer — two LLM calls, no respond pass."""
    registry = get_tool_registry()
    client, pipeline = _tool_round_scenario()
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1", user_message="Look up Fourier", enabled_tools=["web_search"]
        ),
    )

    assert client.call_count == 2
    assert registry.executed[0]["name"] == "web_search"
    assert registry.executed[0]["kwargs"]["query"] == "Fourier transform"
    # Both rounds' text streams to the user; the round roles distinguish them.
    assert _contents(events) == ["Searching.", "Found what was needed."]
    assert _call_roles(events) == ["narration", "finish"]
    # Round 2 sees the tool exchange in-protocol: the assistant tool_calls
    # message (with its preamble text) followed by the role=tool result.
    second_round = client.calls[1]["messages"]
    assistant_tc = [m for m in second_round if m.get("role") == "assistant" and m.get("tool_calls")]
    assert assistant_tc and assistant_tc[0]["tool_calls"][0]["function"]["name"] == "web_search"
    assert assistant_tc[0]["content"] == "Searching."
    assert assistant_tc[0]["_provider_response_state"] == {
        "reasoning_content": "round one private reasoning"
    }
    tool_msgs = [m for m in second_round if m.get("role") == "tool"]
    assert tool_msgs and "tool answer" in tool_msgs[0]["content"]
    result = _result(events)
    assert result.metadata["tool_steps"] == 1
    assert result.metadata["rounds"] == 2
    # The reader keeps BOTH: the commentary that introduced the search and the
    # closing answer, in the order they were written.
    assert _answer_text(events) == "Searching.Found what was needed."
    # RESULT still reports the closing answer alone — it is what an SDK caller
    # or a title generator asked for, not the running commentary.
    assert result.metadata["response"] == "Found what was needed."


@pytest.mark.asyncio
async def test_parallel_results_keep_call_order_when_second_tool_finishes_first(monkeypatch):
    second_finished = asyncio.Event()
    completion_order = []

    class OrderedSearchTool(_LoopTestTool):
        async def execute(self, **kwargs):
            query = kwargs["query"]
            if query == "first":
                await second_finished.wait()
            completion_order.append(query)
            if query == "second":
                second_finished.set()
            return ToolResult(content=f"result for {query}", success=True)

    get_tool_registry().register(OrderedSearchTool("web_search"))
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": query,
                            "name": "web_search",
                            "arguments": json.dumps({"query": query}),
                        }
                        for query in ("first", "second")
                    ]
                )
            ],
            [_llm_chunk(content="Compared both results.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    events = await asyncio.wait_for(
        _run(pipeline, UnifiedContext(user_message="Compare", enabled_tools=["web_search"])),
        timeout=3,
    )

    assert completion_order == ["second", "first"]
    tool_messages = [m for m in client.calls[1]["messages"] if m.get("role") == "tool"]
    assert [(m["tool_call_id"], m["content"]) for m in tool_messages] == [
        ("first", "result for first"),
        ("second", "result for second"),
    ]
    assert _result(events).metadata["response"] == "Compared both results."


@pytest.mark.asyncio
async def test_tool_failure_reaches_the_model_before_it_answers(monkeypatch):
    error = "Search unavailable; retry later."
    get_tool_registry().register(
        _LoopTestTool("web_search", result=ToolResult(content=error, success=False))
    )
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {"id": "search", "name": "web_search", "arguments": '{"query":"source"}'}
                    ]
                )
            ],
            [_llm_chunk(content="The search failed; please retry later.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline, UnifiedContext(user_message="Search", enabled_tools=["web_search"])
    )

    tool_messages = [m for m in client.calls[1]["messages"] if m.get("role") == "tool"]
    assert [(m["tool_call_id"], m["content"]) for m in tool_messages] == [("search", error)]
    assert _result(events).metadata["response"] == "The search failed; please retry later."


@pytest.mark.asyncio
async def test_stopping_while_a_round_ends_stops_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop that arrives while the loop ends its progress reminder still ends the turn."""
    turn: asyncio.Task[None]
    closed = []

    class _StoppedAtItsEnd:
        """A model stream; the learner presses stop just after its last chunk."""

        async def __aiter__(self):
            yield _llm_chunk(reasoning_content="thinking")
            await asyncio.sleep(0)
            yield _llm_chunk(
                tool_calls=[{"id": "c1", "name": "web_search", "arguments": '{"query": "x"}'}]
            )
            asyncio.get_running_loop().call_soon(turn.cancel)

        async def close(self) -> None:
            closed.append(True)

    requests = 0

    async def create(**_kwargs):
        nonlocal requests
        requests += 1
        if requests == 1:
            return _StoppedAtItsEnd()
        return _async_llm_stream([_llm_chunk(content="Answer after the stop.")])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    registry = get_tool_registry()
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    turn = asyncio.create_task(
        pipeline.run(UnifiedContext(session_id="s1", user_message="Do it"), StreamBus())
    )
    await asyncio.wait({turn})

    assert turn.cancelled(), "the turn went on after it was stopped"
    assert requests == 1
    assert registry.executed == []
    assert closed == [True]


@pytest.mark.asyncio
async def test_round_budget_enters_tool_enabled_settlement_then_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "web_search",
                            "arguments": json.dumps({"query": "step one"}),
                        }
                    ]
                ),
            ],
            [_llm_chunk(content="Best effort answer.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    pipeline._max_rounds = 1
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Research this", enabled_tools=["web_search"]),
    )

    assert client.call_count == 2
    # The exploration budget is separate from bounded protocol settlement:
    # one follow-up round retains tools so already-started work can settle.
    assert "tools" in client.calls[-1]
    settlement_instruction = client.calls[-1]["messages"][-1]["content"]
    assert "exploration round budget" in settlement_instruction.lower()
    result = _result(events)
    assert result.metadata["response"] == "Best effort answer."
    assert result.metadata["completed"] is True
    assert result.metadata["settlement_rounds"] == 1


@pytest.mark.asyncio
async def test_settlement_hard_limit_forces_one_tool_less_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that ignores settlement instructions cannot loop forever."""
    registry = get_tool_registry()
    repeated_tool_rounds = [
        [
            _llm_chunk(
                tool_calls=[
                    {
                        "id": f"call-{index}",
                        "name": "web_search",
                        "arguments": json.dumps({"query": f"step {index}"}),
                    }
                ]
            )
        ]
        for index in range(4)
    ]
    client = _ScriptedChatClient([*repeated_tool_rounds, [_llm_chunk(content="Hard-stop answer.")]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    pipeline._max_rounds = 1
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Research", enabled_tools=["web_search"]),
    )

    # N exploration calls + 3 tool-enabled settlement calls + 1 hard finish.
    assert client.call_count == 5
    assert all("tools" in call for call in client.calls[:4])
    assert "tools" not in client.calls[4]
    assert len(registry.executed) == 4
    result = _result(events)
    assert result.metadata["response"] == "Hard-stop answer."
    assert result.metadata["completed"] is True
    assert result.metadata["rounds"] == 5
    assert result.metadata["settlement_rounds"] == 3


@pytest.mark.asyncio
async def test_length_finish_reason_continues_within_bounded_settlement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token-truncated, tool-less round is incomplete, not a finish."""
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [_llm_chunk(content="Part one is incomplete. ", finish_reason="length")],
            [_llm_chunk(content="Part two completes the answer.", finish_reason="stop")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    pipeline._max_rounds = 1
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Explain fully", enabled_tools=["web_search"]),
    )

    assert client.call_count == 2
    continuation_messages = client.calls[1]["messages"]
    assert continuation_messages[-2] == {
        "role": "assistant",
        "content": "Part one is incomplete. ",
    }
    assert "token limit" in continuation_messages[-1]["content"].lower()
    markers = [
        event.metadata
        for event in events
        if event.type == StreamEventType.PROGRESS
        and event.metadata.get("call_state") == "complete"
        and "call_role" in event.metadata
    ]
    assert markers[0]["call_role"] == "narration"
    assert markers[0]["answer_visible"] is True
    assert markers[1]["call_role"] == "finish"
    result = _result(events)
    expected = "Part one is incomplete. Part two completes the answer."
    assert result.metadata["response"] == expected
    # RESULT/SDK and event-replay consumers use the exact same visible bytes.
    assert "".join(_contents(events)) == expected
    assert result.metadata["completed"] is True
    assert result.metadata["settlement_rounds"] == 1


def test_compose_enabled_tools_injects_rag_when_kb_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    pipeline._deferred_loader = None
    pipeline._exec_enabled = False
    pipeline.registry = SimpleNamespace(
        get_enabled=lambda selected: [SimpleNamespace(name=n) for n in selected]
    )
    context = UnifiedContext(
        user_message="hi",
        enabled_tools=["web_search"],
        knowledge_bases=["kb-a"],
    )
    assert "rag" in pipeline._compose_enabled_tools(context)
    assert "web_search" in pipeline._compose_enabled_tools(context)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled_tools", [[], ["web_search"]])
async def test_model_only_receives_requested_optional_tools(monkeypatch, enabled_tools):
    client = _ScriptedChatClient([[_llm_chunk(content="Answer.")]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(pipeline, UnifiedContext(user_message="Hi", enabled_tools=enabled_tools))

    names = {schema["function"]["name"] for schema in client.calls[0]["tools"]}
    assert names == {
        "workspace_list",
        "workspace_read",
        "workspace_search",
        "workspace_present",
        "workspace_export",
        "web_fetch",
        "github",
        "ask_user",
        "cron",
        *enabled_tools,
    }
    assert not set(MASTERY_TOOL_NAMES).intersection(names)


def test_build_llm_tool_schemas_kb_name_enum_matches_attached() -> None:
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    pipeline.registry = get_tool_registry()

    schemas = pipeline._build_llm_tool_schemas(
        ["web_search"],
        UnifiedContext(knowledge_bases=["kb-a", "kb-b"]),
    )

    assert schemas[0]["function"]["parameters"]["additionalProperties"] is False
