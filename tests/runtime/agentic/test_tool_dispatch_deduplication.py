# MIT-licensed project file (not derived from DeepTutor sources).
"""Round-level guarantees for duplicate and pausing tool calls."""

from __future__ import annotations

import json

import pytest

from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.runtime.agentic.tool_dispatch import dispatch_tool_calls
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.tools.builtin import AskUserTool


class _CountingTool(BaseTool):
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="counting_test_tool",
            description="Records a synthetic call.",
            parameters=[ToolParameter(name="value", type="string")],
        )

    async def execute(self, **kwargs: object) -> ToolResult:
        self.calls.append({key: value for key, value in kwargs.items() if key != "event_sink"})
        return ToolResult(content=f"handled:{kwargs['value']}")


def _registry(counter: _CountingTool) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(counter)
    registry.register(AskUserTool())
    return registry


async def _dispatch(
    registry: ToolRegistry, calls: list[dict[str, str]], stream: StreamBus | None = None
):
    return await dispatch_tool_calls(
        tool_calls=calls,
        context=UnifiedContext(session_id="synthetic-session", user_message="hello"),
        stream=stream or StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=registry,
    )


@pytest.mark.asyncio
async def test_identical_tool_calls_execute_once_and_explain_the_skipped_call() -> None:
    counter = _CountingTool()
    outcome = await _dispatch(
        _registry(counter),
        [
            {"id": "first", "name": "counting_test_tool", "arguments": '{"value": "same"}'},
            {"id": "second", "name": "counting_test_tool", "arguments": '{"value": "same"}'},
        ],
    )

    assert counter.calls == [{"value": "same"}]
    assert [message["tool_call_id"] for message in outcome.tool_messages] == ["first", "second"]
    assert outcome.tool_messages[0]["content"] == "handled:same"
    assert "duplicate parallel tool_call" in outcome.tool_messages[1]["content"]
    assert "first" in outcome.tool_messages[1]["content"]


@pytest.mark.asyncio
async def test_different_arguments_keep_both_tool_calls_executable() -> None:
    counter = _CountingTool()
    outcome = await _dispatch(
        _registry(counter),
        [
            {"id": "first", "name": "counting_test_tool", "arguments": '{"value": "one"}'},
            {"id": "second", "name": "counting_test_tool", "arguments": '{"value": "two"}'},
        ],
    )

    assert counter.calls == [{"value": "one"}, {"value": "two"}]
    assert [message["content"] for message in outcome.tool_messages] == [
        "handled:one",
        "handled:two",
    ]


@pytest.mark.asyncio
async def test_only_the_first_question_card_is_shown_while_other_tools_still_run() -> None:
    counter = _CountingTool()
    stream = StreamBus()
    outcome = await _dispatch(
        _registry(counter),
        [
            {
                "id": "card-one",
                "name": "ask_user",
                "arguments": json.dumps(
                    {"questions": [{"prompt": "First?", "options": ["A", "B"]}]}
                ),
            },
            {
                "id": "card-two",
                "name": "ask_user",
                "arguments": json.dumps(
                    {"questions": [{"prompt": "Second?", "options": ["C", "D"]}]}
                ),
            },
            {"id": "other", "name": "counting_test_tool", "arguments": '{"value": "kept"}'},
        ],
        stream,
    )
    await stream.close()

    assert counter.calls == [{"value": "kept"}]
    shown = [
        event.content
        async for event in stream.subscribe()
        if event.type is StreamEventType.TOOL_CALL
    ]
    assert sorted(shown) == ["ask_user", "counting_test_tool"]
    assert outcome.pause is True
    assert outcome.pause_tool_call_id == "card-one"
    assert len(outcome.pause_payload["ask_user"]["questions"]) == 1
    assert outcome.pause_payload["ask_user"]["questions"][0]["prompt"] == "First?"
    messages = {message["tool_call_id"]: message["content"] for message in outcome.tool_messages}
    assert "handled:kept" == messages["other"]
    assert "additional parallel ask_user tool_call" in messages["card-two"]
    assert "card-one" in messages["card-two"]
