# MIT-licensed project file (not derived from DeepTutor sources).
"""Storage and removal of OCR tasks: the student's file, the recognized text and page pictures.

Which tasks are still needed is the caller's knowledge; this module only removes them safely.
Spending records live in another file and are never removed here.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
import fcntl
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import time
from typing import Iterator

logger = logging.getLogger(__name__)

#: Pages given back in one short transaction; other writers get their turn in between.
_RELEASE_PAGES = 2048
#: Longer than the 0.1 s after which a waiting connection looks again.
_RELEASE_PAUSE_S = 0.12
#: Rewriting the file blocks every OCR request of this student, so a larger one waits for a later
#: sweep, after its finished tasks have expired.
MAX_REWRITE_BYTES = 1024 * 1024 * 1024
#: Left free on the disk while the file is rewritten.
_DISK_MARGIN_BYTES = 1024 * 1024 * 1024
_STRAY_LOCK_AGE_S = 24 * 60 * 60
#: What the engines did (``cloud.CloudCalls``); ``input`` is the sha256 of the file sent.
ENGINE_CALLS_TABLE = """CREATE TABLE IF NOT EXISTS engine_calls (
    key TEXT NOT NULL, engine TEXT NOT NULL, input TEXT NOT NULL, job_id TEXT, entry_id TEXT,
    result TEXT, created_at REAL NOT NULL, PRIMARY KEY(key, engine, input))"""


@dataclass(frozen=True, slots=True)
class StoredTask:
    """Facts for deciding about one task, without the student's text."""

    key: str
    request_id: str
    billing_context: str
    state: str
    #: None for tasks stored before this time was recorded.
    created_at: float | None
    #: None while the task is unfinished or its charge is unknown.
    expires_at: float | None
    size: int
    #: Marked while a worker held it; the worker or the next sweep deletes it.
    discarded: bool = False


def _path(root: Path) -> Path:
    return root / "tasks.sqlite"


def open_tasks(
    root: Path, *, read_only: bool = False
) -> AbstractContextManager[sqlite3.Connection]:
    return open_file(_path(root), read_only=read_only)


@contextmanager
def open_file(path: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """A connection whose changes are committed at the end of the block."""
    if read_only:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    else:
        db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def create_tables(root: Path) -> None:
    with open_tasks(root) as db:
        # Effective only for a new file; compact() converts an existing one.
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        db.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
            key TEXT PRIMARY KEY, scope TEXT NOT NULL, fingerprint TEXT NOT NULL,
            request TEXT NOT NULL, content BLOB NOT NULL, prepared BLOB,
            snapshot TEXT NOT NULL)"""
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS assets "
            "(key TEXT, ref TEXT, content BLOB, PRIMARY KEY(key, ref))"
        )
        # A table of its own: the previous release still writes ``tasks`` after a rollback.
        db.execute(
            """CREATE TABLE IF NOT EXISTS task_retention (
            key TEXT PRIMARY KEY, created_at REAL, discarded INTEGER NOT NULL DEFAULT 0)"""
        )
        db.execute(ENGINE_CALLS_TABLE)


@contextmanager
def lock_task(root: Path, key: str) -> Iterator[bool]:
    """Whether this caller now owns the task; False while any process works on it.

    The lock disappears with its process, so no expiry can start a second live worker.
    """
    path = root / f"{key}.lock"
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # A file removed with its task between open and lock protects nothing any more.
            owned = os.fstat(lock.fileno()).st_ino == path.stat().st_ino
        except (BlockingIOError, FileNotFoundError):
            owned = False
        yield owned


def is_discarded(root: Path, key: str) -> bool:
    with open_tasks(root) as db:
        row = db.execute("SELECT discarded FROM task_retention WHERE key=?", (key,)).fetchone()
    return bool(row and row[0])


def _discard(root: Path, key: str, *, mark_running: bool) -> bool:
    for _attempt in range(2):
        with lock_task(root, key) as owned:
            if owned:
                with open_tasks(root) as db:
                    db.execute("BEGIN IMMEDIATE")
                    for table in ("assets", "engine_calls", "task_retention", "tasks"):
                        db.execute(f"DELETE FROM {table} WHERE key=?", (key,))  # noqa: S608
                (root / f"{key}.lock").unlink(missing_ok=True)
                return True
        if not mark_running:
            return False
        # The worker looks for this mark after it released the lock. If that was just now, the
        # second attempt gets the lock.
        with open_tasks(root) as db:
            db.execute(
                "INSERT INTO task_retention (key, discarded) SELECT key, 1 FROM tasks WHERE key=? "
                "ON CONFLICT(key) DO UPDATE SET discarded=1",
                (key,),
            )
    return False


def discard_tasks(root: Path, keys: Iterable[str], *, mark_running: bool = False) -> int:
    """Delete tasks and give their space back.

    A running task is left alone, or with ``mark_running`` deletes itself when it stops. Repeating the call is harmless. Returns how many are gone already. Blocks on the disk.
    """
    if not _path(root).is_file():
        return 0
    create_tables(root)
    removed = sum(_discard(root, key, mark_running=mark_running) for key in keys)
    if removed:
        _release_space(root)
    return removed


def discard_billing_contexts(root: Path, billing_contexts: Collection[str]) -> int:
    """Delete every attempt made under these billing contexts, also one that is still running."""
    if not _path(root).is_file():
        return 0
    keys: list[str] = []
    with open_tasks(root) as db:
        for context in billing_contexts:
            keys += [
                row[0] for row in db.execute("SELECT key FROM tasks WHERE scope=?", (context,))
            ]
    return discard_tasks(root, keys, mark_running=True)


def stored_tasks(root: Path, billing_context: str | None = None) -> list[StoredTask]:
    """All stored tasks, or those of one billing context. Changes nothing, and never blocks other requests for long."""
    if not _path(root).is_file():
        return []
    with open_tasks(root, read_only=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"tasks", "assets"} <= tables:
            return []
        keys = [
            row[0]
            for row in db.execute(
                "SELECT key FROM tasks WHERE ?1 IS NULL OR scope=?1", (billing_context,)
            )
        ]
    columns = "r.created_at, r.discarded"
    source = "tasks t LEFT JOIN task_retention r ON r.key=t.key"
    if "task_retention" not in tables:
        columns, source = "NULL, 0", "tasks t"
    tasks = []
    for key in keys:
        with open_tasks(root, read_only=True) as db:
            row = db.execute(
                f"""SELECT json_extract(snapshot, '$.request_id'), scope,
                json_extract(snapshot, '$.state'), json_extract(snapshot, '$.expires_at'), {columns},
                length(content) + coalesce(length(prepared), 0) + coalesce(
                    (SELECT sum(length(a.content)) FROM assets a WHERE a.key=t.key), 0)
                FROM {source} WHERE t.key=?""",  # noqa: S608
                (key,),
            ).fetchone()
        if row is not None:
            request_id, context, state, expires_at, created_at, discarded, size = row
            expires = datetime.fromisoformat(expires_at).timestamp() if expires_at else None
            tasks.append(
                StoredTask(
                    key, request_id, context, state, created_at, expires, size, bool(discarded)
                )
            )
    return tasks


def _release_space(root: Path) -> None:
    """Shorten the file by its unused pages; does nothing before the file was converted."""
    with open_tasks(root) as db:
        if db.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
            return
        unused = db.execute("PRAGMA freelist_count").fetchone()[0]
        while unused:
            db.execute(f"PRAGMA incremental_vacuum({_RELEASE_PAGES})").fetchall()
            before, unused = unused, db.execute("PRAGMA freelist_count").fetchone()[0]
            if unused >= before:
                return
            time.sleep(_RELEASE_PAUSE_S)


def compact(root: Path) -> None:
    """Give unused space back and remove lock files whose task is gone.

    A file from before this module is rewritten once, which needs free disk space of twice its
    remaining content; afterwards space is returned in small steps.
    """
    if not _path(root).is_file():
        return
    _remove_stray_locks(root)
    with open_tasks(root) as db:
        # The previous release, after a rollback, deletes tasks without this table.
        db.execute(ENGINE_CALLS_TABLE)
        db.execute("DELETE FROM engine_calls WHERE key NOT IN (SELECT key FROM tasks)")
    with open_tasks(root) as db:
        converted = db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        unused = db.execute("PRAGMA freelist_count").fetchone()[0]
    if converted:
        _release_space(root)
        return
    live = (pages - unused) * page_size
    if live > MAX_REWRITE_BYTES or shutil.disk_usage(root).free < 2 * live + _DISK_MARGIN_BYTES:
        logger.warning(
            "OCR task file not compacted yet: %d bytes in use, %d unused", live, unused * page_size
        )
        return
    started = time.monotonic()
    with open_tasks(root) as db:
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        db.execute("VACUUM")
    logger.info(
        "OCR task file compacted: %d bytes kept, %d released in %.1f s",
        live,
        unused * page_size,
        time.monotonic() - started,
    )


def _remove_stray_locks(root: Path) -> None:
    # Listed before the tasks: a task is always stored before its lock file appears.
    # The pattern is a task key; the spending record has a lock of its own here.
    locks = list(root.glob("?" * 64 + ".lock"))
    with open_tasks(root) as db:
        known = {row[0] for row in db.execute("SELECT key FROM tasks")}
    for path in locks:
        try:
            if path.stem in known or time.time() - path.stat().st_mtime < _STRAY_LOCK_AGE_S:
                continue
        except FileNotFoundError:
            continue
        with lock_task(root, path.stem) as owned:
            if owned:
                path.unlink(missing_ok=True)
