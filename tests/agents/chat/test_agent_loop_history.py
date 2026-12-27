# Modified by the Gradus project, 2026.
"""What the agent loop sends again in later requests, and keeps for the next turn."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from tests._support.agent_loop import (  # noqa: F401 - fixtures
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

pytestmark = pytest.mark.real_llm_resolver


def _persisted_turn_scenario(monkeypatch):
    from deeptutor.core.context import WorkspaceRuntimeContext

    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    content="Checking. ",
                    reasoning_content="private plan",
                    tool_calls=[
                        {"id": "search-1", "name": "web_search", "arguments": '{"query":"cache"}'},
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [
                _llm_chunk(
                    content="The answer.", reasoning_content="private finish", finish_reason="stop"
                )
            ],
            [_llm_chunk(content="The follow-up.", finish_reason="stop")],
        ]
    )

    def pipeline():
        result = AgenticChatPipeline(language="en")
        result.registry = get_tool_registry()
        monkeypatch.setattr(result, "_build_openai_client", lambda: client)
        return result

    first = UnifiedContext(
        session_id="cache-session",
        user_message="Question",
        runtime=TurnRuntimeContext(
            workspace=WorkspaceRuntimeContext(logical_output_dir="outputs/turn-1"),
        ),
    )
    return client, pipeline, first


async def _restore_followup_context(tmp_path, record):
    from deeptutor.core.context import WorkspaceRuntimeContext
    from deeptutor.services.session.context_builder import ContextBuilder
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    store = SQLiteSessionStore(db_path=tmp_path / "history.db")
    session = await store.create_session()
    sid = session["id"]
    await store.add_message(sid, "user", "Question")
    await store.add_message(
        sid, "assistant", "Display text may be repaired", metadata={"model_turn": record}
    )
    # Reopen the store: replay cannot depend on an in-memory loop instance.
    restored = SQLiteSessionStore(db_path=tmp_path / "history.db")
    built = await ContextBuilder(restored).build(
        session_id=sid,
        llm_config=SimpleNamespace(
            model="gpt-test",
            context_window=128000,
            max_tokens=4096,
        ),
    )
    second = UnifiedContext(
        session_id="cache-session",
        user_message="Follow-up",
        runtime=TurnRuntimeContext(
            workspace=WorkspaceRuntimeContext(logical_output_dir="outputs/turn-2"),
            model_history=built.model_history,
            previous_model_turn=built.previous_model_turn,
        ),
    )
    return second


@pytest.mark.asyncio
async def test_persisted_tool_turn_extends_request_prefix_after_resume(monkeypatch, tmp_path):
    """A new pipeline/database read must preserve seed, reasoning and tools."""
    client, pipeline, first = _persisted_turn_scenario(monkeypatch)
    await _run(pipeline(), first)
    record = first.runtime.model_turn
    assert record is not None
    assert [m["role"] for m in record["messages"][-3:]] == [
        "assistant",
        "tool",
        "assistant",
    ]
    assert record["messages"][-4] == {"role": "user", "content": "Question"}
    second = await _restore_followup_context(tmp_path, record)
    await _run(pipeline(), second)
    previous, resumed = client.calls[1], client.calls[2]
    assert previous["tools"] == resumed["tools"]
    # The fresh workspace slot replaces its obsolete runtime snapshot while
    # durable dialogue, reasoning, and tool protocol remain an exact prefix.
    retained = [
        message
        for message in previous["messages"]
        if not str(message.get("content", "")).startswith("[Runtime context: workspace]")
    ]
    assert resumed["messages"][: len(retained)] == retained
    assert "outputs/turn-1" not in resumed["messages"][0]["content"]
    assert "outputs/turn-2" in resumed["messages"][-2]["content"]
    assert resumed["messages"][-3]["reasoning_content"] == "private finish"
    assert all("_context_snapshot" not in m for m in resumed["messages"])
    updates = [
        m["_context_snapshot"]
        for m in second.runtime.model_turn["messages"]
        if "_context_snapshot" in m
    ]
    assert updates == ["workspace"]


def test_runtime_sections_are_updated_and_cleared_independently(monkeypatch):
    pipeline = AgenticChatPipeline(language="en")
    first = UnifiedContext(user_message="Hello", source_manifest="Lecture notes.")
    messages = pipeline._build_loop_messages(context=first, enabled_tools=[])
    second = UnifiedContext(
        user_message="Continue",
        source_manifest="Lecture notes.",
        runtime=TurnRuntimeContext(
            model_history=messages[1:] + [{"role": "assistant", "content": "Hi"}]
        ),
    )
    same = pipeline._build_loop_messages(context=second, enabled_tools=[])
    assert same[-1] == {"role": "user", "content": "Continue"}
    assert len(same) == len(messages) + 2
    second.source_manifest = ""
    cleared = pipeline._build_loop_messages(context=second, enabled_tools=[])
    assert cleared[0] == same[0]
    assert cleared[-2]["_context_snapshot"] == "sources"
    assert "empty" in cleared[-2]["content"]
    assert cleared[-3]["content"] == "Hi"


@pytest.mark.asyncio
async def test_anthropic_gateway_request_carries_cache_control_breakpoints(
    monkeypatch: pytest.MonkeyPatch, casdoor_models
) -> None:
    """The loop must apply the provider's prompt-caching treatment (#2078).

    The loop builds its own request kwargs, so an ``anthropic/`` model on a
    prompt-caching gateway used to send no ``cache_control`` breakpoint at all.
    It now marks system, the last message, and the end of the durable history.
    """
    casdoor_models(loop_catalog("anthropic/claude-haiku-5.5", "openrouter"))
    client = _ScriptedChatClient([[_llm_chunk(content="Answer", finish_reason="stop")]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    durable = [
        {"role": "user", "content": "Question one"},
        {"role": "assistant", "content": "Answer one"},
    ]
    await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Question two",
            runtime=TurnRuntimeContext(model_history=list(durable)),
        ),
    )

    sent = client.calls[0]["messages"]
    marked = [
        index
        for index, message in enumerate(sent)
        if isinstance(message.get("content"), list)
        and any(
            isinstance(block, dict) and "cache_control" in block for block in message["content"]
        )
    ]
    # system + end-of-stable-history (the durable assistant turn) + last message.
    assert len(marked) == 3
    assert sent[0]["role"] == "system"
    # The middle breakpoint sits on the last durable assistant turn, before the
    # trailing (possibly multi-message) user block of this turn.
    assert sent[marked[1]]["role"] == "assistant"
    assert sent[marked[1]]["content"][-1]["text"] == "Answer one"
    assert marked[-1] == len(sent) - 1
    assert sent[-1]["role"] == "user"
    assert all(
        block.get("cache_control") == {"type": "ephemeral"}
        for index in marked
        for block in sent[index]["content"]
        if isinstance(block, dict) and "cache_control" in block
    )


@pytest.mark.asyncio
async def test_non_anthropic_gateway_request_gets_no_cache_control(
    monkeypatch: pytest.MonkeyPatch, casdoor_models
) -> None:
    """A non-Anthropic model on the same gateway must not receive markers."""
    casdoor_models(loop_catalog("google/gemini-2.0-flash", "openrouter"))
    client = _ScriptedChatClient([[_llm_chunk(content="Answer", finish_reason="stop")]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(pipeline, UnifiedContext(session_id="s1", user_message="Hi"))

    assert all(
        not isinstance(message.get("content"), list) for message in client.calls[0]["messages"]
    )


@pytest.mark.asyncio
async def test_native_anthropic_binding_leaves_markers_to_the_provider(
    monkeypatch: pytest.MonkeyPatch, casdoor_models
) -> None:
    """The native Anthropic adapter applies its own cache_control.

    The loop must not pre-mark that path, or the adapter's own breakpoints
    would be added on top of the loop's.
    """
    casdoor_models(loop_catalog("claude-sonnet-4-5", "anthropic"))
    client = _ScriptedChatClient([[_llm_chunk(content="Answer", finish_reason="stop")]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(pipeline, UnifiedContext(session_id="s1", user_message="Hi"))

    assert all(
        not isinstance(message.get("content"), list) for message in client.calls[0]["messages"]
    )


@pytest.mark.asyncio
async def test_finish_round_persists_provider_response_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = get_tool_registry()
    native_items = [{"type": "reasoning", "id": "rs_1", "summary": []}]
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    content="A direct answer.",
                    reasoning_content="private reasoning",
                    provider_specific_fields={"native_output_items": native_items},
                )
            ]
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(session_id="s1", user_message="Hello")

    await _run(pipeline, context)

    assert context.runtime.provider_response_state == {
        "responses_output_items": native_items,
        "reasoning_content": "private reasoning",
    }


@pytest.mark.asyncio
async def test_gemini_tool_round_replays_thought_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second request must echo Gemini's signature on the assistant
    function call, otherwise the compatibility endpoint returns HTTP 400."""
    registry = get_tool_registry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "function-call-1",
                            "name": "web_search",
                            "arguments": json.dumps({"query": "Fourier transform"}),
                            "extra_content": {
                                "google": {"thought_signature": "signature-from-gemini"}
                            },
                        }
                    ]
                )
            ],
            [_llm_chunk(content="Found it.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Look up Fourier",
            enabled_tools=["web_search"],
        ),
    )

    second_round = client.calls[1]["messages"]
    assistant_message = next(message for message in second_round if message.get("tool_calls"))
    assistant_call = assistant_message["tool_calls"][0]
    assert assistant_call["extra_content"] == {
        "google": {"thought_signature": "signature-from-gemini"}
    }


class _CheckpointRegistry(_Registry):
    async def execute(self, name: str, **kwargs):
        self.executed.append({"name": name, "kwargs": kwargs})
        query = str(kwargs.get("query") or "")
        return ToolResult(
            content=f"noisy tool result for {query}",
            success=True,
            metadata={"_context_checkpoint": {"summary": f"checkpoint: {query}"}},
        )


def _checkpoint_client():
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(content="Searching step one."),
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
            [
                _llm_chunk(content="Searching step two."),
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "call-2",
                            "name": "web_search",
                            "arguments": json.dumps({"query": "step two"}),
                        }
                    ]
                ),
            ],
            [_llm_chunk(content="Final from checkpoints.")],
        ]
    )
    return client


@pytest.mark.asyncio
async def test_context_checkpoint_folds_completed_tool_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _CheckpointRegistry()
    client = _checkpoint_client()
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Research this",
            enabled_tools=["web_search"],
        ),
    )

    assert client.call_count == 3
    second_round = client.calls[1]["messages"]
    assert any(
        m.get("role") == "system" and "checkpoint: step one" in str(m.get("content"))
        for m in second_round
    )
    assert not any(m.get("role") == "tool" for m in second_round)
    assert not any("Searching step one." in str(m.get("content")) for m in second_round)
    third_round = client.calls[2]["messages"]
    checkpoint_text = "\n".join(
        str(m.get("content") or "") for m in third_round if m.get("role") == "system"
    )
    assert "checkpoint: step one" in checkpoint_text
    assert "checkpoint: step two" in checkpoint_text
    assert not any(m.get("role") == "tool" for m in third_round)
    assert not any("noisy tool result" in str(m.get("content")) for m in third_round)
    result = _result(events)
    assert result.metadata["response"] == "Final from checkpoints."


@pytest.mark.asyncio
async def test_context_checkpoint_state_replaces_instead_of_stacking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _StatefulCheckpointRegistry(_Registry):
        async def execute(self, name: str, **kwargs):
            query = str(kwargs.get("query") or "")
            return ToolResult(
                content=f"noisy tool result for {query}",
                success=True,
                metadata={
                    "_context_checkpoint": {
                        "summary": f"checkpoint: {query}",
                        "state": f"state after {query}",
                    }
                },
            )

    def _search(call_id: str, query: str) -> SimpleNamespace:
        return _llm_chunk(
            tool_calls=[
                {"id": call_id, "name": "web_search", "arguments": json.dumps({"query": query})}
            ]
        )

    client = _ScriptedChatClient(
        [
            [_search("call-1", "step one")],
            [_search("call-2", "step two")],
            [_llm_chunk(content="Final.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = _StatefulCheckpointRegistry()
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    await _run(
        pipeline,
        UnifiedContext(session_id="s1", user_message="Research this", enabled_tools=["web_search"]),
    )

    second_round = [m.get("content") for m in client.calls[1]["messages"]]
    assert second_round[-2:] == [
        "[Context checkpoint]\ncheckpoint: step one",
        "state after step one",
    ]
    third_round = client.calls[2]["messages"]
    contents = [str(m.get("content") or "") for m in third_round]
    # Summaries accumulate as history; only the latest state is kept, last.
    assert contents[-3:] == [
        "[Context checkpoint]\ncheckpoint: step one",
        "[Context checkpoint]\ncheckpoint: step two",
        "state after step two",
    ]
    assert "state after step one" not in contents
    assert not any(m.get("role") == "tool" for m in third_round)
