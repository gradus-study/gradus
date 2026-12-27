# Modified by the Gradus project, 2026.
"""Extensions of the agent loop, installed the way a plug-in package is."""

from __future__ import annotations

import json

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from tests._support.agent_loop import (  # noqa: F401 - fixtures
    LoopPlugin,
    _answer_text,
    _contents,
    _install_plugin,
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
from tests._support.model_server import serve_models

pytestmark = pytest.mark.real_llm_resolver


class SilentArtifactPlugin(LoopPlugin):
    """The artifact is the answer, so there is no text."""

    def finish_instruction(self, context, final_text):  # noqa: ANN001
        return ""

    def final_text_override(self, context, final_text):  # noqa: ANN001
        return ""


@pytest.mark.asyncio
async def test_capability_can_intentionally_finish_with_empty_text(
    monkeypatch: pytest.MonkeyPatch, install_plugin
) -> None:
    """Structured-artifact capabilities suppress prose after committing it."""

    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "commit-1",
                            "name": "web_search",
                            "arguments": json.dumps({"query": "commit artifact"}),
                        }
                    ]
                )
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    install_plugin(SilentArtifactPlugin)

    events = await _run(
        pipeline,
        UnifiedContext(session_id="structured", user_message="Build the artifact"),
    )

    assert _contents(events) == []
    result = _result(events)
    assert result.metadata["completed"] is True
    assert result.metadata["response"] == ""


@pytest.mark.asyncio
async def test_explore_context_pre_pass_seeds_loop_without_polluting_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the user attaches fresh context, the explore_context pre-pass runs
    before the answer loop and folds an objective briefing into the loop's
    user-message seed — while its own output never appears as the answer."""

    explorer, _titles = serve_models(monkeypatch)
    explorer.answer = "The user and the external agent updated the navigation."

    registry = get_tool_registry()
    client = _ScriptedChatClient([[_llm_chunk(content="Here is what that chat did.")]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    context = UnifiedContext(
        session_id="s1",
        user_message="what did this chat do?",
        source_manifest="[Attached Sources]\n- id=hs-imported_claude_code_x type=history",
        metadata={
            "source_index": {"hs-imported_claude_code_x": "## Claude Code\nI updated the nav."},
            "history_references": ["imported_claude_code_x"],
        },
    )
    events = await _run(pipeline, context)

    assert "id=hs-imported_claude_code_x" in explorer.prompt
    # The briefing rode into the answer loop's trailing user message (the seed).
    first_call_messages = client.calls[0]["messages"]
    seed_user_msg = first_call_messages[-1]["content"]
    assert "external agent updated the navigation" in seed_user_msg

    # The pre-pass streamed THINKING (reasoning trace), never CONTENT — the
    # answer is only the chat loop's finish text.
    assert _contents(events) == ["Here is what that chat did."]
    explore_thinking = "".join(
        e.content
        for e in events
        if e.type == StreamEventType.THINKING
        and str((e.metadata or {}).get("call_kind")) == "context_exploration"
    )
    assert "external agent updated the navigation" in explore_thinking


class BufferingPlugin(LoopPlugin):
    buffers_visible_output = True


@pytest.mark.asyncio
async def test_protocol_capabilities_still_withhold_their_rounds(
    monkeypatch: pytest.MonkeyPatch, install_plugin
) -> None:
    """A capability that declares buffering keeps it.

    Visualization's deliverable is the committed payload and its prose is
    discarded, so streaming that prose would show the reader scaffolding that
    is about to be thrown away.
    """
    pieces = ["draw", "ing ", "it"]
    client = _ScriptedChatClient([[_llm_chunk(content=piece) for piece in pieces]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    install_plugin(BufferingPlugin)

    events = await _run(pipeline, UnifiedContext(session_id="s1", user_message="Draw it"))

    assert _contents(events) == ["".join(pieces)]


class EndLoopOnResumePlugin(LoopPlugin):
    async def on_user_resume(self, context, ask_user, *, reply_text, answers):  # noqa: ANN001
        _ = ask_user, reply_text, answers
        context.interaction.end_loop = True


class _EndLoopPausingRegistry(_Registry):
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
async def test_ask_user_resume_end_loop_skips_further_llm(
    monkeypatch: pytest.MonkeyPatch, install_plugin
) -> None:
    """Neutral ``metadata['end_loop']`` after resume stops without another LLM round."""
    registry = _EndLoopPausingRegistry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="One question."),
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
            # Must not be reached when end_loop is set on resume.
            [_llm_chunk(content="Should not stream.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    install_plugin(EndLoopOnResumePlugin)

    async def _waiter():
        return {"text": "abort please"}

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s-end-loop",
            user_message="Quick question",
            enabled_tools=["ask_user"],
            runtime=TurnRuntimeContext(wait_for_user_reply=_waiter),
        ),
    )

    assert client.call_count == 1
    assert "Should not stream." not in _contents(events)
    result = _result(events)
    assert result.metadata["completed"] is False
    # The user did answer, so the reply must still reach the transcript — only
    # the further LLM rounds are skipped.
    replies = [
        event
        for event in events
        if (event.metadata or {}).get("trace_kind") == "user_reply"
        and (event.metadata or {}).get("reply_preview") == "abort please"
    ]
    assert len(replies) == 1


class NoticePlugin(LoopPlugin):
    notice = "The profile change could not be saved."

    def final_text_override(self, context, final_text):  # noqa: ANN001
        return f"{self.notice}\n\n{final_text}"


@pytest.mark.asyncio
async def test_public_answer_with_capability_notice_is_preserved_once(monkeypatch, install_plugin):
    explanation = "Your objection is valid because B also satisfies the condition."
    notice = NoticePlugin.notice
    client = _ScriptedChatClient([[_llm_chunk(content=explanation)]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    install_plugin(NoticePlugin)
    events = await _run(pipeline, UnifiedContext(user_message="Why not B?"))
    answer = _answer_text(events)
    assert answer.count(explanation) == 1
    assert answer.count(notice) == 1
    assert answer.startswith(explanation)
    assert _result(events).metadata["response"] == answer
