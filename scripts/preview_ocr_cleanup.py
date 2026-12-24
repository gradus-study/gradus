# MIT-licensed project file (not derived from DeepTutor sources).
"""Count what the OCR cleanup would delete. Writes nothing and prints no student content.

Run it in the application image with the application's data volume and environment, with ``--rm``
so that nothing stays behind even if it is killed: ``python scripts/preview_ocr_cleanup.py``.
Data it cannot read is named as skipped.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import shutil
import signal
import sqlite3
import sys
import tempfile


@contextmanager
def _ended_by_sigterm() -> Iterator[None]:
    """Let SIGTERM (``podman stop``) unwind the program, so that a copied database is removed."""
    before = signal.signal(signal.SIGTERM, lambda *_args: sys.exit(143))
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def _swept_storages() -> set[Path]:
    """Storage of the accounts the cleanup visits: those that can sign in."""
    from deeptutor.multi_user import identity
    from deeptutor.multi_user.paths import scope_for_user

    # Not registered_users(), which rewrites records of an older form.
    records, _retired, _changed = identity._load_user_registry()
    return {
        scope_for_user(record["id"], is_admin=record["role"] == "admin").root
        for record in records.values()
        if not record.get("disabled")
    }


def _reason(exc: Exception) -> str:
    from deeptutor.services.rag.student_storage import StorageUnreadable

    # Other messages may hold a path with a name the student chose.
    return str(exc) if isinstance(exc, StorageUnreadable) else type(exc).__name__


@contextmanager
def _last_activity(chat_history: Path) -> Iterator[Callable[[str], float | None]]:
    """Look up when a conversation was last used.

    The application's own reader upgrades the database when it opens it. Reading a database in
    WAL mode may create files next to it, so one with pending changes is read from a copy.
    """
    with _ended_by_sigterm(), tempfile.TemporaryDirectory() as scratch:
        path, options = chat_history, "mode=ro&immutable=1"
        wal = Path(f"{chat_history}-wal")
        if wal.exists():
            path, options = Path(scratch) / "chat.db", "mode=rw"
            shutil.copyfile(chat_history, path)
            shutil.copyfile(wal, f"{path}-wal")
        with closing(sqlite3.connect(f"{path.as_uri()}?{options}", uri=True)) as db:

            def last_active_at(session_id: str) -> float | None:
                row = db.execute(
                    "SELECT updated_at FROM sessions WHERE id=?", (session_id,)
                ).fetchone()
                return None if row is None else float(row[0])

            yield last_active_at


def _attachments(tasks: Counter[str], sizes: Counter[str]) -> None:
    from deeptutor.services.ocr import list_ocr_tasks
    from deeptutor.services.rag.attachment_retention import find_unneeded_ocr_tasks
    from deeptutor.services.rag.student_storage import account_storages, workspace_storages

    swept = _swept_storages()
    if not swept:
        print("  no account can sign in; the cleanup visits none")
    for account in account_storages():
        if account.paths.workspace_root not in swept:
            continue
        workspaces = workspace_storages(account)
        while True:
            workspace_id = "?"
            try:
                workspace_id, paths = next(workspaces, (None, None))
                if paths is None:
                    break
                if not list_ocr_tasks(paths=paths):
                    continue
                with _last_activity(paths.get_chat_history_db()) as lookup:
                    found = find_unneeded_ocr_tasks(paths=paths, activity_lookup=lookup)
            except (OSError, ValueError, sqlite3.Error) as exc:
                print(f"  {account.owner_id}/{workspace_id or '-'}: skipped ({_reason(exc)})")
                continue
            print(f"  {account.owner_id}/{workspace_id or '-'}: {found}")
            tasks.update(found.tasks.values())
            sizes.update(found.bytes_by_reason)


def _size(directory: Path) -> int:
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def main() -> int:
    from deeptutor.multi_user.identity import UserStoreUnavailable
    from deeptutor.services.ocr_incremental.service import preview_deleted_materials

    print("Chat attachments, per account and workspace:")
    tasks: Counter[str] = Counter()
    sizes: Counter[str] = Counter()
    try:
        _attachments(tasks, sizes)
    except (UserStoreUnavailable, OSError) as exc:
        print(f"  stopped: the list of accounts or their storage cannot be read ({_reason(exc)})")
        return 1
    for reason in tasks:
        print(f"  total {reason}: {tasks[reason]} tasks, {sizes[reason] / 1e6:.1f} MB")
    print("Library materials:")
    try:
        deleted = preview_deleted_materials()
        size = sum(map(_size, deleted.results))
    except (OSError, RuntimeError) as exc:
        # The cleanup stops at the same place and removes nothing.
        print(f"  skipped, the queue cannot be read ({_reason(exc)})")
        return 1
    print(f"  queue rows without a document: {len(deleted.rows)}")
    if deleted.unreadable:
        print(
            f"  OCR results: none is removed until this is solved ({_reason(deleted.unreadable)})"
        )
        return 1
    print(f"  OCR results without a document: {len(deleted.results)}, {size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
