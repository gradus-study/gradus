# MIT-licensed project file (not derived from DeepTutor sources).
"""Backfill adders for legacy materials in account-owned knowledge libraries."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3

from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.file_io import atomic_write_json, shared_path_lock


def _workspace_roots(account_root: Path) -> list[Path]:
    roots = [account_root]
    catalog = account_root / "user" / ".runtime" / "workspaces.sqlite3"
    if catalog.is_symlink() or not catalog.resolve().is_relative_to(account_root):
        raise ValueError("Redirected workspace catalog")
    if not catalog.is_file():
        return roots
    with sqlite3.connect(f"{catalog.resolve().as_uri()}?mode=ro", uri=True) as conn:
        rows = conn.execute("SELECT payload FROM workspaces").fetchall()
    for (payload,) in rows:
        binding = json.loads(payload)
        if binding.get("kind") != "workspace" or binding.get("owner_id") != account_root.name:
            continue
        candidate = Path(binding["path"]).resolve()
        users_root = account_root.parent.resolve()
        if candidate.is_relative_to(users_root) and not candidate.is_relative_to(
            account_root.resolve()
        ):
            # A workspace inside another account's storage is never this owner's.
            raise ValueError("Workspace points into another account")
        if not candidate.is_dir():
            raise OSError("Workspace directory unavailable")
        for directory in (candidate / ".deeptutor", candidate / ".deeptutor" / "data"):
            if directory.is_symlink():
                raise ValueError("Redirected workspace storage")
        roots.append(candidate / ".deeptutor" / "data")
    return list(dict.fromkeys(roots))


def _libraries(account_root: Path, owner_id: str):
    for workspace_root in _workspace_roots(account_root):
        base = workspace_root / "knowledge_bases"
        config_path = base / "kb_config.json"
        if not base.is_dir():
            continue
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        entries = config.get("knowledge_bases") or {}
        for kb_dir in sorted(base.iterdir()):
            if not kb_dir.is_dir():
                continue
            name = kb_dir.name
            entry = entries.get(name) or {}
            if entry.get("owner_id") not in (None, "", owner_id):
                continue
            for path in (base, kb_dir, kb_dir / "metadata.json", kb_dir / "raw"):
                if path.is_symlink():
                    raise ValueError("Redirected library storage")
            yield name, kb_dir


def _missing_adders(kb_dir: Path) -> tuple[dict, list[str]]:
    metadata_path = kb_dir / "metadata.json"
    metadata = (
        json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.exists() else {}
    )
    adders = metadata.get("adders") or {}
    if not isinstance(adders, dict):
        raise ValueError("Invalid adders")
    raw = kb_dir / "raw"
    paths = (
        sorted(
            path.relative_to(raw).as_posix()
            for path in raw.rglob("*")
            if path.is_file() and not path.is_symlink()
        )
        if raw.is_dir()
        else []
    )
    missing = [path for path in paths if path not in adders]
    return metadata, missing


def migrate(data_root: Path, *, apply: bool, backup_root: Path | None = None) -> int:
    data_root = data_root.resolve()
    if (data_root / "users").is_symlink():
        raise ValueError("Redirected account storage")
    targets = []
    for account_root in (
        sorted((data_root / "users").iterdir()) if (data_root / "users").is_dir() else []
    ):
        if not account_root.is_dir() or account_root.is_symlink():
            continue
        owner_id = account_root.name
        for name, kb_dir in _libraries(account_root, owner_id):
            _, missing = _missing_adders(kb_dir)
            # Output intentionally includes no account or material identifiers.
            print(f"{json.dumps(name, ensure_ascii=False)}: {len(missing)}")
            if missing:
                targets.append((kb_dir, owner_id))
    if not apply or not targets:
        return 0

    with ExitStack() as locks:
        pending = []
        for kb_dir, owner_id in sorted(set(targets)):
            locks.enter_context(shared_path_lock(kb_dir / "metadata.json"))
            metadata, missing = _missing_adders(kb_dir)
            if missing:
                pending.append((kb_dir, owner_id, metadata, missing))
        if not pending:
            return 0
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        parent = backup_root or data_root / "system" / "backups"
        backup_dir = parent / f"legacy-material-adders-{timestamp}"
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        manifest = {}
        # Keep every metadata lock through backup and replacement.
        for index, (kb_dir, _, _, _) in enumerate(pending):
            metadata_path = kb_dir / "metadata.json"
            relative = (
                metadata_path.relative_to(data_root)
                if metadata_path.is_relative_to(data_root)
                else Path("external") / str(index) / "metadata.json"
            )
            manifest[str(relative)] = {
                "source": str(metadata_path),
                "existed": metadata_path.exists(),
            }
            if metadata_path.exists():
                backup_path = backup_dir / relative
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(metadata_path, backup_path)
                with backup_path.open("rb") as backup:
                    os.fsync(backup.fileno())
        atomic_write_json(backup_dir / "manifest.json", manifest, durable=True)
        for kb_dir, owner_id, metadata, missing in pending:
            metadata_path = kb_dir / "metadata.json"
            adders = metadata.get("adders") or {}
            metadata["adders"] = adders
            for key in missing:
                adders.setdefault(key, owner_id)
            atomic_write_json(metadata_path, metadata, durable=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write missing adders")
    parser.add_argument(
        "--data-root", type=Path, help="runtime data root (defaults to the configured data root)"
    )
    parser.add_argument(
        "--backup-dir", type=Path, help="backup directory (default: data/system/backups/...)"
    )
    args = parser.parse_args(argv)
    root = args.data_root or get_runtime_data_root()
    try:
        return migrate(root, apply=args.apply, backup_root=args.backup_dir)
    except Exception as exc:
        print(f"Migration failed ({type(exc).__name__}).")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
