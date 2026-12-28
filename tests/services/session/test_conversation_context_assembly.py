"""Conversation-context checks for interrupted turns, images, branches, and usage."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.llm.metrics import CallMeasurement
from deeptutor.services.session.context_builder import ContextBuilder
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


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="Interrupted assistant rows are not grouped with their user row during context trimming.",
)
async def test_stopped_partial_answer_stays_with_its_question(tmp_path) -> None:
    store = new_store(tmp_path / "partial.db")
    session = await store.create_session()
    await store.add_message(session["id"], "user", "older question " * 500)
    await store.add_message(session["id"], "assistant", "older answer " * 500)
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor)
    session, turn = await runtime.start_turn(
        {"session_id": session["id"], "content": "current question " * 500}
    )
    await tutor.started.wait()
    reader = LiveReader(runtime, turn["id"])
    tutor.say("current partial answer " * 500)
    await reader.until("content")
    assert await runtime.cancel_turn(turn["id"])
    await reader.finished()

    user, answer = (await store.get_messages(session["id"]))[-2:]
    assert (user["role"], answer["role"]) == ("user", "assistant")
    builder = ContextBuilder(store)
    builder._summarize = AsyncMock(return_value=("Older context", []))
    built = await builder.build(
        session_id=session["id"],
        llm_config=_config(context_window=1024),
        leaf_message_id=answer["id"],
    )

    assert builder._summarize.await_count == 1
    assert [item["content"] for item in built.conversation_history[-2:]] == [
        user["content"],
        answer["content"],
    ]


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
    branch_a = await store.add_message(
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
