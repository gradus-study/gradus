# Modified by the Gradus project, 2026.
"""The store helpers behind a new answer, and when no new answer is started.

New answers as a page asks for them are in tests/api/test_ws_new_answer.py and test_ws_resend.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.services.session.runtime_test_helpers import (
    LiveReader,
    new_store,
    read_turn,
    scripted_runtime,
)


@pytest.fixture
def store(tmp_path: Path) -> SQLiteSessionStore:
    return SQLiteSessionStore(db_path=tmp_path / "regenerate.db")


# ---------------------------------------------------------------------------
# Store helpers
# ---------------------------------------------------------------------------


class TestStoreTailRollback:
    def test_get_last_message_no_filter(self, store: SQLiteSessionStore) -> None:
        session = asyncio.run(store.create_session())
        sid = session["id"]
        asyncio.run(store.add_message(sid, role="user", content="q1"))
        last_id = asyncio.run(store.add_message(sid, role="assistant", content="a1"))

        last = asyncio.run(store.get_last_message(sid))
        assert last is not None
        assert last["id"] == last_id
        assert last["role"] == "assistant"

    def test_get_last_message_filtered_by_role(self, store: SQLiteSessionStore) -> None:
        session = asyncio.run(store.create_session())
        sid = session["id"]
        u1 = asyncio.run(store.add_message(sid, role="user", content="q1"))
        asyncio.run(store.add_message(sid, role="assistant", content="a1"))
        u2 = asyncio.run(store.add_message(sid, role="user", content="q2"))
        asyncio.run(store.add_message(sid, role="assistant", content="a2"))

        last_user = asyncio.run(store.get_last_message(sid, role="user"))
        assert last_user is not None
        assert last_user["id"] == u2
        assert last_user["content"] == "q2"
        # Sanity: u1 still exists but is not the last user.
        assert u1 != u2

    def test_get_last_message_empty_session(self, store: SQLiteSessionStore) -> None:
        session = asyncio.run(store.create_session())
        assert asyncio.run(store.get_last_message(session["id"])) is None


# ---------------------------------------------------------------------------
# When no new answer is started
# ---------------------------------------------------------------------------


def _seed_session(store: SQLiteSessionStore) -> tuple[str, int, int]:
    """Create a session with a question and its answer."""
    sid = asyncio.run(store.create_session())["id"]
    preferences = {"capability": "chat", "tools": ["rag"], "language": "en"}
    asyncio.run(store.update_session_preferences(sid, preferences))
    user_id = asyncio.run(store.add_message(sid, "user", "what is 2+2?", capability="chat"))
    assistant_id = asyncio.run(store.add_message(sid, "assistant", "4", capability="chat"))
    return sid, user_id, assistant_id


class TestRegenerateLastTurn:
    def test_validation_failure_preserves_existing_assistant_message(
        self, store: SQLiteSessionStore
    ) -> None:
        sid, user_id, assistant_id = _seed_session(store)
        runtime = TurnRuntimeManager(store=store)

        with pytest.raises(ValueError):
            asyncio.run(
                runtime.regenerate_last_turn(
                    sid,
                    overrides={"llm_selection": {"profile_id": "missing-model"}},
                )
            )

        remaining = asyncio.run(store.get_messages(sid))
        assert [message["id"] for message in remaining] == [user_id, assistant_id]

    def test_replacement_deletion_failure_keeps_old_answer_and_aborts_launch(
        self,
        store: SQLiteSessionStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sid, user_id, assistant_id = _seed_session(store)
        runtime = TurnRuntimeManager(store=store)

        # The database fails in the middle of the replacement; no outside boundary reaches that step.
        def refuse_delete(_connection, _change, _mutation) -> None:
            raise RuntimeError("Unable to replace the previous assistant message")

        monkeypatch.setattr(store, "_apply_turn_mutation", refuse_delete)
        with pytest.raises(RuntimeError, match="Unable to replace the previous assistant"):
            asyncio.run(runtime.regenerate_last_turn(sid))

        assert [message["id"] for message in asyncio.run(store.get_messages(sid))] == [
            user_id,
            assistant_id,
        ]
        assert asyncio.run(store.get_active_turn(sid)) is None

    def test_empty_session_raises_nothing_to_regenerate(self, store: SQLiteSessionStore) -> None:
        session = asyncio.run(store.create_session())
        runtime = TurnRuntimeManager(store=store)

        with pytest.raises(RuntimeError) as exc:
            asyncio.run(runtime.regenerate_last_turn(session["id"]))
        assert str(exc.value) == "nothing_to_regenerate"

    def test_missing_session_raises_nothing_to_regenerate(self, store: SQLiteSessionStore) -> None:
        runtime = TurnRuntimeManager(store=store)
        with pytest.raises(RuntimeError) as exc:
            asyncio.run(runtime.regenerate_last_turn("does-not-exist"))
        assert str(exc.value) == "nothing_to_regenerate"

    def test_empty_session_id_does_not_create_turn_lock(self, store: SQLiteSessionStore) -> None:
        runtime = TurnRuntimeManager(store=store)
        before = {path.name for path in store.db_path.parent.iterdir()}
        with pytest.raises(RuntimeError, match="nothing_to_regenerate"):
            asyncio.run(runtime.regenerate_last_turn("  "))
        assert {path.name for path in store.db_path.parent.iterdir()} == before

    def test_active_running_turn_raises_busy(self, store: SQLiteSessionStore) -> None:
        sid, _user_id, _assistant_id = _seed_session(store)
        # Create a running turn directly via the store.
        asyncio.run(store.create_turn(sid, capability="chat"))

        runtime = TurnRuntimeManager(store=store)
        with pytest.raises(RuntimeError) as exc:
            asyncio.run(runtime.regenerate_last_turn(sid))
        assert str(exc.value) == "regenerate_busy"


@pytest.mark.asyncio
async def test_failed_first_answer_gets_a_title_after_successful_regeneration(
    tmp_path, monkeypatch
) -> None:
    calls = 0

    async def tutor(_context, stream) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            await stream.content("The first attempt started.", source="chat")
            raise RuntimeError("synthetic model failure")
        await stream.content("The successful answer explains the topic.", source="chat")

    async def title_stream(**_kwargs):
        yield "Successful answer"

    monkeypatch.setattr("deeptutor.services.llm.stream", title_stream)
    runtime = scripted_runtime(new_store(tmp_path / "title.db"), tutor)

    session, failed = await runtime.start_turn(
        {"content": "Explain the topic.", "capability": "chat", "tools": []}
    )
    failed_events = await read_turn(runtime, failed["id"])
    failed_done = next(event for event in failed_events if event["type"] == "done")
    assert failed_done["metadata"]["status"] == "failed"

    _session, regenerated = await runtime.regenerate_last_turn(session["id"])
    regenerated_events = await read_turn(runtime, regenerated["id"])

    stored_session = await runtime.store.get_session(session["id"])
    assert stored_session["title"] == "Successful answer"
    assert any(
        event["type"] == "session_meta" and event["metadata"]["title"] == "Successful answer"
        for event in regenerated_events
    )
    assistant_messages = [
        message
        for message in await runtime.store.get_messages(session["id"])
        if message["role"] == "assistant"
    ]
    assert [message["content"] for message in assistant_messages] == [
        "The successful answer explains the topic."
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("rename_before_regenerate", [False, True])
async def test_regenerate_preserves_generated_or_manual_title(
    tmp_path, monkeypatch, rename_before_regenerate: bool
) -> None:
    async def tutor(_context, stream) -> None:
        await stream.content("A stable answer.", source="chat")

    async def title_stream(**_kwargs):
        yield "Generated title"

    monkeypatch.setattr("deeptutor.services.llm.stream", title_stream)
    runtime = scripted_runtime(new_store(tmp_path / f"title-{rename_before_regenerate}.db"), tutor)

    session, first = await runtime.start_turn(
        {"content": "What is stable?", "capability": "chat", "tools": []}
    )
    # The title is written after DONE by the turn's own task, so wait for that task.
    first_task = runtime._executions[first["id"]].task
    await read_turn(runtime, first["id"])
    await asyncio.wait_for(first_task, timeout=10)
    if rename_before_regenerate:
        await runtime.store.update_session_title(session["id"], "Manual title")

    _session, regenerated = await runtime.regenerate_last_turn(session["id"])
    regenerated_task = runtime._executions[regenerated["id"]].task
    regenerated_events = await read_turn(runtime, regenerated["id"])
    await asyncio.wait_for(regenerated_task, timeout=10)

    stored_session = await runtime.store.get_session(session["id"])
    assert stored_session["title"] == (
        "Manual title" if rename_before_regenerate else "Generated title"
    )
    assert not any(event["type"] == "session_meta" for event in regenerated_events)


@pytest.mark.asyncio
async def test_a_rename_while_the_title_is_being_written_is_kept(tmp_path, monkeypatch) -> None:
    async def tutor(_context, stream) -> None:
        await stream.content("A stable answer.", source="chat")

    title_requested = asyncio.Event()
    release_title = asyncio.Event()

    async def title_stream(**_kwargs):
        title_requested.set()
        await release_title.wait()
        yield "Generated title"

    monkeypatch.setattr("deeptutor.services.llm.stream", title_stream)
    runtime = scripted_runtime(new_store(tmp_path / "rename-during-title.db"), tutor)

    session, turn = await runtime.start_turn(
        {"content": "What is stable?", "capability": "chat", "tools": []}
    )
    # The page stops reading at DONE; the title is written after it, by the turn's own task.
    turn_task = runtime._executions[turn["id"]].task
    page = LiveReader(runtime, turn["id"])
    await page.until("done")
    await asyncio.wait_for(title_requested.wait(), timeout=10)
    await runtime.store.update_session_title(session["id"], "Manual title")
    release_title.set()
    events = await page.finished()
    await asyncio.wait_for(turn_task, timeout=10)

    stored_session = await runtime.store.get_session(session["id"])
    assert stored_session["title"] == "Manual title"
    assert not any(event["type"] == "session_meta" for event in events)


@pytest.mark.asyncio
async def test_edit_and_side_conversations_are_named_after_their_first_answer(
    tmp_path, monkeypatch
) -> None:
    async def tutor(_context, stream) -> None:
        await stream.content("A synthetic answer.", source="chat")

    async def title_stream(**_kwargs):
        yield "Conversation title"

    monkeypatch.setattr("deeptutor.services.llm.stream", title_stream)

    edit_store = new_store(tmp_path / "edit.db")
    edit_runtime = scripted_runtime(edit_store, tutor)
    edit_session = await edit_store.create_session()
    old_question = await edit_store.add_message(edit_session["id"], "user", "Old question")
    _session, edited = await edit_runtime.start_turn(
        {
            "content": "Edited question",
            "session_id": edit_session["id"],
            "capability": "chat",
            "tools": [],
            "parent_message_id": None,
            "edited_message_id": old_question,
        }
    )
    await read_turn(edit_runtime, edited["id"])
    assert (await edit_store.get_session(edit_session["id"]))["title"] == "Conversation title"

    side_store = new_store(tmp_path / "side.db")
    side_runtime = scripted_runtime(side_store, tutor)
    parent = await side_store.create_session()
    source = await side_store.add_message(parent["id"], "assistant", "Parent answer")
    side_session, side_turn = await side_runtime.start_turn(
        {
            "content": "Question about the parent answer",
            "capability": "chat",
            "tools": [],
            "config": {
                "selection_tutor_context": {
                    "scope": "conversation",
                    "parent_session_id": parent["id"],
                    "source_message_id": source,
                }
            },
        }
    )
    await read_turn(side_runtime, side_turn["id"])
    assert (await side_store.get_session(side_session["id"]))["title"] == "Conversation title"
