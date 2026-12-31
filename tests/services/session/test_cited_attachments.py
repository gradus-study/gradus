"""A citation of a file the student sent names that file, live and in every later read.

Real session store, turn executor, attachment store and capability; tm-service is a localhost
stub that answers with the row shape the tutor sends today.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import json
from pathlib import Path
import sqlite3
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import attachments as attachments_router
from deeptutor.api.routers import file_preview
from deeptutor.services.rag.attachment_store import (
    NOTEBOOK_OWNER_PREFIX,
    LocalDiskAttachmentStore,
)
from deeptutor.services.rag.library_copies import SavedMaterial
from deeptutor.services.session import attachments as session_attachments
from deeptutor.services.session import cited_attachments
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.services.session.test_tm_turn_attachments import (  # noqa: F401 - fixtures
    Lesson,
    env,
    lesson,
    sent,
)
from tests.uploads import upload_id

PDF = "application/pdf"
BOOK = {
    "n": 9,
    "type": "rag",
    "title": "Synthetic Calculus",
    "kb_name": "kb-a",
    "document_id": "doc-synthetic-a",
    "page": 12,
    "chunk_id": "chunk-0001",
}


def tutor_row(attachment_id: str, n: int = 1, title: str = "指导书.pdf") -> dict[str, Any]:
    """What the tutor sends for a passage of an attachment, textbook library name included."""
    return {
        "n": n,
        "type": "rag",
        "title": title,
        "kb_name": "kb_textbooks",
        "document_id": f"attachment:{attachment_id}",
        "page": 3,
        "chunk_id": f"attachment:{attachment_id}:2:0",
    }


def test_cited_attachment_id_uses_document_id_only() -> None:
    assert cited_attachments.cited_attachment_id(
        {"document_key": "attachment:old-shape"}
    ) is None


def pdf(attachment_id: str, filename: str = "指导书.pdf") -> dict[str, Any]:
    return {
        "type": "file",
        "id": attachment_id,
        "filename": filename,
        "mime_type": PDF,
        "base64": base64.b64encode(b"%PDF-1.4 synthetic").decode(),
    }


def marked(session_id: str, attachment_id: str, n: int = 1) -> dict[str, Any]:
    row = tutor_row(attachment_id, n)
    del row["kb_name"]
    row["attachment"] = {
        "session_id": session_id,
        "attachment_id": attachment_id,
        "filename": "指导书.pdf",
        "mime_type": PDF,
    }
    return row


def rows_of(events: Any) -> list[dict[str, Any]]:
    found = []
    for event in events:
        kind = event["type"] if isinstance(event, dict) else event.type.value
        metadata = event["metadata"] if isinstance(event, dict) else event.metadata
        if kind == "sources":
            found.extend(metadata["sources"])
    return found


async def cite(lesson: Lesson, *rows: dict[str, Any], files: Any = (), **extra: Any) -> Any:  # noqa: F811
    result = await lesson.turns.send(
        lesson.sid,
        "这段在讲什么？",
        attachments=list(files),
        config={"stub_mode": "sources", "stub_sources": list(rows)},
        **extra,
    )
    assert not [e.content for e in result.events if e.type.value == "error"]
    lesson.sid = result.session_id
    return result


def stored_rows(store: SQLiteSessionStore, turn_id: str) -> list[dict[str, Any]]:
    with sqlite3.connect(store.db_path) as db:
        found = db.execute(
            "SELECT metadata_json FROM turn_events WHERE turn_id=? AND type='sources'", (turn_id,)
        ).fetchall()
    return [row for (text,) in found for row in json.loads(text)["sources"]]


def as_stored_before(store: SQLiteSessionStore, turn_id: str, rows: list[dict[str, Any]]) -> None:
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "UPDATE turn_events SET metadata_json=? WHERE turn_id=? AND type='sources'",
            (json.dumps({"sources": rows}, ensure_ascii=False), turn_id),
        )


async def every_read(lesson: Lesson, turn_id: str) -> list[list[dict[str, Any]]]:  # noqa: F811
    """The conversation, its full trace, the replayed turn and the read port."""
    store = lesson.turns.store
    [message] = [
        m
        for m in await store.get_messages(lesson.sid)
        if m["role"] == "assistant" and (m.get("trace") or {}).get("turn_id") == turn_id
    ]
    trace = await store.get_message_trace(lesson.sid, message["id"])
    return [
        rows_of(message["events"]),
        rows_of(trace["events"]),
        rows_of(await store.get_turn_events(turn_id)),
        rows_of(lesson.reader.get_turn_events(turn_id)),
    ]


def without_chunk(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k != "chunk_id"} for row in rows]


async def assert_everywhere(lesson: Lesson, turn_id: str, rows: list[dict[str, Any]]) -> None:  # noqa: F811
    preview, *full = await every_read(lesson, turn_id)
    # The bounded preview has never carried chunk ids.
    assert preview == without_chunk(rows)
    for read in full:
        assert read == rows


@pytest.mark.asyncio
async def test_a_cited_file_is_named_live_when_stored_and_when_reread(lesson: Lesson) -> None:  # noqa: F811
    result = await cite(lesson, tutor_row(upload_id("5c5c82a0")), BOOK, files=[pdf("5c5c82a0")])
    expected = [marked(lesson.sid, upload_id("5c5c82a0")), BOOK]
    assert rows_of(result.events) == expected
    assert stored_rows(lesson.turns.store, result.turn_id) == expected
    await assert_everywhere(lesson, result.turn_id, expected)


@pytest.mark.asyncio
async def test_an_old_conversation_is_marked_when_read_and_not_rewritten(lesson: Lesson) -> None:  # noqa: F811
    result = await cite(lesson, tutor_row(upload_id("5c5c82a0")), files=[pdf("5c5c82a0")])
    old = [tutor_row(upload_id("5c5c82a0")), BOOK]
    as_stored_before(lesson.turns.store, result.turn_id, old)
    await assert_everywhere(
        lesson, result.turn_id, [marked(lesson.sid, upload_id("5c5c82a0")), BOOK]
    )
    assert stored_rows(lesson.turns.store, result.turn_id) == old


@pytest.mark.asyncio
async def test_a_message_that_keeps_its_own_events_is_marked_too(lesson: Lesson) -> None:  # noqa: F811
    """Conversations from before turn events hold them on the message."""
    await cite(lesson, files=[pdf("5c5c82a0")])
    store = lesson.turns.store
    message_id = await store.add_message(
        lesson.sid,
        "assistant",
        "[1]",
        events=[{"type": "sources", "metadata": {"sources": [tutor_row(upload_id("5c5c82a0"))]}}],
    )
    [message] = [m for m in await store.get_messages(lesson.sid) if m["id"] == message_id]
    assert rows_of(message["events"]) == without_chunk([marked(lesson.sid, upload_id("5c5c82a0"))])


@pytest.mark.asyncio
async def test_a_file_of_an_earlier_version_of_the_question_is_found(lesson: Lesson) -> None:  # noqa: F811
    first = await cite(lesson, tutor_row(upload_id("old")), files=[pdf("old")])
    question = (await lesson.messages())[0]
    edited = await cite(
        lesson,
        tutor_row(upload_id("old")),
        files=[pdf("new")],
        parent_message_id=None,
        edited_message_id=question["id"],
        newest_seen_message_id=10**9,
    )
    assert rows_of(edited.events) == [marked(lesson.sid, upload_id("old"))]
    for turn in (first, edited):
        await assert_everywhere(lesson, turn.turn_id, [marked(lesson.sid, upload_id("old"))])


@pytest.mark.asyncio
async def test_a_file_of_another_conversation_never_opens_as_a_book(lesson: Lesson) -> None:  # noqa: F811
    await cite(lesson, files=[pdf("elsewhere")])
    lesson.sid = None
    result = await cite(lesson, tutor_row(upload_id("elsewhere")), files=[pdf("mine")])
    [row] = rows_of(result.events)
    assert row["attachment"] == {"missing": True}
    assert "kb_name" not in row
    assert row["title"] == "指导书.pdf"
    await assert_everywhere(lesson, result.turn_id, [row])


@pytest.mark.asyncio
async def test_a_deleted_file_is_reported_as_missing(lesson: Lesson) -> None:  # noqa: F811
    await cite(lesson, files=[pdf("5c5c82a0")])
    result = await cite(lesson, tutor_row(upload_id("5c5c82a0")))
    question, answer = (await lesson.messages())[:2]
    deleted = await lesson.turns.store.delete_turn_by_message(lesson.sid, question["id"])
    assert deleted["deleted"], answer
    [preview, *_] = await every_read(lesson, result.turn_id)
    assert preview[0]["attachment"] == {"missing": True}
    assert "kb_name" not in preview[0]
    # What was stored while the file existed is not trusted either.
    assert stored_rows(lesson.turns.store, result.turn_id)[0]["attachment"]["filename"]


@pytest.mark.asyncio
async def test_a_quoted_passage_is_not_a_file(lesson: Lesson) -> None:  # noqa: F811
    quote = {"type": "quote", "text": "引用"}
    result = await cite(lesson, tutor_row(upload_id("q1")), files=[quote])
    assert rows_of(result.events)[0]["attachment"] == {"missing": True}


@pytest.mark.asyncio
async def test_a_failed_lookup_claims_no_deletion_and_no_book(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await cite(lesson, files=[pdf("5c5c82a0")])

    def broken(*_args: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteSessionReader, "name_cited_attachments", broken)
        result = await cite(lesson, tutor_row(upload_id("5c5c82a0")), BOOK)
    row = tutor_row(upload_id("5c5c82a0"))
    del row["kb_name"]
    assert stored_rows(lesson.turns.store, result.turn_id) == [row, BOOK]
    # The next read finds it.
    await assert_everywhere(
        lesson, result.turn_id, [marked(lesson.sid, upload_id("5c5c82a0")), BOOK]
    )


@pytest.mark.asyncio
async def test_one_read_of_the_sent_files_serves_every_citation(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [tutor_row(upload_id("5c5c82a0"), n) for n in range(1, 6)]
    await cite(lesson, *rows, files=[pdf("5c5c82a0")])
    for _ in range(3):
        last = await cite(lesson, *rows)
    statements: list[str] = []
    connect = sqlite3.connect

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    parsed: list[int] = []
    read = cited_attachments.sent_files
    monkeypatch.setattr(
        cited_attachments, "sent_files", lambda records: parsed.append(1) or read(records)
    )
    monkeypatch.setattr(sqlite3, "connect", traced)
    messages = await lesson.turns.store.get_messages(lesson.sid)
    assert sum(len(rows_of(m["events"])) for m in messages) == 20
    assert parsed == [1]
    assert sum("attachments_json" in text for text in statements) == 1
    statements.clear()
    await lesson.turns.store.get_turn_events(last.turn_id)
    assert sum("attachments_json" in text for text in statements) == 1


@pytest.mark.asyncio
async def test_a_turn_that_cites_only_books_reads_no_files(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cited_attachments, "sent_files", lambda _records: pytest.fail("no file was cited")
    )
    result = await cite(lesson, BOOK, files=[pdf("5c5c82a0")])
    assert rows_of(result.events) == [BOOK]
    await assert_everywhere(lesson, result.turn_id, [BOOK])


@pytest.fixture
def files_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    files = LocalDiskAttachmentStore(tmp_path / "attachments")
    store = SQLiteSessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(session_attachments, "get_attachment_store", lambda: files)
    monkeypatch.setattr(
        attachments_router,
        "resolve_attachment_original",
        lambda session_id, attachment_id, filename: files.resolve_path(
            session_id=session_id, attachment_id=attachment_id, filename=filename
        ),
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_store.get_attachment_store", lambda: files
    )
    monkeypatch.setattr(
        "deeptutor.services.session.sqlite_store.get_sqlite_session_store", lambda: store
    )
    monkeypatch.setattr(file_preview, "_cache_dir", lambda: tmp_path / "cache")

    async def render(_data: bytes, _filename: str, _cache_dir: Path) -> bytes:
        return b"%PDF-1.7\npreview"

    monkeypatch.setattr(file_preview, "render_office_pdf", render)
    app = FastAPI()
    app.include_router(attachments_router.router, prefix="/files/attachments")
    app.include_router(file_preview.router, prefix="/api/file-preview")

    class Api:
        def __init__(self) -> None:
            self.store = store
            self.client = TestClient(app)

        async def put(
            self,
            owner: str,
            attachment_id: str = "a1",
            filename: str = "slides.pptx",
        ) -> None:
            await files.put(
                session_id=owner,
                attachment_id=attachment_id,
                filename=filename,
                data=b"office",
                mime_type="",
            )

        def statuses(self, owner: str) -> tuple[int, int]:
            """The original and its PDF preview."""
            url = f"/files/attachments/{owner}/a1/slides.pptx"
            return (
                self.client.get(url).status_code,
                self.client.get("/api/file-preview/pdf", params={"source": url}).status_code,
            )

    return Api()


@pytest.mark.asyncio
async def test_a_file_opens_only_while_its_conversation_exists(files_api: Any) -> None:
    await files_api.store.create_session(session_id="lesson-1")
    await files_api.put("lesson-1")
    assert files_api.statuses("lesson-1") == (200, 200)

    with files_api.store._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='lesson-1'")
    assert files_api.statuses("lesson-1") == (404, 404)
    await files_api.store.restore_session("lesson-1")
    assert files_api.statuses("lesson-1") == (200, 200)

    # The stored bytes may outlive the conversation until cleanup runs.
    await files_api.store.delete_session("lesson-1")
    assert files_api.statuses("lesson-1") == (404, 404)


@pytest.mark.asyncio
async def test_a_file_of_someone_elses_conversation_does_not_open(files_api: Any) -> None:
    """One shared attachment directory can be configured; the account's own store decides."""
    await files_api.put("not-mine")
    assert files_api.statuses("not-mine") == (404, 404)


@pytest.mark.asyncio
async def test_question_notebook_pictures_have_no_conversation(files_api: Any) -> None:
    owner = f"{NOTEBOOK_OWNER_PREFIX}0123456789abcdef01234567"
    await files_api.put(owner)
    assert files_api.statuses(owner) == (200, 200)


def test_attachment_visibility_accepts_notebook_and_open_conversations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        session_attachments,
        "get_attachment_store",
        lambda: None,
    )
    assert session_attachments.attachments_open(f"{NOTEBOOK_OWNER_PREFIX}synthetic") is True

    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_is_open",
        lambda session_id: session_id == "open-session",
    )
    assert session_attachments.attachments_open("open-session") is True
    assert session_attachments.attachments_open("closed-session") is False


@pytest.mark.asyncio
async def test_a_part_of_the_original_can_be_requested(files_api: Any) -> None:
    """The reader asks for one byte to learn whether the file still exists."""
    await files_api.store.create_session(session_id="lesson-1")
    await files_api.put("lesson-1")
    response = files_api.client.get(
        "/files/attachments/lesson-1/a1/slides.pptx", headers={"Range": "bytes=0-0"}
    )
    assert (response.status_code, response.content) == (206, b"o")


@pytest.mark.asyncio
async def test_a_deleted_conversation_neither_parses_nor_saves_its_files(
    files_api: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    from types import SimpleNamespace

    from deeptutor.services.path_service import PathService
    from deeptutor.services.rag import submit_attachment_parse

    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)

    async def get_turn(_turn_id: str) -> dict[str, str]:
        return {"session_id": "lesson-1"}

    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader",
        lambda: SimpleNamespace(get_turn=get_turn),
    )

    async def save(*_args: Any, **_kwargs: Any) -> SavedMaterial:
        return SavedMaterial("account:u:kb:notes", "conversation/notes.txt")

    monkeypatch.setattr("deeptutor.services.rag.save_for_student", save)
    await files_api.store.create_session(session_id="lesson-1")
    await files_api.put("lesson-1", "a2", "notes.txt")
    parsed = await submit_attachment_parse(
        "lesson-1", "a2", filename="notes.txt", content=b"Resonance", media_type="text/plain"
    )
    assert parsed is not None and parsed["state"] == "parsed"

    def statuses() -> tuple[int, int, int]:
        url = "/files/attachments/lesson-1/a2"
        retry = {"request_id": "again", "retry_of": parsed["request_id"], "turn_id": "t"}
        return (
            files_api.client.get(f"{url}/parse").status_code,
            files_api.client.post(f"{url}/parse/retry", json=retry).status_code,
            files_api.client.post(f"{url}/save").status_code,
        )

    # A file that was read completely has nothing to retry.
    assert statuses() == (200, 409, 200)
    with files_api.store._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='lesson-1'")
    assert statuses() == (404, 404, 200)
    await files_api.store.restore_session("lesson-1")
    assert statuses() == (200, 409, 200)
