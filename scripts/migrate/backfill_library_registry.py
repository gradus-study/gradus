"""Delete when: the library registry backfill rollback period has ended."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import tempfile
from uuid import uuid4


def _backup_path(metadata_file: Path) -> Path:
    return metadata_file.with_name(metadata_file.name + ".lss05-backup")


def _imported_document_ids(store_root: Path, label: str) -> dict[str, str]:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", label) is None:
        raise ValueError("The service library label is invalid.")
    catalog = store_root / "service-row-ids.sqlite3"
    if not catalog.is_file():
        raise FileNotFoundError("The service import id map does not exist.")
    connection = sqlite3.connect(f"{catalog.resolve().as_uri()}?mode=ro", uri=True)
    try:
        has_mapping = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_id_map'"
        ).fetchone()
        if not has_mapping:
            raise ValueError("The service import id map has not been recorded.")
        old_to_new = dict(
            connection.execute(
                "SELECT old_id, new_id FROM library_id_map "
                "WHERE library_label=? AND entity_kind='document'",
                (label,),
            )
        )
        location = (
            connection.execute(
                "SELECT path FROM library_locations WHERE label=?", (label,)
            ).fetchone()
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_locations'"
            ).fetchone()
            else None
        )
    finally:
        connection.close()

    database = Path(location[0]) if location else store_root / f"{label}.sqlite3"
    if not database.is_file():
        raise FileNotFoundError("The imported library store does not exist.")
    library = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        imported = {
            str(row[0]) for row in library.execute("SELECT document_key FROM library_documents")
        }
    finally:
        library.close()
    if len(imported) != len(old_to_new) or imported != set(old_to_new.values()):
        raise ValueError("The document id map does not match the imported document count.")
    return {str(new): str(old) for old, new in old_to_new.items()}


def _atomic_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _registry_plan(store_root: Path, label: str, metadata_file: Path) -> dict:
    old_by_new = _imported_document_ids(store_root, label)
    imported_ids = set(old_by_new)
    entries = {}
    for document_id in sorted(imported_ids):
        old_key = old_by_new[document_id]
        relative = PurePosixPath(old_key)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("An imported document key is not a safe relative path.")
        entries[relative.as_posix()] = {
            "document_id": document_id,
            "path": relative.as_posix(),
        }

    if not metadata_file.is_file():
        raise FileNotFoundError("Backend metadata must exist before it can be backed up.")
    original = json.loads(metadata_file.read_text(encoding="utf-8"))
    if not isinstance(original, dict):
        raise ValueError("Backend metadata must contain a JSON object.")
    updated = dict(original)
    updated["library_search_label"] = label
    updated["library_search_documents"] = entries
    if len(updated["library_search_documents"]) != len(imported_ids):
        raise ValueError("Registry document count does not match the imported document count.")
    encoded = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return {
        "metadata_file": metadata_file,
        "before": metadata_file.read_bytes(),
        "after": encoded,
        "document_count": len(imported_ids),
    }


def planned_document_ids(store_root: Path, label: str, metadata_file: Path) -> dict[str, str]:
    """The ``path -> document id`` registry a backfill would write, without writing it."""
    plan = _registry_plan(store_root, label, metadata_file)
    documents = json.loads(plan["after"])["library_search_documents"]
    return {path: entry["document_id"] for path, entry in documents.items()}


def _include_raw_documents(plan: dict) -> int:
    """Preserve existing ids and allocate ids for raw files absent from the service map."""
    original = json.loads(plan["before"])
    updated = json.loads(plan["after"])
    documents = updated["library_search_documents"]
    existing = original.get("library_search_documents", {})
    for path, entry in existing.items():
        if path in documents and entry != documents[path]:
            raise ValueError("An existing document id conflicts with the service import map.")
        documents[path] = entry
    raw = plan["metadata_file"].parent / "raw"
    allocated = 0
    for file in sorted(raw.rglob("*")):
        relative = file.relative_to(raw)
        if not file.is_file() or any(part.startswith(".") for part in relative.parts):
            continue
        key = relative.as_posix()
        if key not in documents:
            documents[key] = {"document_id": str(uuid4()), "path": key}
            allocated += 1
    plan["after"] = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return allocated


def backfill_registry(
    store_root: Path,
    label: str,
    metadata_file: Path,
    *,
    dry_run: bool,
) -> dict[str, int | bool]:
    plan = _registry_plan(store_root, label, metadata_file)
    allocated = _include_raw_documents(plan)
    if dry_run:
        return {
            "documents": int(plan["document_count"]),
            "allocated": allocated,
            "written": False,
            "dry_run": True,
        }
    backup = _backup_path(metadata_file)
    before = plan["before"]
    if before is not None and not backup.exists():
        _atomic_bytes(backup, before)
    if before != plan["after"]:
        _atomic_bytes(metadata_file, plan["after"])
    return {
        "documents": int(plan["document_count"]),
        "allocated": allocated,
        "written": before != plan["after"],
        "dry_run": False,
    }


def restore_registry(metadata_file: Path) -> None:
    backup = _backup_path(metadata_file)
    if not backup.is_file():
        raise FileNotFoundError(f"Registry backup does not exist: {backup}")
    _atomic_bytes(metadata_file, backup.read_bytes())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--store-root", type=Path)
    parser.add_argument("--library-id")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args()
    if args.restore:
        if args.dry_run or args.store_root is not None or args.library_id is not None:
            parser.error("--restore only accepts --metadata")
        restore_registry(args.metadata)
        print(json.dumps({"restored": True}))
        return 0
    if args.store_root is None or args.library_id is None:
        parser.error("--store-root and --library-id are required unless restoring")
    if args.dry_run:
        plan = _registry_plan(args.store_root, args.library_id, args.metadata)
        print(plan["after"].decode("utf-8"), end="")
    print(
        json.dumps(
            backfill_registry(
                args.store_root, args.library_id, args.metadata, dry_run=args.dry_run
            ),
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
