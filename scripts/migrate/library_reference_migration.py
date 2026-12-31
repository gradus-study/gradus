"""Delete when: approved reference migration and its rollback period have ended."""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from typing import Any
from urllib.parse import quote

from deeptutor.services.session.model_history import normalize_model_turn
from scripts.migrate.library_reference_preflight import (
    PreflightError,
    _preflight_sources,
    _sources,
)


class MigrationError(ValueError):
    """An offline input or reference cannot be verified without guessing."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise MigrationError(reason)


def _canonical(path: Path) -> None:
    _require(path.is_absolute() and ".." not in path.parts, "paths must be canonical and absolute")
    for ancestor in (path, *path.parents):
        _require(not ancestor.is_symlink(), "symbolic links are not supported")


def _read(path: Path) -> bytes:
    _canonical(path)
    info = path.stat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "input must be an unaliased file")
    return path.read_bytes()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        _require(key not in value, "duplicate JSON keys are not supported")
        value[key] = item
    return value


def _constant(_value: str) -> None:
    raise MigrationError("non-finite JSON is not supported")


def _json(raw: str | bytes) -> Any:
    try:
        return json.loads(
            raw, object_pairs_hook=_unique, parse_constant=_constant, parse_float=_finite
        )
    except (UnicodeError, ValueError) as error:
        if isinstance(error, MigrationError):
            raise
        raise MigrationError("invalid JSON") from None


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _encode(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()


def _finite(raw: str) -> float:
    value = float(raw)
    _require(math.isfinite(value), "non-finite JSON is not supported")
    return value


def delegated_source(row: dict[str, Any], attachment_ids: set[str]) -> bool:
    """Leave attachment and passage source rows to the attachment migration."""
    identity = row.get("document_id")
    return (
        (isinstance(identity, str) and identity in attachment_ids)
        or row.get("type") == "attachment"
        or bool(
            {
                "attachment",
                "attachment_id",
                "chunk_id",
                "chunkId",
                "chunk_ids",
                "passage_id",
                "passage_ids",
            }
            & row.keys()
        )
        or any(
            isinstance(row.get(key), str) and row[key].startswith("attachment:")
            for key in ("document_key", "document_id")
        )
    )


def attachment_progress_event(value: Any) -> bool:
    """Recognize attachment progress metadata, not source or document references."""
    return (
        isinstance(value, dict)
        and {"attachment_id", "filename", "phase"} <= value.keys()
        and value.keys()
        <= {
            "attachment_id",
            "filename",
            "phase",
            "failure",
            "request_id",
            "session_id",
            "unread_pages",
        }
        and all(
            isinstance(value[key], str) and value[key]
            for key in ("attachment_id", "filename", "phase")
        )
    )


@dataclass
class Resolver:
    """Only the selected account's explicitly inventoried, registered libraries."""

    prefix: str
    documents: dict[str, dict[str, str]]
    allowed: dict[str, set[str]]
    attachment_ids: set[str] = field(default_factory=set)
    counts: dict[str, int] = field(
        default_factory=lambda: {
            "references_before": 0,
            "references_after": 0,
            "document_keys_changed": 0,
            "partner_keys_removed": 0,
            "lesson_messages_removed": 0,
            "cells_changed": 0,
        }
    )

    def source(self, row: Any) -> dict[str, Any]:
        _require(isinstance(row, dict), "source rows must be objects")
        if delegated_source(row, self.attachment_ids):
            return row
        if row.get("type") in {"web", "workspace_item"}:
            self.audit(row)
            return row
        _require(row.get("type") == "rag", "unsupported source kind")
        kb = row.get("kb_name")
        _require(isinstance(kb, str) and bool(kb), "source has no explicit library")
        name = kb.removeprefix(self.prefix)
        _require(name in self.documents, "source is outside the inventoried account libraries")
        _require(
            kb in {name, self.prefix + name},
            "shared and foreign library scopes are unsupported",
        )
        old, current = row.get("document_key"), row.get("document_id")
        _require(
            ("document_key" in row) != ("document_id" in row),
            "source must have exactly one document identity",
        )
        documents = self.documents[name]
        if "document_key" in row:
            _require(
                isinstance(old, str) and old in self.allowed[name],
                "reference is not inventoried",
            )
            candidates = ({documents[old]} if old in documents else set()) | (
                {old} if old in documents.values() else set()
            )
            _require(len(candidates) == 1, "reference is absent or ambiguous in registration")
            document_id = candidates.pop()
        else:
            _require(
                isinstance(current, str) and current in documents.values(),
                "current document ID is not registered in its library",
            )
            document_id = current
        _require(
            not document_id.startswith("attachment:"),
            "attachment identities need a separately approved migration",
        )
        rewritten = {key: item for key, item in row.items() if key != "document_key"}
        rewritten["document_id"] = document_id
        self.audit(rewritten, allow_document=True)
        self.counts["references_before"] += 1
        self.counts["document_keys_changed"] += int("document_key" in row)
        return rewritten

    def audit(self, value: Any, *, allow_document: bool = False) -> None:
        """Refuse known references outside the explicitly supported storage slots."""
        if isinstance(value, dict):
            forbidden = {
                "document_key",
                "source_document_key",
                "chunk_id",
                "chunkId",
                "chunk_ids",
                "passage_id",
                "attachment_id",
                "attachment",
                "_lesson_packet",
                "partner_group_references",
            }
            if not allow_document:
                forbidden.add("document_id")
            _require(
                not (forbidden & value.keys()), "unsupported reference or legacy field location"
            )
            for item in value.values():
                self.audit(item)
        elif isinstance(value, list):
            for item in value:
                self.audit(item)

    def metadata(self, value: Any, *, turn_event: bool = False) -> dict[str, Any]:
        _require(isinstance(value, dict), "metadata must be an object")
        if turn_event and attachment_progress_event(value):
            return value
        value = dict(value)
        if "sources" in value:
            _require(
                isinstance(value["sources"], list),
                "legacy grouped sources need separate migration",
            )
            value["sources"] = [self.source(row) for row in value["sources"]]
        if "model_turn" in value:
            turn = value["model_turn"]
            _require(isinstance(turn, dict), "model turn must be an object")
            _require(turn.get("version") == 1, "unknown model turn version")
            messages = turn.get("messages")
            _require(isinstance(messages, list), "model turn has no messages")
            self.audit({key: item for key, item in turn.items() if key != "messages"})
            kept = []
            original_messages = []
            for message in messages:
                _require(isinstance(message, dict), "model message must be an object")
                unmarked = {key: item for key, item in message.items() if key != "_lesson_packet"}
                self.audit(unmarked)
                original_messages.append(unmarked)
                if "_lesson_packet" in message:
                    _require(
                        message["_lesson_packet"] is True
                        and message.get("role") == "user"
                        and not ({"tool_calls", "tool_call_id"} & message.keys()),
                        "lesson marker is not an independent retired user packet",
                    )
                    self.counts["lesson_messages_removed"] += 1
                else:
                    kept.append(message)
            # Strict replay readers reject the retired marker; retain its message
            # when validating the original protocol so deletion cannot repair it.
            _require(
                normalize_model_turn({**turn, "messages": original_messages}) is not None,
                "original model protocol is incomplete",
            )
            turn = {**turn, "messages": kept}
            _require(normalize_model_turn(turn) is not None, "model protocol would be incomplete")
            value["model_turn"] = turn
        self.audit(
            {
                key: item
                for key, item in value.items()
                if key not in {"sources", "model_turn", "tm_turn_points"}
            }
        )
        return value


def _inputs(
    data_root: Path, account_id: str, inventory: Path
) -> tuple[Path, Resolver, dict[Path, bytes]]:
    _canonical(data_root)
    _require(data_root.is_dir(), "backend data root is absent")
    _require(
        bool(account_id)
        and account_id not in {".", ".."}
        and not any(char in account_id for char in "/\\:"),
        "account ID is invalid",
    )
    account = data_root if account_id == "local-admin" else data_root / "users" / account_id
    _canonical(account)
    database = account / "user" / "chat_history.db"
    _canonical(database)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{database}{suffix}")
        _require(
            not sidecar.exists() and not sidecar.is_symlink(),
            "stop writers and checkpoint SQLite first",
        )
    raw = _read(inventory)
    try:
        manifest = _json(raw)
        sources = _sources(manifest)
        # Check the entire inventory's scope before preflight can read any metadata.
        for source, row in zip(sources, manifest["sources"], strict=True):
            metadata = source.metadata_file
            _canonical(metadata)
            _require(
                metadata.parent.parent == account / "knowledge_bases"
                and metadata.name == "metadata.json"
                and row["kind"] == "library"
                and source.source_id == f"{account_id}/{metadata.parent.name}",
                "inventory identity does not match account and library storage",
            )
        _preflight_sources(inventory, sources, raw)
    except PreflightError:
        raise MigrationError("registered-reference preflight refused the inventory") from None
    snapshots = {inventory: raw}
    documents: dict[str, dict[str, str]] = {}
    allowed: dict[str, set[str]] = {}
    for source in sources:
        metadata = source.metadata_file
        metadata_raw = _read(metadata)
        snapshots[metadata] = metadata_raw
        value = _json(metadata_raw)
        _require(value["library_search_label"] == source.library_label, "library label changed")
        documents[metadata.parent.name] = {
            path: entry["document_id"] for path, entry in value["library_search_documents"].items()
        }
        allowed[metadata.parent.name] = set(source.document_keys)
    prefix = "admin:kb:" if account_id == "local-admin" else "user:kb:"
    attachment_ids = set()
    catalog = account / "evidence" / f"account-{quote(account_id, safe='')}" / "attachments.sqlite"
    _canonical(catalog)
    if catalog.exists():
        for suffix in ("-wal", "-shm", "-journal"):
            _require(not Path(f"{catalog}{suffix}").exists(), "checkpoint attachment catalog first")
        snapshots[catalog] = _read(catalog)
        with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            for identity, owner, workspace in db.execute(
                "SELECT document_id,owner_id,workspace_id FROM documents"
            ):
                _require(
                    owner == account_id and workspace == "", "attachment catalog scope mismatch"
                )
                attachment_ids.add(identity)
    _preflight_sources(inventory, sources, raw)
    _unchanged(snapshots)
    return database, Resolver(prefix, documents, allowed, attachment_ids), snapshots


def _unchanged(snapshots: dict[Path, bytes]) -> None:
    for path, raw in snapshots.items():
        _require(_read(path) == raw, "migration input changed")


def _count_persisted_references(db: sqlite3.Connection, attachment_ids: set[str]) -> int:
    """Count actual target rows independently of the transformation's counters."""
    metadata = [
        _json(raw or "{}")
        for table in ("messages", "turn_events")
        for (raw,) in db.execute(f"SELECT metadata_json FROM {table}")
    ]
    for (raw,) in db.execute("SELECT events_json FROM messages"):
        metadata.extend(event.get("metadata", {}) for event in _json(raw or "[]"))
    count = 0
    for value in metadata:
        for source in value.get("sources", []):
            if delegated_source(source, attachment_ids):
                continue
            if source.get("type") == "rag":
                _require(
                    "document_key" not in source
                    and isinstance(source.get("document_id"), str)
                    and bool(source["document_id"]),
                    "an unmigrated document reference remains",
                )
                count += 1
    return count


def _plan(database: Path, before: bytes, resolver: Resolver) -> bytes:
    # Immutable mode cannot create WAL/SHM files during a preview. Sidecars are refused above.
    with (
        closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as source,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        source.backup(db)
        _require(
            db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "database is corrupt",
        )
        _require(
            not db.execute("PRAGMA foreign_key_check").fetchall(),
            "database has dangling relations",
        )
        statements = []
        for row_id, raw in db.execute("SELECT id, preferences_json FROM sessions").fetchall():
            value = _json(raw or "{}")
            _require(isinstance(value, dict), "session preferences must be an object")
            _require(not value.get("workspace_id"), "archived workspace scope is unsupported")
            updated = dict(value)
            if "partner_group_references" in updated:
                empty = updated["partner_group_references"]
                _require(
                    empty is None or empty == "" or empty == [] or empty == {},
                    "non-empty partner references need manual review",
                )
                del updated["partner_group_references"]
                resolver.counts["partner_keys_removed"] += 1
            resolver.audit(updated)
            if updated != value:
                statements.append(
                    (
                        "UPDATE sessions SET preferences_json=? WHERE id=?",
                        _encode(updated).decode(),
                        row_id,
                    )
                )
        for row_id, metadata, events, attachments in db.execute(
            "SELECT id, metadata_json, events_json, attachments_json FROM messages"
        ).fetchall():
            _require(isinstance(_json(attachments or "[]"), list), "attachments must be a list")
            value = _json(metadata or "{}")
            updated = resolver.metadata(value)
            if updated != value:
                statements.append(
                    (
                        "UPDATE messages SET metadata_json=? WHERE id=?",
                        _encode(updated).decode(),
                        row_id,
                    )
                )
            event_rows = _json(events or "[]")
            _require(isinstance(event_rows, list), "message events must be a list")
            new_events = []
            for event in event_rows:
                _require(isinstance(event, dict), "message event must be an object")
                new_events.append(
                    {**event, "metadata": resolver.metadata(event.get("metadata", {}))}
                    if "metadata" in event
                    else event
                )
                resolver.audit({key: item for key, item in event.items() if key != "metadata"})
            if new_events != event_rows:
                statements.append(
                    (
                        "UPDATE messages SET events_json=? WHERE id=?",
                        _encode(new_events).decode(),
                        row_id,
                    )
                )
        for row_id, raw in db.execute("SELECT id, metadata_json FROM turn_events").fetchall():
            value = _json(raw or "{}")
            updated = resolver.metadata(value, turn_event=True)
            if updated != value:
                statements.append(
                    (
                        "UPDATE turn_events SET metadata_json=? WHERE id=?",
                        _encode(updated).decode(),
                        row_id,
                    )
                )
        _require(_read(database) == before, "database changed during preview")
        for sql, value, row_id in statements:
            cursor = db.execute(sql, (value, row_id))
            _require(cursor.rowcount == 1, "migration target is not unique")
        db.commit()
        resolver.counts["cells_changed"] = len(statements)
        resolver.counts["references_after"] = _count_persisted_references(
            db, resolver.attachment_ids
        )
        _require(
            resolver.counts["references_before"] == resolver.counts["references_after"],
            "reference counts changed",
        )
        return db.serialize() if statements else before


def _sync(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _backup_alias(path: Path) -> Path | None:
    """Recognize only an interrupted publication's one private, same-inode link."""
    _canonical(path)
    info = path.stat()
    _require(
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.geteuid()
        and info.st_nlink in {1, 2},
        "backup must be a private file with no unexplained aliases",
    )
    if info.st_nlink == 1:
        return None
    aliases = []
    for candidate in path.parent.glob(".reference-migration-*"):
        _canonical(candidate)
        other = candidate.stat()
        if (info.st_dev, info.st_ino) == (other.st_dev, other.st_ino):
            aliases.append(candidate)
    _require(len(aliases) == 1, "backup has an unexplained hard link")
    return aliases[0]


def _read_backup(path: Path) -> bytes:
    _backup_alias(path)
    return path.read_bytes()


def _backup_layout(directory: Path) -> tuple[Path, ...]:
    names = {"before.sqlite3", "after.sqlite3", "receipt.json"}
    aliases = {
        alias
        for name in names
        if (path := directory / name).exists()
        if (alias := _backup_alias(path)) is not None
    }
    staged = []
    for path in directory.iterdir():
        _canonical(path)
        if path.name in names or path in aliases:
            continue
        _require(
            path.name.startswith(".reference-migration-"),
            "backup directory contains unrelated files",
        )
        info = path.stat()
        _require(
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1,
            "backup staging file must be private with no aliases",
        )
        staged.append(path)
    return tuple(staged)


def _recover_staged(directory: Path, expected: tuple[bytes, ...], *, apply: bool) -> None:
    """Remove unpublished snapshots only after every candidate matches the audited plan."""
    if not directory.exists():
        return
    staged = _backup_layout(directory)
    for path in staged:
        _require(
            _read_backup(path) in expected,
            "backup directory contains an unrelated temporary file",
        )
    if apply and staged:
        for path in staged:
            path.unlink()
        _sync(directory)


def _publish(
    path: Path,
    raw: bytes,
    *,
    replace: bool = False,
    original: os.stat_result | None = None,
) -> None:
    if not replace and path.exists():
        _require(_read_backup(path) == raw, "existing backup is not from this migration")
        alias = _backup_alias(path)
        if alias is not None:
            alias.unlink()
        _sync(path.parent)
        return
    descriptor, name = tempfile.mkstemp(prefix=".reference-migration-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            if original is not None:
                os.fchmod(stream.fileno(), stat.S_IMODE(original.st_mode))
                info = os.fstat(stream.fileno())
                if (info.st_uid, info.st_gid) != (original.st_uid, original.st_gid):
                    os.fchown(stream.fileno(), original.st_uid, original.st_gid)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
        _sync(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
        _sync(path.parent)


def migrate(
    data_root: Path,
    account_id: str,
    inventory: Path,
    backup: Path,
    *,
    apply: bool = False,
    reverse: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Preview or atomically migrate one account's registered document references.

    All paths are explicit, absolute offline inputs. ``account_id`` selects the
    existing admin or user storage layout, never an ambient identity. ``inventory``
    uses the registration preflight format with account-qualified source IDs.
    A new private ``backup`` directory holds exact before/after states and a receipt.
    ``apply`` requires ``offline`` acknowledgement; ``reverse`` selects the original
    state and can be previewed without ``apply``. Attachment and passage source rows
    pass through unchanged. Unknown scopes, malformed/ambiguous registered references
    and changed inputs raise MigrationError.
    """
    _require(
        not apply or offline, "writes require explicit confirmation that all writers are stopped"
    )
    _canonical(backup)
    _require(
        not backup.is_relative_to(data_root) and not data_root.is_relative_to(backup),
        "backup and backend input trees must be separate",
    )
    if backup.exists():
        _require(
            backup.is_dir() and stat.S_IMODE(backup.stat().st_mode) & 0o077 == 0,
            "backup directory must be private",
        )
        _backup_layout(backup)
    database, resolver, snapshots = _inputs(data_root, account_id, inventory)
    before = _read(database)
    inputs = {str(path): _digest(raw) for path, raw in snapshots.items()}
    context = {"database": str(database), "account_id": account_id, "inputs": inputs}
    receipt_path = backup / "receipt.json"
    if receipt_path.exists():
        receipt_raw = _read_backup(receipt_path)
        receipt = _json(receipt_raw)
        _require(
            isinstance(receipt, dict) and receipt.get("format") == "registered-reference-backup",
            "backup format is unsupported",
        )
        # Older receipts do not establish that the stricter reference audit ran.
        _require(receipt.get("version") == 2, "backup receipt version is unsupported")
        _require(
            receipt.get("context") == context,
            "backup scope or inputs changed",
        )
        old, new = _read_backup(backup / "before.sqlite3"), _read_backup(backup / "after.sqlite3")
        _require(
            receipt.get("before_sha256") == _digest(old)
            and receipt.get("after_sha256") == _digest(new),
            "backup snapshots are damaged",
        )
        _require(before in (old, new), "database changed after migration; restore refused")
        target = old if reverse else new
        _unchanged({**snapshots, database: before})
        _recover_staged(backup, (old, new, receipt_raw), apply=apply)
        if apply:
            for name, raw in (
                ("before.sqlite3", old),
                ("after.sqlite3", new),
                ("receipt.json", receipt_raw),
            ):
                _publish(backup / name, raw)
            _unchanged({**snapshots, database: before})
        if apply and before != target:
            _publish(database, target, replace=True, original=database.stat())
        return {
            "full_migration_ready": False,
            "mode": ("reverse" if apply else "reverse-dry-run")
            if reverse
            else ("apply" if apply else "dry-run"),
            "database_changed": apply and before != target,
            "already_at_target": before == target,
        }
    _require(not reverse, "reverse requires a complete backup receipt")
    after = _plan(database, before, resolver)
    _unchanged({**snapshots, database: before})
    for name, raw in (("before.sqlite3", before), ("after.sqlite3", after)):
        if (path := backup / name).exists():
            _require(_read_backup(path) == raw, "existing backup is not from this migration")
    receipt = {
        "format": "registered-reference-backup",
        "version": 2,
        "context": context,
        "before_sha256": _digest(before),
        "after_sha256": _digest(after),
        "counts": resolver.counts,
    }
    receipt_raw = _encode(receipt)
    _recover_staged(backup, (before, after, receipt_raw), apply=apply)
    if apply and before != after:
        if not backup.exists():
            backup.mkdir(mode=0o700)
        # Also retry the parent sync if an earlier run died just after mkdir.
        _sync(backup.parent)
        _require(
            backup.is_dir() and stat.S_IMODE(backup.stat().st_mode) & 0o077 == 0,
            "backup directory must be private",
        )
        _backup_layout(backup)
        _publish(backup / "before.sqlite3", before)
        _publish(backup / "after.sqlite3", after)
        _publish(receipt_path, receipt_raw)
        _unchanged({**snapshots, database: before})
        _publish(database, after, replace=True, original=database.stat())
    return {
        "full_migration_ready": False,
        "mode": "apply" if apply else "dry-run",
        "database_changed": apply and before != after,
        **resolver.counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--backup-dir", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--reverse", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = migrate(
            args.data_root,
            args.account_id,
            args.inventory,
            args.backup_dir,
            apply=(args.apply or args.reverse) and not args.dry_run,
            reverse=args.reverse,
            offline=args.offline,
        )
    except (MigrationError, OSError, sqlite3.Error, PreflightError):
        print("reference migration refused: unsafe or unsupported offline inputs", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
