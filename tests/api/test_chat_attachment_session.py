"""Session-owned originals and evidence parse cleanup at the public route boundary."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from deeptutor.api.routers import sessions as sessions_router
from deeptutor.services.path_service import PathService
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.mark.asyncio
async def test_conversation_delete_removes_original_and_evidence_parse_state(
    tmp_path,
    monkeypatch,
) -> None:
    from deeptutor.services.rag import request_attachment_parse, session_deletion_consumer
    from deeptutor.services.session.deletion_lifecycle import compose_session_deletions
    from deeptutor.services.storage import get_attachment_store
    from deeptutor.services.storage.attachment_store import reset_attachment_store

    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.path_service.get_path_service", lambda: paths)
    monkeypatch.setattr("deeptutor.services.workspace.service.get_path_service", lambda: paths)
    reset_attachment_store()
    store = SQLiteSessionStore(tmp_path / "sessions.db")
    await store.create_session(session_id="conversation-1", title="Conversation")
    attachment_store = get_attachment_store()
    await attachment_store.put(
        session_id="conversation-1",
        attachment_id="file-1",
        filename="notes.txt",
        data=b"original",
        mime_type="text/plain",
    )
    request_attachment_parse("conversation-1", "file-1")

    monkeypatch.setattr(sessions_router, "get_session_store", lambda: store)
    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda _name: False)
    lifecycle = compose_session_deletions(store)

    result = await asyncio.wait_for(sessions_router.delete_session("conversation-1"), timeout=5)

    assert result == {"deleted": True, "session_id": "conversation-1"}
    # Duplicate deletion delivery and a delayed parse request cannot resurrect work.
    event = store.deletions.deleted_sessions().items[0]
    session_deletion_consumer(lifecycle.scope)(event)
    request_attachment_parse("conversation-1", "file-1")
    assert (
        attachment_store.resolve_path(
            session_id="conversation-1",
            attachment_id="file-1",
            filename="notes.txt",
        )
        is None
    )
    with sqlite3.connect(paths.get_parse_cache_root() / "chat_attachments.sqlite") as db:
        assert (
            db.execute(
                "SELECT * FROM attachment_parses WHERE session_id=?",
                ("conversation-1",),
            ).fetchall()
            == []
        )
        assert db.execute(
            "SELECT session_id FROM deleted_sessions WHERE session_id=?",
            ("conversation-1",),
        ).fetchone() == ("conversation-1",)
    reset_attachment_store()


@pytest.mark.asyncio
async def test_conversation_last_active_at_reads_updated_at(tmp_path, monkeypatch) -> None:
    from deeptutor.services.session import conversation_last_active_at
    import deeptutor.services.session.sqlite_store as sqlite_store_module

    store = SQLiteSessionStore(tmp_path / "sessions.db")
    await store.create_session(session_id="active", title="Active")
    await store.add_message("active", "user", "new activity")
    expected = (await store.get_session("active"))["updated_at"]
    monkeypatch.setattr(sqlite_store_module, "get_sqlite_session_store", lambda: store)

    assert conversation_last_active_at("active") == expected
    assert conversation_last_active_at("missing") is None
