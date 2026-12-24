# Modified by the Gradus project, 2026.
"""Handing a turn over: the delegate's run becomes the conversation's own."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from deeptutor.capabilities.handoff import capability as handoff
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.core.turn_request import TurnRequest
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.session._turn_runtime_shared import _should_capture_assistant_content
from deeptutor.services.subagent.types import ConsultResult, SubagentEvent


async def _drain(bus: StreamBus, work) -> list:
    events = []

    async def collect():
        async for event in bus.subscribe():
            events.append(event)

    reader = asyncio.create_task(collect())
    await asyncio.sleep(0)
    await work()
    await bus.close()
    await reader
    return events


def _context(answer_by: str) -> UnifiedContext:
    return UnifiedContext(
        session_id="chat-1",
        user_message="Why does BM25 saturate?",
        runtime=TurnRuntimeContext(answer_by=answer_by),
    )


def test_answer_by_names_a_kind_and_a_target() -> None:
    assert handoff.parse_answer_by("partner:p1") is None
    assert handoff.parse_answer_by("subagent:Claude Code") == ("subagent", "Claude Code")
    assert handoff.parse_answer_by("deeptutor:x") is None
    assert handoff.parse_answer_by("partner:") is None
    assert TurnRequest(content="hi", answer_by="subagent:Codex").answer_by == "subagent:Codex"
    with pytest.raises(ValueError):
        TurnRequest(content="hi", answer_by="partner:p1")
    with pytest.raises(ValueError):
        TurnRequest(content="hi", answer_by="everyone")


def test_a_blank_answer_by_hands_the_thread_back() -> None:
    # The web client sends "" when Dito answers, e.g. in an "Ask Dito" side chat.
    for blank in ("", "  "):
        request = TurnRequest.model_validate({"content": "hi", "answer_by": blank})
        assert request.answer_by is None
        # Still restated, so the preparer clears a stored hand-off.
        assert request.to_payload()["answer_by"] is None
    assert "answer_by" not in TurnRequest(content="hi").to_payload()


@pytest.mark.asyncio
async def test_an_agent_run_is_written_as_rounds_and_tool_rows(monkeypatch) -> None:
    """Running text becomes deltas; a tool closes the round it interrupts; the
    last round is the finish — so the answer persists and the process folds."""

    class Backend:
        async def consult(self, question, *, on_event, config, **_):
            assert question == "Why does BM25 saturate?"
            seen_config["prompt"] = config.system_prompt
            await on_event(SubagentEvent("reasoning", "Check the", meta={"merge_id": "r:1"}))
            await on_event(
                SubagentEvent("reasoning", "Check the formula", meta={"merge_id": "r:1"})
            )
            await on_event(SubagentEvent("text", "Let me look", meta={"merge_id": "t:1"}))
            await on_event(SubagentEvent("tool", "Bash: grep -n k1 bm25.py"))
            await on_event(SubagentEvent("tool_result", "12: k1 = 1.2"))
            await on_event(SubagentEvent("text", "Term frequency", meta={"merge_id": "t:2"}))
            await on_event(
                SubagentEvent("text", "Term frequency saturates at k1.", meta={"merge_id": "t:2"})
            )
            return ConsultResult(final_text="Term frequency saturates at k1.", session_id="s-9")

    import deeptutor.access.knowledge as access
    import deeptutor.services.subagent as subagent
    import deeptutor.services.subagent.sessions as sessions

    monkeypatch.setattr(
        access,
        "resolve_kb_metadata",
        lambda ref: {"type": "subagent", "agent_kind": "claude_code", "name": ref, "cwd": "/repo"},
    )
    monkeypatch.setattr(subagent, "get_backend", lambda kind: Backend())
    seen_config = {}

    from deeptutor.services.subagent.config import BackendConfig

    monkeypatch.setattr(
        subagent,
        "load_subagent_settings",
        lambda: SimpleNamespace(backend=lambda kind: BackendConfig()),
    )
    remembered = {}
    monkeypatch.setattr(sessions, "get_session", lambda key: None)
    monkeypatch.setattr(
        sessions, "remember_session", lambda key, sid, **_: remembered.setdefault(key, sid)
    )

    bus = StreamBus()
    events = await _drain(
        bus, lambda: handoff.HandoffCapability().run(_context("subagent:Claude Code"), bus)
    )

    answer = "".join(e.content for e in events if _should_capture_assistant_content(e))
    assert answer == "Let me look\n\nTerm frequency saturates at k1."
    thinking = "".join(e.content for e in events if e.type == StreamEventType.THINKING)
    assert thinking == "Check the formula"
    roles = [
        e.metadata["call_role"]
        for e in events
        if e.metadata.get("trace_kind") == "call_status"
        and e.metadata.get("call_kind") == "agent_loop_round"
        and e.metadata.get("call_state") == "complete"
    ]
    assert roles == ["narration", "finish"]
    tool = next(e for e in events if e.type == StreamEventType.TOOL_CALL)
    result = next(e for e in events if e.type == StreamEventType.TOOL_RESULT)
    assert tool.content == "Bash" and tool.metadata["args"] == {"input": "grep -n k1 bm25.py"}
    assert result.metadata["call_id"] == tool.metadata["call_id"]
    final = next(e for e in events if e.type == StreamEventType.RESULT)
    assert final.metadata["response"] == "Term frequency saturates at k1."
    assert final.metadata["metadata"]["answered_by"]["name"] == "Claude Code"
    assert final.metadata["metadata"]["answered_by"]["agent"] == "claude_code"
    assert remembered == {"chat-1::Claude Code": "s-9"}
    # It is told it is answering the learner, not being consulted by DeepTutor.
    assert "answering the user directly" in seen_config["prompt"]
