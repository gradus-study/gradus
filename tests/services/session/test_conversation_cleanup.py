"""One shared cleanup behind every chat-deletion entry point; turns abandon their cards."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest


@pytest.fixture
def effects(monkeypatch: pytest.MonkeyPatch, tmp_path) -> dict[str, list[Any]]:
    log: dict[str, list[Any]] = {"detach": [], "attachments": [], "abandon": []}

    from deeptutor.learning.session_cleanup import AcademicSessionCleanup
    from deeptutor.learning.storage import LearningStore

    learning = LearningStore(tmp_path / "learning")
    detach = learning.detach_session

    def record_detach(session_id, **kwargs):
        log["detach"].append(session_id)
        return detach(session_id, **kwargs)

    def abandon(session_id, turn_ids):
        log["abandon"].append((session_id, list(turn_ids)))
        return []

    monkeypatch.setattr(learning, "detach_session", record_detach)
    monkeypatch.setattr(learning, "abandon_session_interactions", abandon)
    monkeypatch.setattr(
        LearningStore,
        "abandon_session_interactions",
        lambda _self, session_id, turn_ids: abandon(session_id, turn_ids),
    )

    class FakeAttachments:
        async def delete_session(self, session_id: str) -> None:
            log["attachments"].append(session_id)

        def delete_session_sync(self, session_id: str) -> None:
            log["attachments"].append(session_id)

        def session_references(self, **_kwargs):
            return ()

    monkeypatch.setattr(
        "deeptutor.learning.service.session_deletion_consumer",
        lambda scope: AcademicSessionCleanup(scope, lambda: learning),
    )
    monkeypatch.setattr(
        "deeptutor.services.storage.attachment_store.get_attachment_store",
        lambda: FakeAttachments(),
    )
    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda name: name == "mastery")
    return log


class _Sessions:
    def __init__(self, tmp_path):
        from deeptutor.services.session.deletion_lifecycle import compose_session_deletions
        from deeptutor.services.session.sqlite_store import SQLiteSessionStore

        self.store = SQLiteSessionStore(tmp_path / "sessions.db")
        compose_session_deletions(self.store)

    async def delete_session(self, sid: str, *, operation="delete") -> bool:
        self.store._create_session_sync(session_id=sid)
        return await self.store.delete_session(sid, operation=operation)

    async def list_active_turns(self, _sid: str) -> list[dict[str, Any]]:
        return []


def _assert_full_cleanup(log: dict[str, list[Any]], sid: str) -> None:
    assert log["detach"] == [sid]
    assert log["attachments"] == [sid]


def test_application_service_delete_runs_the_full_cleanup(
    monkeypatch: pytest.MonkeyPatch, effects: dict[str, list[Any]], tmp_path
) -> None:
    from deeptutor.app.service import TurnApplicationService

    service = TurnApplicationService.__new__(TurnApplicationService)
    monkeypatch.setattr(service, "_resolve", lambda: (_Sessions(tmp_path), None), raising=False)
    assert asyncio.run(service.delete_session("s1")) is True
    _assert_full_cleanup(effects, "s1")


def test_sessions_router_cleanup_runs_the_full_cleanup(
    monkeypatch: pytest.MonkeyPatch, effects: dict[str, list[Any]], tmp_path
) -> None:
    from deeptutor.api.routers import sessions

    store = _Sessions(tmp_path)
    store.store._create_session_sync(session_id="s2")
    monkeypatch.setattr(sessions, "get_session_store", lambda: store.store)
    asyncio.run(sessions.delete_session("s2"))
    assert effects["detach"] == ["s2"]
    assert effects["attachments"] == ["s2"]


def test_abandon_turn_cards_passes_only_real_turn_ids(effects: dict[str, list[Any]]) -> None:
    from deeptutor.services.session.conversation_cleanup import ConversationCleanup

    asyncio.run(ConversationCleanup.abandon_turn_cards("s4", [None, "", "t1", "t2"]))
    asyncio.run(ConversationCleanup.abandon_turn_cards("s4", [None]))
    assert effects["abandon"] == [("s4", ["t1", "t2"])]


def test_deleting_one_message_abandons_the_card_its_turn_posed(
    monkeypatch: pytest.MonkeyPatch, effects: dict[str, list[Any]], tmp_path
) -> None:
    from deeptutor.api.routers import sessions

    from deeptutor.learning.application import LearningApplication
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    def abandon(_self, session_id, turn_ids, **_kwargs):
        effects["abandon"].append((session_id, list(turn_ids)))
        return []

    monkeypatch.setattr(LearningApplication, "_abandon", abandon)
    store = SQLiteSessionStore(tmp_path / "turns.db")
    store._create_session_sync(session_id="s5")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO turns (id,session_id,capability,status,created_at,updated_at) "
            "VALUES ('turn-9','s5','chat','completed',0,0)"
        )
    message_id = asyncio.run(
        store.add_message("s5", "user", "hello", metadata={"turn_id": "turn-9"})
    )
    monkeypatch.setattr(sessions, "get_sqlite_session_store", lambda: store)
    monkeypatch.setattr(
        sessions,
        "get_attachment_store",
        lambda: SimpleNamespace(delete_attachment=lambda *_a: None),
    )
    asyncio.run(sessions.delete_turn_by_message("s5", message_id))
    assert effects["abandon"] == [("s5", ["turn-9"])]
