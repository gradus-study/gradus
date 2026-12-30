"""Session-owned originals and evidence parse cleanup at the public route boundary."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from contextlib import closing
import sqlite3

import pytest

from deeptutor.access.account import account_context
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag import request_attachment_parse, session_deletion_consumer
from deeptutor.services.rag.attachment_store import get_attachment_store
from deeptutor.services.session import conversation_last_active_at, get_session_store
from deeptutor.services.session.events import SessionDeleted
from tests._support.lessons import Pages

pytestmark = pytest.mark.usefixtures("library_search")


@pytest.fixture
def student(make_user):
    user = make_user("student")
    with account_context(user.id):
        yield user


@pytest.mark.asyncio
async def test_conversation_delete_removes_original_and_evidence_parse_state(student) -> None:
    store = get_session_store()
    await store.create_session(session_id="conversation-1", title="Conversation")
    attachment_store = get_attachment_store()
    file = {"session_id": "conversation-1", "attachment_id": "file-1", "filename": "notes.txt"}
    await attachment_store.put(**file, data=b"original", mime_type="text/plain")
    request_attachment_parse("conversation-1", "file-1")
    assert attachment_store.resolve_path(**file).read_bytes() == b"original"
    records = get_path_service().get_parse_cache_root() / "chat_attachments.sqlite"

    def rows(statement: str) -> list[tuple]:
        with closing(sqlite3.connect(records)) as db:
            return db.execute(statement).fetchall()

    parses = "SELECT session_id, attachment_id FROM attachment_parses"
    assert rows(parses) == [("conversation-1", "file-1")]

    async with asyncio.timeout(30):
        result = await Pages(student.id).ok("DELETE", "/sessions/conversation-1")

    assert result == {"deleted": True, "session_id": "conversation-1"}
    assert rows(parses) == []
    # Duplicate deletion delivery and a delayed parse request cannot resurrect work.
    with closing(sqlite3.connect(store.db_path)) as db:
        row = db.execute(
            "SELECT event_id, user_id, workspace_id, session_id, occurred_at "
            "FROM session_deletion_outbox WHERE session_id='conversation-1'"
        ).fetchone()
    assert row is not None
    event = SessionDeleted(*row)
    session_deletion_consumer(store.deletions.scope)(event)
    request_attachment_parse("conversation-1", "file-1")
    assert attachment_store.resolve_path(**file) is None
    assert rows(parses) == []
    assert rows("SELECT session_id FROM deleted_sessions") == [("conversation-1",)]


@pytest.mark.asyncio
async def test_conversation_last_active_at_reads_updated_at(student) -> None:
    store = get_session_store()
    await store.create_session(session_id="active", title="Active")
    created = conversation_last_active_at("active")
    await store.add_message("active", "user", "new activity")
    expected = (await store.get_session("active"))["updated_at"]

    assert conversation_last_active_at("active") == expected > created
    assert conversation_last_active_at("missing") is None
