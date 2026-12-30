# Modified by the Gradus project, 2026.
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import pytest

from deeptutor.api.routers import sessions as router
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.mark.asyncio
async def test_delete_removes_conversation_descendants_and_messages(
    tmp_path, monkeypatch, library_search
):
    from deeptutor.learning.models import LearningProgress
    from deeptutor.learning.session_cleanup import AcademicSessionCleanup
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.rag import owned_document
    from deeptutor.services.rag.attachment_store import get_attachment_store
    from deeptutor.services.session.deletion_lifecycle import compose_session_deletions

    store = SQLiteSessionStore(tmp_path / "sessions.db")
    attachment_store = get_attachment_store()
    originals = {}
    for sid, parent in (("root", ""), ("child", "root"), ("grandchild", "child"), ("other", "")):
        await store.create_session(session_id=sid, title=sid)
        await store.add_message(sid, "user", "private conversation")
        await store.update_session_preferences(sid, {"parent_session_id": parent, "archived": True})
        await attachment_store.put(
            session_id=sid,
            attachment_id=f"attachment-{sid}",
            filename="notes.txt",
            data=f"synthetic attachment for {sid}".encode(),
        )
        originals[sid] = attachment_store.resolve_path(
            session_id=sid,
            attachment_id=f"attachment-{sid}",
            filename="notes.txt",
        )
    monkeypatch.setattr(router, "get_session_store", lambda: store)
    learning = LearningStore(tmp_path / "learning")
    for sid in ("root", "child", "grandchild", "other"):
        learning.save(LearningProgress(book_id=sid))
    monkeypatch.setattr(
        "deeptutor.learning.service.session_deletion_consumer",
        lambda scope: AcademicSessionCleanup(scope, lambda: learning),
    )
    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda _name: True)
    compose_session_deletions(store)
    turns = SimpleNamespace(cancel_turn_and_wait=AsyncMock(return_value=True))
    monkeypatch.setattr(router, "_turn_application_service", lambda: turns)
    monkeypatch.setattr(
        store, "list_active_turns", AsyncMock(side_effect=lambda sid: [{"id": f"turn-{sid}"}])
    )

    result = await router.delete_session("root")

    assert result == {"deleted": True, "session_id": "root"}
    for sid in ("root", "child", "grandchild"):
        assert await store.get_session(sid) is None
        assert await store.get_messages(sid) == []
        assert await store.restore_session(sid) is False
        assert not originals[sid].exists()
        assert (
            attachment_store.resolve_path(
                session_id=sid,
                attachment_id=f"attachment-{sid}",
                filename="notes.txt",
            )
            is None
        )
        assert owned_document(sid, f"attachment-{sid}") is None
        assert not learning.exists(sid)
    turns.cancel_turn_and_wait.assert_any_await(f"turn-{sid}")
    assert await store.get_session("other") is not None
    assert originals["other"].is_file()
    assert owned_document("other", "attachment-other") is not None
    assert learning.exists("other")
    assert len(await store.get_messages("other")) == 1
    assert await store.list_deleted_sessions() == []


@pytest.mark.asyncio
async def test_missing_or_unowned_session_has_no_deletion_side_effects(monkeypatch):
    store = SimpleNamespace(get_session=AsyncMock(return_value=None), delete_session=AsyncMock())
    monkeypatch.setattr(router, "get_session_store", lambda: store)
    with pytest.raises(HTTPException) as exc:
        await router.delete_session("missing")
    assert exc.value.status_code == 404
    store.delete_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_keeps_session_when_turn_cancellation_times_out(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "sessions.db")
    await store.create_session(session_id="busy", title="Busy")
    await store.begin_turn("busy", "mastery_path", turn_id="waiting-turn")
    await store.update_turn_status("waiting-turn", "waiting_input")
    monkeypatch.setattr(router, "get_session_store", lambda: store)
    turns = SimpleNamespace(cancel_turn_and_wait=AsyncMock(return_value=False))
    monkeypatch.setattr(router, "_turn_application_service", lambda: turns)

    with pytest.raises(HTTPException) as exc:
        await router.delete_session("busy")

    assert exc.value.status_code == 409
    assert await store.get_session("busy") is not None
    assert await store.get_turn("waiting-turn") is not None


@pytest.mark.asyncio
async def test_legacy_deleted_chats_migrate_to_archive_without_data_loss(tmp_path):
    path = tmp_path / "sessions.db"
    store = SQLiteSessionStore(path)
    await store.create_session(session_id="legacy", title="Keep me")
    await store.update_session_preferences("legacy", {"pinned": True})
    await store.add_message("legacy", "user", "Keep this message")
    before = await store.get_session("legacy")
    with store._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='legacy'")

    store = SQLiteSessionStore(path)
    restored = await store.get_session("legacy")
    assert restored["preferences"]["archived"] is True
    assert restored["preferences"]["pinned"] is True
    assert restored["updated_at"] == before["updated_at"]
    assert (await store.get_messages("legacy"))[0]["content"] == "Keep this message"
    assert await store.list_deleted_sessions() == []
    assert await store.migrate_workspace_preferences() == 0
