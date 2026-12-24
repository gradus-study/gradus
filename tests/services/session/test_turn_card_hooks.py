"""Regenerate and edit-and-resend abandon the cards of the replaced turns (preparer hooks)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.api.test_unified_ws_turn_runtime import (  # noqa: F401 - the autouse isolation fixture
    _fake_persona_service,
    _fake_skill_service,
    _isolate_runtime_services,
    _noop_async,
)


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []

    def record(_self: Any, session_id: str, turn_ids: Any, **_kw: Any) -> list[str]:
        calls.append((session_id, [str(t) for t in turn_ids]))
        return []

    from deeptutor.learning.application import LearningApplication

    monkeypatch.setattr(LearningApplication, "_abandon", record)

    class FakeContextBuilder:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        async def build(self, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, _context: Any):
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="ok",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)
    return calls


async def _first_turn(runtime: TurnRuntimeManager) -> tuple[dict[str, Any], dict[str, Any]]:
    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "hello",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
        }
    )
    async for _ in runtime.subscribe_turn(turn["id"], after_seq=0):
        pass
    return session, turn


@pytest.mark.asyncio
async def test_regenerate_abandons_the_cards_of_the_replaced_turn(
    tmp_path, recorded: list[tuple[str, list[str]]]
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session, turn = await _first_turn(runtime)
    assert recorded == []
    assistant = next(m for m in await store.get_messages(session["id"]) if m["role"] == "assistant")
    assert assistant["metadata"]["turn_id"] == turn["id"]

    await runtime.regenerate_last_turn(session["id"])

    assert recorded == [(session["id"], [turn["id"]])]


@pytest.mark.asyncio
async def test_edit_and_resend_abandons_the_cards_of_the_abandoned_branch(
    monkeypatch: pytest.MonkeyPatch, tmp_path, recorded: list[tuple[str, list[str]]]
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session, turn = await _first_turn(runtime)

    first_user = (await store.get_messages(session["id"]))[0]
    # No course plan on this plain chat: the abandon must not depend on one.
    _session, edited = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "hello, edited",
            "session_id": session["id"],
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
            "edited_message_id": first_user["id"],
        }
    )
    async for _ in runtime.subscribe_turn(edited["id"], after_seq=0):
        pass

    assert (session["id"], [turn["id"]]) in recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "assistant"])
async def test_deleting_either_row_of_a_turn_reports_that_turn(
    tmp_path, recorded: list[tuple[str, list[str]]], role: str
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session, turn = await _first_turn(runtime)
    rows = await store.get_messages(session["id"])
    target = next(row for row in rows if row["role"] == role)

    result = await store.delete_turn_by_message(session["id"], target["id"])

    assert result["deleted"] is True
    assert result["turn_id"] == turn["id"]


@pytest.mark.asyncio
async def test_a_turn_finished_by_academic_affairs_is_marked_on_its_answer(
    tmp_path, monkeypatch: pytest.MonkeyPatch, recorded: list[tuple[str, list[str]]]
) -> None:
    """The row keeps its capability, so that a retry starts with teaching again."""
    from deeptutor.runtime import orchestrator

    answer = orchestrator.ChatOrchestrator.handle

    async def handle(self: Any, context: Any):
        context.runtime.academic_request = request
        async for event in answer(self, context):
            yield event

    monkeypatch.setattr(orchestrator.ChatOrchestrator, "handle", handle)
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    for request, expected in (("notes", "academic"), ("", None)):
        session, _ = await _first_turn(TurnRuntimeManager(store))
        messages = await store.get_messages(session["id"])
        assistant = next(m for m in messages if m["role"] == "assistant")
        assert assistant["metadata"].get("answered_by") == expected
        assert "academic" not in assistant["capability"]


@pytest.mark.asyncio
async def test_a_stopped_turn_of_academic_affairs_is_marked_too(
    tmp_path, monkeypatch: pytest.MonkeyPatch, recorded: list[tuple[str, list[str]]]
) -> None:
    from deeptutor.runtime import orchestrator

    answer = orchestrator.ChatOrchestrator.handle

    async def handle(self: Any, context: Any):
        context.runtime.academic_request = "notes"
        async for event in answer(self, context):
            if event.type == StreamEventType.DONE:
                raise asyncio.CancelledError
            yield event

    monkeypatch.setattr(orchestrator.ChatOrchestrator, "handle", handle)
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    session, _ = await _first_turn(TurnRuntimeManager(store))
    messages = await store.get_messages(session["id"])
    assistant = next(m for m in messages if m["role"] == "assistant")
    assert assistant["content"]
    assert assistant["metadata"].get("answered_by") == "academic"
