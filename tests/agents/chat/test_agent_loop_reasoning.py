# Modified by the Gradus project, 2026.
"""Private reasoning in the agent loop: never the answer, and never mistaken for one."""

from __future__ import annotations

import json

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.agents.loop import agent_loop as agent_loop_mod
from deeptutor.agents.loop.agent_loop import InlineThinkFilter
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.llm import LLMReasoningBudgetExhausted
from tests._support.agent_loop import (  # noqa: F401 - fixtures
    _answer_text,
    _contents,
    _isolated_runtime,
    _llm_chunk,
    _result,
    _run,
    _ScriptedChatClient,
    loop_libraries,
    no_sandbox,
    registered_test_tools,
)

pytestmark = pytest.mark.real_llm_resolver


class TestInlineThinkFilter:
    @staticmethod
    def _run(chunks: list[str]) -> list[tuple[str, str]]:
        f = InlineThinkFilter()
        out: list[tuple[str, str]] = []
        for c in chunks:
            out.extend(f.feed(c))
        out.extend(f.flush())
        return out

    @staticmethod
    def _join(segments: list[tuple[str, str]], kind: str) -> str:
        return "".join(text for k, text in segments if k == kind)

    def test_plain_content_passes_through(self) -> None:
        segs = self._run(["hello ", "world"])
        assert self._join(segs, "content") == "hello world"
        assert self._join(segs, "thinking") == ""

    def test_think_block_split_to_thinking(self) -> None:
        segs = self._run(["<think>plan</think>answer"])
        assert self._join(segs, "thinking") == "plan"
        assert self._join(segs, "content") == "answer"

    def test_tag_split_across_chunks(self) -> None:
        segs = self._run(["before<thi", "nk>inner</th", "ink>after"])
        assert self._join(segs, "content") == "beforeafter"
        assert self._join(segs, "thinking") == "inner"

    def test_unclosed_think_stays_thinking(self) -> None:
        # Interrupted stream: an opened think block never closes — its text
        # must never surface as content (mirrors clean_thinking_tags).
        segs = self._run(["<think>only reasoning, no answer"])
        assert self._join(segs, "content") == ""
        assert "only reasoning" in self._join(segs, "thinking")

    def test_thinking_variant_tag(self) -> None:
        segs = self._run(["<thinking>x</thinking>y"])
        assert self._join(segs, "thinking") == "x"
        assert self._join(segs, "content") == "y"

    def test_non_think_tags_untouched(self) -> None:
        segs = self._run(["a <b>bold</b> ", "and a < b comparison"])
        assert self._join(segs, "content") == "a <b>bold</b> and a < b comparison"

    def test_multiple_think_blocks(self) -> None:
        segs = self._run(["<think>1</think>mid<think>2</think>end"])
        assert self._join(segs, "content") == "midend"
        assert self._join(segs, "thinking") == "12"


@pytest.mark.asyncio
async def test_inline_think_streams_to_trace_not_bubble(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Providers that inline <think> in the content channel: think text must
    stream as thinking events; only the post-think text is user content."""
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="<think>let me "),
                _llm_chunk(content="reason</think>"),
                _llm_chunk(content="The answer."),
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Hi"))

    assert _contents(events) == ["The answer."]
    thinking = "".join(e.content for e in events if e.type == StreamEventType.THINKING)
    assert "let me reason" in thinking
    result = _result(events)
    assert result.metadata["response"] == "The answer."
    assert result.metadata["completed"] is True


@pytest.mark.asyncio
async def test_empty_finish_gets_one_nudge_then_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool-less round that is ALL internal reasoning must not finalize as
    an empty answer: the loop nudges once and the model recovers."""
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            # Round 1: the model "finishes" with nothing but think text.
            [_llm_chunk(content="<think>I wrote a whole script here</think>")],
            # Round 2 (after the nudge): a real answer.
            [_llm_chunk(content="Here is the real answer.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Make a PDF"))

    assert client.call_count == 2
    # The nudge round keeps the raw think text in-conversation and appends
    # the nudge instruction as the trailing user message.
    second_round = client.calls[1]["messages"]
    assert second_round[-1]["role"] == "user"
    assert "internal reasoning" in second_round[-1]["content"]
    assert any(
        m.get("role") == "assistant" and "whole script" in str(m.get("content"))
        for m in second_round
    )
    result = _result(events)
    assert result.metadata["response"] == "Here is the real answer."
    assert result.metadata["completed"] is True


@pytest.mark.asyncio
async def test_truncated_pure_reasoning_round_is_told_to_act_not_continue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A round that reasoned itself out of budget has nothing to continue from.

    "Continue from where it ended" assumes visible output to resume. A reasoning
    model that spends its whole budget revising a plan it had already settled
    produces none, so that instruction sends it back into the same loop: rounds
    burn, nothing reaches the reader, and the turn looks stuck.
    """
    client = _ScriptedChatClient(
        [
            [_llm_chunk(content="<think>让我再想一遍这道题</think>", finish_reason="length")],
            [_llm_chunk(content="答案是 42。")],
        ]
    )
    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="出题"))

    assert client.call_count == 2
    instruction = str(client.calls[1]["messages"][-1]["content"])
    assert "spent its entire output budget on internal reasoning" in instruction
    assert "Continue from where it ended" not in instruction
    assert _answer_text(events) == "答案是 42。"


@pytest.mark.asyncio
async def test_truncated_reasoning_round_replays_state_and_keeps_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one reasoning-budget recovery keeps provider state and tools."""
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    reasoning_content="I have enough context to act.",
                    finish_reason="length",
                )
            ],
            [_llm_chunk(content="Implemented the requested change.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Implement it", enabled_tools=["web_search"]),
    )

    assert client.call_count == 2
    second_round = client.calls[1]["messages"]
    assert "tools" in client.calls[1]
    assert any(
        message.get("role") == "assistant"
        and message.get("reasoning_content") == "I have enough context to act."
        for message in second_round
    )
    assert "Act now" in str(second_round[-1]["content"])
    first_complete = next(
        event
        for event in events
        if event.type == StreamEventType.PROGRESS
        and event.metadata.get("trace_kind") == "call_status"
        and event.metadata.get("call_state") == "complete"
        and event.metadata.get("finish_reason") == "length"
    )
    # The budget the round asked for, not a literal: `chat.responding.max_tokens`
    # is an agents.yaml knob, so pinning the shipped default here made the test
    # read whatever budget the developer running it happens to have configured.
    assert first_complete.metadata["requested_max_tokens"] == pipeline.loop_max_tokens
    assert first_complete.metadata["usage_reported"] is False
    assert first_complete.metadata["completion_tokens"] == "unavailable"
    assert first_complete.metadata["reasoning_chars"] > 0
    assert first_complete.metadata["content_chars"] == 0
    assert first_complete.metadata["tool_call_count"] == 0
    assert _answer_text(events) == "Implemented the requested change."


@pytest.mark.asyncio
async def test_repeated_reasoning_budget_exhaustion_is_retryable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second pure-reasoning truncation stops after the single recovery."""
    client = _ScriptedChatClient(
        [
            [_llm_chunk(reasoning_content="first pass", finish_reason="length")],
            [_llm_chunk(reasoning_content="second pass", finish_reason="length")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    with pytest.raises(LLMReasoningBudgetExhausted) as raised:
        await pipeline.run(
            UnifiedContext(
                session_id="s1", user_message="Implement it", enabled_tools=["web_search"]
            ),
            StreamBus(),
        )

    assert client.call_count == 2
    assert raised.value.error_code == "reasoning_budget_exhausted"
    assert raised.value.retryable is True
    assert "useful response" not in str(raised.value).lower()


@pytest.mark.asyncio
async def test_reasoning_progress_is_throttled_and_contains_no_reasoning_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reasoning-only streams emit opaque 15-second progress markers."""
    clock = iter([0.0, 16.0, 20.0, 31.0, 40.0])
    monkeypatch.setattr(agent_loop_mod, "monotonic", lambda: next(clock, 40.0))
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(reasoning_content="private one"),
                _llm_chunk(reasoning_content="private two"),
                _llm_chunk(reasoning_content="private three"),
            ],
            [_llm_chunk(content="Now acting.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Do it"))

    progress = [
        event
        for event in events
        if event.type == StreamEventType.PROGRESS
        and event.metadata.get("trace_kind") == "reasoning_progress"
    ]
    assert len(progress) == 2
    assert [event.metadata["reasoning_chars"] for event in progress] == [11, 35]
    assert [event.metadata["elapsed_s"] for event in progress] == [16.0, 31.0]
    assert all(event.metadata.get("call_id") for event in progress)
    assert all("private" not in event.content for event in progress)
    assert _answer_text(events) == "Now acting."


@pytest.mark.asyncio
async def test_reasoning_progress_stops_after_visible_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([0.0, 16.0, 20.0, 31.0])
    monkeypatch.setattr(agent_loop_mod, "monotonic", lambda: next(clock, 31.0))
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(reasoning_content="private"),
                _llm_chunk(content="Started acting."),
                _llm_chunk(reasoning_content="late private"),
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Do it"))

    progress = [
        event
        for event in events
        if event.type == StreamEventType.PROGRESS
        and event.metadata.get("trace_kind") == "reasoning_progress"
    ]
    assert len(progress) == 1
    assert _answer_text(events) == "Started acting."


@pytest.mark.asyncio
async def test_forced_finish_reasoning_budget_exhaustion_is_not_empty_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool-less hard finish has the same dedicated failure boundary."""
    registry = get_tool_registry()
    tool_rounds = [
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
    client = _ScriptedChatClient(
        [
            *tool_rounds,
            [_llm_chunk(reasoning_content="still thinking", finish_reason="length")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    pipeline._max_rounds = 1
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    with pytest.raises(LLMReasoningBudgetExhausted) as raised:
        await pipeline.run(
            UnifiedContext(session_id="s1", user_message="Research", enabled_tools=["web_search"]),
            StreamBus(),
        )

    assert client.call_count == 5
    assert raised.value.error_code == "reasoning_budget_exhausted"
    assert raised.value.retryable is True


@pytest.mark.asyncio
async def test_truncated_round_with_visible_text_still_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partially written answer is resumed, as before."""
    client = _ScriptedChatClient(
        [
            [_llm_chunk(content="答案的前半段", finish_reason="length")],
            [_llm_chunk(content="和后半段。")],
        ]
    )
    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="讲一下"))

    instruction = str(client.calls[1]["messages"][-1]["content"])
    assert "Continue from where it ended" in instruction
    assert _answer_text(events) == "答案的前半段和后半段。"


@pytest.mark.asyncio
async def test_forced_tool_round_keeps_inline_reasoning_in_the_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forced tool rounds preserve prose while routing reasoning to the trace."""
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="<think>先想清楚要问什么</think>先确认你的目标。"),
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "ask-1",
                            "name": "ask_user",
                            "arguments": json.dumps({"questions": [{"id": "q1", "prompt": "?"}]}),
                        }
                    ]
                ),
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="zh")
    pipeline.initial_tool_choice = "ask_user"
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="帮我问", enabled_tools=["ask_user"]),
    )

    thinking = "".join(e.content for e in events if e.type == StreamEventType.THINKING)
    assert "先想清楚要问什么" in thinking
    # The reasoning is trace-only: it must not become the answer.
    assert "先想清楚要问什么" not in _answer_text(events)
    assert "先确认你的目标。" in _answer_text(events)


@pytest.mark.asyncio
async def test_inline_think_is_never_answer_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ordinary round splits inline reasoning off the reply."""
    client = _ScriptedChatClient([[_llm_chunk(content="<think>推导过程</think>结论是 A。")]])
    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="算"))

    thinking = "".join(e.content for e in events if e.type == StreamEventType.THINKING)
    assert thinking == "推导过程"
    assert _answer_text(events) == "结论是 A。"


@pytest.mark.asyncio
async def test_repeated_reasoning_only_finishes_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second reasoning-only miss gets a stronger directive and a hard finish."""
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [_llm_chunk(content="<think>first empty</think>")],
            [_llm_chunk(content="<think>still empty</think>")],
            [_llm_chunk(content="Recovered after the hard finish.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    pipeline._max_rounds = 1
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Answer"))

    assert client.call_count == 3
    forced_request = client.calls[2]["messages"]
    forced_instruction = str(forced_request[-1]["content"])
    assert "Do not reason further" in forced_instruction
    assert "Stop calling tools" in forced_instruction
    result = _result(events)
    assert result.metadata["response"] == "Recovered after the hard finish."
    assert result.metadata["completed"] is True
    assert result.metadata["settlement_rounds"] == 1


@pytest.mark.asyncio
async def test_reasoning_only_hard_finish_has_distinct_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reasoning without an answer is not reported as an opaque model failure."""
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [_llm_chunk(content="<think>first empty</think>")],
            [_llm_chunk(content="<think>still empty</think>")],
            [_llm_chunk(content="<think>reasoned away the hard finish</think>")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    pipeline._max_rounds = 1
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Answer"))

    assert client.call_count == 3
    result = _result(events)
    assert result.metadata["response"] == (
        "The model produced internal reasoning but no usable answer. "
        "Please try again or narrow the request."
    )
    assert result.metadata["completed"] is True
    assert result.metadata["settlement_rounds"] == 1
