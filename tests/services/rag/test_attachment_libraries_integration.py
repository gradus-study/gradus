# MIT-licensed project file (not derived from DeepTutor sources).
"""Integration tests covering library-backed attachments, routers, and recovery edge cases."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import types
import unittest.mock

from fastapi import HTTPException
import httpx
import pytest

from deeptutor.access.account import account_context
from deeptutor.services.rag.attachment_libraries import (
    AttachmentLibraryStore,
    UnsentQuotaExceeded,
    _default_service_mover,
    _default_service_remover,
    _run_maybe_async,
    conversation_library_id,
    current_attachment_library_store,
    my_materials_library_id,
    unsent_library_id,
)
from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchServiceError,
)


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.asyncio
async def test_service_mover_remover_and_run_maybe_async(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        if request.url.path.endswith("/move_document"):
            return httpx.Response(
                200,
                json={
                    "schema_version": "lib.move_document.v1",
                    "document_key": body["document_key"],
                    "source_library_id": body["source_library_id"],
                    "target_library_id": body["target_library_id"],
                    "moved": True,
                    "passage_count": 4,
                },
            )
        return httpx.Response(
            200,
            json={
                "schema_version": "lib.remove_document.v1",
                "removed": True,
                "passage_count": 0,
            },
        )

    client = LibrarySearchClient("http://svc.local", "tok", transport=httpx.MockTransport(handler))
    monkeypatch.setattr("deeptutor.services.rag.library_search_client.from_env", lambda: client)

    mover = _default_service_mover()
    remover = _default_service_remover()
    assert await mover("src", "dst", "doc-1") == 4
    await remover("dst", None)
    await remover("dst", "doc-1")
    assert [path for path, _ in calls] == [
        "/internal/lib/move_document",
        "/internal/lib/remove_document",
        "/internal/lib/remove_document",
    ]

    async def _coro() -> str:
        return "ok"

    # Calling _run_maybe_async on an awaitable inside a running loop must raise.
    pending = _coro()
    try:
        with pytest.raises(RuntimeError, match="Cannot block"):
            _run_maybe_async(pending)
    finally:
        pending.close()
    assert _run_maybe_async("plain") == "plain"


def test_run_maybe_async_executes_coroutine_outside_loop() -> None:
    async def _coro() -> int:
        return 7

    assert _run_maybe_async(_coro()) == 7


@pytest.mark.asyncio
async def test_move_document_async_failures_compensation_and_tombstone_drain(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    moved: list[tuple[str, str, str]] = []
    removed: list[tuple[str, str | None]] = []
    fail_remove = True
    fail_forward = False

    async def mover(src: str, dst: str, key: str) -> int:
        moved.append((src, dst, key))
        if fail_forward and dst.startswith("conv-"):
            raise LibrarySearchServiceError("timeout", code="timeout", status_code=504)
        return 1

    async def remover(lib_id: str, key: str | None) -> None:
        removed.append((lib_id, key))
        if fail_remove:
            raise RuntimeError("remote remover down")

    store = AttachmentLibraryStore(tmp_path, mover=mover, remover=remover, clock=clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-a",
        filename="a.pdf",
        data=b"%PDF-a",
        mime_type="application/pdf",
    )
    target_lib = conversation_library_id("alice", "s-a")

    # Forward remote failure attempts compensation and clears pending move.
    fail_forward = True
    with pytest.raises(LibrarySearchServiceError):
        await store.move_document_async(
            "doc-a",
            uploaded.library_id,
            target_lib,
            target_kind="conversation_attachment",
            owner_id="alice",
            session_id="s-a",
        )
    assert moved == [
        (uploaded.library_id, target_lib, "doc-a"),
        (target_lib, uploaded.library_id, "doc-a"),
    ]

    # Local failure after service move compensates and drains tombstoned source async.
    fail_forward = False
    moved.clear()
    sent = await store.move_document_async(
        "doc-a",
        uploaded.library_id,
        target_lib,
        target_kind="conversation_attachment",
        owner_id="alice",
        session_id="s-a",
    )

    def tombstone_and_fail(stage: str) -> None:
        if stage == "service_moved":
            with store._connect() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO deleted_libraries (library_id, deleted_at) VALUES (?, ?)",
                    (target_lib, clock()),
                )
            raise RuntimeError("service stage boom")

    with pytest.raises(RuntimeError, match="service stage boom"):
        await store.move_document_async(
            "doc-a",
            target_lib,
            my_materials_library_id("alice"),
            target_kind="my_materials",
            owner_id="alice",
            session_id="s-a",
            stage_hook=tombstone_and_fail,
        )
    # Remote removal failed, so it stays queued until retry succeeds.
    assert not sent.storage_path.exists()
    fail_remove = False
    assert await store._drain_pending_remote_removals_async() == 1
    assert await store._drain_pending_remote_removals_async() == 0

    # Sync drain handles exception cleanly as well.
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_remote_removals (library_id, document_key, created_at) "
            "VALUES (?, ?, ?)",
            ("lib-x", "doc-x", clock()),
        )

    def sync_remover(lib_id: str, key: str | None) -> None:
        removed.append((lib_id, key))
        if fail_remove:
            raise RuntimeError("remote remover down")

    store._remover = sync_remover
    fail_remove = True
    assert store._drain_pending_remote_removals_sync() == 0
    fail_remove = False
    assert store._drain_pending_remote_removals_sync() == 1


@pytest.mark.asyncio
async def test_move_document_async_before_commit_failure_and_compensate_error(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    fail_comp = True

    async def mover(src: str, dst: str, key: str) -> int:
        if fail_comp and dst.startswith("unsent-"):
            raise RuntimeError("comp boom")
        return 1

    store = AttachmentLibraryStore(tmp_path, mover=mover, clock=clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-ac",
        filename="ac.pdf",
        data=b"%PDF-ac",
        mime_type="application/pdf",
    )
    target_lib = conversation_library_id("alice", "s-ac")

    def boom(stage: str) -> None:
        if stage == "before_commit":
            raise RuntimeError("commit boom")

    with pytest.raises(RuntimeError, match="commit boom"):
        await store.move_document_async(
            "doc-ac",
            uploaded.library_id,
            target_lib,
            target_kind="conversation_attachment",
            owner_id="alice",
            session_id="s-ac",
            stage_hook=boom,
        )
    # Compensation failed, so pending_moves row stays for recovery.
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pending_moves WHERE document_key='doc-ac'"
            ).fetchone()[0]
            == 1
        )
    # Recover after advancing past lease and allowing compensation.
    fail_comp = False
    clock.advance(61)
    assert await asyncio.to_thread(store.recover_pending_operations) == 1


def test_fk_migration_rebuild_and_recovery_edge_cases(tmp_path: Path, monkeypatch) -> None:
    # Build a pre-upgrade DB with NO ACTION FK on extracted_texts and missing columns.
    db_path = tmp_path / "attachment_libraries.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE libraries ("
        "library_id TEXT PRIMARY KEY, kind TEXT NOT NULL, owner_id TEXT NOT NULL, "
        "access_list TEXT NOT NULL, session_id TEXT, workspace_id TEXT NOT NULL DEFAULT '', "
        "created_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE documents ("
        "document_key TEXT PRIMARY KEY, library_id TEXT NOT NULL, owner_id TEXT NOT NULL, "
        "filename TEXT NOT NULL, mime_type TEXT NOT NULL, size_bytes INTEGER NOT NULL, "
        "sha256 TEXT NOT NULL, vector_enabled INTEGER NOT NULL, origin_session_id TEXT, "
        "source_library_id TEXT, storage_path TEXT NOT NULL, created_at REAL NOT NULL, "
        "expires_at REAL)"
    )
    conn.execute(
        "CREATE TABLE extracted_texts ("
        "document_key TEXT NOT NULL, page_index INTEGER NOT NULL, text TEXT NOT NULL, "
        "PRIMARY KEY (document_key, page_index), "
        "FOREIGN KEY (document_key) REFERENCES documents(document_key))"
    )
    conn.execute(
        "CREATE TABLE pending_moves ("
        "document_key TEXT PRIMARY KEY, source_library_id TEXT NOT NULL, "
        "target_library_id TEXT NOT NULL, source_path TEXT NOT NULL, target_path TEXT NOT NULL, "
        "target_kind TEXT NOT NULL, owner_id TEXT NOT NULL, origin_session_id TEXT, "
        "origin_workspace_id TEXT NOT NULL DEFAULT '', expires_at REAL, state TEXT NOT NULL, "
        "created_at REAL NOT NULL)"
    )
    conn.execute("INSERT INTO libraries VALUES ('unsent-u', 'unsent', 'u', '[\"u\"]', NULL, '', 1)")
    conn.execute(
        "INSERT INTO documents VALUES ('d1', 'unsent-u', 'u', 'a.txt', 'text/plain', 1, 'h', 0, "
        "NULL, NULL, ?, 1, NULL)",
        (str(tmp_path / "missing"),),
    )
    conn.execute("INSERT INTO extracted_texts VALUES ('d1', 0, 'hello')")
    conn.commit()
    conn.close()

    clock = _FakeClock()
    store = AttachmentLibraryStore(tmp_path, clock=clock)
    with store._connect() as c:
        fks = c.execute("PRAGMA foreign_key_list(extracted_texts)").fetchall()
        assert any(str(row[6]).upper() == "CASCADE" for row in fks)
        assert c.execute("SELECT text FROM extracted_texts WHERE document_key='d1'").fetchone() == (
            "hello",
        )

    # put_unsent via source_path with cross-device fallback (EXDEV -> copyfile).
    src = tmp_path / "upload.bin"
    src.write_bytes(b"hello-source")
    orig_link = os.link

    def _exdev(s, d):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", _exdev)
    doc = store.put_unsent(
        owner_id="alice",
        document_key="doc-sp",
        filename="upload.bin",
        mime_type="application/octet-stream",
        source_path=src,
    )
    monkeypatch.setattr(os, "link", orig_link)
    assert doc.storage_path.read_bytes() == b"hello-source"

    # Pending unlink OSError keeps row pending.
    blocked = tmp_path / "blocked.tmp"
    blocked.write_bytes(b"x")
    with store._connect() as c:
        c.execute(
            "INSERT INTO pending_unlinks (path, created_at) VALUES (?, ?)", (str(blocked), clock())
        )
    orig_unlink = Path.unlink

    def _fail_unlink(self, *args, **kwargs):
        if self == blocked:
            raise OSError("busy")
        return orig_unlink(self, *args, **kwargs)

    with unittest.mock.patch.object(Path, "unlink", _fail_unlink):
        assert store._drain_pending_unlinks() == 0
    assert store._drain_pending_unlinks() == 1

    # Recovery skips missing-both files row and retains pending_moves.
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-missboth",
        filename="mb.pdf",
        data=b"%PDF-mb",
        mime_type="application/pdf",
    )
    uploaded.storage_path.unlink()
    with store._connect() as c:
        c.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, lease_until, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-missboth",
                "m-mb",
                uploaded.library_id,
                conversation_library_id("alice", "s-mb"),
                str(uploaded.storage_path),
                str(tmp_path / "never-created.pdf"),
                "conversation_attachment",
                "alice",
                "s-mb",
                "",
                None,
                1,
                0,
                clock() - 10,
                "prepared",
                clock(),
            ),
        )
    assert store.recover_pending_operations() == 0

    # Unsent quota exceeded rolls back cleanly.
    small = AttachmentLibraryStore(tmp_path, clock=clock, max_unsent_bytes=2)
    with pytest.raises(UnsentQuotaExceeded):
        small.put_unsent(owner_id="alice", document_key="doc-bigq", filename="q.txt", data=b"123")


def test_attachment_source_reads_and_denies_library_texts(tmp_path: Path, monkeypatch, make_user):
    from deeptutor.services.rag.attachment_source import AttachmentParse, attachment_page_texts

    user = make_user("src-owner", role="user")
    other = make_user("src-other", role="user")
    store = AttachmentLibraryStore(tmp_path)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_libraries.current_attachment_library_store",
        lambda root=None: store,
    )
    store.put_unsent(
        owner_id=user.id,
        document_key="doc-src",
        filename="s.pdf",
        data=b"%PDF-s",
        mime_type="application/pdf",
    )
    store.send_unsent_to_conversation(
        owner_id=user.id, document_key="doc-src", session_id="s-src", workspace_id=""
    )
    store.replace_extracted_texts("doc-src", {0: "page zero text"}, generation=1)
    parse = AttachmentParse(state="parsed", page_count=1, request_id="r1")

    with account_context(user.id):
        assert attachment_page_texts("s-src", "doc-src", parse) == ["page zero text"]
        assert attachment_page_texts("wrong-session", "doc-src", parse) == [None]
    with account_context(other.id):
        assert attachment_page_texts("s-src", "doc-src", parse) == [None]


@pytest.mark.asyncio
async def test_uploads_attachments_and_file_preview_routers_library_paths(
    tmp_path: Path, monkeypatch, make_user
):
    from deeptutor.api.routers import attachments as attachments_router
    from deeptutor.api.routers import file_preview as preview_router
    from deeptutor.api.routers import uploads as uploads_router

    user = make_user("http-owner", role="user")
    other = make_user("http-other", role="user")
    store = AttachmentLibraryStore(tmp_path)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_libraries.current_attachment_library_store",
        lambda root=None: store,
    )
    store.put_unsent(
        owner_id=user.id,
        document_key="up-lib-only",
        filename="only.pdf",
        data=b"%PDF-only",
        mime_type="application/pdf",
    )

    class _EmptyUnsent:
        @classmethod
        def of_account(cls):
            return cls()

        def get(self, _uid: str):
            return None

        def remove(self, _uid: str):
            return None

    monkeypatch.setattr(uploads_router, "UnsentUploads", _EmptyUnsent)
    monkeypatch.setattr("deeptutor.services.session.unsent_uploads.UnsentUploads", _EmptyUnsent)

    # Recovered library-only unsent upload is readable by owner, denied to other account.
    with account_context(user.id):
        meta, path = await uploads_router._find("up-lib-only")
        assert meta.upload_id == "up-lib-only"
        assert path.is_file()
        prev_path, prev_name = preview_router._resolve_authorized_file(
            "/files/uploads/up-lib-only/content", {}
        )
        assert prev_path == path
        assert prev_name == "only.pdf"
    with account_context(other.id):
        with pytest.raises(HTTPException) as exc:
            await uploads_router._find("up-lib-only")
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            preview_router._resolve_authorized_file("/files/uploads/up-lib-only/content", {})
        assert exc.value.status_code == 404

    # Send -> move to My Materials -> delete conversation -> reopen via attachments & preview.
    sent = store.send_unsent_to_conversation(
        owner_id=user.id, document_key="up-lib-only", session_id="s-http-del", workspace_id=""
    )
    kept = store.move_to_my_materials(
        owner_id=user.id, document_key="up-lib-only", session_id="s-http-del", workspace_id=""
    )
    store.delete_conversation_library(user.id, "s-http-del", workspace_id="")

    with account_context(user.id):
        resolved = await attachments_router._stored_file("s-http-del", "up-lib-only", "only.pdf")
        assert resolved == kept.storage_path
        p_path, _p_name = preview_router._resolve_authorized_file(
            "/files/attachments/s-http-del/up-lib-only/only.pdf", {}
        )
        assert p_path == kept.storage_path
    with account_context(other.id):
        with pytest.raises(HTTPException) as exc:
            await attachments_router._stored_file("s-http-del", "up-lib-only", "only.pdf")
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            preview_router._resolve_authorized_file(
                "/files/attachments/s-http-del/up-lib-only/only.pdf", {}
            )
        assert exc.value.status_code == 404

    # Delete unsent upload endpoint removes library document.
    store.put_unsent(
        owner_id=user.id,
        document_key="up-del-btn",
        filename="del.txt",
        data=b"bye",
        mime_type="text/plain",
    )
    with account_context(user.id):
        resp = await uploads_router.delete_upload("up-del-btn")
        assert resp.status_code == 204
    assert store.has_document("up-del-btn") is False
    assert sent.storage_path != kept.storage_path


@pytest.mark.asyncio
async def test_message_files_library_resend_rollback_and_pending_restore(
    tmp_path: Path, monkeypatch, make_user
):
    from deeptutor.services.session.message_files import (
        MessageFiles,
        _library_unsent,
        _library_unsent_path,
    )

    user = make_user("mf-owner", role="user")
    store = AttachmentLibraryStore(tmp_path)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_libraries.current_attachment_library_store",
        lambda root=None: store,
    )
    store.put_unsent(
        owner_id=user.id,
        document_key="mf-doc-1",
        filename="one.pdf",
        data=b"%PDF-1",
        mime_type="application/pdf",
    )
    store.put_unsent(
        owner_id=user.id,
        document_key="mf-doc-2",
        filename="two.pdf",
        data=b"%PDF-2",
        mime_type="application/pdf",
    )

    class _LegacyStore:
        def __init__(self, base: Path) -> None:
            self.base = base
            self.returned: list[str] = []

        def get(self, _uid: str):
            return None

        def place(self, *, session_id: str, attachment_id: str, filename: str):
            target = self.base / session_id / f"{attachment_id}_{filename}"
            return target, f"/files/attachments/{session_id}/{attachment_id}/{filename}"

        def claim(self, destinations: dict[str, Path]) -> list[str]:
            return list(destinations.keys())

        def give_back(self, claimed) -> None:
            self.returned.extend(u.upload_id for u, _p in claimed)

        def find(self, *, session_id: str, attachment_id: str):
            return None

    legacy_store = _LegacyStore(tmp_path / "legacy")
    monkeypatch.setattr(
        "deeptutor.services.session.message_files.UnsentUploads.of_account",
        lambda: legacy_store,
    )
    monkeypatch.setattr(
        "deeptutor.services.storage.get_attachment_store",
        lambda: legacy_store,
    )

    class _SessionStore:
        async def sent_attachments(self, _sid: str):
            return {}

    with account_context(user.id):
        assert _library_unsent("mf-doc-1") is not None
        assert _library_unsent_path("mf-doc-1") is not None
        mf = await MessageFiles.resolve(
            _SessionStore(),
            "s-mf",
            [{"type": "upload", "upload_id": "mf-doc-1"}],
        )
        await mf.take("s-mf")
        assert store.get_document("mf-doc-1", user.id).library_id == conversation_library_id(
            user.id, "s-mf"
        )
        # Normal give_back returns doc to unsent library.
        await mf.give_back(_SessionStore(), "s-mf")
        assert store.get_document("mf-doc-1", user.id).library_id == unsent_library_id(user.id)

        # Failed restore_to_unsent schedules a durable pending_restores entry.
        mf2 = await MessageFiles.resolve(
            _SessionStore(),
            "s-mf2",
            [
                {"type": "upload", "upload_id": "mf-doc-1"},
                {"type": "upload", "upload_id": "mf-doc-2"},
            ],
        )
        await mf2.take("s-mf2")
        orig_restore = store.restore_to_unsent

        def _fail_first_restore(**kwargs):
            if kwargs["document_key"] == "mf-doc-1":
                raise RuntimeError("restore boom")
            return orig_restore(**kwargs)

        monkeypatch.setattr(store, "restore_to_unsent", _fail_first_restore)
        await mf2.give_back(_SessionStore(), "s-mf2")
        with store._connect() as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM pending_restores WHERE document_key='mf-doc-1'"
                ).fetchone()[0]
                == 1
            )


@pytest.mark.asyncio
async def test_save_attachment_and_save_for_student_library_paths(
    tmp_path: Path, monkeypatch, make_user
):
    from deeptutor.services.rag.attachment_library import save_attachment_to_library
    from deeptutor.services.rag.library_copies import LibraryPorts, save_for_student
    from deeptutor.services.rag.upload_submission import UploadSubmission

    user = make_user("save-owner", role="user")
    store = AttachmentLibraryStore(tmp_path)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_libraries.current_attachment_library_store",
        lambda root=None: store,
    )

    class _FakeManager:
        def get_kb_entry(self, _name: str):
            return {}

        def get_knowledge_base_path(self, name: str):
            return tmp_path / name

    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_library._resolve_target",
        lambda ref: (
            types.SimpleNamespace(name="personal", id="account:kb:personal"),
            _FakeManager(),
        ),
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_copies._catalogue_id",
        lambda ref: "account:kb:personal",
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_copies._stores_shared_catalog",
        lambda: False,
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_copies._own_library",
        lambda _ports: asyncio.sleep(0, result="account:kb:personal"),
    )

    submission = UploadSubmission(dispatch=lambda *a, **k: "ok", queue_scope=lambda r: None)
    ports = LibraryPorts(
        submission=lambda: submission,
        create_library=lambda _n: asyncio.sleep(0),
    )

    store.put_unsent(
        owner_id=user.id,
        document_key="sav-doc",
        filename="notes.pdf",
        data=b"%PDF-sav",
        mime_type="application/pdf",
    )
    store.put_unsent(
        owner_id=user.id,
        document_key="sav-unsent",
        filename="u.pdf",
        data=b"%PDF-u",
        mime_type="application/pdf",
    )
    store.send_unsent_to_conversation(
        owner_id=user.id, document_key="sav-doc", session_id="s-sav", workspace_id=""
    )

    async def _always_owner(_sid: str) -> bool:
        return True

    with account_context(user.id):
        # First save moves to My Materials; second save returns idempotently.
        first = await save_attachment_to_library(
            "s-sav",
            "sav-doc",
            "account:kb:personal",
            submission=submission,
            resolve_original=lambda *a: None,
            verify_owner=_always_owner,
        )
        assert first == "sav-doc"
        second = await save_attachment_to_library(
            "s-sav",
            "sav-doc",
            "account:kb:personal",
            submission=submission,
            resolve_original=lambda *a: None,
            verify_owner=_always_owner,
        )
        assert second == "sav-doc"
        # Default-target save_for_student succeeds idempotently.
        saved = await save_for_student(
            "s-sav",
            "sav-doc",
            None,
            ports=ports,
            resolve_original=lambda *a: None,
            verify_owner=_always_owner,
        )
        assert saved.material_id == "sav-doc"
        # Wrong conversation raises PermissionError.
        with pytest.raises(PermissionError):
            await save_attachment_to_library(
                "s-other",
                "sav-doc",
                "account:kb:personal",
                submission=submission,
                resolve_original=lambda *a: None,
                verify_owner=_always_owner,
            )
        # Unsent document cannot be saved.
        with pytest.raises(PermissionError):
            await save_attachment_to_library(
                "s-sav",
                "sav-unsent",
                "account:kb:personal",
                submission=submission,
                resolve_original=lambda *a: None,
                verify_owner=_always_owner,
            )
        # Shared catalog guard blocks default-target save.
        monkeypatch.setattr(
            "deeptutor.services.rag.library_copies._stores_shared_catalog",
            lambda: True,
        )
        with pytest.raises(ValueError, match="administrator"):
            await save_for_student(
                "s-sav",
                "sav-doc",
                None,
                ports=ports,
                resolve_original=lambda *a: None,
                verify_owner=_always_owner,
            )


def test_current_attachment_library_store_env_wiring(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", "http://svc.local")
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "secret")
    store = current_attachment_library_store(tmp_path)
    assert store._mover is not None
    assert store._remover is not None
    monkeypatch.delenv("LIBRARY_SEARCH_SERVICE_URL")
    monkeypatch.delenv("LIBRARY_SEARCH_TOKEN")
    store_local = current_attachment_library_store(tmp_path)
    assert store_local._mover is None
    assert store_local._remover is None
