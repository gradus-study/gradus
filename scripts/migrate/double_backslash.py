"""A one-off migration of stored assistant math delimiters.

The web renders messages.content, including tm.presentation.v1 answers; there
is no separate persisted presentation body. Assistant content is repaired and
its legacy/canonical event layout offsets are shifted by the deleted slashes.
Event payload text and all other message fields stay verbatim.
Sessions (including recycled/imported/alternate branches) are counted in full;
messages_scanned counts assistant rows only.

The app's DEEPTUTOR_HOME (or cwd) supplies <home>/data. Compose mounts the host's
GRADUS_DATA_DIR there. Discover admin and data/users/* account databases plus
registered content-workspace databases through user/.runtime/workspaces.sqlite3.
No store is initialized and no missing database is created.

Quiesce the backend for the whole apply window by stopping the app container
and running the script in a one-off container with the same mounts. A dry-run
may run inside the live container. Private temporary copies include SQLite WAL sidecars
so dry-run never writes into the data tree. Apply creates a verified, timestamped
SQLite backup next to EVERY database that will change before updating any of
them; committed WAL pages are included. Planning parses all affected event JSON
and computes every replacement before backups or writes. A backup failure
refuses all updates. Each database is updated transactionally; a write failure
restores every attempted database from its verified backup before returning.
Success prints only three aggregate counts; failure prints migration_errors: 1
to stderr without exception details or message text. Repeated apply changes zero.

The image's supervisord has no control socket, so ``supervisorctl`` cannot
stop the backend inside the container. From ``deploy/prod`` on the host, with
the deployment's usual compose files and environment (``$DC`` below)::

    $DC exec -T app python -m scripts.migrate.double_backslash   # dry-run
    $DC stop app
    $DC run --rm --no-deps -T --entrypoint python app \
        -m scripts.migrate.double_backslash --apply
    $DC run --rm --no-deps -T --entrypoint python app \
        -m scripts.migrate.double_backslash   # expect 0 changes
    $DC up -d --no-build --no-deps app
"""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import Iterator

from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.utils.math_delimiters import normalize_double_delimiters

_CODE_MARKERS = re.compile(r"```|~~~|<pre\b|<code\b", re.IGNORECASE)


@dataclass
class Counts:
    sessions_scanned: int = 0
    messages_scanned: int = 0
    messages_that_would_change: int = 0
    messages_skipped_with_code: int = 0


@dataclass
class MessageReplacement:
    message_id: int
    original: str = field(repr=False)
    content: str = field(repr=False)
    original_events: str | None = field(repr=False)
    events: str | None = field(repr=False)


@dataclass
class EventReplacement:
    turn_id: str
    seq: int
    original: str = field(repr=False)
    metadata: str = field(repr=False)


@dataclass
class DatabasePlan:
    path: Path
    replacements: list[MessageReplacement] = field(default_factory=list, repr=False)
    event_replacements: list[EventReplacement] = field(default_factory=list, repr=False)


@contextmanager
def read_snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    # mode=ro on a WAL database can still create -shm; read only a private copy.
    with TemporaryDirectory(prefix="double-backslash-") as directory:
        snapshot = Path(directory) / path.name
        for suffix in ("", "-wal", "-shm"):
            source = path.with_name(path.name + suffix)
            if source.exists():
                shutil.copyfile(source, snapshot.with_name(snapshot.name + suffix))
        with closing(sqlite3.connect(f"{snapshot.as_uri()}?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn


def confined_file(path: Path, root: Path) -> Path | None:
    relative = path.relative_to(root)
    current = root
    if current.is_symlink():
        return None
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            return None
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        return None
    return resolved


def discover_databases(data_root: Path) -> list[Path]:
    data_root = data_root.absolute()
    if data_root.is_symlink():
        return []
    accounts = [data_root]
    users = data_root / "users"
    if not users.is_symlink():
        accounts.extend(sorted(users.glob("*")))
    databases: set[Path] = set()
    for account in accounts:
        candidates = [(account / "user" / "chat_history.db", data_root)]
        catalog = confined_file(account / "user" / ".runtime" / "workspaces.sqlite3", data_root)
        if catalog is not None:
            with read_snapshot(catalog) as conn:
                for (payload,) in conn.execute("SELECT payload FROM workspaces"):
                    row = json.loads(payload)
                    if not isinstance(row, dict):
                        raise ValueError("Invalid workspace record")
                    if row.get("kind") != "workspace":
                        continue
                    root = Path(row["path"]).expanduser()
                    if not root.is_absolute() or not root.is_dir():
                        raise ValueError("Registered workspace is unavailable")
                    boundary = data_root if root.is_relative_to(data_root) else root
                    candidates.append(
                        (root / ".deeptutor" / "data" / "user" / "chat_history.db", boundary)
                    )
        for path, root in candidates:
            resolved = confined_file(path, root)
            if resolved is not None:
                databases.add(resolved)
    return sorted(databases)


def plan_database(path: Path, counts: Counts) -> DatabasePlan:
    plan = DatabasePlan(path)
    with read_snapshot(path) as conn:
        counts.sessions_scanned += conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        shifts_by_message: dict[int, list[int]] = {}
        for message_id, content, raw in conn.execute(
            "SELECT id, content, events_json FROM messages WHERE role = 'assistant' ORDER BY id"
        ):
            counts.messages_scanned += 1
            if _CODE_MARKERS.search(content or ""):
                # Answers with any code block or HTML code element are left alone:
                # a wrong guess about where code ends would corrupt stored code.
                if "\\\\(" in content or "\\\\[" in content:
                    counts.messages_skipped_with_code += 1
                continue
            normalized, _ = normalize_double_delimiters(content)
            if normalized != content:
                shifts = deletion_offsets(content, normalized)
                shifts_by_message[message_id] = shifts
                events = json.loads(raw) if raw else None
                changed = False
                if isinstance(events, list):
                    for event in events:
                        if isinstance(event, dict):
                            changed |= shifted_metadata(event.get("metadata"), shifts)
                plan.replacements.append(
                    MessageReplacement(
                        message_id,
                        content,
                        normalized,
                        raw,
                        json.dumps(events, ensure_ascii=False) if changed else raw,
                    )
                )
                counts.messages_that_would_change += 1
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if shifts_by_message and {"turns", "turn_events"} <= tables:
            for message_id, turn_id, seq, raw in conn.execute(
                """SELECT t.assistant_message_id, e.turn_id, e.seq, e.metadata_json
                   FROM turn_events AS e JOIN turns AS t ON t.id=e.turn_id"""
            ):
                shifts = shifts_by_message.get(message_id)
                if shifts is None:
                    continue
                metadata = json.loads(raw) if raw else None
                if shifted_metadata(metadata, shifts):
                    plan.event_replacements.append(
                        EventReplacement(
                            turn_id, seq, raw, json.dumps(metadata, ensure_ascii=False)
                        )
                    )
    return plan


def backup_database(path: Path) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = path.with_name(f"{path.name}.double-backslash-{timestamp}.bak")
    # Exclusive creation prevents overwriting an earlier backup; chat text is private.
    descriptor = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with (
            read_snapshot(path) as source,
            closing(sqlite3.connect(backup)) as target,
        ):
            source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Backup verification failed")
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    return backup


def restore_database(path: Path, backup: Path) -> None:
    with (
        closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as target,
    ):
        source.backup(target)
        if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Restore verification failed")


def shifted_metadata(metadata: object, shifts: list[int]) -> bool:
    if not isinstance(metadata, dict):
        return False
    offset = metadata.get("assistant_content_offset")
    if type(offset) is not int or not 0 <= offset < len(shifts):
        return False
    shifted = offset - shifts[offset]
    if shifted == offset:
        return False
    metadata["assistant_content_offset"] = shifted
    return True


def deletion_offsets(original: str, normalized: str) -> list[int]:
    # Normalization only deletes backslashes. Greedy matching maps original
    # Python character boundaries, the units used by _stamp_content_offset.
    shifts = [0]
    deleted = 0
    cursor = 0
    for char in original:
        if cursor < len(normalized) and char == normalized[cursor]:
            cursor += 1
        elif char == "\\":
            deleted += 1
        else:
            raise ValueError("Unexpected non-delimiter edit")
        shifts.append(deleted)
    if cursor != len(normalized):
        raise ValueError("Unexpected non-delimiter edit")
    return shifts


def apply_database(plan: DatabasePlan) -> None:
    with closing(sqlite3.connect(f"{plan.path.as_uri()}?mode=rw", uri=True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in plan.replacements:
            updated = conn.execute(
                """UPDATE messages SET content=?, events_json=?
                   WHERE id=? AND role='assistant' AND content=? AND events_json IS ?""",
                (row.content, row.events, row.message_id, row.original, row.original_events),
            )
            if updated.rowcount != 1:
                raise ValueError("Message changed after scan")
        for event in plan.event_replacements:
            updated = conn.execute(
                """UPDATE turn_events SET metadata_json=?
                   WHERE turn_id=? AND seq=? AND metadata_json IS ?""",
                (event.metadata, event.turn_id, event.seq, event.original),
            )
            if updated.rowcount != 1:
                raise ValueError("Event changed after scan")


def migrate(data_root: Path | None = None, *, apply: bool = False) -> Counts:
    counts = Counts()
    plans = [
        plan_database(path, counts)
        for path in discover_databases(data_root or get_runtime_data_root())
    ]
    changed = [plan for plan in plans if plan.replacements]
    if apply:
        backups = {plan.path: backup_database(plan.path) for plan in changed}
        attempted: list[Path] = []
        try:
            for plan in changed:
                attempted.append(plan.path)
                apply_database(plan)
        except BaseException:
            restore_failed = False
            for path in reversed(attempted):
                try:
                    restore_database(path, backups[path])
                except BaseException:
                    # Continue restoring the remaining databases even if one restore fails.
                    restore_failed = True
            if restore_failed:
                raise RuntimeError("Batch restoration failed") from None
            raise
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="back up and apply repairs")
    mode.add_argument("--dry-run", action="store_true", help="count repairs only (default)")
    args = parser.parse_args(argv)
    try:
        counts = migrate(apply=args.apply)
    except (Exception, KeyboardInterrupt):
        print("migration_errors: 1", file=sys.stderr)
        return 1
    print(f"sessions_scanned: {counts.sessions_scanned}")
    print(f"messages_scanned: {counts.messages_scanned}")
    print(f"messages_that_would_change: {counts.messages_that_would_change}")
    print(f"messages_skipped_with_code: {counts.messages_skipped_with_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
