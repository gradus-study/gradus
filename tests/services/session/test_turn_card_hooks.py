"""Regenerate and edit-and-resend abandon the cards of the replaced turns (preparer hooks)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any

import pytest

from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.services.session.runtime_test_helpers import (
    HeldTutor,
    LiveReader,
    first_turn,
    new_store,
    read_turn,
    say_ok,
    scripted_runtime,
)

pytestmark = pytest.mark.usefixtures("turns_offline")


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []

    def record(_self: Any, session_id: str, turn_ids: Any, **_kw: Any) -> list[str]:
        calls.append((session_id, [str(t) for t in turn_ids]))
        return []

    from deeptutor.learning.application import LearningApplication

    monkeypatch.setattr(LearningApplication, "_abandon", record)
    return calls


@pytest.mark.asyncio
async def test_regenerate_abandons_the_cards_of_the_replaced_turn(
    tmp_path, recorded: list[tuple[str, list[str]]]
) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, say_ok)
    session, turn = await first_turn(runtime)
    assert recorded == []
    assistant = next(m for m in await store.get_messages(session["id"]) if m["role"] == "assistant")
    assert assistant["metadata"]["turn_id"] == turn["id"]

    await runtime.regenerate_last_turn(session["id"])

    assert recorded == [(session["id"], [turn["id"]])]


@pytest.mark.asyncio
async def test_edit_and_resend_abandons_the_cards_of_the_abandoned_branch(
    tmp_path, recorded: list[tuple[str, list[str]]]
) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, say_ok)
    session, turn = await first_turn(runtime)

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
    await read_turn(runtime, edited["id"])

    assert (session["id"], [turn["id"]]) in recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "assistant"])
async def test_deleting_either_row_of_a_turn_reports_that_turn(
    tmp_path, recorded: list[tuple[str, list[str]]], role: str
) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, say_ok)
    session, turn = await first_turn(runtime)
    rows = await store.get_messages(session["id"])
    target = next(row for row in rows if row["role"] == role)

    result = await store.delete_turn_by_message(session["id"], target["id"])

    assert result["deleted"] is True
    assert result["turn_id"] == turn["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("request_kind", "expected"), [("notes", "academic"), ("", None)])
async def test_a_turn_finished_by_academic_affairs_is_marked_on_its_answer(
    tmp_path, request_kind: str, expected: str | None
) -> None:
    """The row keeps its capability, so that a retry starts with teaching again."""

    async def academic(context: Any, stream: Any) -> None:
        context.runtime.academic_request = request_kind
        await stream.content("ok", source="chat")

    store = new_store(tmp_path / "chat_history.db")
    session, _ = await first_turn(scripted_runtime(store, academic))

    assistant = (await store.get_messages(session["id"]))[-1]
    assert (assistant["role"], assistant["content"]) == ("assistant", "ok")
    assert assistant["metadata"].get("answered_by") == expected
    assert assistant["capability"] == "chat"


@pytest.mark.asyncio
async def test_a_stopped_turn_of_academic_affairs_is_marked_too(tmp_path) -> None:
    held = HeldTutor()

    async def academic(context: Any, stream: Any) -> None:
        context.runtime.academic_request = "notes"
        await held(context, stream)

    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, academic)
    session, turn = await runtime.start_turn({"content": "hello", "capability": "chat"})
    page = LiveReader(runtime, turn["id"])
    held.say("ok")
    await page.until("content")
    await runtime.cancel_turn(turn["id"])
    await page.finished()

    assistant = (await store.get_messages(session["id"]))[-1]
    assert (assistant["role"], assistant["content"]) == ("assistant", "ok")
    assert assistant["metadata"].get("answered_by") == "academic"
