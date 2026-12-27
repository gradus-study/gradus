"""The branch attachment read on real executor turns, at the moment the capability starts."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from deeptutor.services.i18n import t
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.services.session.runtime_test_helpers import (
    first_turn,
    new_store,
    read_turn,
    say_ok,
    scripted_runtime,
)
from tests.uploads import as_sent, upload_id

pytestmark = pytest.mark.usefixtures("turns_offline")

_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


async def _never_flush(_self: Any, _execution: Any) -> None:
    return None


class PhotoTalk:
    """A conversation whose tutor looks the photo up as soon as its turn starts."""

    image = {"type": "image", "id": "photo", "filename": "p.png", "mime_type": "image/png"}

    def __init__(self, path) -> None:
        self.path = path
        self.seen: list[Any] = []
        self.runtime = scripted_runtime(new_store(path), self._look)

    async def _look(self, context: Any, stream: Any) -> None:
        reader = SQLiteSessionReader(self.path)
        turn_id = context.metadata["turn_id"]
        self.seen.append(reader.get_turn_attachment(turn_id, upload_id("photo")))
        await stream.content("ok", source="chat")

    async def send(self, session_id: str | None, attachments: list[Any], **extra: Any) -> str:
        session, turn = await self.runtime.start_turn(
            {
                "content": "hello",
                "session_id": session_id,
                "capability": "chat",
                "attachments": [as_sent(item) for item in attachments],
                **extra,
            }
        )
        await read_turn(self.runtime, turn["id"])
        return session["id"]


@pytest.fixture
def talk(tmp_path, monkeypatch) -> PhotoTalk:
    # Reading must not depend on the periodic event flush winning a race.
    monkeypatch.setattr(TurnRuntimeManager, "_flush_live_prefix", _never_flush)
    return PhotoTalk(tmp_path / "chat_history.db")


@pytest.mark.asyncio
async def test_first_follow_up_edited_and_regenerated_turns_can_read_the_photo(
    talk: PhotoTalk,
) -> None:
    session_id = await talk.send(None, [{**talk.image, "base64": _PNG}])
    await talk.send(session_id, [])
    _session, again = await talk.runtime.regenerate_last_turn(session_id)
    await read_turn(talk.runtime, again["id"])
    # The page resends an edited question's files by their IDs.
    [record] = (await talk.runtime.store.get_messages(session_id))[0]["attachments"]
    await talk.send(session_id, [{**talk.image, "id": record["id"]}], parent_message_id=None)

    expected = {
        "session_id": session_id,
        "attachment_id": upload_id("photo"),
        "filename": "p.png",
        "mime_type": "image/png",
    }
    assert talk.seen == [expected] * 4


@pytest.mark.asyncio
async def test_a_photo_is_deleted_only_with_the_last_version_that_shows_it(
    talk: PhotoTalk,
) -> None:
    store = talk.runtime.store
    session_id = await talk.send(None, [{**talk.image, "base64": _PNG}])
    question = (await store.get_messages(session_id))[0]
    [record] = question["attachments"]
    await talk.send(session_id, [{**talk.image, "id": record["id"]}], parent_message_id=None)

    deleted = await store.delete_turn_by_message(session_id, question["id"])
    assert deleted["deleted"] is True
    assert deleted["attachment_ids"] == []

    [edited] = [row for row in await store.get_messages(session_id) if row["role"] == "user"]
    deleted = await store.delete_turn_by_message(session_id, edited["id"])
    assert deleted["attachment_ids"] == [upload_id("photo")]


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 2])
async def test_regenerating_survives_one_short_write_lock(
    monkeypatch,
    tmp_path,
    failures,
) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, say_ok)
    session, _turn = await first_turn(runtime)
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
        await read_turn(runtime, again["id"])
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
