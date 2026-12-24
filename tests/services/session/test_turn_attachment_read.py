"""The branch attachment read on real executor turns, at the moment the capability starts."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.i18n import t
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.api.test_unified_ws_turn_runtime import (  # noqa: F401 - the autouse isolation fixture
    _isolate_runtime_services,
)
from tests.services.session.test_turn_card_hooks import (  # noqa: F401 - runtime doubles
    _first_turn,
    recorded,
)
from tests.uploads import as_sent, upload_id

_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


async def _never_flush(_self: Any, _execution: Any) -> None:
    return None


@pytest.mark.asyncio
async def test_first_follow_up_and_regenerated_turns_can_read_the_photo(
    monkeypatch,
    tmp_path,
    recorded,  # noqa: F811
) -> None:
    path = tmp_path / "chat_history.db"
    seen: list[Any] = []

    class ReadingOrchestrator:
        async def handle(self, context: Any):
            turn_id = context.metadata["turn_id"]
            seen.append(SQLiteSessionReader(path).get_turn_attachment(turn_id, upload_id("photo")))
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="ok",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", ReadingOrchestrator)
    # Reading must not depend on the periodic event flush winning a race.
    monkeypatch.setattr(TurnRuntimeManager, "_flush_live_prefix", _never_flush)
    runtime = TurnRuntimeManager(SQLiteSessionStore(path))
    image = {"type": "image", "id": "photo", "filename": "p.png", "mime_type": "image/png"}

    async def send(session_id, attachments, **extra):
        session, turn = await runtime.start_turn(
            {
                "type": "start_turn",
                "content": "hello",
                "session_id": session_id,
                "capability": None,
                "tools": [],
                "knowledge_bases": [],
                "attachments": [as_sent(item) for item in attachments],
                "language": "en",
                "config": {},
                **extra,
            }
        )
        async for _ in runtime.subscribe_turn(turn["id"], after_seq=0):
            pass
        return session["id"]

    session_id = await send(None, [{**image, "base64": _PNG}])
    await send(session_id, [])
    _session, again = await runtime.regenerate_last_turn(session_id)
    async for _ in runtime.subscribe_turn(again["id"], after_seq=0):
        pass

    expected = {
        "session_id": session_id,
        "attachment_id": upload_id("photo"),
        "filename": "p.png",
        "mime_type": "image/png",
    }
    assert seen == [expected] * 3

    # The page resends an edited question's files by their IDs.
    question = (await runtime.store.get_messages(session_id))[0]
    [record] = question["attachments"]
    await send(session_id, [{**image, "id": record["id"]}], parent_message_id=None)
    assert seen[3:] == [expected]

    # Deleting the first question must not take the photo its edited version still shows.
    deleted = await runtime.store.delete_turn_by_message(session_id, question["id"])
    assert deleted["deleted"] and deleted["attachment_ids"] == []
    [edited] = [
        m
        for m in await runtime.store.get_messages(session_id)
        if m["role"] == "user" and m["attachments"]
    ]
    deleted = await runtime.store.delete_turn_by_message(session_id, edited["id"])
    assert deleted["attachment_ids"] == [upload_id("photo")]


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 2])
async def test_regenerating_survives_one_short_write_lock(
    monkeypatch,
    tmp_path,
    recorded,  # noqa: F811
    failures,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session, _turn = await _first_turn(runtime)
    real, left = store.append_events, [failures]

    async def locked(*args, **kwargs):
        if left[0]:
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        return await real(*args, **kwargs)

    monkeypatch.setattr(store, "append_events", locked)
    monkeypatch.setattr(TurnRuntimeManager, "_flush_live_prefix", _never_flush)
    if failures == 1:
        _session, again = await runtime.regenerate_last_turn(session["id"])
        async for _ in runtime.subscribe_turn(again["id"], after_seq=0):
            pass
        return
    with pytest.raises(RuntimeError) as refused:
        await runtime.regenerate_last_turn(session["id"])
    assert str(refused.value) == t("api.turn_not_started")
    with store._connect() as conn:
        [error] = conn.execute("SELECT error FROM turns WHERE status='failed'").fetchone()
    assert "locked" not in error
    # Nothing was replaced, so the learner can simply try again.
    assert [m["role"] for m in await store.get_messages(session["id"])] == ["user", "assistant"]
    await runtime.regenerate_last_turn(session["id"])
