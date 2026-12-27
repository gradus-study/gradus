# Modified by the Gradus project, 2026.
"""Questions that the agent loop puts to the learner in the middle of a turn."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from tests._support.agent_loop import (  # noqa: F401 - fixtures
    _answer_text,
    _async_llm_stream,
    _call_roles,
    _contents,
    _isolated_runtime,
    _llm_chunk,
    _Registry,
    _result,
    _run,
    _ScriptedChatClient,
    loop_libraries,
    no_sandbox,
    registered_test_tools,
)

pytestmark = pytest.mark.real_llm_resolver


@pytest.mark.asyncio
async def test_ask_user_available_every_round(monkeypatch: pytest.MonkeyPatch) -> None:
    """The single loop offers the full tool belt — including ask_user — on
    every round; there is no respond stage that narrows tools to ask_user."""
    registry = get_tool_registry()
    client = _ScriptedChatClient([[_llm_chunk(content="Final answer.")]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Quick question",
            enabled_tools=["web_search", "ask_user"],
        ),
    )

    loop_tools = {t["function"]["name"] for t in client.calls[0]["tools"]}
    assert loop_tools == {
        "workspace_list",
        "workspace_read",
        "workspace_search",
        "workspace_present",
        "workspace_export",
        "web_search",
        "web_fetch",
        "github",
        "ask_user",
        "cron",
    }


@pytest.mark.asyncio
async def test_initial_tool_choice_preserves_preamble_and_only_forces_first_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _PausingRegistry(_Registry):
        async def execute(self, name: str, **kwargs):
            self.executed.append({"name": name, "kwargs": kwargs})
            return ToolResult(
                content="Asked the user.",
                success=True,
                pause_for_user={"questions": [{"id": "q1", "prompt": "What matters most?"}]},
            )

    registry = _PausingRegistry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="Let me ask one thing first."),
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "ask_user",
                            "arguments": json.dumps(
                                {"questions": [{"id": "q1", "prompt": "What matters most?"}]}
                            ),
                        }
                    ]
                ),
            ],
            [_llm_chunk(content="Completed with the added context.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en", initial_tool_choice="ask_user")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    async def _waiter():
        return {"text": "Accuracy"}

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Help with this task",
            runtime=TurnRuntimeContext(wait_for_user_reply=_waiter),
        ),
    )

    assert client.calls[0]["tool_choice"] == {
        "type": "function",
        "function": {"name": "ask_user"},
    }
    assert client.calls[1]["tool_choice"] == "auto"
    assert _contents(events) == ["Let me ask one thing first.", "Completed with the added context."]


class _RejectedSchemaPausingRegistry(_Registry):
    async def execute(self, name: str, **kwargs):
        self.executed.append({"name": name, "kwargs": kwargs})
        return ToolResult(
            content="Asked the user.",
            success=True,
            pause_for_user={"questions": kwargs["questions"]},
        )


class _SchemaRejectingClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

        class _Completions:
            def __init__(self, parent: _SchemaRejectingClient) -> None:
                self.parent = parent

            async def create(self, **kwargs):
                self.parent.calls.append(kwargs)
                if len(self.parent.calls) == 1:
                    raise ValueError("unsupported parameter: tools")
                content = (
                    "Which outcome matters most?"
                    if len(self.parent.calls) == 2
                    else "Completed after clarification."
                )
                return _async_llm_stream([_llm_chunk(content=content)])

        self.chat = SimpleNamespace(completions=_Completions(self))


@pytest.mark.asyncio
async def test_forced_ask_user_uses_a_card_when_provider_rejects_tool_schemas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _RejectedSchemaPausingRegistry()
    client = _SchemaRejectingClient()
    pipeline = AgenticChatPipeline(language="en", initial_tool_choice="ask_user")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    async def _waiter():
        return {"text": "Accuracy"}

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Help with this task",
            runtime=TurnRuntimeContext(wait_for_user_reply=_waiter),
        ),
    )

    assert "tools" in client.calls[0]
    assert "tools" not in client.calls[1]
    assert [item["name"] for item in registry.executed] == ["ask_user"]
    assert registry.executed[0]["kwargs"]["questions"] == [
        {
            "id": "clarification",
            "prompt": "Which outcome matters most?",
            "allow_free_text": True,
        }
    ]
    assert _contents(events) == ["Which outcome matters most?", "Completed after clarification."]
    assert any(event.metadata.get("tool_schema_fallback") for event in events)


class _ReplyPausingRegistry(_Registry):
    async def execute(self, name: str, **kwargs):
        self.executed.append({"name": name, "kwargs": kwargs})
        if name == "ask_user":
            return ToolResult(
                content="Asked the user.",
                success=True,
                pause_for_user={"questions": [{"id": "q1", "prompt": "Which topic?"}]},
            )
        return await super().execute(name, **kwargs)


@pytest.mark.asyncio
async def test_ask_user_pause_resumes_and_streams_interleaved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _ReplyPausingRegistry()
    client = _ScriptedChatClient(
        [
            # Round 1: a clarification (narration text + ask_user tool call).
            [
                _llm_chunk(content="Let me check one thing."),
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "ask_user",
                            "arguments": json.dumps(
                                {"questions": [{"id": "q1", "prompt": "Which topic?"}]}
                            ),
                        }
                    ]
                ),
            ],
            # Round 2 finishes after the user's reply resumes the loop.
            [_llm_chunk(content="The answer.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    async def _waiter():
        return {"text": "Topic A"}

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Quick question",
            enabled_tools=["ask_user"],
            runtime=TurnRuntimeContext(wait_for_user_reply=_waiter),
        ),
    )

    assert client.call_count == 2
    assert _contents(events) == ["Let me check one thing.", "The answer."]
    assert _call_roles(events) == ["narration", "finish"]
    # The reply was substituted into the role=tool message in-protocol.
    final_round = client.calls[-1]["messages"]
    tool_msgs = [m for m in final_round if m.get("role") == "tool"]
    assert tool_msgs and "Topic A" in tool_msgs[-1]["content"]
    result = _result(events)
    # The persisted answer is the finish round's text.
    assert result.metadata["response"] == "The answer."
    assert result.metadata["completed"] is True


@pytest.mark.asyncio
async def test_unresolved_ask_user_halts_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    class _PausingRegistry(_Registry):
        async def execute(self, name: str, **kwargs):
            self.executed.append({"name": name, "kwargs": kwargs})
            return ToolResult(
                content="Asked the user.",
                success=True,
                pause_for_user={"questions": [{"id": "q1", "prompt": "Which topic?"}]},
            )

    registry = _PausingRegistry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "ask_user",
                            "arguments": json.dumps({"questions": []}),
                        }
                    ]
                ),
            ],
            # No further scripted responses: with no wait_for_user_reply waiter
            # the loop must halt here instead of producing another answer.
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Help me study", enabled_tools=["ask_user"]),
    )

    assert client.call_count == 1
    assert _contents(events) == ["Which topic?"]
    result = _result(events)
    assert result.metadata["completed"] is False


def _draft_payloads(events: list[StreamEvent]) -> list[dict[str, Any]]:
    """Card previews the round published while ``ask_user`` was streaming."""
    return [
        event.metadata["ask_user_draft"]
        for event in events
        if event.type == StreamEventType.PROGRESS
        and isinstance(event.metadata.get("ask_user_draft"), dict)
    ]


def _ask_user_argument_chunks() -> list[str]:
    """The card's arguments split the way a provider streams them."""
    arguments = json.dumps(
        {
            "intro": "Which path?",
            "questions": [
                {
                    "id": "which",
                    "prompt": "Where should we pick up?",
                    "options": [
                        {"label": "Advanced route", "description": "15 goals in all"},
                        {"label": "Core design", "description": "4 goals, focused"},
                    ],
                }
            ],
        },
        ensure_ascii=False,
    )
    size = 30
    return [arguments[start : start + size] for start in range(0, len(arguments), size)]


@pytest.mark.asyncio
async def test_ask_user_card_is_previewed_while_its_arguments_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A card is drawn as it is written, not dropped in whole at the end.

    ``ask_user``'s arguments *are* what the reader is waiting on, and writing
    a card with explained options takes seconds. The round used to go silent
    for all of it. Now each fragment grows a preview, and the last preview
    matches the payload the dispatched call carries.
    """
    chunks = _ask_user_argument_chunks()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="Let me check which one you mean."),
                _llm_chunk(tool_calls=[{"id": "ask-1", "name": "ask_user", "arguments": ""}]),
                *(
                    _llm_chunk(tool_calls=[{"id": "ask-1", "name": "ask_user", "arguments": chunk}])
                    for chunk in chunks
                ),
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="take me back", enabled_tools=["ask_user"]),
    )

    drafts = _draft_payloads(events)
    assert drafts, "the card was never previewed"
    shapes = [(len(d["questions"]), sum(len(q["options"]) for q in d["questions"])) for d in drafts]
    assert shapes == sorted(shapes), f"the previewed card shrank: {shapes}"
    assert drafts[-1]["intro"] == "Which path?"
    assert [
        option["label"] for question in drafts[-1]["questions"] for option in question["options"]
    ] == ["Advanced route", "Core design"]
    # Every preview arrives before the call that replaces it.
    types = [
        event.type
        for event in events
        if event.type == StreamEventType.TOOL_CALL
        or (
            event.type == StreamEventType.PROGRESS
            and isinstance(event.metadata.get("ask_user_draft"), dict)
        )
    ]
    assert types.index(StreamEventType.TOOL_CALL) == len(drafts)


@pytest.mark.asyncio
async def test_native_adapter_tool_argument_previews_reach_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A native-provider adapter reports arguments on the chunk, not the delta.

    Responses-API providers hand the loop one finished tool call, so their
    in-flight arguments ride on ``provider_specific_fields`` instead. Both
    shapes must end at the same preview.
    """
    chunks = _ask_user_argument_chunks()
    accumulated: list[str] = []
    for chunk in chunks:
        accumulated.append((accumulated[-1] if accumulated else "") + chunk)
    client = _ScriptedChatClient(
        [
            [
                *(
                    _llm_chunk(
                        provider_specific_fields={
                            "tool_args_preview": {
                                "id": "ask-1",
                                "name": "ask_user",
                                "arguments": text,
                            }
                        }
                    )
                    for text in accumulated
                ),
                _llm_chunk(
                    tool_calls=[
                        {"id": "ask-1|item-9", "name": "ask_user", "arguments": accumulated[-1]}
                    ]
                ),
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="take me back", enabled_tools=["ask_user"]),
    )

    drafts = _draft_payloads(events)
    assert drafts, "the card was never previewed"
    assert drafts[-1]["intro"] == "Which path?"
    # The composite dispatch id and the preview id name the same card.
    call_ids = {
        event.metadata.get("draft_call_id")
        for event in events
        if isinstance(event.metadata.get("ask_user_draft"), dict)
    }
    assert call_ids == {"ask-1"}


@pytest.mark.asyncio
async def test_truncated_tool_call_says_the_output_hit_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reader must learn the round was cut off, not just that an arg is missing.

    A generated canvas came back empty with nothing on screen explaining why: a
    reasoning model spent the round's budget on ``<think>`` and the tool call's
    JSON stopped mid-argument, so the only trace row was the arg guard's
    "missing query" — which reads as a model that forgot a field (#1546).
    """
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    content="<think>先想清楚画什么</think>",
                    tool_calls=[{"id": "a", "name": "web_search", "arguments": '{"que'}],
                    finish_reason="length",
                )
            ],
            [_llm_chunk(content="答案", finish_reason="stop")],
        ]
    )
    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="画一张图"))

    warnings = [
        str(event.content)
        for event in events
        if (event.metadata or {}).get("trace_kind") == "warning"
    ]
    assert any("输出 token 上限" in text for text in warnings)
    # The notice is a report, not a control-flow change: the round is handled
    # exactly as before and the turn still finishes.
    assert _answer_text(events) == "答案"
