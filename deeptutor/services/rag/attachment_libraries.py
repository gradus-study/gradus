# MIT-licensed project file (not derived from DeepTutor sources).
"""Conversation attachment libraries and per-account unsent libraries.

Models four library kinds: ``my_materials``, ``shared``, ``conversation_attachment``,
and ``unsent``. Both original files and extracted text live inside the library store.
Moving a document across libraries uses ``lib.move_document.v1`` without copying the
original file bytes, preserving document ID, chunk references, message references, and
document-level vector settings (``vector_enabled=False`` for attachments).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Iterator, Literal
from urllib.parse import quote
import uuid

from deeptutor.utils.filenames import safe_filename

logger = logging.getLogger(__name__)

_ACTIVE_MOVES_LOCK = threading.RLock()
_ACTIVE_MOVE_IDS: set[str] = set()

LibraryKind = Literal["my_materials", "shared", "conversation_attachment", "unsent"]

UNSENT_KEEP_SECONDS = 24 * 60 * 60
MAX_UNSENT_BYTES = 400 * 1024 * 1024
MAX_UNSENT_FILES = 200

MoveHook = Callable[[str], None]
ServiceMover = Callable[[str, str, str], int | Awaitable[int]]
ServiceRemover = Callable[[str, str | None], None | Awaitable[None]]


class UnsentQuotaExceeded(ValueError):
    """Raised when adding a file would exceed the per-account unsent library quota."""


def _label_digest(*parts: str) -> str:
    encoded = json.dumps(list(parts), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def unsent_library_id(owner_id: str) -> str:
    """Stable library label for an account's unsent uploads library."""
    return f"unsent-{_label_digest(owner_id)}"


def conversation_library_id(owner_id: str, session_id: str, workspace_id: str = "") -> str:
    """Stable library label for one conversation's attachment library."""
    return f"conv-{_label_digest(owner_id, workspace_id, session_id)}"


def my_materials_library_id(owner_id: str, name: str = "my-materials") -> str:
    """Stable library label for an account's own materials library."""
    return f"lib-{_label_digest(owner_id, name)}"


def _safe_name(filename: str) -> str:
    base = os.path.basename(filename or "")
    return safe_filename(base) or "file"


def _service_configured() -> bool:
    return bool(
        os.environ.get("LIBRARY_SEARCH_SERVICE_URL", "").strip()
        and os.environ.get("LIBRARY_SEARCH_TOKEN", "").strip()
    )


def _default_service_mover() -> ServiceMover:
    from deeptutor.services.rag.library_search_client import from_env

    async def _move(source_library_id: str, target_library_id: str, document_key: str) -> int:
        client = from_env()
        result = await client.move_document(
            {
                "schema_version": "lib.move_document.v1",
                "document_key": document_key,
                "source_library_id": source_library_id,
                "target_library_id": target_library_id,
            }
        )
        if (
            result.get("moved") is not True
            or result.get("document_key") != document_key
            or result.get("source_library_id") != source_library_id
            or result.get("target_library_id") != target_library_id
        ):
            raise RuntimeError(f"move_document did not confirm move for {document_key}")
        return int(result.get("passage_count") or 0)

    return _move


def _default_service_remover() -> ServiceRemover:
    from deeptutor.services.rag.library_search_client import from_env

    async def _remove(library_id: str, document_key: str | None) -> None:
        client = from_env()
        await client.remove_document(
            {
                "schema_version": "lib.remove_document.v1",
                "library_id": library_id,
                "document_key": document_key,
            }
        )

    return _remove


def _run_maybe_async(result: object) -> object:
    if inspect.isawaitable(result):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(result)  # type: ignore[arg-type]
        raise RuntimeError("Cannot block on an async library service call inside an event loop")
    return result


@dataclass(frozen=True, slots=True)
class AttachmentLibrary:
    """Metadata and access list for a single library."""

    library_id: str
    kind: LibraryKind
    owner_id: str
    access_list: tuple[str, ...]
    session_id: str | None = None
    workspace_id: str = ""
    created_at: float = 0.0

    def can_read(self, account_id: str, *, for_tutor: bool = False) -> bool:
        """Return whether ``account_id`` may read this library.

        Unsent libraries are never readable by the tutor or retrieval.
        """
        if for_tutor and self.kind == "unsent":
            return False
        if not account_id:
            return False
        return account_id == self.owner_id or account_id in self.access_list


@dataclass(frozen=True, slots=True)
class AttachmentDocument:
    """A document stored in a library with its ownership, path, and vector setting."""

    document_key: str
    library_id: str
    owner_id: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    vector_enabled: bool
    origin_session_id: str | None
    origin_workspace_id: str
    source_library_id: str | None
    storage_path: Path
    created_at: float
    expires_at: float | None = None


class AttachmentLibraryStore:
    """SQLite-backed library registry and zero-copy local original store."""

    def __init__(
        self,
        root: Path,
        *,
        mover: ServiceMover | None = None,
        remover: ServiceRemover | None = None,
        clock: Callable[[], float] = time.time,
        max_unsent_bytes: int = MAX_UNSENT_BYTES,
        max_unsent_files: int = MAX_UNSENT_FILES,
    ) -> None:
        self._root = Path(root)
        self._db_path = self._root / "attachment_libraries.sqlite3"
        self._libraries_dir = self._root / "libraries"
        self._mover = mover
        self._remover = remover
        self._clock = clock
        self._max_unsent_bytes = max_unsent_bytes
        self._max_unsent_files = max_unsent_files

    @property
    def root(self) -> Path:
        return self._root

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._db_path, isolation_level=None)
        try:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA foreign_keys=ON")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > 1:
                raise RuntimeError(f"Unsupported attachment_libraries schema version: {version}")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS libraries (
                    library_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    access_list TEXT NOT NULL,
                    session_id TEXT,
                    workspace_id TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS documents (
                    document_key TEXT PRIMARY KEY,
                    library_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    vector_enabled INTEGER NOT NULL,
                    origin_session_id TEXT,
                    origin_workspace_id TEXT NOT NULL DEFAULT '',
                    source_library_id TEXT,
                    storage_path TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL,
                    parse_generation INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (library_id) REFERENCES libraries(library_id)
                )"""
            )
            cols = {str(row[1]) for row in connection.execute("PRAGMA table_info(documents)")}
            if "origin_workspace_id" not in cols:
                connection.execute(
                    "ALTER TABLE documents ADD COLUMN origin_workspace_id TEXT NOT NULL DEFAULT ''"
                )
            if "parse_generation" not in cols:
                connection.execute(
                    "ALTER TABLE documents ADD COLUMN parse_generation INTEGER NOT NULL DEFAULT 0"
                )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS extracted_texts (
                    document_key TEXT NOT NULL,
                    page_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    PRIMARY KEY (document_key, page_index),
                    FOREIGN KEY (document_key) REFERENCES documents(document_key) ON DELETE CASCADE
                )"""
            )
            fk_rows = connection.execute("PRAGMA foreign_key_list(extracted_texts)").fetchall()
            has_cascade_fk = any(
                row[2] == "documents"
                and row[3] == "document_key"
                and row[4] == "document_key"
                and str(row[6]).upper() == "CASCADE"
                for row in fk_rows
            )
            if not has_cascade_fk:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute(
                        """CREATE TABLE extracted_texts_new (
                            document_key TEXT NOT NULL,
                            page_index INTEGER NOT NULL,
                            text TEXT NOT NULL,
                            PRIMARY KEY (document_key, page_index),
                            FOREIGN KEY (document_key) REFERENCES documents(document_key)
                                ON DELETE CASCADE
                        )"""
                    )
                    connection.execute(
                        "INSERT INTO extracted_texts_new (document_key, page_index, text) "
                        "SELECT document_key, page_index, text FROM extracted_texts "
                        "WHERE document_key IN (SELECT document_key FROM documents)"
                    )
                    connection.execute("DROP TABLE extracted_texts")
                    connection.execute("ALTER TABLE extracted_texts_new RENAME TO extracted_texts")
                    connection.execute("COMMIT")
                except BaseException:
                    connection.execute("ROLLBACK")
                    raise
            connection.execute(
                """CREATE TABLE IF NOT EXISTS pending_moves (
                    document_key TEXT PRIMARY KEY,
                    move_id TEXT NOT NULL DEFAULT '',
                    source_library_id TEXT NOT NULL,
                    target_library_id TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    target_kind TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    origin_session_id TEXT,
                    origin_workspace_id TEXT NOT NULL DEFAULT '',
                    expires_at REAL,
                    target_created INTEGER NOT NULL DEFAULT 0,
                    requires_remote INTEGER NOT NULL DEFAULT 0,
                    lease_until REAL NOT NULL DEFAULT 0,
                    state TEXT NOT NULL,
                    created_at REAL NOT NULL
                )"""
            )
            pm_cols = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(pending_moves)")
            }
            if "target_created" not in pm_cols:
                connection.execute(
                    "ALTER TABLE pending_moves ADD COLUMN target_created INTEGER NOT NULL DEFAULT 0"
                )
            if "move_id" not in pm_cols:
                connection.execute(
                    "ALTER TABLE pending_moves ADD COLUMN move_id TEXT NOT NULL DEFAULT ''"
                )
            if "requires_remote" not in pm_cols:
                connection.execute(
                    "ALTER TABLE pending_moves ADD COLUMN requires_remote INTEGER NOT NULL DEFAULT 0"
                )
            if "lease_until" not in pm_cols:
                connection.execute(
                    "ALTER TABLE pending_moves ADD COLUMN lease_until REAL NOT NULL DEFAULT 0"
                )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS pending_unlinks (
                    path TEXT PRIMARY KEY,
                    created_at REAL NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS deleted_libraries (
                    library_id TEXT PRIMARY KEY,
                    deleted_at REAL NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS pending_restores (
                    document_key TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    source_library_id TEXT NOT NULL,
                    expires_at REAL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS pending_remote_removals (
                    library_id TEXT NOT NULL,
                    document_key TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (library_id, document_key)
                )"""
            )
            has_doc_generations = (
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_generations'"
                ).fetchone()
                is not None
            )
            if not has_doc_generations:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute(
                        """CREATE TABLE IF NOT EXISTS document_generations (
                            document_key TEXT PRIMARY KEY,
                            generation INTEGER NOT NULL
                        )"""
                    )
                    connection.execute(
                        "INSERT INTO document_generations (document_key, generation) "
                        "SELECT document_key, parse_generation FROM documents "
                        "WHERE parse_generation > 0 "
                        "ON CONFLICT(document_key) DO UPDATE SET "
                        "generation = max(generation, excluded.generation)"
                    )
                    connection.execute("COMMIT")
                except BaseException:
                    connection.execute("ROLLBACK")
                    raise
            if version == 0:
                connection.execute("PRAGMA user_version = 1")
            yield connection
        finally:
            connection.close()

    def _raw_dir(self, library_id: str) -> Path:
        return self._libraries_dir / library_id / "raw"

    def _target_file(
        self, library_id: str, document_key: str, filename: str, *, unique: bool = False
    ) -> Path:
        safe_key = quote(
            document_key,
            safe="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
        )
        suffix = f"{uuid.uuid4().hex[:8]}_" if unique else ""
        return self._raw_dir(library_id) / f"{safe_key}_{suffix}{_safe_name(filename)}"

    @staticmethod
    def _row_to_library(row: tuple) -> AttachmentLibrary:
        return AttachmentLibrary(
            library_id=row[0],
            kind=row[1],
            owner_id=row[2],
            access_list=tuple(json.loads(row[3])),
            session_id=row[4],
            workspace_id=row[5],
            created_at=float(row[6]),
        )

    @staticmethod
    def _row_to_document(row: tuple) -> AttachmentDocument:
        return AttachmentDocument(
            document_key=row[0],
            library_id=row[1],
            owner_id=row[2],
            filename=row[3],
            mime_type=row[4],
            size_bytes=int(row[5]),
            sha256=row[6],
            vector_enabled=bool(row[7]),
            origin_session_id=row[8],
            origin_workspace_id=row[9] or "",
            source_library_id=row[10],
            storage_path=Path(row[11]),
            created_at=float(row[12]),
            expires_at=None if row[13] is None else float(row[13]),
        )

    _DOC_COLS = (
        "document_key, library_id, owner_id, filename, mime_type, size_bytes, "
        "sha256, vector_enabled, origin_session_id, origin_workspace_id, "
        "source_library_id, storage_path, created_at, expires_at"
    )

    def _drain_pending_unlinks(self) -> int:
        with self._connect() as conn:
            paths = [
                str(row[0]) for row in conn.execute("SELECT path FROM pending_unlinks").fetchall()
            ]
        removed = 0
        for raw in paths:
            try:
                Path(raw).unlink(missing_ok=True)
            except OSError:
                logger.warning("Pending unlink deferred for %s", raw)
                continue
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute("DELETE FROM pending_unlinks WHERE path=?", (raw,))
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            removed += 1
        return removed

    _MOVE_LEASE_S = 60.0

    def _assert_and_renew_lease(self, document_key: str, move_id: str) -> None:
        """Renew the move lease inside a transaction; abort if expired or stolen."""
        now = float(self._clock())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                updated = conn.execute(
                    "UPDATE pending_moves SET lease_until=? "
                    "WHERE document_key=? AND move_id=? AND lease_until>?",
                    (now + self._MOVE_LEASE_S, document_key, move_id, now),
                ).rowcount
                if updated != 1:
                    raise RuntimeError(f"Move lease expired for {document_key}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _drain_pending_remote_removals_sync(self) -> int:
        if self._remover is None:
            return 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT library_id, document_key FROM pending_remote_removals"
            ).fetchall()
        removed = 0
        for library_id, document_key in rows:
            try:
                _run_maybe_async(self._remover(library_id, document_key or None))
            except Exception:
                logger.exception(
                    "Pending remote removal deferred for %s/%s", library_id, document_key
                )
                continue
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "DELETE FROM pending_remote_removals WHERE library_id=? AND document_key=?",
                        (library_id, document_key),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            removed += 1
        return removed

    async def _drain_pending_remote_removals_async(self) -> int:
        if self._remover is None:
            return 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT library_id, document_key FROM pending_remote_removals"
            ).fetchall()
        removed = 0
        for library_id, document_key in rows:
            try:
                result = self._remover(library_id, document_key or None)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception(
                    "Pending remote removal deferred for %s/%s", library_id, document_key
                )
                continue
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "DELETE FROM pending_remote_removals WHERE library_id=? AND document_key=?",
                        (library_id, document_key),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            removed += 1
        return removed

    def _clear_move_and_purge_if_deleted(
        self, document_key: str, move_id: str, source_library_id: str
    ) -> bool:
        """Atomically clear ``pending_moves`` and purge if ``source_library_id`` is tombstoned."""
        now = float(self._clock())
        purged = False
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                removed = conn.execute(
                    "DELETE FROM pending_moves WHERE document_key=? AND move_id=?",
                    (document_key, move_id),
                ).rowcount
                if removed != 1:
                    conn.execute("COMMIT")
                    return False
                tombstoned = (
                    conn.execute(
                        "SELECT 1 FROM deleted_libraries WHERE library_id=?",
                        (source_library_id,),
                    ).fetchone()
                    is not None
                )
                has_restore = (
                    conn.execute(
                        "SELECT 1 FROM pending_restores WHERE document_key=?",
                        (document_key,),
                    ).fetchone()
                    is not None
                )
                if tombstoned and not has_restore:
                    row = conn.execute(
                        "SELECT storage_path FROM documents WHERE document_key=? AND library_id=?",
                        (document_key, source_library_id),
                    ).fetchone()
                    if row is not None:
                        deleted = conn.execute(
                            "DELETE FROM documents WHERE document_key=? AND library_id=?",
                            (document_key, source_library_id),
                        ).rowcount
                        if deleted == 1:
                            conn.execute(
                                "DELETE FROM extracted_texts WHERE document_key=?",
                                (document_key,),
                            )
                            conn.execute(
                                "INSERT OR IGNORE INTO pending_unlinks (path, created_at) "
                                "VALUES (?, ?)",
                                (str(row[0]), now),
                            )
                            conn.execute(
                                "INSERT OR IGNORE INTO pending_remote_removals "
                                "(library_id, document_key, created_at) VALUES (?, ?, ?)",
                                (source_library_id, document_key, now),
                            )
                            purged = True
                    remaining = int(
                        conn.execute(
                            "SELECT count(*) FROM documents WHERE library_id=?",
                            (source_library_id,),
                        ).fetchone()[0]
                    )
                    if remaining == 0:
                        conn.execute(
                            "DELETE FROM libraries WHERE library_id=?", (source_library_id,)
                        )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return purged

    def schedule_pending_restore(
        self,
        *,
        owner_id: str,
        document_key: str,
        source_library_id: str,
        expires_at: float | None,
    ) -> None:
        """Persist a failed send rollback in ``pending_restores`` for durable retry."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO pending_restores "
                    "(document_key, owner_id, source_library_id, expires_at) "
                    "VALUES (?, ?, ?, ?)",
                    (document_key, owner_id, source_library_id, expires_at),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def recover_pending_operations(self) -> int:
        """Reconcile interrupted moves, pending restores, remote removals, and unlinks."""
        recovered = self._drain_pending_unlinks()
        recovered += self._drain_pending_remote_removals_sync()
        now = float(self._clock())
        with self._connect() as conn:
            moves = conn.execute(
                "SELECT document_key, move_id, source_library_id, target_library_id, "
                "source_path, target_path, target_created, requires_remote, lease_until, state "
                "FROM pending_moves"
            ).fetchall()
        for (
            doc_key,
            old_move_id,
            source_lib,
            target_lib,
            source_path_str,
            target_path_str,
            target_created,
            requires_remote,
            lease_until,
            state,
        ) in moves:
            if float(lease_until) > now:
                continue
            with _ACTIVE_MOVES_LOCK:
                if old_move_id in _ACTIVE_MOVE_IDS:
                    continue
            if int(requires_remote) and self._mover is None:
                continue
            claim_id = uuid.uuid4().hex
            claim_until = now + self._MOVE_LEASE_S
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    claimed = conn.execute(
                        "UPDATE pending_moves SET move_id=?, lease_until=? "
                        "WHERE document_key=? AND move_id=? AND lease_until<=?",
                        (claim_id, claim_until, doc_key, old_move_id, now),
                    ).rowcount
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            if claimed != 1:
                continue
            with _ACTIVE_MOVES_LOCK:
                _ACTIVE_MOVE_IDS.add(claim_id)
            try:
                with self._connect() as conn:
                    row = conn.execute(
                        "SELECT library_id FROM documents WHERE document_key=?", (doc_key,)
                    ).fetchone()
                current_lib = row[0] if row is not None else None
                if current_lib == source_lib:
                    if (
                        int(requires_remote)
                        and state in {"prepared", "service_moved"}
                        and self._mover is not None
                    ):
                        self._assert_and_renew_lease(doc_key, claim_id)
                        compensated = self._compensate_sync(
                            self._mover, source_lib, target_lib, doc_key
                        )
                        if not compensated:
                            continue
                    src_path = Path(source_path_str)
                    dst_path = Path(target_path_str)
                    missing_both = False
                    with self._connect() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            now_inner = float(self._clock())
                            renewed = conn.execute(
                                "UPDATE pending_moves SET lease_until=? "
                                "WHERE document_key=? AND move_id=? AND lease_until>?",
                                (now_inner + self._MOVE_LEASE_S, doc_key, claim_id, now_inner),
                            ).rowcount
                            if renewed != 1:
                                raise RuntimeError(f"Move lease expired for {doc_key}")
                            if dst_path.exists() and not src_path.exists():
                                src_path.parent.mkdir(parents=True, exist_ok=True)
                                os.replace(dst_path, src_path)
                            elif not src_path.exists() and not dst_path.exists():
                                missing_both = True
                            conn.execute("COMMIT")
                        except BaseException:
                            conn.execute("ROLLBACK")
                            raise
                    if missing_both:
                        logger.error(
                            "Cannot clear pending move for %s: both source and target files missing",
                            doc_key,
                        )
                        continue
                    if int(target_created):
                        self._cleanup_empty_created_library(
                            target_lib, exclude_document_key=doc_key
                        )
                purged = self._clear_move_and_purge_if_deleted(doc_key, claim_id, source_lib)
                if purged:
                    self._drain_pending_remote_removals_sync()
                    self._drain_pending_unlinks()
                recovered += 1
            finally:
                with _ACTIVE_MOVES_LOCK:
                    _ACTIVE_MOVE_IDS.discard(claim_id)

        with self._connect() as conn:
            restores = conn.execute(
                "SELECT document_key, owner_id, source_library_id, expires_at FROM pending_restores"
            ).fetchall()
        for doc_key, owner_id, source_lib, expires_at in restores:
            with self._connect() as conn:
                busy = conn.execute(
                    "SELECT 1 FROM pending_moves WHERE document_key=?", (doc_key,)
                ).fetchone()
                cur_row = conn.execute(
                    "SELECT library_id FROM documents WHERE document_key=?", (doc_key,)
                ).fetchone()
            if busy is not None:
                continue
            already_restored = cur_row is None or cur_row[0] == unsent_library_id(owner_id)
            if not already_restored:
                try:
                    self.restore_to_unsent(
                        owner_id=owner_id,
                        document_key=doc_key,
                        source_library_id=source_lib,
                        expires_at=expires_at,
                        clear_pending_restore=True,
                    )
                except Exception:
                    logger.exception("Pending restore deferred for %s", doc_key)
                    continue
                recovered += 1
                continue
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute("DELETE FROM pending_restores WHERE document_key=?", (doc_key,))
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            recovered += 1
        return recovered

    def ensure_library(
        self,
        library_id: str,
        *,
        kind: LibraryKind,
        owner_id: str,
        access_list: tuple[str, ...] | None = None,
        session_id: str | None = None,
        workspace_id: str = "",
    ) -> tuple[AttachmentLibrary, bool]:
        """Return an existing library or create it; second element is True if created."""
        allowed = (
            (owner_id,)
            if kind in {"conversation_attachment", "unsent"}
            else (access_list if access_list is not None else (owner_id,))
        )
        now = float(self._clock())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT library_id, kind, owner_id, access_list, session_id, workspace_id, "
                    "created_at FROM libraries WHERE library_id=?",
                    (library_id,),
                ).fetchone()
                if existing is not None:
                    conn.execute("COMMIT")
                    return self._row_to_library(existing), False
                conn.execute(
                    "INSERT INTO libraries "
                    "(library_id, kind, owner_id, access_list, session_id, workspace_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        library_id,
                        kind,
                        owner_id,
                        json.dumps(list(allowed)),
                        session_id,
                        workspace_id,
                        now,
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return (
            AttachmentLibrary(
                library_id=library_id,
                kind=kind,
                owner_id=owner_id,
                access_list=tuple(allowed),
                session_id=session_id,
                workspace_id=workspace_id,
                created_at=now,
            ),
            True,
        )

    def has_document(self, document_key: str) -> bool:
        """Return whether ``document_key`` is registered in this library store."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM documents WHERE document_key=?", (document_key,)
            ).fetchone()
        return row is not None

    def get_document(
        self,
        document_key: str,
        account_id: str,
        *,
        for_tutor: bool = False,
        expected_library_id: str | None = None,
    ) -> AttachmentDocument | None:
        """Return document metadata if ``account_id`` has read permission on its current library."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT d.document_key, d.library_id, d.owner_id, d.filename, d.mime_type, "
                "d.size_bytes, d.sha256, d.vector_enabled, d.origin_session_id, "
                "d.origin_workspace_id, d.source_library_id, d.storage_path, d.created_at, "
                "d.expires_at, l.kind, l.owner_id, l.access_list, l.session_id, "
                "l.workspace_id, l.created_at "
                "FROM documents AS d JOIN libraries AS l ON l.library_id=d.library_id "
                "WHERE d.document_key=? "
                "AND d.library_id NOT IN (SELECT library_id FROM deleted_libraries)",
                (document_key,),
            ).fetchone()
        if row is None:
            return None
        doc = self._row_to_document(row[:14])
        library = self._row_to_library((doc.library_id, *row[14:]))
        if expected_library_id is not None and doc.library_id != expected_library_id:
            return None
        if not library.can_read(account_id, for_tutor=for_tutor):
            return None
        if doc.expires_at is not None and doc.expires_at <= float(self._clock()):
            return None
        return doc

    def resolve_document_file(
        self,
        document_key: str,
        account_id: str,
        *,
        for_tutor: bool = False,
        expected_library_id: str | None = None,
    ) -> Path | None:
        """Return the original file path if authorized and present on disk."""
        doc = self.get_document(
            document_key,
            account_id,
            for_tutor=for_tutor,
            expected_library_id=expected_library_id,
        )
        if doc is None or not doc.storage_path.is_file():
            return None
        return doc.storage_path

    def resolve_attachment_file(
        self,
        account_id: str,
        session_id: str,
        document_key: str,
        *,
        workspace_id: str = "",
    ) -> Path | None:
        """Resolve an attachment or one moved from this exact conversation into another library."""
        doc = self.get_document(document_key, account_id, for_tutor=True)
        if doc is None or not doc.storage_path.is_file():
            return None
        conv_lib = conversation_library_id(account_id, session_id, workspace_id)
        if doc.library_id == conv_lib or (
            doc.origin_session_id == session_id and doc.origin_workspace_id == workspace_id
        ):
            return doc.storage_path
        return None

    def put_unsent(
        self,
        *,
        owner_id: str,
        document_key: str,
        filename: str,
        data: bytes = b"",
        mime_type: str = "",
        now: float | None = None,
        source_path: Path | None = None,
    ) -> AttachmentDocument:
        """Store an uploaded file in the account's unsent library with transactional quota enforcement."""
        current = float(self._clock() if now is None else now)
        lib_id = unsent_library_id(owner_id)
        self.ensure_library(lib_id, kind="unsent", owner_id=owner_id)

        # Unique disk name ensures reusing a document_key after expiry never collides with deferred unlinks.
        target = self._target_file(lib_id, document_key, filename, unique=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        moved_to_target = False
        try:
            if source_path is not None:
                size_bytes = source_path.stat().st_size
                digest_obj = hashlib.sha256()
                with source_path.open("rb") as fh:
                    while chunk := fh.read(1024 * 1024):
                        digest_obj.update(chunk)
                digest = digest_obj.hexdigest()
                try:
                    os.link(source_path, staging)
                except OSError:
                    import shutil

                    shutil.copyfile(source_path, staging)
            else:
                size_bytes = len(data)
                digest = hashlib.sha256(data).hexdigest()
                staging.write_bytes(data)
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    expired_rows = conn.execute(
                        "SELECT document_key, storage_path FROM documents "
                        "WHERE library_id=? AND expires_at IS NOT NULL AND expires_at <= ? "
                        "AND document_key NOT IN (SELECT document_key FROM pending_moves)",
                        (lib_id, current),
                    ).fetchall()
                    for exp_key, exp_path in expired_rows:
                        deleted = conn.execute(
                            "DELETE FROM documents WHERE document_key=? AND library_id=? "
                            "AND expires_at IS NOT NULL AND expires_at <= ? "
                            "AND document_key NOT IN (SELECT document_key FROM pending_moves)",
                            (exp_key, lib_id, current),
                        ).rowcount
                        if deleted == 1:
                            conn.execute(
                                "DELETE FROM extracted_texts WHERE document_key=?", (exp_key,)
                            )
                            if Path(exp_path) != target:
                                conn.execute(
                                    "INSERT OR IGNORE INTO pending_unlinks (path, created_at) "
                                    "VALUES (?, ?)",
                                    (str(exp_path), current),
                                )
                    count, total_bytes = conn.execute(
                        "SELECT count(*), coalesce(sum(size_bytes), 0) FROM documents "
                        "WHERE library_id=? AND (expires_at IS NULL OR expires_at > ?)",
                        (lib_id, current),
                    ).fetchone()
                    if (
                        int(count) >= self._max_unsent_files
                        or int(total_bytes) + size_bytes > self._max_unsent_bytes
                    ):
                        raise UnsentQuotaExceeded("Unsent library quota exceeded")
                    gen_row = conn.execute(
                        "SELECT generation FROM document_generations WHERE document_key=?",
                        (document_key,),
                    ).fetchone()
                    next_gen = (int(gen_row[0]) + 1) if gen_row is not None else 1
                    conn.execute(
                        "INSERT OR REPLACE INTO document_generations (document_key, generation) "
                        "VALUES (?, ?)",
                        (document_key, next_gen),
                    )
                    conn.execute(
                        f"INSERT INTO documents ({self._DOC_COLS}, parse_generation) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, '', NULL, ?, ?, ?, ?)",
                        (
                            document_key,
                            lib_id,
                            owner_id,
                            _safe_name(filename),
                            mime_type or "application/octet-stream",
                            size_bytes,
                            digest,
                            str(target),
                            current,
                            current + UNSENT_KEEP_SECONDS,
                            next_gen,
                        ),
                    )
                    os.replace(staging, target)
                    moved_to_target = True
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    if moved_to_target:
                        target.unlink(missing_ok=True)
                    raise
        finally:
            staging.unlink(missing_ok=True)
        self._drain_pending_unlinks()
        return AttachmentDocument(
            document_key=document_key,
            library_id=lib_id,
            owner_id=owner_id,
            filename=_safe_name(filename),
            mime_type=mime_type or "application/octet-stream",
            size_bytes=size_bytes,
            sha256=digest,
            vector_enabled=False,
            origin_session_id=None,
            origin_workspace_id="",
            source_library_id=None,
            storage_path=target,
            created_at=current,
            expires_at=current + UNSENT_KEEP_SECONDS,
        )

    def delete_unsent(self, owner_id: str, document_key: str) -> bool:
        """Delete one unsent upload owned by ``owner_id`` and reclaim its quota immediately."""
        lib_id = unsent_library_id(owner_id)
        now = float(self._clock())
        deleted_any = False
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT storage_path FROM documents WHERE document_key=? AND library_id=? "
                    "AND document_key NOT IN (SELECT document_key FROM pending_moves)",
                    (document_key, lib_id),
                ).fetchone()
                if row is not None:
                    deleted = conn.execute(
                        "DELETE FROM documents WHERE document_key=? AND library_id=? "
                        "AND document_key NOT IN (SELECT document_key FROM pending_moves)",
                        (document_key, lib_id),
                    ).rowcount
                    if deleted == 1:
                        conn.execute(
                            "DELETE FROM extracted_texts WHERE document_key=?", (document_key,)
                        )
                        conn.execute(
                            "INSERT OR IGNORE INTO pending_unlinks (path, created_at) "
                            "VALUES (?, ?)",
                            (str(row[0]), now),
                        )
                        deleted_any = True
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        if deleted_any:
            self._drain_pending_unlinks()
        return deleted_any

    def sweep_unsent(self, *, owner_id: str | None = None, now: float | None = None) -> int:
        """Delete unsent documents expired at or before ``now`` (24h TTL) atomically."""
        self.recover_pending_operations()
        current = float(self._clock() if now is None else now)
        deleted_count = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if owner_id is not None:
                    rows = conn.execute(
                        "SELECT document_key, library_id, storage_path FROM documents "
                        "WHERE library_id=? AND expires_at IS NOT NULL AND expires_at <= ? "
                        "AND document_key NOT IN (SELECT document_key FROM pending_moves)",
                        (unsent_library_id(owner_id), current),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT d.document_key, d.library_id, d.storage_path "
                        "FROM documents AS d JOIN libraries AS l ON l.library_id=d.library_id "
                        "WHERE l.kind='unsent' AND d.expires_at IS NOT NULL AND d.expires_at <= ? "
                        "AND d.document_key NOT IN (SELECT document_key FROM pending_moves)",
                        (current,),
                    ).fetchall()
                for doc_key, lib_id, storage_path in rows:
                    deleted = conn.execute(
                        "DELETE FROM documents WHERE document_key=? AND library_id=? "
                        "AND expires_at IS NOT NULL AND expires_at <= ? "
                        "AND document_key NOT IN (SELECT document_key FROM pending_moves)",
                        (doc_key, lib_id, current),
                    ).rowcount
                    if deleted == 1:
                        conn.execute("DELETE FROM extracted_texts WHERE document_key=?", (doc_key,))
                        conn.execute(
                            "INSERT OR IGNORE INTO pending_unlinks (path, created_at) "
                            "VALUES (?, ?)",
                            (str(storage_path), current),
                        )
                        deleted_count += 1
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        self._drain_pending_unlinks()
        return deleted_count

    def get_parse_generation(self, document_key: str) -> int | None:
        """Return current ``parse_generation`` for ``document_key``, or ``None`` if absent."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT parse_generation FROM documents WHERE document_key=?", (document_key,)
            ).fetchone()
        return int(row[0]) if row is not None else None

    def replace_extracted_texts(
        self, document_key: str, pages: dict[int, str], *, generation: int | None = None
    ) -> None:
        """Replace extracted pages for an existing document inside one fenced transaction."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT parse_generation FROM documents WHERE document_key=?",
                    (document_key,),
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return
                current_gen = int(row[0])
                if generation is not None and generation < current_gen:
                    conn.execute("COMMIT")
                    return
                next_gen = current_gen + 1 if generation is None else int(generation) + 1
                conn.execute(
                    "UPDATE documents SET parse_generation=? WHERE document_key=?",
                    (next_gen, document_key),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO document_generations (document_key, generation) "
                    "VALUES (?, ?)",
                    (document_key, next_gen),
                )
                conn.execute("DELETE FROM extracted_texts WHERE document_key=?", (document_key,))
                for page_index, text in pages.items():
                    conn.execute(
                        "INSERT INTO extracted_texts (document_key, page_index, text) "
                        "VALUES (?, ?, ?)",
                        (document_key, int(page_index), text),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def clear_extracted_text(self, document_key: str) -> None:
        """Remove stored extracted page text and bump generation to fence stale parses."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT parse_generation FROM documents WHERE document_key=?",
                    (document_key,),
                ).fetchone()
                if row is not None:
                    next_gen = int(row[0]) + 1
                    conn.execute(
                        "UPDATE documents SET parse_generation=? WHERE document_key=?",
                        (next_gen, document_key),
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO document_generations (document_key, generation) "
                        "VALUES (?, ?)",
                        (document_key, next_gen),
                    )
                conn.execute("DELETE FROM extracted_texts WHERE document_key=?", (document_key,))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def get_extracted_text(
        self,
        document_key: str,
        account_id: str,
        *,
        for_tutor: bool = False,
        session_id: str | None = None,
        workspace_id: str = "",
    ) -> dict[int, str] | None:
        """Return extracted page texts if ``account_id`` may read the document."""
        doc = self.get_document(document_key, account_id, for_tutor=for_tutor)
        if doc is None:
            return None
        if session_id is not None:
            conv_lib = conversation_library_id(account_id, session_id, workspace_id)
            if doc.library_id != conv_lib and not (
                doc.origin_session_id == session_id and doc.origin_workspace_id == workspace_id
            ):
                return None
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT page_index, text FROM extracted_texts "
                "WHERE document_key=? ORDER BY page_index",
                (document_key,),
            ).fetchall()
        return {int(page): str(text) for page, text in rows}

    def _cleanup_empty_created_library(
        self, library_id: str, *, exclude_document_key: str | None = None
    ) -> None:
        deleted_row = False
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                remaining = int(
                    conn.execute(
                        "SELECT count(*) FROM documents WHERE library_id=?", (library_id,)
                    ).fetchone()[0]
                )
                if exclude_document_key is None:
                    pending_for_target = (
                        conn.execute(
                            "SELECT 1 FROM pending_moves WHERE target_library_id=?",
                            (library_id,),
                        ).fetchone()
                        is not None
                    )
                else:
                    pending_for_target = (
                        conn.execute(
                            "SELECT 1 FROM pending_moves "
                            "WHERE target_library_id=? AND document_key!=?",
                            (library_id, exclude_document_key),
                        ).fetchone()
                        is not None
                    )
                if remaining == 0 and not pending_for_target:
                    deleted_row = (
                        conn.execute(
                            "DELETE FROM libraries WHERE library_id=?", (library_id,)
                        ).rowcount
                        == 1
                    )
                    if deleted_row:
                        raw_dir = self._raw_dir(library_id)
                        for directory in (raw_dir, raw_dir.parent):
                            try:
                                directory.rmdir()
                            except OSError:
                                pass
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        if not deleted_row:
            return

    def _record_pending_move(
        self,
        document_key: str,
        *,
        move_id: str,
        origin_session_id: str | None,
        origin_workspace_id: str,
        expires_at: float | None,
        target_created: bool,
        requires_remote: bool,
        state: str,
    ) -> None:
        now = float(self._clock())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                updated = conn.execute(
                    "UPDATE pending_moves SET state=?, target_created=?, requires_remote=?, "
                    "origin_session_id=?, origin_workspace_id=?, expires_at=?, created_at=? "
                    "WHERE document_key=? AND move_id=?",
                    (
                        state,
                        int(target_created),
                        int(requires_remote),
                        origin_session_id,
                        origin_workspace_id,
                        expires_at,
                        now,
                        document_key,
                        move_id,
                    ),
                ).rowcount
                if updated != 1:
                    raise RuntimeError(f"Move ownership lost for {document_key}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _clear_pending_move(self, document_key: str, move_id: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "DELETE FROM pending_moves WHERE document_key=? AND move_id=?",
                    (document_key, move_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _prepare_move(
        self,
        document_key: str,
        source_library_id: str,
        target_library_id: str,
        *,
        move_id: str,
        target_kind: LibraryKind,
        owner_id: str,
        session_id: str | None,
        workspace_id: str,
        origin_session_id: str | None,
        origin_workspace_id: str,
        expires_at: float | None,
        requires_remote: bool,
        require_pending_restore: bool = False,
        stage_hook: MoveHook | None,
    ) -> tuple[AttachmentDocument, Path, bool]:
        if source_library_id == target_library_id:
            raise ValueError("Source and target libraries must differ")
        allowed = (owner_id,)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                now = float(self._clock())
                if require_pending_restore:
                    has_restore = (
                        conn.execute(
                            "SELECT 1 FROM pending_restores WHERE document_key=?",
                            (document_key,),
                        ).fetchone()
                        is not None
                    )
                    if not has_restore:
                        raise RuntimeError(f"Pending restore already consumed for {document_key}")
                if (
                    conn.execute(
                        "SELECT 1 FROM deleted_libraries WHERE library_id=?",
                        (target_library_id,),
                    ).fetchone()
                    is not None
                ):
                    raise RuntimeError(f"Target library {target_library_id} was deleted")
                row = conn.execute(
                    f"SELECT {self._DOC_COLS} FROM documents WHERE document_key=? AND library_id=?",
                    (document_key, source_library_id),
                ).fetchone()
                if row is None:
                    raise FileNotFoundError(
                        f"Document {document_key} not found in {source_library_id}"
                    )
                doc = self._row_to_document(row)
                if doc.owner_id != owner_id:
                    raise PermissionError("Only the document owner may move this document")
                if doc.expires_at is not None and doc.expires_at <= now:
                    raise FileNotFoundError(f"Document {document_key} has expired")
                if not doc.storage_path.is_file():
                    raise FileNotFoundError(f"Original file missing for document {document_key}")
                if stage_hook is not None:
                    stage_hook("before_target_create")
                target_path = self._target_file(
                    target_library_id, document_key, doc.filename, unique=True
                )
                created_cursor = conn.execute(
                    "INSERT OR IGNORE INTO libraries "
                    "(library_id, kind, owner_id, access_list, session_id, workspace_id, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        target_library_id,
                        target_kind,
                        owner_id,
                        json.dumps(list(allowed)),
                        session_id,
                        workspace_id,
                        now,
                    ),
                )
                target_created = created_cursor.rowcount == 1
                try:
                    conn.execute(
                        "INSERT INTO pending_moves "
                        "(document_key, move_id, source_library_id, target_library_id, "
                        "source_path, target_path, target_kind, owner_id, origin_session_id, "
                        "origin_workspace_id, expires_at, target_created, requires_remote, "
                        "lease_until, state, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            doc.document_key,
                            move_id,
                            source_library_id,
                            target_library_id,
                            str(doc.storage_path),
                            str(target_path),
                            target_kind,
                            doc.owner_id,
                            origin_session_id,
                            origin_workspace_id,
                            expires_at,
                            int(target_created),
                            int(requires_remote),
                            now + self._MOVE_LEASE_S,
                            "prepared",
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise RuntimeError(f"Move already in progress for {document_key}") from exc
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        if stage_hook is not None:
            try:
                stage_hook("target_created")
            except BaseException:
                self._clear_pending_move(document_key, move_id)
                if target_created:
                    self._cleanup_empty_created_library(target_library_id)
                raise
        return doc, target_path, target_created

    def _commit_move(
        self,
        doc: AttachmentDocument,
        source_library_id: str,
        target_library_id: str,
        target_path: Path,
        *,
        move_id: str,
        origin_session_id: str | None,
        origin_workspace_id: str,
        expires_at: float | None,
        target_created: bool,
        clear_pending_restore: bool = False,
        stage_hook: MoveHook | None,
    ) -> AttachmentDocument:
        source_path = doc.storage_path
        moved_file = False
        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    now = float(self._clock())
                    renewed = conn.execute(
                        "UPDATE pending_moves SET lease_until=? "
                        "WHERE document_key=? AND move_id=? AND lease_until>?",
                        (now + self._MOVE_LEASE_S, doc.document_key, move_id, now),
                    ).rowcount
                    if renewed != 1:
                        raise RuntimeError(f"Move lease expired for {doc.document_key}")
                    if not source_path.is_file():
                        raise FileNotFoundError(
                            f"Original file missing for document {doc.document_key}"
                        )
                    if (
                        conn.execute(
                            "SELECT 1 FROM deleted_libraries WHERE library_id=?",
                            (target_library_id,),
                        ).fetchone()
                        is not None
                    ):
                        raise RuntimeError(f"Target library {target_library_id} was deleted")
                    if (
                        conn.execute(
                            "SELECT 1 FROM documents WHERE document_key=? AND library_id=? "
                            "AND (expires_at IS NULL OR expires_at > ?)",
                            (doc.document_key, source_library_id, now),
                        ).fetchone()
                        is None
                    ):
                        raise RuntimeError("Source document changed or expired during move")
                    updated = conn.execute(
                        "UPDATE documents SET library_id=?, source_library_id=?, "
                        "origin_session_id=?, origin_workspace_id=?, storage_path=?, expires_at=? "
                        "WHERE document_key=? AND library_id=?",
                        (
                            target_library_id,
                            source_library_id,
                            origin_session_id,
                            origin_workspace_id,
                            str(target_path),
                            expires_at,
                            doc.document_key,
                            source_library_id,
                        ),
                    ).rowcount
                    if updated != 1:
                        raise RuntimeError("Source document changed during move")
                    if stage_hook is not None:
                        stage_hook("before_commit")
                    deleted = conn.execute(
                        "DELETE FROM pending_moves WHERE document_key=? AND move_id=?",
                        (doc.document_key, move_id),
                    ).rowcount
                    if deleted != 1:
                        raise RuntimeError(f"Move ownership lost for {doc.document_key}")
                    if clear_pending_restore:
                        conn.execute(
                            "DELETE FROM pending_restores WHERE document_key=?",
                            (doc.document_key,),
                        )
                    if source_path != target_path:
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(source_path, target_path)
                        moved_file = True
                    if stage_hook is not None:
                        stage_hook("file_moved")
                    conn.execute("COMMIT")
                except BaseException:
                    if moved_file and target_path.exists():
                        try:
                            source_path.parent.mkdir(parents=True, exist_ok=True)
                            os.replace(target_path, source_path)
                        except OSError:
                            logger.exception(
                                "Could not restore original file for document %s; "
                                "keeping pending move",
                                doc.document_key,
                            )
                    conn.execute("ROLLBACK")
                    raise
        except BaseException:
            if target_created:
                self._cleanup_empty_created_library(
                    target_library_id, exclude_document_key=doc.document_key
                )
            raise
        return AttachmentDocument(
            document_key=doc.document_key,
            library_id=target_library_id,
            owner_id=doc.owner_id,
            filename=doc.filename,
            mime_type=doc.mime_type,
            size_bytes=doc.size_bytes,
            sha256=doc.sha256,
            vector_enabled=doc.vector_enabled,
            origin_session_id=origin_session_id,
            origin_workspace_id=origin_workspace_id,
            source_library_id=source_library_id,
            storage_path=target_path,
            created_at=doc.created_at,
            expires_at=expires_at,
        )

    @staticmethod
    def _is_not_found_error(exc: BaseException) -> bool:
        from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

        return isinstance(exc, LibrarySearchServiceError) and exc.code in {
            "document_not_found",
            "library_not_found",
        }

    def _compensate_sync(
        self, mover: ServiceMover, source_library_id: str, target_library_id: str, document_key: str
    ) -> bool:
        try:
            _run_maybe_async(mover(target_library_id, source_library_id, document_key))
            return True
        except Exception as exc:
            if self._is_not_found_error(exc):
                return True
            logger.exception(
                "Compensating move failed for document %s (%s -> %s)",
                document_key,
                target_library_id,
                source_library_id,
            )
            return False

    async def _compensate_async(
        self, mover: ServiceMover, source_library_id: str, target_library_id: str, document_key: str
    ) -> bool:
        try:
            result = mover(target_library_id, source_library_id, document_key)
            if inspect.isawaitable(result):
                await result
            return True
        except Exception as exc:
            if self._is_not_found_error(exc):
                return True
            logger.exception(
                "Compensating move failed for document %s (%s -> %s)",
                document_key,
                target_library_id,
                source_library_id,
            )
            return False

    def move_document(
        self,
        document_key: str,
        source_library_id: str,
        target_library_id: str,
        *,
        target_kind: LibraryKind,
        owner_id: str,
        session_id: str | None = None,
        workspace_id: str = "",
        expires_at: float | None = None,
        clear_origin: bool = False,
        clear_pending_restore: bool = False,
        stage_hook: MoveHook | None = None,
    ) -> AttachmentDocument:
        """Atomically move a document between library tags without copying its original file."""
        move_id = uuid.uuid4().hex
        mover = self._mover
        with _ACTIVE_MOVES_LOCK:
            _ACTIVE_MOVE_IDS.add(move_id)
        try:
            origin_session = None if clear_origin else session_id
            origin_workspace = "" if clear_origin else workspace_id
            doc, target_path, target_created = self._prepare_move(
                document_key,
                source_library_id,
                target_library_id,
                move_id=move_id,
                target_kind=target_kind,
                owner_id=owner_id,
                session_id=session_id,
                workspace_id=workspace_id,
                origin_session_id=origin_session,
                origin_workspace_id=origin_workspace,
                expires_at=expires_at,
                requires_remote=mover is not None,
                require_pending_restore=clear_pending_restore,
                stage_hook=stage_hook,
            )
            origin_session = None if clear_origin else (doc.origin_session_id or session_id)
            origin_workspace = "" if clear_origin else (doc.origin_workspace_id or workspace_id)
            try:
                if mover is not None:
                    _run_maybe_async(mover(source_library_id, target_library_id, document_key))
                    self._record_pending_move(
                        doc.document_key,
                        move_id=move_id,
                        origin_session_id=origin_session,
                        origin_workspace_id=origin_workspace,
                        expires_at=expires_at,
                        target_created=target_created,
                        requires_remote=True,
                        state="service_moved",
                    )
                if stage_hook is not None:
                    stage_hook("service_moved")
            except BaseException:
                # Ambiguous remote failure: always attempt compensation; keep row if it fails.
                compensated = True
                if mover is not None:
                    try:
                        self._assert_and_renew_lease(document_key, move_id)
                    except RuntimeError:
                        compensated = False
                    else:
                        compensated = self._compensate_sync(
                            mover, source_library_id, target_library_id, document_key
                        )
                if compensated:
                    purged = self._clear_move_and_purge_if_deleted(
                        document_key, move_id, source_library_id
                    )
                    if target_created:
                        self._cleanup_empty_created_library(target_library_id)
                    if purged:
                        self._drain_pending_remote_removals_sync()
                        self._drain_pending_unlinks()
                raise
            try:
                return self._commit_move(
                    doc,
                    source_library_id,
                    target_library_id,
                    target_path,
                    move_id=move_id,
                    origin_session_id=origin_session,
                    origin_workspace_id=origin_workspace,
                    expires_at=expires_at,
                    target_created=target_created,
                    clear_pending_restore=clear_pending_restore,
                    stage_hook=stage_hook,
                )
            except BaseException:
                compensated = True
                if mover is not None:
                    try:
                        self._assert_and_renew_lease(document_key, move_id)
                    except RuntimeError:
                        compensated = False
                    else:
                        compensated = self._compensate_sync(
                            mover, source_library_id, target_library_id, document_key
                        )
                if compensated and doc.storage_path.is_file():
                    purged = self._clear_move_and_purge_if_deleted(
                        document_key, move_id, source_library_id
                    )
                    if purged:
                        self._drain_pending_remote_removals_sync()
                        self._drain_pending_unlinks()
                raise
        finally:
            with _ACTIVE_MOVES_LOCK:
                _ACTIVE_MOVE_IDS.discard(move_id)

    async def move_document_async(
        self,
        document_key: str,
        source_library_id: str,
        target_library_id: str,
        *,
        target_kind: LibraryKind,
        owner_id: str,
        session_id: str | None = None,
        workspace_id: str = "",
        expires_at: float | None = None,
        clear_origin: bool = False,
        stage_hook: MoveHook | None = None,
    ) -> AttachmentDocument:
        """Async variant calling ``lib.move_document.v1`` cleanly on the event loop."""
        move_id = uuid.uuid4().hex
        mover = self._mover or _default_service_mover()
        with _ACTIVE_MOVES_LOCK:
            _ACTIVE_MOVE_IDS.add(move_id)
        try:
            origin_session = None if clear_origin else session_id
            origin_workspace = "" if clear_origin else workspace_id
            doc, target_path, target_created = self._prepare_move(
                document_key,
                source_library_id,
                target_library_id,
                move_id=move_id,
                target_kind=target_kind,
                owner_id=owner_id,
                session_id=session_id,
                workspace_id=workspace_id,
                origin_session_id=origin_session,
                origin_workspace_id=origin_workspace,
                expires_at=expires_at,
                requires_remote=True,
                stage_hook=stage_hook,
            )
            origin_session = None if clear_origin else (doc.origin_session_id or session_id)
            origin_workspace = "" if clear_origin else (doc.origin_workspace_id or workspace_id)
            try:
                result = mover(source_library_id, target_library_id, document_key)
                if inspect.isawaitable(result):
                    await result
                self._record_pending_move(
                    doc.document_key,
                    move_id=move_id,
                    origin_session_id=origin_session,
                    origin_workspace_id=origin_workspace,
                    expires_at=expires_at,
                    target_created=target_created,
                    requires_remote=True,
                    state="service_moved",
                )
                if stage_hook is not None:
                    stage_hook("service_moved")
            except BaseException:
                try:
                    self._assert_and_renew_lease(document_key, move_id)
                except RuntimeError:
                    compensated = False
                else:
                    compensated = await self._compensate_async(
                        mover, source_library_id, target_library_id, document_key
                    )
                if compensated:
                    purged = self._clear_move_and_purge_if_deleted(
                        document_key, move_id, source_library_id
                    )
                    if target_created:
                        self._cleanup_empty_created_library(target_library_id)
                    if purged:
                        await self._drain_pending_remote_removals_async()
                        self._drain_pending_unlinks()
                raise
            try:
                return self._commit_move(
                    doc,
                    source_library_id,
                    target_library_id,
                    target_path,
                    move_id=move_id,
                    origin_session_id=origin_session,
                    origin_workspace_id=origin_workspace,
                    expires_at=expires_at,
                    target_created=target_created,
                    stage_hook=stage_hook,
                )
            except BaseException:
                try:
                    self._assert_and_renew_lease(document_key, move_id)
                except RuntimeError:
                    compensated = False
                else:
                    compensated = await self._compensate_async(
                        mover, source_library_id, target_library_id, document_key
                    )
                if compensated and doc.storage_path.is_file():
                    purged = self._clear_move_and_purge_if_deleted(
                        document_key, move_id, source_library_id
                    )
                    if purged:
                        await self._drain_pending_remote_removals_async()
                        self._drain_pending_unlinks()
                raise
        finally:
            with _ACTIVE_MOVES_LOCK:
                _ACTIVE_MOVE_IDS.discard(move_id)

    def send_unsent_to_conversation(
        self,
        *,
        owner_id: str,
        document_key: str,
        session_id: str,
        workspace_id: str = "",
        stage_hook: MoveHook | None = None,
    ) -> AttachmentDocument:
        """Move an unsent upload into the conversation's attachment library."""
        return self.move_document(
            document_key,
            unsent_library_id(owner_id),
            conversation_library_id(owner_id, session_id, workspace_id),
            target_kind="conversation_attachment",
            owner_id=owner_id,
            session_id=session_id,
            workspace_id=workspace_id,
            expires_at=None,
            clear_origin=False,
            stage_hook=stage_hook,
        )

    def restore_to_unsent(
        self,
        *,
        owner_id: str,
        document_key: str,
        source_library_id: str,
        expires_at: float | None,
        clear_pending_restore: bool = False,
    ) -> AttachmentDocument:
        """Return a failed send to the unsent library, preserving its TTL and clearing origin."""
        return self.move_document(
            document_key,
            source_library_id,
            unsent_library_id(owner_id),
            target_kind="unsent",
            owner_id=owner_id,
            expires_at=expires_at,
            clear_origin=True,
            clear_pending_restore=clear_pending_restore,
        )

    def move_to_my_materials(
        self,
        *,
        owner_id: str,
        document_key: str,
        session_id: str | None = None,
        workspace_id: str = "",
        target_library_id: str | None = None,
        stage_hook: MoveHook | None = None,
    ) -> AttachmentDocument:
        """Move an attachment into the owner's "My Materials" library without copying."""
        expected_lib = (
            conversation_library_id(owner_id, session_id, workspace_id)
            if session_id is not None
            else None
        )
        doc = self.get_document(document_key, owner_id, expected_library_id=expected_lib)
        if doc is None:
            raise FileNotFoundError(f"Document {document_key} not found")
        target = target_library_id or my_materials_library_id(owner_id)
        return self.move_document(
            document_key,
            doc.library_id,
            target,
            target_kind="my_materials",
            owner_id=owner_id,
            session_id=doc.origin_session_id or session_id,
            workspace_id=doc.origin_workspace_id or workspace_id,
            expires_at=None,
            clear_origin=False,
            stage_hook=stage_hook,
        )

    def delete_conversation_library(
        self,
        owner_id: str,
        session_id: str,
        *,
        workspace_id: str = "",
    ) -> int:
        """Delete a conversation's attachment library, preserving documents already moved out."""
        lib_id = conversation_library_id(owner_id, session_id, workspace_id)
        now = float(self._clock())
        deleted_count = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existed = (
                    conn.execute("SELECT 1 FROM libraries WHERE library_id=?", (lib_id,)).fetchone()
                    is not None
                )
                rows = conn.execute(
                    "SELECT document_key, storage_path FROM documents WHERE library_id=? "
                    "AND document_key NOT IN (SELECT document_key FROM pending_moves) "
                    "AND document_key NOT IN (SELECT document_key FROM pending_restores)",
                    (lib_id,),
                ).fetchall()
                deleted_keys: list[str] = []
                for doc_key, storage_path in rows:
                    deleted = conn.execute(
                        "DELETE FROM documents WHERE document_key=? AND library_id=? "
                        "AND document_key NOT IN (SELECT document_key FROM pending_moves) "
                        "AND document_key NOT IN (SELECT document_key FROM pending_restores)",
                        (doc_key, lib_id),
                    ).rowcount
                    if deleted == 1:
                        conn.execute("DELETE FROM extracted_texts WHERE document_key=?", (doc_key,))
                        conn.execute(
                            "INSERT OR IGNORE INTO pending_unlinks (path, created_at) "
                            "VALUES (?, ?)",
                            (str(storage_path), now),
                        )
                        deleted_keys.append(doc_key)
                        deleted_count += 1
                conn.execute(
                    "INSERT OR IGNORE INTO deleted_libraries (library_id, deleted_at) "
                    "VALUES (?, ?)",
                    (lib_id, now),
                )
                remaining = int(
                    conn.execute(
                        "SELECT count(*) FROM documents WHERE library_id=?", (lib_id,)
                    ).fetchone()[0]
                )
                incoming = int(
                    conn.execute(
                        "SELECT count(*) FROM pending_moves WHERE target_library_id=?",
                        (lib_id,),
                    ).fetchone()[0]
                )
                if existed:
                    if remaining == 0 and incoming == 0:
                        conn.execute(
                            "INSERT OR IGNORE INTO pending_remote_removals "
                            "(library_id, document_key, created_at) VALUES (?, '', ?)",
                            (lib_id, now),
                        )
                    else:
                        for doc_key in deleted_keys:
                            conn.execute(
                                "INSERT OR IGNORE INTO pending_remote_removals "
                                "(library_id, document_key, created_at) VALUES (?, ?, ?)",
                                (lib_id, doc_key, now),
                            )
                if remaining == 0:
                    conn.execute("DELETE FROM libraries WHERE library_id=?", (lib_id,))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        self._drain_pending_remote_removals_sync()
        self._drain_pending_unlinks()
        raw_dir = self._raw_dir(lib_id)
        for directory in (raw_dir, raw_dir.parent):
            try:
                directory.rmdir()
            except OSError:
                pass
        return deleted_count


def current_attachment_library_store(root: Path | None = None) -> AttachmentLibraryStore:
    """Return the attachment library store for ``root`` or the active account/workspace."""
    if root is None:
        from deeptutor.services.path_service import get_path_service

        root = get_path_service().get_parse_cache_root()
    configured = _service_configured()
    return AttachmentLibraryStore(
        root,
        mover=_default_service_mover() if configured else None,
        remover=_default_service_remover() if configured else None,
        clock=lambda: time.time(),
    )


__all__ = [
    "AttachmentDocument",
    "AttachmentLibrary",
    "AttachmentLibraryStore",
    "LibraryKind",
    "MAX_UNSENT_BYTES",
    "MAX_UNSENT_FILES",
    "UNSENT_KEEP_SECONDS",
    "UnsentQuotaExceeded",
    "conversation_library_id",
    "current_attachment_library_store",
    "my_materials_library_id",
    "unsent_library_id",
]
