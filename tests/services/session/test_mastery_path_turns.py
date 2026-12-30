# Modified by the Gradus project, 2026.
"""Turns of a learning path: its question cards, its binding and its one-turn-at-a-time rule."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.learning.models import InteractionStatus
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.runtime.turn_composition import explanation_history
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.services.session.runtime_test_helpers import (
    HeldTutor,
    new_store,
    read_turn,
    scripted_runtime,
)

pytestmark = pytest.mark.usefixtures("turns_offline")


def _mastery_payload(session_id: str, path_id: str) -> dict:
    return {
        "type": "start_turn",
        "session_id": session_id,
        "capability": "mastery_path",
        "mastery_path_id": path_id,
        "content": "continue",
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
    }


def _mastery_chat_payload(session_id: str, path_id: str) -> dict:
    return {
        **_mastery_payload(session_id, path_id),
        "capability": "chat",
        "workspace_mode": "mastery_path",
    }




def _verdicts(events: list[dict], kind: str) -> list[dict]:
    """The verdicts of ``kind`` that reached the card."""
    return [
        event["metadata"]["tool_metadata"][kind]
        for event in events
        if event["type"] == "tool_result" and kind in (event["metadata"].get("tool_metadata") or {})
    ]








@pytest.mark.asyncio
async def test_a_conversation_admits_one_turn_at_a_time_without_a_path_lease(tmp_path) -> None:
    """The session's active-turn guard admits one turn; paths take no lease."""
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, HeldTutor(), capability="mastery_path")
    first_session = await store.ensure_session("session-1")
    second_session = await store.ensure_session("session-2")

    _, first_turn = await runtime.start_turn(_mastery_payload(first_session["id"], "shared"))
    with pytest.raises(RuntimeError, match="active turn"):
        await runtime.start_turn(_mastery_payload(first_session["id"], "shared"))
    assert (await store.get_active_turn(first_session["id"]))["id"] == first_turn["id"]
    # Another conversation on the same path is guarded by academic transactions only.
    _, second_turn = await runtime.start_turn(_mastery_payload(second_session["id"], "shared"))
    assert (await store.get_turn(second_turn["id"]))["status"] == "running"

    await runtime.cancel_turn(first_turn["id"])
    await runtime.cancel_turn(second_turn["id"])


@pytest.mark.asyncio
async def test_chat_action_inside_mastery_keeps_path_binding(tmp_path) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, HeldTutor())
    session = await store.ensure_session("session-1")
    _, turn = await runtime.start_turn(_mastery_chat_payload(session["id"], "shared"))

    detail = await store.get_session(session["id"])
    assert detail is not None
    assert detail["preferences"]["workspace_mode"] == "mastery_path"
    assert detail["preferences"]["capability"] == "chat"

    await runtime.cancel_turn(turn["id"])


@pytest.mark.asyncio
async def test_mastery_turn_rejects_session_from_an_unrelated_topic(tmp_path) -> None:
    store = new_store(tmp_path / "chat_history.db")
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor, capability="mastery_path")
    session = await store.ensure_session("session-1")
    await store.update_session_preferences(session["id"], {"mastery_path_id": "topic-a"})
    LearningStore().bind_session("topic-a", session["id"])

    with pytest.raises(RuntimeError, match="mastery_session_topic_mismatch"):
        await runtime.start_turn(_mastery_payload(session["id"], "topic-b"))

    detail = await store.get_session(session["id"])
    assert detail is not None
    assert detail["preferences"]["mastery_path_id"] == "topic-a"
    assert await store.get_active_turn(session["id"]) is None
    assert LearningStore().path_id_for_session(session["id"]) == "topic-a"
    assert not tutor.started.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("capability", "started_on", "ended_on", "pushed"),
    [
        # Otherwise the composer keeps naming the path the turn started on.
        pytest.param("mastery_path", "calculus", "algebra", ["algebra"], id="path switched"),
        pytest.param("mastery_path", "calculus", "calculus", [], id="path kept"),
        pytest.param("chat", "", "algebra", [], id="plain chat"),
    ],
)
async def test_a_mid_turn_path_switch_is_pushed_to_the_client(
    tmp_path, capability: str, started_on: str, ended_on: str, pushed: list[str]
) -> None:
    async def tutor(context, stream) -> None:
        assert context.metadata["mastery_path_id"] == started_on
        context.metadata["mastery_path_id"] = ended_on
        await stream.content("Next.", source="mastery")

    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, tutor, capability=capability)
    session = await store.ensure_session("session-1")
    _, turn = await runtime.start_turn(
        {**_mastery_payload(session["id"], started_on), "capability": capability}
    )
    events = await read_turn(runtime, turn["id"])

    assert [event["metadata"]["status"] for event in events if event["type"] == "done"] == [
        "completed"
    ]
    assert [
        event["metadata"]["mastery_path_id"]
        for event in events
        if event["type"] == "session_meta" and "mastery_path_id" in event["metadata"]
    ] == pushed
