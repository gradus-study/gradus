"""Remove retired model services, optional tools, and document parser settings.

Delete when: staging and production have migrated and the rollback period is over.
Run on staging and production at the next release before this code ships.
Stop the application first; advisory locks exclude concurrent migration runs.
Pass the deployment data directory with --data-root. Dry-run is the default;
--apply saves byte-for-byte .before-settings-migration.bak backups before writes.
Only imagegen/videogen services are removed; other unknown services need review.
Malformed tool selections are refused rather than replaced with new defaults.
document_parsing.json and mineru.json are deleted; dry-run prints the stored
engine and feature-toggle values so the operator can review them before removal.
Run from the repository root: python -m scripts.migrate.settings_catalog_and_tools
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Any

from deeptutor.services.path_service import PathService
from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES


def _account_roots(root: Path) -> list[Path]:
    roots = [root]
    users = root / "users"
    if users.is_symlink():
        raise ValueError(f"Refusing symbolic link: {users}")
    if users.is_dir():
        for user in sorted(users.iterdir()):
            if user.is_symlink():
                raise ValueError(f"Refusing symbolic link: {user}")
            if user.is_dir():
                roots.append(user)
    return roots


def _settings_files(root: Path) -> list[Path]:
    files = []
    for account_root in _account_roots(root):
        if (account_root / "user").is_symlink():
            raise ValueError(f"Refusing symbolic link: {account_root / 'user'}")
        paths = PathService(workspace_root=account_root)
        # Resolve both shared and personal catalogs through the same path
        # service used by the application for each account workspace.
        names = ("model_catalog", "interface")
        for name in names:
            path = paths.get_settings_file(name)
            if any(parent.is_symlink() for parent in (path, *path.parents)):
                raise ValueError(f"Refusing symbolic link in settings path: {path}")
            if path.is_file():
                files.append(path)
    return files


def _retired_document_parsing_files(root: Path) -> list[Path]:
    files = []
    for account_root in _account_roots(root):
        settings_dir = PathService(workspace_root=account_root).get_settings_dir()
        if settings_dir.is_symlink():
            raise ValueError(f"Refusing symbolic link: {settings_dir}")
        for name in ("document_parsing.json", "mineru.json"):
            path = settings_dir / name
            if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
                raise ValueError(f"Refusing symbolic link in settings path: {path}")
            if path.is_file():
                files.append(path)
    return files


def _document_parsing_preview(path: Path, original: bytes) -> str:
    try:
        payload = json.loads(original)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "unreadable JSON; no values displayed"
    if not isinstance(payload, dict):
        return "settings are not an object; no values displayed"
    keys = ("engine", "auto_ocr_fallback", "visual_assets_referenced_blocks_only")
    values = {key: payload[key] for key in keys if key in payload}
    return json.dumps(values, ensure_ascii=False, sort_keys=True)


def _migrated(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    if path.stem == "model_catalog":
        services = payload.get("services", {})
        if not isinstance(services, dict):
            raise ValueError(f"{path}: services must be an object")
        for name in ("imagegen", "videogen"):
            services.pop(name, None)
    elif "enabled_optional_tools" in payload:
        value = payload["enabled_optional_tools"]
        if not isinstance(value, list):
            raise ValueError(f"{path}: enabled_optional_tools must be a list; repair it explicitly")
        payload["enabled_optional_tools"] = [
            name for name in value if isinstance(name, str) and name in USER_TOGGLEABLE_TOOL_NAMES
        ]
    return payload


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace(path: Path, payload: dict[str, Any]) -> None:
    before = path.stat()
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            try:
                os.fchown(stream.fileno(), before.st_uid, before.st_gid)
            except PermissionError:
                pass  # An unprivileged operator cannot give a file to another owner.
            os.fchmod(stream.fileno(), stat.S_IMODE(before.st_mode))
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.data_root.is_symlink() or not args.data_root.is_dir():
            raise ValueError("--data-root must be an existing directory, not a symbolic link")
        with ExitStack() as stack:
            changes = []
            root = args.data_root.resolve()
            retired_files = set(_retired_document_parsing_files(root))
            for path in (*_settings_files(root), *sorted(retired_files)):
                stream = stack.enter_context(path.open("rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                original = stream.read()
                payload = json.loads(original)
                if not isinstance(payload, dict):
                    raise ValueError(f"{path}: settings must be an object")
                updated = None if path in retired_files else _migrated(path, json.loads(original))
                if path in retired_files or updated != payload:
                    changes.append((path, original, updated))
            if args.apply:
                # Back up every changed file before replacing any of them.
                for path, original, _ in changes:
                    backup = path.with_name(f"{path.name}.before-settings-migration.bak")
                    if backup.is_symlink():
                        raise ValueError(f"Refusing symbolic link: {backup}")
                    if backup.exists():
                        if backup.read_bytes() != original:
                            raise ValueError(
                                f"{backup}: existing backup differs; preserve and review it"
                            )
                    else:
                        descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(descriptor, "wb") as stream:
                            stream.write(original)
                            stream.flush()
                            os.fsync(stream.fileno())
                        _sync_directory(backup.parent)
                for path, _, updated in changes:
                    if updated is None:
                        path.unlink()
                        _sync_directory(path.parent)
                        print(f"Deleted {path}")
                    else:
                        _replace(path, updated)
                        print(f"Migrated {path}")
            else:
                for path, original, updated in changes:
                    if updated is None:
                        preview = _document_parsing_preview(path, original)
                        print(f"Would delete {path}; stored document-parsing values: {preview}")
                    else:
                        print(f"Would migrate {path}")
            print(f"{len(changes)} files {'changed' if args.apply else 'would change'}")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
