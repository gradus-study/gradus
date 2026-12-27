# Modified by the Gradus project, 2026.
"""The store helpers behind a new answer, and when no new answer is started.

New answers as a page asks for them are in tests/api/test_ws_new_answer.py and test_ws_resend.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import (
    TurnRuntimeManager,
    _extract_regenerate_flag,
)


@pytest.fixture
def store(tmp_path: Path) -> SQLiteSessionStore:
    return SQLiteSessionStore(db_path=tmp_path / "regenerate.db")


# ---------------------------------------------------------------------------
# _extract_regenerate_flag
# ---------------------------------------------------------------------------


class TestExtractRegenerateFlag:
    def test_default_is_false(self) -> None:
        assert _extract_regenerate_flag({}) is False

    def test_none_config_is_false(self) -> None:
        assert _extract_regenerate_flag(None) is False

    def test_true_bool(self) -> None:
        config = {"_regenerate": True}
        assert _extract_regenerate_flag(config) is True
        assert "_regenerate" not in config  # popped

    def test_true_string(self) -> None:
        assert _extract_regenerate_flag({"_regenerate": "true"}) is True

    def test_one_string(self) -> None:
        assert _extract_regenerate_flag({"_regenerate": "1"}) is True

    def test_false_string(self) -> None:
        assert _extract_regenerate_flag({"_regenerate": "false"}) is False


# ---------------------------------------------------------------------------
# Store helpers
# ---------------------------------------------------------------------------


class TestStoreTailRollback:
    def test_delete_message_removes_only_target(self, store: SQLiteSessionStore) -> None:
        session = asyncio.run(store.create_session())
        sid = session["id"]
        m1 = asyncio.run(store.add_message(sid, role="user", content="hi"))
        m2 = asyncio.run(store.add_message(sid, role="assistant", content="hello"))

        deleted = asyncio.run(store.delete_message(m2))
        assert deleted is True

        remaining = asyncio.run(store.get_messages(sid))
        assert [m["id"] for m in remaining] == [m1]
        assert remaining[0]["role"] == "user"

    def test_delete_message_returns_false_when_missing(self, store: SQLiteSessionStore) -> None:
        assert asyncio.run(store.delete_message(99999)) is False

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
