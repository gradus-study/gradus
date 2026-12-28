"""Conversation-context checks for interrupted turns, images, branches, and usage."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.llm.metrics import CallMeasurement
from deeptutor.services.session.context_builder import ContextBuilder, _ContextSummaryAgent
from tests.services.session.runtime_test_helpers import (
    HeldTutor,
    LiveReader,
    new_store,
    read_turn,
    scripted_runtime,
)

pytestmark = pytest.mark.usefixtures("turns_offline")


def _config(*, context_window: int = 128_000) -> SimpleNamespace:
    return SimpleNamespace(model="test-model", binding="test", max_tokens=4096, context_window=context_window)


@pytest.fixture
def summary_prompts(tmp_path, monkeypatch):
    from deeptutor.services.config import loader

    monkeypatch.setattr(loader, "PROJECT_ROOT", tmp_path)
    settings = tmp_path / "data" / "user" / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "agents.yaml").write_text("{}\n", encoding="utf-8")
    prompts = []

    async def summarize(_self, **kwargs):
        prompts.append(kwargs["user_prompt"])
        yield "Older context."

    monkeypatch.setattr(_ContextSummaryAgent, "stream_llm", summarize)
    return prompts


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_turn", [False, True])
async def test_stopped_partial_answer_stays_with_its_question(
    tmp_path, summary_prompts, newer_turn
) -> None:
    store = new_store(tmp_path / "partial.db")
    session = await store.create_session()
    await store.add_message(session["id"], "user", "older question " * 500)
    await store.add_message(session["id"], "assistant", "older answer " * 500)
    current_question = ("current question " * 500).strip()
    partial_answer = ("current partial answer " * 500).strip()
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor)
    session, turn = await runtime.start_turn(
        {"session_id": session["id"], "content": current_question}
    )
    await tutor.started.wait()
    reader = LiveReader(runtime, turn["id"])
    tutor.say(partial_answer)
    await reader.until("content")
    assert await runtime.cancel_turn(turn["id"])
    await reader.finished()

    user, answer = (await store.get_messages(session["id"]))[-2:]
    assert (user["role"], answer["role"]) == ("user", "assistant")
    assert answer["parent_message_id"] == user["id"]
    assert "model_turn" not in (answer.get("metadata") or {})
    context_rows = await store.get_messages_for_context(session["id"], answer["id"])
    assert context_rows[-1]["turn_status"] == "cancelled"
    if newer_turn:
        async def followup(context, stream):
            context.runtime.model_turn = {
                "version": 1,
                "messages": [
                    {"role": "user", "content": ("next question " * 500).strip()},
                    {"role": "assistant", "content": ("next answer " * 500).strip()},
                ],
            }
            await stream.content(("next answer " * 500).strip(), source="chat")

        next_runtime = scripted_runtime(store, followup)
        _, next_turn = await next_runtime.start_turn(
            {"session_id": session["id"], "content": ("next question " * 500).strip()}
        )
        await read_turn(next_runtime, next_turn["id"])
    messages = await store.get_messages(session["id"])
    builder = ContextBuilder(store)
    built = await builder.build(
        session_id=session["id"],
        llm_config=_config(context_window=1024),
        leaf_message_id=messages[-1]["id"],
    )

    assert len(summary_prompts) == 1
    assert built.conversation_summary == "Older context."
    if newer_turn:
        expected = [("next question " * 500).strip(), ("next answer " * 500).strip()]
        assert [item["content"] for item in built.conversation_history[-2:]] == expected
        assert [item["content"] for item in built.model_history[-2:]] == expected
        assert user["content"].strip() in summary_prompts[0]
        assert answer["content"].strip() in summary_prompts[0]
    else:
        assert [item["content"] for item in built.conversation_history[-2:]] == [
            current_question.strip(),
            partial_answer.strip(),
        ]
        assert [item["content"] for item in built.model_history[-2:]] == [
            current_question.strip(),
            partial_answer.strip(),
        ]
        assert user["content"].strip() not in summary_prompts[0]
        assert answer["content"].strip() not in summary_prompts[0]
    saved = await store.get_session(session["id"])
    assert saved["summary_up_to_msg_id"] == (answer["id"] if newer_turn else messages[1]["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["chat", "tm_mastery"])
async def test_complete_answer_stays_with_its_question(
    tmp_path, summary_prompts, capability
) -> None:
    store = new_store(tmp_path / "complete.db")
    session = await store.create_session()
    await store.add_message(session["id"], "user", "older question " * 500)
    older_answer = await store.add_message(session["id"], "assistant", "older answer " * 500)

    async def tutor(context, stream):
        if capability == "chat":
            context.runtime.model_turn = {
                "version": 1,
                "messages": [
                {"role": "user", "content": ("current question " * 500).strip()},
                {"role": "assistant", "content": ("current complete answer " * 500).strip()},
                ],
            }
        await stream.content(("current complete answer " * 500).strip(), source=capability)

    runtime = scripted_runtime(store, tutor, capability=capability)
    _, turn = await runtime.start_turn(
        {
            "session_id": session["id"],
            "content": ("current question " * 500).strip(),
            "capability": capability,
        }
    )
    await read_turn(runtime, turn["id"])
    messages = await store.get_messages(session["id"])
    built = await ContextBuilder(store).build(
        session_id=session["id"],
        llm_config=_config(context_window=1024),
        leaf_message_id=messages[-1]["id"],
    )

    assert len(summary_prompts) == 1
    assert built.conversation_summary == "Older context."
    expected = [("current question " * 500).strip(), ("current complete answer " * 500).strip()]
    assert [item["content"] for item in built.conversation_history[-2:]] == expected
    assert [item["content"] for item in built.model_history[-2:]] == expected
    assert all(content not in summary_prompts[0] for content in expected)
    saved = await store.get_session(session["id"])
    assert saved["summary_up_to_msg_id"] == older_answer


@pytest.mark.asyncio
async def test_side_chat_keeps_its_own_prior_image_in_model_history(tmp_path) -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,side-image"}}
    store = new_store(tmp_path / "side-image.db")
    parent = await store.create_session()
    await store.add_message(parent["id"], "assistant", "Parent context")
    seen: list[list[dict[str, Any]]] = []

    async def tutor(context, stream) -> None:
        if context.runtime.model_history:
            seen.append(context.runtime.model_history)
        context.runtime.model_turn = {
            "version": 1,
            "messages": [
                {"role": "user", "content": ["first side question", image]},
                {"role": "assistant", "content": "first answer"},
            ],
        }
        await stream.content("answer", source="chat")

    runtime = scripted_runtime(store, tutor)
    side_context = {
        "scope": "conversation",
        "parent_session_id": parent["id"],
    }
    session, turn = await runtime.start_turn(
        {"content": "first side question", "config": {"selection_tutor_context": side_context}}
    )
    await read_turn(runtime, turn["id"])
    _session, second_turn = await runtime.start_turn(
        {
            "session_id": session["id"],
            "content": "follow up",
            "config": {"selection_tutor_context": side_context},
        }
    )
    await read_turn(runtime, second_turn["id"])

    assert any(
        image in message.get("content", [])
        for history in seen
        for message in history
        if isinstance(message.get("content"), list)
    )


@pytest.mark.asyncio
async def test_branch_context_does_not_replay_an_image_from_a_sibling(tmp_path) -> None:
    image_a = {"type": "image_url", "image_url": {"url": "data:image/png;base64,branch-a"}}
    image_b = {"type": "image_url", "image_url": {"url": "data:image/png;base64,branch-b"}}
    store = new_store(tmp_path / "branch-image.db")
    session = await store.create_session()
    root = await store.add_message(session["id"], "user", "Root")
    await store.add_message(
        session["id"],
        "assistant",
        "Branch A",
        parent_message_id=root,
        metadata={
            "model_turn": {
                "version": 1,
                "messages": [
                    {"role": "user", "content": ["A", image_a]},
                    {"role": "assistant", "content": "Branch A"},
                ],
            }
        },
    )
    branch_b = await store.add_message(
        session["id"],
        "assistant",
        "Branch B",
        parent_message_id=root,
        metadata={
            "model_turn": {
                "version": 1,
                "messages": [
                    {"role": "user", "content": ["B", image_b]},
                    {"role": "assistant", "content": "Branch B"},
                ],
            }
        },
    )

    built = await ContextBuilder(store).build(
        session_id=session["id"],
        llm_config=_config(),
        leaf_message_id=branch_b,
    )

    assert any(
        image_b in message.get("content", [])
        for message in built.model_history
        if isinstance(message.get("content"), list)
    )
    assert all(
        image_a not in message.get("content", [])
        for message in built.model_history
        if isinstance(message.get("content"), list)
    )


@pytest.mark.asyncio
async def test_done_frame_keeps_provider_usage(tmp_path) -> None:
    async def tutor(_context, stream) -> None:
        measurement = CallMeasurement(model="test-model", provider="test")
        measurement.finish(
            SimpleNamespace(usage={"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10})
        )
        await stream.emit(
            StreamEvent(
                type=StreamEventType.DONE,
                source="chat",
                metadata={"usage_summary": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}},
            )
        )

    store = new_store(tmp_path / "usage.db")
    runtime = scripted_runtime(store, tutor)
    _session, turn = await runtime.start_turn({"content": "Question"})
    events = await read_turn(runtime, turn["id"])

    done = next(event for event in events if event["type"] == "done")
    assert done["metadata"]["usage_summary"]["total_tokens"] == 10
