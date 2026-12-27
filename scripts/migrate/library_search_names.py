# MIT-licensed project file (not derived from DeepTutor sources).
"""Rename the library search's on-disk names in existing libraries, or back.

Earlier releases wrote ``cheap_first`` (and, for a library made with the old
stand-alone engine, ``tm_fts``) as a library's ``rag_provider`` in
``kb_config.json`` and ``metadata.json``, ``tm_fts`` as ``provider`` and
``signature`` in every index version's ``meta.json``, and named the index file
``tm_fts.sqlite3``. The current code only knows ``library_search`` and
``fulltext_index.sqlite3``: without this migration it finds no index and marks
every library for a rebuild. ``--reverse`` writes the old names back, so the
previous release can run again after a rollback.

Only names change; no index content is rewritten, so the dense index stays valid.
Each step is skipped when it is already done, so a run can be repeated after a
failure. Stop the app first: an index file whose ``-wal`` cannot be written back
stops the run before anything is renamed.

Command line::

    python -m scripts.migrate.library_search_names DATA_DIR [DATA_DIR ...] [--dry-run] [--reverse]

Every ``kb_config.json`` under the given directories is migrated.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from deeptutor.knowledge.kb_types import external_root_of
from deeptutor.services.file_io import atomic_write_json

CONFIG_FILENAME = "kb_config.json"
METADATA_FILENAME = "metadata.json"
VERSION_PREFIX = "version-"

NEW_PROVIDER = "library_search"
NEW_INDEX_FILENAME = "fulltext_index.sqlite3"
# Names written by earlier releases. ``--reverse`` writes the first of each.
OLD_PROVIDERS = ("cheap_first", "tm_fts")
OLD_VERSION_PROVIDER = "tm_fts"
OLD_INDEX_FILENAME = "tm_fts.sqlite3"

SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
# Directories that never hold a library root; skipping them keeps the walk fast.
SKIPPED_DIRS = frozenset({"parse_cache", "raw", ".opening", "__pycache__"})


class MigrationError(RuntimeError):
    """A library is in a state the migration will not guess about."""


@dataclass
class Report:
    """What a run changed (or, with ``--dry-run``, would change)."""

    changes: list[str] = field(default_factory=list)

    def add(self, message: str) -> None:
        self.changes.append(message)


@dataclass(frozen=True)
class Direction:
    """The names one run reads and writes."""

    reverse: bool

    def provider(self, value: Any) -> str | None:
        """Return the library provider to write instead of ``value``, if any."""
        if self.reverse:
            return OLD_PROVIDERS[0] if value == NEW_PROVIDER else None
        return NEW_PROVIDER if value in OLD_PROVIDERS else None

    def version_provider(self, value: Any) -> str | None:
        """Return the index version provider to write instead of ``value``, if any."""
        if self.reverse:
            return OLD_VERSION_PROVIDER if value == NEW_PROVIDER else None
        return NEW_PROVIDER if value in OLD_PROVIDERS else None

    @property
    def index_names(self) -> tuple[str, str]:
        """``(current file name, target file name)`` of the index file."""
        if self.reverse:
            return NEW_INDEX_FILENAME, OLD_INDEX_FILENAME
        return OLD_INDEX_FILENAME, NEW_INDEX_FILENAME


def find_library_roots(directories: list[Path]) -> list[Path]:
    """Every directory holding a ``kb_config.json`` under ``directories``."""
    roots: set[Path] = set()
    for directory in directories:
        if not directory.is_dir():
            raise MigrationError(f"{directory} is not a directory")
        for current, children, files in os.walk(directory):
            if CONFIG_FILENAME in files:
                roots.add(Path(current).resolve())
            children[:] = [
                name
                for name in children
                if name not in SKIPPED_DIRS and not name.startswith(VERSION_PREFIX)
            ]
    return sorted(roots)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MigrationError(f"cannot read {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise MigrationError(f"{path} is not a JSON object")
    return payload


def _library_dirs(root: Path, config: dict[str, Any]) -> list[tuple[str, dict[str, Any], Path]]:
    libraries = config.get("knowledge_bases")
    if not isinstance(libraries, dict):
        return []
    found = []
    for name, entry in sorted(libraries.items()):
        if not isinstance(entry, dict):
            continue
        external = external_root_of(entry)
        folder = Path(external).expanduser() if external else root / name
        found.append((name, entry, folder))
    return found


def _write_back_wal(database: Path) -> None:
    """Fold the ``-wal`` into the database; raise if a sidecar is left over."""
    if any(Path(f"{database}{suffix}").exists() for suffix in SIDECAR_SUFFIXES):
        # The last connection to close writes the -wal back and removes both sidecars;
        # one the app still holds keeps them, which the check below reports.
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as exc:
            raise MigrationError(f"cannot write back the -wal of {database}: {exc}") from exc
        finally:
            connection.close()
    left = [Path(f"{database}{suffix}") for suffix in SIDECAR_SUFFIXES]
    left = [path for path in left if path.exists()]
    if left:
        names = ", ".join(path.name for path in left)
        raise MigrationError(f"{database} still has {names}; stop the app first")


def _migrate_version(version: Path, direction: Direction, report: Report, dry_run: bool) -> None:
    current_name, target_name = direction.index_names
    current, target = version / current_name, version / target_name
    if current.exists():
        if target.exists():
            raise MigrationError(f"{version} has both {current_name} and {target_name}")
        if dry_run:
            report.add(f"rename {current} -> {target_name}")
        else:
            _write_back_wal(current)
            current.rename(target)
            report.add(f"renamed {current} -> {target_name}")

    meta_path = version / "meta.json"
    if not meta_path.is_file():
        return
    meta = _read_json(meta_path)
    updated = dict(meta)
    for key in ("provider", "signature"):
        replacement = direction.version_provider(meta.get(key))
        if replacement is not None:
            updated[key] = replacement
    if updated != meta:
        if not dry_run:
            atomic_write_json(meta_path, updated, durable=True)
        report.add(f"{'set' if not dry_run else 'would set'} provider in {meta_path}")


def _migrate_library(folder: Path, direction: Direction, report: Report, dry_run: bool) -> None:
    if not folder.is_dir():
        return
    for version in sorted(folder.glob(f"{VERSION_PREFIX}*")):
        if version.is_dir():
            _migrate_version(version, direction, report, dry_run)
    metadata_path = folder / METADATA_FILENAME
    if metadata_path.is_file():
        metadata = _read_json(metadata_path)
        replacement = direction.provider(metadata.get("rag_provider"))
        if replacement is not None:
            if not dry_run:
                atomic_write_json(metadata_path, {**metadata, "rag_provider": replacement}, durable=True)
            report.add(f"{'set' if not dry_run else 'would set'} rag_provider in {metadata_path}")


def migrate_root(root: Path, *, reverse: bool = False, dry_run: bool = False) -> Report:
    """Migrate one library root: its libraries first, its ``kb_config.json`` last."""
    direction = Direction(reverse)
    report = Report()
    config_path = root / CONFIG_FILENAME
    config = _read_json(config_path)
    changed = False
    for name, entry, folder in _library_dirs(root, config):
        replacement = direction.provider(entry.get("rag_provider"))
        if replacement is None and entry.get("rag_provider") not in (NEW_PROVIDER, *OLD_PROVIDERS):
            continue
        _migrate_library(folder, direction, report, dry_run)
        if replacement is not None:
            entry["rag_provider"] = replacement
            changed = True
            report.add(f"{'set' if not dry_run else 'would set'} rag_provider of {name} in {config_path}")
    if changed and not dry_run:
        atomic_write_json(config_path, config, durable=True)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directories", nargs="+", type=Path, help="data directories to search")
    parser.add_argument("--dry-run", action="store_true", help="list the changes without making them")
    parser.add_argument("--reverse", action="store_true", help="write the old names back")
    args = parser.parse_args(argv)
    try:
        roots = find_library_roots(args.directories)
        for root in roots:
            report = migrate_root(root, reverse=args.reverse, dry_run=args.dry_run)
            for line in report.changes:
                print(line)
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{len(roots)} library roots {'checked' if args.dry_run else 'migrated'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
