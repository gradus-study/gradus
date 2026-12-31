"""Delete when: the approved attachment and reference migration is complete and rolled back if needed."""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from typing import Any


class InventoryError(ValueError):
    """An explicit inventory cannot safely describe a single-account migration scope."""


@dataclass
class Report:
    account_id: str
    references: list[dict[str, Any]] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    archives: list[dict[str, Any]] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        return {
            "format": "gradus-private-library-reference-inventory",
            "version": 1,
            "account_id": self.account_id,
            "read_only": True,
            "full_migration_ready": False,
            "references": self.references,
            "attachments": self.attachments,
            "archives": self.archives,
            "blockers": sorted(set(self.blockers)),
        }


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise InventoryError("JSON objects must not contain duplicate keys")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise InventoryError("JSON must not contain non-finite constants")


def _read_json(path: Path, label: str) -> tuple[Any, bytes]:
    try:
        raw = path.read_bytes()
        return (
            json.loads(
                raw,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            ),
            raw,
        )
    except InventoryError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise InventoryError(f"{label} must contain readable unique-key JSON") from None


def _validate_path(path: Path, root: Path, *, directory: bool = False) -> None:
    if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
        raise InventoryError("all inputs must be canonical paths inside account_root")
    try:
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise InventoryError("inventory inputs must not use symbolic links")
        info = path.stat()
    except InventoryError:
        raise
    except (OSError, ValueError):
        raise InventoryError("inventory input is unavailable") from None
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not expected or (not directory and info.st_nlink != 1):
        raise InventoryError("inventory inputs must be regular single-link files or directories")


def _manifest(path: Path) -> tuple[dict[str, Any], dict[Path, bytes]]:
    try:
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise InventoryError("inventory inputs must not use symbolic links")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise InventoryError("inventory manifest must be an unaliased regular file")
    except InventoryError:
        raise
    except (OSError, ValueError):
        raise InventoryError("inventory manifest is unavailable") from None
    try:
        raw = path.read_bytes()
        value = json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except InventoryError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise InventoryError("inventory manifest must be readable unique-key JSON") from None
    expected = {
        "format",
        "version",
        "account_id",
        "account_root",
        "session_db",
        "attachment_catalog",
        "parse_db",
        "attachment_roots",
        "archives",
    }
    if (
        not isinstance(value, dict)
        or set(value) != expected
        or value["format"] != "gradus-reference-inventory-input"
        or value["version"] != 1
        or not isinstance(value["account_id"], str)
        or not value["account_id"]
    ):
        raise InventoryError("inventory manifest fields or version are invalid")
    root = Path(value["account_root"])
    if not root.is_absolute() or ".." in root.parts or root.as_posix() != value["account_root"]:
        raise InventoryError("account_root must be a canonical absolute path")
    root = Path(os.path.normpath(root))
    _validate_path(root, root, directory=True)

    if any(
        not isinstance(value[key], str) for key in ("session_db", "attachment_catalog", "parse_db")
    ):
        raise InventoryError("database paths must be strings")
    file_paths = [Path(value[key]) for key in ("session_db", "attachment_catalog", "parse_db")]
    roots = value["attachment_roots"]
    archives = value["archives"]
    if not isinstance(roots, list) or not isinstance(archives, list):
        raise InventoryError("attachment_roots and archives must be lists")
    if any(
        not isinstance(item, dict)
        or set(item) != {"path", "workspace_id"}
        or not isinstance(item["path"], str)
        for item in roots
    ):
        raise InventoryError("each attachment root must declare path and workspace_id")
    if any(
        not isinstance(item, dict)
        or set(item) != {"path", "workspace_id"}
        or not isinstance(item["path"], str)
        for item in archives
    ):
        raise InventoryError("each archive must declare path and workspace_id")
    root_paths = [Path(item["path"]) for item in roots]
    archive_paths = [Path(item["path"]) for item in archives]
    if len(set(file_paths + root_paths + archive_paths)) != len(
        file_paths + root_paths + archive_paths
    ):
        raise InventoryError("inventory input paths must be unique")

    for item in roots:
        if not isinstance(item["workspace_id"], str):
            raise InventoryError("workspace_id must be a string")
    for item in archives:
        if not isinstance(item["workspace_id"], str):
            raise InventoryError("workspace_id must be a string")

    # Validate every listed input before reading any database or archive metadata.
    for file_path in file_paths + archive_paths:
        _validate_path(file_path, root)
    for database in file_paths:
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{database}{suffix}")
            if sidecar.exists() or sidecar.is_symlink():
                raise InventoryError("SQLite inputs with sidecars require an offline checkpoint")
    for directory in root_paths:
        _validate_path(directory, root, directory=True)
    return value, {path: raw}


def _read_database(path: Path, label: str) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection
    except sqlite3.Error:
        raise InventoryError(f"{label} cannot be opened read-only") from None


def _tables(db: sqlite3.Connection) -> set[str]:
    return {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def _json_cell(value: str | None, fallback: Any, label: str) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(
            value,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except InventoryError:
        raise
    except (TypeError, ValueError):
        raise InventoryError(f"{label} contains invalid JSON") from None


_REFERENCE_FIELDS = {
    "document_id": "document_id",
    "document_key": "document_key",
    "chunk_id": "chunk_id",
    "chunkId": "chunkId",
    "passage_id": "passage_id",
}


def _collect_references(
    value: Any, location: str, output: list[dict[str, Any]], *, depth: int = 0
) -> None:
    if depth > 80:
        raise InventoryError("stored JSON nesting exceeds the supported limit")
    if isinstance(value, dict):
        for field_name, kind in _REFERENCE_FIELDS.items():
            if field_name not in value:
                continue
            item = value[field_name]
            if not isinstance(item, str) or not item:
                raise InventoryError("reference identity fields must be non-empty strings")
            output.append({"kind": kind, "value": item, "location": location})
        for key, child in value.items():
            if key in {"chunk_ids", "passage_ids"}:
                if not isinstance(child, list) or any(
                    not isinstance(item, str) or not item for item in child
                ):
                    raise InventoryError("passage reference lists must contain non-empty strings")
                kind = "chunk_id" if key == "chunk_ids" else "passage_id"
                output.extend({"kind": kind, "value": item, "location": location} for item in child)
            else:
                _collect_references(child, location, output, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            _collect_references(child, location, output, depth=depth + 1)


def _stored_references(manifest: dict[str, Any], report: Report) -> None:
    path = Path(manifest["session_db"])
    before = path.read_bytes()
    with closing(_read_database(path, "session database")) as db:
        required = {"sessions", "messages"}
        if not required.issubset(_tables(db)):
            raise InventoryError("session database schema is unsupported")
        for row in db.execute("SELECT id, preferences_json FROM sessions ORDER BY id"):
            preferences = _json_cell(row["preferences_json"], {}, "session preferences")
            _collect_references(preferences, f"session:{row['id']}:preferences", report.references)
        columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
        required_columns = {
            "id",
            "session_id",
            "role",
            "attachments_json",
            "metadata_json",
            "events_json",
        }
        if not required_columns.issubset(columns):
            raise InventoryError("message database schema is unsupported")
        for row in db.execute(
            "SELECT id,session_id,role,attachments_json,metadata_json,events_json "
            "FROM messages ORDER BY id"
        ):
            base = f"message:{row['id']}"
            attachments = _json_cell(row["attachments_json"], [], f"{base} attachments")
            if not isinstance(attachments, list):
                raise InventoryError("message attachments must be lists")
            for ordinal, item in enumerate(attachments):
                if not isinstance(item, dict):
                    raise InventoryError("message attachment records must be objects")
                if item.get("type") == "quote":
                    continue
                identity = item.get("id") or item.get("attachment_id")
                if not isinstance(identity, str) or not identity:
                    raise InventoryError("message attachment has no stable id")
                report.attachments.append(
                    {
                        "account_id": report.account_id,
                        "session_id": row["session_id"],
                        "url_session_id": _session_id_from_url(item.get("url")) or "",
                        "attachment_id": identity,
                        "filename": item.get("filename", ""),
                        "mime_type": item.get("mime_type", ""),
                        "location": f"{base}:attachments:{ordinal}",
                        "workspace_id": "",
                    }
                )
            _collect_references(
                _json_cell(row["metadata_json"], {}, f"{base} metadata"),
                f"{base}:metadata",
                report.references,
            )
            _collect_references(
                _json_cell(row["events_json"], [], f"{base} events"),
                f"{base}:events",
                report.references,
            )
        if "turn_events" in _tables(db):
            for row in db.execute("SELECT id,metadata_json FROM turn_events ORDER BY id"):
                _collect_references(
                    _json_cell(row["metadata_json"], {}, "turn event metadata"),
                    f"turn_event:{row['id']}:metadata",
                    report.references,
                )
    if path.read_bytes() != before:
        raise InventoryError("session database changed during inventory")


def _session_id_from_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    marker = "/files/attachments/"
    if marker not in url:
        return None
    parts = url.split(marker, 1)[1].split("/")
    return parts[0] if len(parts) >= 3 and parts[0] else None


def _catalog(manifest: dict[str, Any], report: Report) -> None:
    path = Path(manifest["attachment_catalog"])
    before = path.read_bytes()
    with closing(_read_database(path, "attachment catalog")) as db:
        tables = _tables(db)
        if not {"libraries", "documents"}.issubset(tables):
            raise InventoryError("attachment catalog schema is unsupported")
        library_columns = {row[1] for row in db.execute("PRAGMA table_info(libraries)")}
        document_columns = {row[1] for row in db.execute("PRAGMA table_info(documents)")}
        if (
            not {"library_id", "owner_id", "session_id", "workspace_id", "access_list"}
            <= library_columns
        ):
            raise InventoryError("attachment library ownership schema is unsupported")
        if (
            not {
                "document_id",
                "library_id",
                "owner_id",
                "session_id",
                "workspace_id",
                "filename",
                "mime_type",
                "size_bytes",
                "sha256",
                "original_path",
                "saved_reference",
            }
            <= document_columns
        ):
            raise InventoryError("attachment document ownership schema is unsupported")
        library_rows = db.execute("SELECT * FROM libraries ORDER BY library_id").fetchall()
        libraries = {row["library_id"]: row for row in library_rows}
        if len(libraries) != len(library_rows):
            raise InventoryError("attachment catalog library identities are ambiguous")
        for document in db.execute("SELECT * FROM documents ORDER BY document_id"):
            library = libraries.get(document["library_id"])
            access_list = (
                _json_cell(library["access_list"], None, "attachment library access list")
                if library is not None
                else None
            )
            if (
                document["owner_id"] != report.account_id
                or library is None
                or library["owner_id"] != report.account_id
                or library["session_id"] != document["session_id"]
                or library["workspace_id"] != document["workspace_id"]
                or access_list != [report.account_id]
            ):
                raise InventoryError("attachment catalog ownership is inconsistent")
            original = Path(document["original_path"])
            root = Path(os.path.normpath(manifest["account_root"]))
            if (
                not original.is_absolute()
                or ".." in original.parts
                or not Path(os.path.normpath(original)).is_relative_to(root)
            ):
                raise InventoryError("attachment catalog original escapes account_root")
            report.attachments.append(
                {
                    "account_id": document["owner_id"],
                    "session_id": document["session_id"],
                    "workspace_id": document["workspace_id"],
                    "attachment_id": document["document_id"],
                    "filename": document["filename"],
                    "mime_type": document["mime_type"],
                    "size_bytes": document["size_bytes"],
                    "sha256": document["sha256"],
                    "original_path": document["original_path"],
                    "saved_reference": document["saved_reference"],
                    "library_id": document["library_id"],
                    "location": "attachment_catalog",
                }
            )
    if path.read_bytes() != before:
        raise InventoryError("attachment catalog changed during inventory")


def _parse_store(manifest: dict[str, Any], report: Report) -> None:
    path = Path(manifest["parse_db"])
    before = path.read_bytes()
    with closing(_read_database(path, "attachment parse store")) as db:
        tables = _tables(db)
        if not {"attachment_copies", "attachment_parses"} <= tables:
            raise InventoryError("attachment parse store schema is unsupported")
        if "attachment_chunks" in tables:
            required = {"session_id", "attachment_id", "page_index", "ordinal", "text"}
            columns = {row[1] for row in db.execute("PRAGMA table_info(attachment_chunks)")}
            if not required <= columns:
                raise InventoryError("legacy attachment passage schema is unsupported")
            for row in db.execute(
                "SELECT session_id,attachment_id,page_index,ordinal FROM attachment_chunks "
                "ORDER BY session_id,attachment_id,page_index,ordinal"
            ):
                report.references.append(
                    {
                        "kind": "legacy_attachment_passage",
                        "value": f"attachment:{row['attachment_id']}:{row['page_index']}:{row['ordinal']}",
                        "session_id": row["session_id"],
                        "attachment_id": row["attachment_id"],
                        "page_index": row["page_index"],
                        "ordinal": row["ordinal"],
                        "location": "attachment_chunks",
                    }
                )
        if "attachment_jobs" in tables:
            columns = {row[1] for row in db.execute("PRAGMA table_info(attachment_jobs)")}
            if not {"session_id", "attachment_id", "snapshot"} <= columns:
                raise InventoryError("attachment job schema is unsupported")
            for row in db.execute(
                "SELECT session_id,attachment_id,snapshot FROM attachment_jobs "
                "ORDER BY session_id,attachment_id"
            ):
                snapshot = _json_cell(row["snapshot"], {}, "attachment job snapshot")
                report.attachments.append(
                    {
                        "session_id": row["session_id"],
                        "attachment_id": row["attachment_id"],
                        "parse_snapshot": snapshot,
                        "location": "attachment_jobs",
                    }
                )
        if "attachment_copies" in tables:
            columns = {row[1] for row in db.execute("PRAGMA table_info(attachment_copies)")}
            if not {"session_id", "attachment_id", "library_ref"} <= columns:
                raise InventoryError("attachment copy schema is unsupported")
            for row in db.execute(
                "SELECT session_id,attachment_id,library_ref FROM attachment_copies "
                "ORDER BY session_id,attachment_id"
            ):
                report.attachments.append(
                    {
                        "session_id": row["session_id"],
                        "attachment_id": row["attachment_id"],
                        "library_ref": row["library_ref"],
                        "location": "attachment_copies",
                    }
                )
        if "attachment_parses" in tables:
            columns = {row[1] for row in db.execute("PRAGMA table_info(attachment_parses)")}
            if not {"session_id", "attachment_id", "state"} <= columns:
                raise InventoryError("attachment parse state schema is unsupported")
            for row in db.execute(
                "SELECT session_id,attachment_id,state FROM attachment_parses "
                "ORDER BY session_id,attachment_id"
            ):
                report.attachments.append(
                    {
                        "session_id": row["session_id"],
                        "attachment_id": row["attachment_id"],
                        "parse_state": row["state"],
                        "location": "attachment_parses",
                    }
                )
            report.blockers.append("attachment_parse_state_is_inventoried_not_migrated")
    if path.read_bytes() != before:
        raise InventoryError("attachment parse store changed during inventory")


def _attachment_roots(manifest: dict[str, Any], report: Report) -> None:
    for entry in manifest["attachment_roots"]:
        root = Path(entry["path"])
        workspace_id = entry["workspace_id"]
        for session_dir in sorted(root.iterdir()):
            if session_dir.is_symlink() or not session_dir.is_dir():
                raise InventoryError("attachment root contains an unsupported entry")
            for item in sorted(session_dir.iterdir()):
                if item.is_symlink() or not item.is_file() or item.stat().st_nlink != 1:
                    raise InventoryError("attachment root contains an unsafe file")
                name = item.name
                if name.startswith("parsed-"):
                    continue
                attachment_id, separator, filename = name.partition("_")
                if not separator or not attachment_id or not filename:
                    raise InventoryError("attachment original filename is unsupported")
                report.attachments.append(
                    {
                        "session_id": session_dir.name,
                        "workspace_id": workspace_id,
                        "attachment_id": attachment_id,
                        "filename": filename,
                        "path": str(item),
                        "size_bytes": item.stat().st_size,
                        "location": "attachment_root",
                    }
                )


def _archives(manifest: dict[str, Any], snapshots: dict[Path, bytes], report: Report) -> None:
    for entry in manifest["archives"]:
        path = Path(entry["path"])
        workspace_id = entry["workspace_id"]
        value, raw = _read_json(path, "conversation archive")
        snapshots[path] = raw
        if not isinstance(value, dict) or not isinstance(value.get("sessions"), list):
            raise InventoryError("conversation archive format is unsupported")
        count_before = len(report.references)
        attachment_count_before = len(report.attachments)
        for session in value["sessions"]:
            if not isinstance(session, dict) or not isinstance(session.get("messages", []), list):
                raise InventoryError("conversation archive session format is unsupported")
            session_id = session.get("session_id")
            if not isinstance(session_id, str) or not session_id:
                raise InventoryError("conversation archive session has no identity")
            for index, message in enumerate(session.get("messages", [])):
                if not isinstance(message, dict):
                    raise InventoryError("conversation archive message format is unsupported")
                _collect_references(
                    message.get("sources", {}),
                    f"archive:{path.name}:{session_id}:message:{index}:sources",
                    report.references,
                )
                attachments = message.get("attachments", [])
                if not isinstance(attachments, list):
                    raise InventoryError("archive message attachments must be a list")
                for ordinal, attachment in enumerate(attachments):
                    if not isinstance(attachment, dict):
                        raise InventoryError("archive message attachment must be an object")
                    if attachment.get("type") == "quote":
                        continue
                    attachment_id = attachment.get("id") or attachment.get("attachment_id")
                    filename = attachment.get("filename")
                    if not isinstance(attachment_id, str) or not attachment_id:
                        raise InventoryError("archive attachment has no stable id")
                    if not isinstance(filename, str) or not filename:
                        raise InventoryError("archive attachment has no filename")
                    url = attachment.get("url")
                    url_session_id = _session_id_from_url(url)
                    report.attachments.append(
                        {
                            "session_id": session_id,
                            "url_session_id": url_session_id or "",
                            "url_session_matches_archive": url_session_id == session_id
                            if url_session_id is not None
                            else None,
                            "attachment_id": attachment_id,
                            "filename": filename,
                            "url": url if isinstance(url, str) else "",
                            "workspace_id": workspace_id,
                            "location": f"archive:{path.name}:{session_id}:message:{index}:attachments:{ordinal}",
                        }
                    )
                _collect_references(
                    message.get("metadata", {}),
                    f"archive:{path.name}:{session_id}:message:{index}:metadata",
                    report.references,
                )
        report.archives.append(
            {
                "archive_name": path.name,
                "workspace_id": workspace_id,
                "sessions": len(value["sessions"]),
                "references": len(report.references) - count_before,
                "attachments": len(report.attachments) - attachment_count_before,
            }
        )


def _validate_attachment_tree(manifest: dict[str, Any], root: Path) -> None:
    """Reject unsafe entries before any database or archive metadata is read."""
    for entry in manifest["attachment_roots"]:
        directory = Path(entry["path"])
        for session_dir in directory.iterdir():
            if session_dir.is_symlink() or not session_dir.is_dir():
                raise InventoryError("attachment root contains an unsupported entry")
            for item in session_dir.iterdir():
                _validate_path(item, root)


def _inventory(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_absolute() or ".." in manifest_path.parts:
        raise InventoryError("manifest path must be absolute without parent traversal")
    manifest_path = Path(os.path.normpath(manifest_path))
    manifest, snapshots = _manifest(manifest_path)
    root = Path(os.path.normpath(manifest["account_root"]))
    paths = [Path(manifest[name]) for name in ("session_db", "attachment_catalog", "parse_db")]
    paths.extend(Path(item["path"]) for item in manifest["attachment_roots"])
    paths.extend(Path(item["path"]) for item in manifest["archives"])
    for path in paths:
        if (
            not path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != str(path)
            or not Path(os.path.normpath(path)).is_relative_to(root)
        ):
            raise InventoryError("all inputs must be canonical paths inside account_root")
    _validate_attachment_tree(manifest, root)
    report = Report(manifest["account_id"])
    _stored_references(manifest, report)
    _catalog(manifest, report)
    _parse_store(manifest, report)
    _attachment_roots(manifest, report)
    _archives(manifest, snapshots, report)
    for path, before in snapshots.items():
        _validate_path(path, root if path != manifest_path else path.parent)
        if path.read_bytes() != before:
            raise InventoryError("an inventory input changed during inventory")
    return report.payload()


def inventory(manifest_path: Path) -> dict[str, Any]:
    """Build a private, read-only inventory from explicitly scoped local inputs."""
    try:
        return _inventory(manifest_path)
    except InventoryError:
        raise
    except (OSError, sqlite3.Error, TypeError, KeyError, IndexError):
        raise InventoryError("an inventory input is malformed or unreadable") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = inventory(args.manifest)
    except InventoryError as error:
        print(f"inventory refused: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
