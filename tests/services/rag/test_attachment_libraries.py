# MIT-licensed project file (not derived from DeepTutor sources).
"""Tests for conversation attachment libraries and per-account unsent libraries."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from deeptutor.services.rag.attachment_libraries import (
    UNSENT_KEEP_SECONDS,
    AttachmentLibraryStore,
    UnsentQuotaExceeded,
    conversation_library_id,
    my_materials_library_id,
    unsent_library_id,
)
from deeptutor.services.rag.library_search_client import LibrarySearchClient
from scripts.checks.library_service_boundary import evidence_session_violations

pytestmark = pytest.mark.no_account


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _get_library(store: AttachmentLibraryStore, library_id: str):
    with store._connect() as conn:
        row = conn.execute(
            "SELECT library_id FROM libraries WHERE library_id=?", (library_id,)
        ).fetchone()
    return row


def _unsent_usage(store: AttachmentLibraryStore, owner_id: str) -> tuple[int, int]:
    current = float(store._clock())
    lib_id = unsent_library_id(owner_id)
    with store._connect() as conn:
        row = conn.execute(
            "SELECT count(*), coalesce(sum(size_bytes), 0) FROM documents "
            "WHERE library_id=? AND (expires_at IS NULL OR expires_at > ?)",
            (lib_id, current),
        ).fetchone()
    return int(row[0]), int(row[1])


def _store(
    tmp_path: Path,
    clock: _FakeClock | None = None,
    *,
    mover=None,
    remover=None,
    max_unsent_bytes: int = 1024 * 1024,
    max_unsent_files: int = 10,
) -> AttachmentLibraryStore:
    return AttachmentLibraryStore(
        tmp_path,
        mover=mover,
        remover=remover,
        clock=clock or _FakeClock(),
        max_unsent_bytes=max_unsent_bytes,
        max_unsent_files=max_unsent_files,
    )


def test_another_account_cannot_access_unsent_or_conversation_attachment(tmp_path: Path) -> None:
    store = _store(tmp_path)
    doc = store.put_unsent(
        owner_id="alice",
        document_key="doc-private",
        filename="secret.pdf",
        data=b"%PDF-1.4 secret",
        mime_type="application/pdf",
    )
    store.replace_extracted_texts(doc.document_key, {0: "private notes"})

    # Owner can access unsent upload directly, tutor/retrieval cannot.
    assert store.resolve_document_file("doc-private", "alice") == doc.storage_path
    assert store.resolve_document_file("doc-private", "alice", for_tutor=True) is None
    assert store.get_extracted_text("doc-private", "alice", for_tutor=True) is None
    assert store.get_document("doc-private", "bob") is None
    assert store.resolve_document_file("doc-private", "bob") is None

    # After sending, owner and tutor can read; another account still cannot.
    sent = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-private", session_id="s-1"
    )
    assert sent.library_id == conversation_library_id("alice", "s-1")
    assert store.resolve_document_file("doc-private", "alice", for_tutor=True) == sent.storage_path
    assert store.get_extracted_text("doc-private", "alice", for_tutor=True) == {0: "private notes"}
    assert store.get_document("doc-private", "bob") is None
    assert store.resolve_document_file("doc-private", "bob", for_tutor=True) is None


def test_unsent_file_deleted_after_24h_and_kept_before_24h(tmp_path: Path) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    doc = store.put_unsent(
        owner_id="alice",
        document_key="doc-ttl",
        filename="draft.txt",
        data=b"hello world",
        mime_type="text/plain",
    )
    store.replace_extracted_texts("doc-ttl", {0: "hello world"})

    clock.advance(UNSENT_KEEP_SECONDS - 1)
    assert store.sweep_unsent(owner_id="alice") == 0
    assert doc.storage_path.is_file()
    assert store.get_document("doc-ttl", "alice") is not None
    assert _unsent_usage(store, "alice") == (1, 11)

    clock.advance(1)
    assert store.sweep_unsent(owner_id="alice") == 1
    assert not doc.storage_path.exists()
    assert store.get_document("doc-ttl", "alice") is None
    assert _unsent_usage(store, "alice") == (0, 0)


def test_sending_removes_file_from_unsent_quota_and_preserves_inode(tmp_path: Path) -> None:
    moved_calls: list[tuple[str, str, str]] = []
    store = _store(
        tmp_path,
        mover=lambda src, dst, key: moved_calls.append((src, dst, key)) or 2,
        max_unsent_bytes=20,
        max_unsent_files=1,
    )
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-1",
        filename="a.pdf",
        data=b"0123456789abcdef",
        mime_type="application/pdf",
    )
    inode_before = os.stat(uploaded.storage_path).st_ino
    assert _unsent_usage(store, "alice") == (1, 16)
    with pytest.raises(UnsentQuotaExceeded):
        store.put_unsent(
            owner_id="alice",
            document_key="doc-2",
            filename="b.pdf",
            data=b"x",
            mime_type="application/pdf",
        )

    sent = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-1", session_id="conv-1"
    )
    assert _unsent_usage(store, "alice") == (0, 0)
    assert sent.document_key == "doc-1"
    assert sent.vector_enabled is False
    assert sent.origin_session_id == "conv-1"
    assert sent.expires_at is None
    assert not uploaded.storage_path.exists()
    assert sent.storage_path.is_file()
    assert os.stat(sent.storage_path).st_ino == inode_before
    assert moved_calls == [
        (unsent_library_id("alice"), conversation_library_id("alice", "conv-1"), "doc-1")
    ]

    # Quota is now free for a second upload.
    second = store.put_unsent(
        owner_id="alice",
        document_key="doc-2",
        filename="b.pdf",
        data=b"next",
        mime_type="application/pdf",
    )
    assert second.library_id == unsent_library_id("alice")


def test_move_to_my_materials_survives_conversation_delete_without_copying(tmp_path: Path) -> None:
    removed_calls: list[tuple[str, str | None]] = []
    store = _store(
        tmp_path,
        remover=lambda lib_id, doc_key: removed_calls.append((lib_id, doc_key)),
    )
    store.put_unsent(
        owner_id="alice",
        document_key="doc-big",
        filename="textbook.pdf",
        data=b"%PDF-big-content",
        mime_type="application/pdf",
    )
    store.replace_extracted_texts("doc-big", {0: "chapter 1"})
    store.put_unsent(
        owner_id="alice",
        document_key="doc-ephemeral",
        filename="note.txt",
        data=b"temporary",
        mime_type="text/plain",
    )
    sent_big = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-big", session_id="s-del"
    )
    sent_tmp = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-ephemeral", session_id="s-del"
    )
    inode_before = os.stat(sent_big.storage_path).st_ino

    kept = store.move_to_my_materials(owner_id="alice", document_key="doc-big")
    assert kept.library_id == my_materials_library_id("alice")
    assert kept.document_key == "doc-big"
    assert kept.origin_session_id == "s-del"
    assert kept.vector_enabled is False
    assert os.stat(kept.storage_path).st_ino == inode_before

    conv_lib = conversation_library_id("alice", "s-del")
    deleted_count = store.delete_conversation_library("alice", "s-del")
    assert deleted_count == 1
    assert removed_calls == [(conv_lib, None)]
    assert _get_library(store, conv_lib) is None
    assert not sent_tmp.storage_path.exists()
    assert store.get_document("doc-ephemeral", "alice") is None

    # Moved document still exists, opens via library permission check, and retains text.
    assert kept.storage_path.is_file()
    assert store.resolve_document_file("doc-big", "alice", for_tutor=True) == kept.storage_path
    assert store.get_extracted_text("doc-big", "alice", for_tutor=True) == {0: "chapter 1"}
    assert store.get_document("doc-big", "bob") is None


@pytest.mark.parametrize(
    "fail_stage",
    ["before_target_create", "target_created", "service_moved", "file_moved", "before_commit"],
)
def test_mid_move_failure_rolls_back_completely(tmp_path: Path, fail_stage: str) -> None:
    store = _store(tmp_path)
    doc = store.put_unsent(
        owner_id="alice",
        document_key="doc-rb",
        filename="rollback.pdf",
        data=b"%PDF-intact",
        mime_type="application/pdf",
    )
    inode_before = os.stat(doc.storage_path).st_ino
    target_lib = conversation_library_id("alice", "s-fail")

    def boom(stage: str) -> None:
        if stage == fail_stage:
            raise RuntimeError(f"boom at {stage}")

    with pytest.raises(RuntimeError, match=fail_stage):
        store.send_unsent_to_conversation(
            owner_id="alice",
            document_key="doc-rb",
            session_id="s-fail",
            stage_hook=boom,
        )

    still_there = store.get_document("doc-rb", "alice")
    assert still_there is not None
    assert still_there.library_id == unsent_library_id("alice")
    assert still_there.storage_path == doc.storage_path
    assert doc.storage_path.is_file()
    assert doc.storage_path.read_bytes() == b"%PDF-intact"
    assert os.stat(doc.storage_path).st_ino == inode_before
    assert _get_library(store, target_lib) is None


@pytest.mark.asyncio
async def test_async_move_uses_lib_move_document_v1_contract(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/lib/move_document"
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "schema_version": "lib.move_document.v1",
                "document_key": body["document_key"],
                "source_library_id": body["source_library_id"],
                "target_library_id": body["target_library_id"],
                "moved": True,
                "passage_count": 3,
            },
        )

    client = LibrarySearchClient(
        "http://service.local",
        "token",
        transport=httpx.MockTransport(handler),
    )

    async def service_mover(src: str, dst: str, key: str) -> int:
        response = await client.move_document(
            {
                "schema_version": "lib.move_document.v1",
                "document_key": key,
                "source_library_id": src,
                "target_library_id": dst,
            }
        )
        return int(response["passage_count"])

    store = _store(tmp_path, mover=service_mover)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-http",
        filename="slides.pdf",
        data=b"%PDF-http",
        mime_type="application/pdf",
    )
    moved = await store.move_document_async(
        "doc-http",
        uploaded.library_id,
        conversation_library_id("alice", "s-http"),
        target_kind="conversation_attachment",
        owner_id="alice",
        session_id="s-http",
    )
    assert moved.library_id == conversation_library_id("alice", "s-http")
    assert captured == [
        {
            "schema_version": "lib.move_document.v1",
            "document_key": "doc-http",
            "source_library_id": unsent_library_id("alice"),
            "target_library_id": conversation_library_id("alice", "s-http"),
        }
    ]


def _write_contexts_yml(root: Path, paths: list[str]) -> None:
    yml = root / "contexts.yml"
    lines = ["contexts:", "  证据:", "    paths:"]
    lines.extend(f"      - {item}" for item in paths)
    yml.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_evidence_session_boundary_detects_reintroduced_imports(tmp_path: Path) -> None:
    _write_contexts_yml(tmp_path, ["deeptutor/services/rag/**"])
    bad = tmp_path / "deeptutor" / "services" / "rag" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from typing import TYPE_CHECKING\n"
        "from deeptutor.services.session import get_session_store\n"
        "from deeptutor.services import session\n"
        "from .. import session as sess\n"
        "from ..session.events import SessionDeleted\n"
        "import importlib\n"
        "if TYPE_CHECKING:\n"
        "    from deeptutor.services.session.events import SessionScope\n"
        "def f():\n"
        "    importlib.import_module('deeptutor.services.session.events')\n",
        encoding="utf-8",
    )
    messages = evidence_session_violations(tmp_path)
    assert len(messages) == 6
    assert all("attachment_libraries" in msg for msg in messages)


def test_compensating_move_runs_on_local_failure_and_missing_original_aborts_early(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, str, str]] = []
    store = _store(
        tmp_path,
        mover=lambda src, dst, key: calls.append((src, dst, key)) or 1,
    )
    doc = store.put_unsent(
        owner_id="alice",
        document_key="doc-comp",
        filename="comp.pdf",
        data=b"%PDF-comp",
        mime_type="application/pdf",
    )
    target_lib = conversation_library_id("alice", "s-comp")

    def fail_before_commit(stage: str) -> None:
        if stage == "before_commit":
            raise RuntimeError("db commit failed")

    with pytest.raises(RuntimeError, match="db commit failed"):
        store.send_unsent_to_conversation(
            owner_id="alice",
            document_key="doc-comp",
            session_id="s-comp",
            stage_hook=fail_before_commit,
        )
    # Forward move followed by compensating move back to source.
    assert calls == [
        (unsent_library_id("alice"), target_lib, "doc-comp"),
        (target_lib, unsent_library_id("alice"), "doc-comp"),
    ]
    assert store.get_document("doc-comp", "alice") is not None
    assert doc.storage_path.is_file()
    assert _get_library(store, target_lib) is None

    # Removing the local original aborts before issuing any remote move.
    calls.clear()
    doc.storage_path.unlink()
    with pytest.raises(FileNotFoundError, match="Original file missing"):
        store.send_unsent_to_conversation(
            owner_id="alice",
            document_key="doc-comp",
            session_id="s-comp",
        )
    assert calls == []


def test_workspace_scoped_delete_duplicate_upload_binding_and_reopen_after_delete(
    tmp_path: Path,
) -> None:
    import sqlite3

    store = _store(tmp_path)
    doc = store.put_unsent(
        owner_id="alice",
        document_key="doc-ws",
        filename="ws.pdf",
        data=b"%PDF-original",
        mime_type="application/pdf",
    )
    # Duplicate upload fails without deleting the existing original.
    with pytest.raises(sqlite3.IntegrityError):
        store.put_unsent(
            owner_id="alice",
            document_key="doc-ws",
            filename="ws.pdf",
            data=b"%PDF-replacement",
            mime_type="application/pdf",
        )
    assert doc.storage_path.read_bytes() == b"%PDF-original"

    # Cannot save an unsent file to My Materials with a conversation binding.
    with pytest.raises(FileNotFoundError):
        store.move_to_my_materials(
            owner_id="alice",
            document_key="doc-ws",
            session_id="s-ws",
            workspace_id="ws-1",
        )

    # Send into non-empty workspace_id, save a copy-free move to My Materials, delete conversation.
    sent = store.send_unsent_to_conversation(
        owner_id="alice",
        document_key="doc-ws",
        session_id="s-ws",
        workspace_id="ws-1",
    )
    ephemeral = store.put_unsent(
        owner_id="alice",
        document_key="doc-ws-tmp",
        filename="tmp.txt",
        data=b"temp",
        mime_type="text/plain",
    )
    store.send_unsent_to_conversation(
        owner_id="alice",
        document_key="doc-ws-tmp",
        session_id="s-ws",
        workspace_id="ws-1",
    )
    # Cannot move from the wrong workspace or wrong conversation.
    with pytest.raises(FileNotFoundError):
        store.move_to_my_materials(
            owner_id="alice",
            document_key="doc-ws",
            session_id="s-ws",
            workspace_id="other-ws",
        )
    sent_inode = os.stat(sent.storage_path).st_ino
    kept = store.move_to_my_materials(
        owner_id="alice",
        document_key="doc-ws",
        session_id="s-ws",
        workspace_id="ws-1",
    )
    assert not sent.storage_path.exists()
    assert kept.storage_path.is_file()
    assert os.stat(kept.storage_path).st_ino == sent_inode
    assert store.delete_conversation_library("alice", "s-ws", workspace_id="ws-1") == 1
    assert store.get_document("doc-ws-tmp", "alice") is None
    assert not ephemeral.storage_path.exists()

    # Moved attachment still opens via resolve_attachment_file ONLY for the exact workspace.
    assert (
        store.resolve_attachment_file("alice", "s-ws", "doc-ws", workspace_id="ws-1")
        == kept.storage_path
    )
    assert store.resolve_attachment_file("alice", "s-ws", "doc-ws", workspace_id="other-ws") is None
    assert store.resolve_attachment_file("bob", "s-ws", "doc-ws", workspace_id="ws-1") is None

    # Deleting an unsent upload reclaims quota immediately; clearing extracted text removes pages.
    extra = store.put_unsent(
        owner_id="alice",
        document_key="doc-del",
        filename="del.txt",
        data=b"delete-me",
        mime_type="text/plain",
    )
    assert _unsent_usage(store, "alice") == (1, 9)
    assert store.delete_unsent("alice", "doc-del") is True
    assert not extra.storage_path.exists()
    assert _unsent_usage(store, "alice") == (0, 0)
    assert store.delete_unsent("alice", "doc-ws") is False

    store.replace_extracted_texts("doc-ws", {0: "stale", 1: "extra"})
    assert store.get_extracted_text(
        "doc-ws", "alice", for_tutor=True, session_id="s-ws", workspace_id="ws-1"
    ) == {0: "stale", 1: "extra"}
    assert (
        store.get_extracted_text(
            "doc-ws", "alice", for_tutor=True, session_id="s-ws", workspace_id="other-ws"
        )
        is None
    )
    store.replace_extracted_texts("doc-ws", {0: "fresh"})
    assert store.get_extracted_text("doc-ws", "alice", for_tutor=True) == {0: "fresh"}
    store.clear_extracted_text("doc-ws")
    assert store.get_extracted_text("doc-ws", "alice", for_tutor=True) == {}


def test_restore_to_unsent_preserves_ttl_and_clears_origin(tmp_path: Path) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-restore",
        filename="r.pdf",
        data=b"%PDF-r",
        mime_type="application/pdf",
    )
    original_expires = uploaded.expires_at
    sent = store.send_unsent_to_conversation(
        owner_id="alice",
        document_key="doc-restore",
        session_id="s-a",
        workspace_id="ws-a",
    )
    assert sent.expires_at is None
    assert sent.origin_session_id == "s-a"
    assert sent.origin_workspace_id == "ws-a"

    restored = store.restore_to_unsent(
        owner_id="alice",
        document_key="doc-restore",
        source_library_id=sent.library_id,
        expires_at=original_expires,
    )
    assert restored.library_id == unsent_library_id("alice")
    assert restored.expires_at == original_expires
    assert restored.origin_session_id is None
    assert restored.origin_workspace_id == ""


def test_recover_pending_moves_and_unlinks_and_expired_reupload(tmp_path: Path) -> None:
    clock = _FakeClock()
    comp_calls: list[tuple[str, str, str]] = []
    store = _store(
        tmp_path,
        clock,
        mover=lambda src, dst, key: comp_calls.append((src, dst, key)) or 1,
    )
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-crash",
        filename="crash.pdf",
        data=b"%PDF-crash",
        mime_type="application/pdf",
    )
    target_lib = conversation_library_id("alice", "s-crash")
    target_path = store._target_file(target_lib, "doc-crash", "crash.pdf")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    # Simulate a crash after remote move and disk rename but before DB commit.
    os.replace(uploaded.storage_path, target_path)
    store.ensure_library(target_lib, kind="conversation_attachment", owner_id="alice")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-crash",
                "m-crash",
                uploaded.library_id,
                target_lib,
                str(uploaded.storage_path),
                str(target_path),
                "conversation_attachment",
                "alice",
                "s-crash",
                "",
                None,
                1,
                1,
                "service_moved",
                clock(),
            ),
        )
    stale = tmp_path / "orphan.tmp"
    stale.write_bytes(b"old")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_unlinks (path, created_at) VALUES (?, ?)", (str(stale), 0)
        )

    assert store.recover_pending_operations() == 2
    assert uploaded.storage_path.is_file()
    assert not target_path.exists()
    assert not stale.exists()
    assert _get_library(store, target_lib) is None
    assert comp_calls == [(target_lib, uploaded.library_id, "doc-crash")]

    # Reuploading the same document_key after expiry must keep the new file intact.
    clock.advance(UNSENT_KEEP_SECONDS + 1)
    reuploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-crash",
        filename="crash.pdf",
        data=b"%PDF-new",
        mime_type="application/pdf",
    )
    assert reuploaded.storage_path.is_file()
    assert reuploaded.storage_path.read_bytes() == b"%PDF-new"
    assert reuploaded.storage_path != uploaded.storage_path


@pytest.mark.asyncio
async def test_service_mover_rejects_unconfirmed_response() -> None:
    import unittest.mock

    from deeptutor.services.rag.attachment_libraries import _default_service_mover

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "schema_version": "lib.move_document.v1",
                "document_key": body["document_key"],
                "source_library_id": body["source_library_id"],
                "target_library_id": body["target_library_id"],
                "moved": False,
                "passage_count": 0,
            },
        )

    client = LibrarySearchClient(
        "http://service.local", "tok", transport=httpx.MockTransport(handler)
    )
    with unittest.mock.patch(
        "deeptutor.services.rag.library_search_client.from_env", return_value=client
    ):
        mover = _default_service_mover()
        with pytest.raises(RuntimeError, match="did not confirm move"):
            await mover("src-lib", "dst-lib", "doc-x")


def test_repository_evidence_has_no_session_imports() -> None:
    root = Path(__file__).resolve().parents[3]
    assert evidence_session_violations(root) == []


def test_evidence_session_boundary_checks_kb_catalog_and_evidence(tmp_path: Path) -> None:
    _write_contexts_yml(tmp_path, ["deeptutor/services/kb_catalog/**", "deeptutor/evidence/**"])
    for rel in (
        "deeptutor/services/kb_catalog/bad.py",
        "deeptutor/evidence/bad.py",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("from deeptutor.services.session import get_session_store\n")
    messages = evidence_session_violations(tmp_path)
    assert len(messages) == 2


def test_recovery_skips_active_move_and_retries_failed_compensation(tmp_path: Path) -> None:
    from deeptutor.services.rag.attachment_libraries import _ACTIVE_MOVE_IDS, _ACTIVE_MOVES_LOCK

    clock = _FakeClock()
    attempts: list[tuple[str, str, str]] = []
    should_fail = True

    def flaky_mover(src: str, dst: str, key: str) -> int:
        attempts.append((src, dst, key))
        if should_fail:
            raise TimeoutError("transient service timeout")
        return 1

    store = _store(tmp_path, clock, mover=flaky_mover)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-retry",
        filename="r.pdf",
        data=b"%PDF-r",
        mime_type="application/pdf",
    )
    target_lib = conversation_library_id("alice", "s-retry")
    target_path = store._target_file(target_lib, "doc-retry", "r.pdf")
    store.ensure_library(target_lib, kind="conversation_attachment", owner_id="alice")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-retry",
                "m-retry",
                uploaded.library_id,
                target_lib,
                str(uploaded.storage_path),
                str(target_path),
                "conversation_attachment",
                "alice",
                "s-retry",
                "",
                None,
                1,
                1,
                "service_moved",
                clock(),
            ),
        )

    # Active move is skipped by unique move_id.
    with _ACTIVE_MOVES_LOCK:
        _ACTIVE_MOVE_IDS.add("m-retry")
    try:
        assert store.recover_pending_operations() == 0
        assert attempts == []
    finally:
        with _ACTIVE_MOVES_LOCK:
            _ACTIVE_MOVE_IDS.discard("m-retry")

    # Compensation failure keeps the pending_moves row so recovery retries it.
    assert store.recover_pending_operations() == 0
    assert len(attempts) == 1
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pending_moves WHERE document_key='doc-retry'"
            ).fetchone()[0]
            == 1
        )

    # Next attempt succeeds after lease expires and clears pending_moves.
    should_fail = False
    clock.advance(61)
    assert store.recover_pending_operations() == 1
    assert len(attempts) == 2
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pending_moves WHERE document_key='doc-retry'"
            ).fetchone()[0]
            == 0
        )


def test_deleted_library_tombstone_and_expired_unsent_move_rejected(tmp_path: Path) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-tomb",
        filename="t.pdf",
        data=b"%PDF-t",
        mime_type="application/pdf",
    )
    store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-tomb", session_id="s-gone"
    )
    assert store.delete_conversation_library("alice", "s-gone") == 1

    # Moving a new file into the tombstoned conversation library must fail.
    second = store.put_unsent(
        owner_id="alice",
        document_key="doc-late",
        filename="late.pdf",
        data=b"%PDF-late",
        mime_type="application/pdf",
    )
    with pytest.raises(RuntimeError, match="was deleted"):
        store.send_unsent_to_conversation(
            owner_id="alice", document_key="doc-late", session_id="s-gone"
        )
    assert second.storage_path.is_file()

    # An expired unsent file cannot be moved into a conversation library.
    clock.advance(UNSENT_KEEP_SECONDS + 1)
    with pytest.raises(FileNotFoundError, match="expired"):
        store.send_unsent_to_conversation(
            owner_id="alice", document_key="doc-late", session_id="s-fresh"
        )
    assert uploaded.library_id == unsent_library_id("alice")


def test_overlapping_move_rejected_and_nonexistent_library_tombstoned(tmp_path: Path) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    # Deleting a conversation that never had a library must still record a tombstone.
    assert store.delete_conversation_library("alice", "s-never") == 0
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-ov",
        filename="ov.pdf",
        data=b"%PDF-ov",
        mime_type="application/pdf",
    )
    with pytest.raises(RuntimeError, match="was deleted"):
        store.send_unsent_to_conversation(
            owner_id="alice", document_key="doc-ov", session_id="s-never"
        )
    # Existing pending_moves row rejects a concurrent move cleanly.
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-ov",
                "m-existing",
                uploaded.library_id,
                conversation_library_id("alice", "s-a"),
                str(uploaded.storage_path),
                str(tmp_path / "other.pdf"),
                "conversation_attachment",
                "alice",
                "s-a",
                "",
                None,
                1,
                1,
                "prepared",
                clock(),
            ),
        )
    with pytest.raises(RuntimeError, match="Move already in progress"):
        store.send_unsent_to_conversation(owner_id="alice", document_key="doc-ov", session_id="s-b")
    # Recovery without a mover must NOT drop a row with requires_remote=1.
    assert store.recover_pending_operations() == 0
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pending_moves WHERE document_key='doc-ov'"
            ).fetchone()[0]
            == 1
        )


def test_user_version_newer_rejected_and_deleted_doc_fences_extracted_text(tmp_path: Path) -> None:
    store = _store(tmp_path)
    # Writing extracted text for a missing/deleted document is a safe no-op.
    store.replace_extracted_texts("doc-missing", {0: "ghost"})
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM extracted_texts WHERE document_key='doc-missing'"
            ).fetchone()[0]
            == 0
        )
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="Unsupported attachment_libraries schema version: 99"):
        store.has_document("doc-missing")


def test_evidence_session_boundary_checks_mixed_ownership_files(tmp_path: Path) -> None:
    _write_contexts_yml(
        tmp_path,
        ["deeptutor/learning/lesson_evidence.py", "deeptutor/custom_evidence/new_mod.py"],
    )
    mixed = tmp_path / "deeptutor" / "learning" / "lesson_evidence.py"
    mixed.parent.mkdir(parents=True, exist_ok=True)
    mixed.write_text("from deeptutor.services.session import get_session_store\n")
    synthetic = tmp_path / "deeptutor" / "custom_evidence" / "new_mod.py"
    synthetic.parent.mkdir(parents=True, exist_ok=True)
    synthetic.write_text("from deeptutor.services import session\n")
    messages = evidence_session_violations(tmp_path)
    assert len(messages) == 2
    assert any("lesson_evidence.py" in msg for msg in messages)
    assert any("new_mod.py" in msg for msg in messages)


def test_pending_move_blocks_deletion_expiry_and_stale_generation_rejected(tmp_path: Path) -> None:
    from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

    clock = _FakeClock()
    store = _store(tmp_path, clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-gen",
        filename="gen.pdf",
        data=b"%PDF-gen",
        mime_type="application/pdf",
    )
    # Stale parse generation is rejected after clear_extracted_text bumps generation.
    store.replace_extracted_texts("doc-gen", {0: "v1"}, generation=1)
    assert store.get_extracted_text("doc-gen", "alice") == {0: "v1"}
    store.clear_extracted_text("doc-gen")
    store.replace_extracted_texts("doc-gen", {0: "stale-v1"}, generation=1)
    assert store.get_extracted_text("doc-gen", "alice") == {}
    fresh_gen = store.get_parse_generation("doc-gen")
    assert fresh_gen is not None
    store.replace_extracted_texts("doc-gen", {0: "fresh-v2"}, generation=fresh_gen)
    assert store.get_extracted_text("doc-gen", "alice") == {0: "fresh-v2"}

    # Active pending_moves row prevents delete_unsent and expiry sweep from deleting it.
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-gen",
                "m-active",
                uploaded.library_id,
                conversation_library_id("alice", "s-gen"),
                str(uploaded.storage_path),
                str(tmp_path / "gen-dst.pdf"),
                "conversation_attachment",
                "alice",
                "s-gen",
                "",
                None,
                1,
                1,
                "prepared",
                clock(),
            ),
        )
    assert store.delete_unsent("alice", "doc-gen") is False
    clock.advance(UNSENT_KEEP_SECONDS + 1)
    assert store.sweep_unsent(owner_id="alice") == 0
    assert uploaded.storage_path.is_file()

    # Structured error matching: only document_not_found/library_not_found count as reconciled.
    assert store._is_not_found_error(
        LibrarySearchServiceError("missing", code="document_not_found", status_code=404)
    )
    assert not store._is_not_found_error(
        LibrarySearchServiceError("boom", code="internal_error", status_code=500)
    )
    assert not store._is_not_found_error(RuntimeError("document not found"))


def test_rollback_into_tombstoned_source_purges_document_and_pending_restore_retries(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    removed: list[tuple[str, str | None]] = []
    store = _store(
        tmp_path,
        clock,
        remover=lambda lib_id, key: removed.append((lib_id, key)),
    )
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-purge",
        filename="p.pdf",
        data=b"%PDF-p",
        mime_type="application/pdf",
    )
    orig_expires = uploaded.expires_at
    sent = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-purge", session_id="s-purge"
    )
    conv_lib = sent.library_id

    # Schedule a durable pending_restore (as message_files does when restore_to_unsent fails).
    store.schedule_pending_restore(
        owner_id="alice",
        document_key="doc-purge",
        source_library_id=conv_lib,
        expires_at=orig_expires,
    )
    assert store.recover_pending_operations() == 1
    restored = store.get_document("doc-purge", "alice")
    assert restored is not None
    assert restored.library_id == unsent_library_id("alice")
    assert restored.expires_at == orig_expires
    assert restored.origin_session_id is None

    # Now send to a fresh conversation, tombstone that conversation during a move, then fail move.
    sent2 = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-purge", session_id="s-race"
    )
    race_lib = sent2.library_id

    def delete_then_fail(stage: str) -> None:
        if stage == "service_moved":
            store.delete_conversation_library("alice", "s-race")
            raise RuntimeError("move interrupted")

    with pytest.raises(RuntimeError, match="move interrupted"):
        store.move_to_my_materials(
            owner_id="alice",
            document_key="doc-purge",
            session_id="s-race",
            stage_hook=delete_then_fail,
        )
    # Rolled-back document in tombstoned conversation must be purged immediately.
    assert store.get_document("doc-purge", "alice") is None
    assert not sent2.storage_path.exists()
    assert (race_lib, "doc-purge") in removed


def test_pending_restores_survive_failure_and_expired_lease_blocks_commit(tmp_path: Path) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-pr",
        filename="pr.pdf",
        data=b"%PDF-pr",
        mime_type="application/pdf",
    )
    sent = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-pr", session_id="s-pr"
    )
    # Schedule restore from a wrong source library so restore fails and row stays persisted.
    store.schedule_pending_restore(
        owner_id="alice",
        document_key="doc-pr",
        source_library_id=conversation_library_id("alice", "s-wrong"),
        expires_at=uploaded.expires_at,
    )
    assert store.recover_pending_operations() == 0
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pending_restores WHERE document_key='doc-pr'"
            ).fetchone()[0]
            == 1
        )
    # Fix source library and retry: now succeeds and removes pending_restores row.
    store.schedule_pending_restore(
        owner_id="alice",
        document_key="doc-pr",
        source_library_id=sent.library_id,
        expires_at=uploaded.expires_at,
    )
    assert store.recover_pending_operations() == 1
    with store._connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pending_restores WHERE document_key='doc-pr'"
            ).fetchone()[0]
            == 0
        )

    # Expired lease aborts before touching disk.
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, lease_until, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-pr",
                "m-expired",
                unsent_library_id("alice"),
                conversation_library_id("alice", "s-exp"),
                str(uploaded.storage_path),
                str(tmp_path / "exp.pdf"),
                "conversation_attachment",
                "alice",
                "s-exp",
                "",
                None,
                1,
                0,
                clock() - 1,
                "prepared",
                clock(),
            ),
        )
    with pytest.raises(RuntimeError, match="Move lease expired"):
        store._assert_and_renew_lease("doc-pr", "m-expired")


def test_delete_conversation_preserves_pending_restore_and_stale_restore_refused(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    uploaded = store.put_unsent(
        owner_id="alice",
        document_key="doc-keep",
        filename="keep.pdf",
        data=b"%PDF-keep",
        mime_type="application/pdf",
    )
    sent = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-keep", session_id="s-keep"
    )
    store.schedule_pending_restore(
        owner_id="alice",
        document_key="doc-keep",
        source_library_id=sent.library_id,
        expires_at=uploaded.expires_at,
    )
    # Deleting the conversation must preserve the document awaiting rollback to unsent.
    assert store.delete_conversation_library("alice", "s-keep") == 0
    assert sent.storage_path.is_file()

    # Recovery completes the restore and consumes pending_restores atomically.
    assert store.recover_pending_operations() == 1
    restored = store.get_document("doc-keep", "alice")
    assert restored is not None
    assert restored.library_id == unsent_library_id("alice")

    # A stale clear_pending_restore=True call refuses after pending_restores is already consumed.
    sent2 = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-keep", session_id="s-fresh2"
    )
    with pytest.raises(RuntimeError, match="Pending restore already consumed"):
        store.restore_to_unsent(
            owner_id="alice",
            document_key="doc-keep",
            source_library_id=sent2.library_id,
            expires_at=uploaded.expires_at,
            clear_pending_restore=True,
        )


def test_delete_conversation_with_protected_doc_only_removes_unprotected_remotely(
    tmp_path: Path,
) -> None:
    removed: list[tuple[str, str | None]] = []
    clock = _FakeClock()
    store = _store(
        tmp_path,
        clock,
        remover=lambda lib_id, key: removed.append((lib_id, key)),
    )
    protected = store.put_unsent(
        owner_id="alice",
        document_key="doc-prot",
        filename="prot.pdf",
        data=b"%PDF-prot",
        mime_type="application/pdf",
    )
    store.put_unsent(
        owner_id="alice",
        document_key="doc-drop",
        filename="drop.pdf",
        data=b"%PDF-drop",
        mime_type="application/pdf",
    )
    sent_prot = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-prot", session_id="s-mix"
    )
    store.send_unsent_to_conversation(owner_id="alice", document_key="doc-drop", session_id="s-mix")
    store.schedule_pending_restore(
        owner_id="alice",
        document_key="doc-prot",
        source_library_id=sent_prot.library_id,
        expires_at=protected.expires_at,
    )
    assert store.delete_conversation_library("alice", "s-mix") == 1
    assert (sent_prot.library_id, "doc-drop") in removed
    assert (sent_prot.library_id, None) not in removed
    assert store.recover_pending_operations() == 1
    restored = store.get_document("doc-prot", "alice")
    assert restored is not None
    assert restored.library_id == unsent_library_id("alice")
    assert restored.storage_path != protected.storage_path

    # Incoming pending_moves row defers whole-library remote removal on delete.
    sent_empty = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-prot", session_id="s-empty"
    )
    assert sent_empty.storage_path != sent_prot.storage_path
    with store._connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO pending_unlinks (path, created_at) VALUES (?, ?)",
            (str(sent_prot.storage_path), clock()),
        )
    store._drain_pending_unlinks()
    assert sent_empty.storage_path.is_file()
    in_lib = conversation_library_id("alice", "s-incoming")
    store.ensure_library(in_lib, kind="conversation_attachment", owner_id="alice")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO pending_moves "
            "(document_key, move_id, source_library_id, target_library_id, source_path, "
            "target_path, target_kind, owner_id, origin_session_id, origin_workspace_id, "
            "expires_at, target_created, requires_remote, lease_until, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "doc-other",
                "m-in",
                sent_empty.library_id,
                in_lib,
                str(sent_empty.storage_path),
                str(tmp_path / "in.pdf"),
                "conversation_attachment",
                "alice",
                "s-incoming",
                "",
                None,
                0,
                1,
                clock() + 60,
                "prepared",
                clock(),
            ),
        )
    removed.clear()
    store.delete_conversation_library("alice", "s-incoming")
    assert (in_lib, None) not in removed


def test_generation_monotonic_across_delete_and_reupload(tmp_path: Path) -> None:
    clock = _FakeClock()
    store = _store(tmp_path, clock)
    store.put_unsent(
        owner_id="alice",
        document_key="doc-mono",
        filename="m.pdf",
        data=b"%PDF-1",
        mime_type="application/pdf",
    )
    gen1 = store.get_parse_generation("doc-mono")
    assert gen1 == 1
    store.replace_extracted_texts("doc-mono", {0: "first"}, generation=gen1)
    assert store.delete_unsent("alice", "doc-mono") is True

    store.put_unsent(
        owner_id="alice",
        document_key="doc-mono",
        filename="m.pdf",
        data=b"%PDF-2",
        mime_type="application/pdf",
    )
    gen2 = store.get_parse_generation("doc-mono")
    assert gen2 is not None and gen2 > gen1
    # Delayed parse from deleted upload is rejected.
    store.replace_extracted_texts("doc-mono", {0: "stale"}, generation=gen1)
    assert store.get_extracted_text("doc-mono", "alice") == {}

    # Backfill from pre-upgrade DB preserves existing parse_generation.
    with store._connect() as conn:
        conn.execute("UPDATE documents SET parse_generation = 5 WHERE document_key = 'doc-mono'")
        conn.execute("DROP TABLE document_generations")
    assert store.delete_unsent("alice", "doc-mono") is True
    store.put_unsent(
        owner_id="alice",
        document_key="doc-mono",
        filename="m.pdf",
        data=b"%PDF-3",
        mime_type="application/pdf",
    )
    assert store.get_parse_generation("doc-mono") == 6

    # Two moves into the SAME destination library produce distinct filenames.
    sent1 = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-mono", session_id="s-same"
    )
    store.restore_to_unsent(
        owner_id="alice",
        document_key="doc-mono",
        source_library_id=sent1.library_id,
        expires_at=clock() + UNSENT_KEEP_SECONDS,
    )
    sent2 = store.send_unsent_to_conversation(
        owner_id="alice", document_key="doc-mono", session_id="s-same"
    )
    assert sent1.storage_path.parent == sent2.storage_path.parent
    assert sent1.storage_path != sent2.storage_path
    with store._connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO pending_unlinks (path, created_at) VALUES (?, ?)",
            (str(sent1.storage_path), clock()),
        )
    store._drain_pending_unlinks()
    assert sent2.storage_path.is_file()
