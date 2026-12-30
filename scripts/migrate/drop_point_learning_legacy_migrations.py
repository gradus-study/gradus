"""Drop only the obsolete point-learning migration registry.

Delete when: production cleanup is complete and the rollback period has ended.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.learning.db import LearningDatabase  # noqa: E402
from deeptutor.learning.migration import mastery_v2_root  # noqa: E402
from deeptutor.services.rag.student_storage import (  # noqa: E402
    account_storages,
    cleanup_workspace_storages,
)


class LegacyRegistryCleanup:
    """Discover existing stores without initializing accounts or learning schemas."""

    def __init__(self, *, apply: bool = False) -> None:
        self.apply = apply
        self.databases: list[Path] = []

    def discover(self) -> None:
        seen: set[tuple[int, int]] = set()
        self.databases.clear()
        for account in account_storages():
            for _, paths in cleanup_workspace_storages(account):
                root = mastery_v2_root(paths.get_workspace_dir() / "learning")
                path = LearningDatabase(root, initialize=False).db_path.resolve()
                try:
                    info = path.stat()
                except FileNotFoundError:
                    continue
                identity = (info.st_dev, info.st_ino)
                if identity not in seen:
                    seen.add(identity)
                    self.databases.append(path)

    def run(self) -> int:
        """Print anonymous per-store counts and totals; errors never expose paths."""
        total_rows = present = 0
        try:
            # Finish discovery before dropping anything if a catalog is unreadable.
            self.discover()
            for number, path in enumerate(self.databases, 1):
                mode = "rw" if self.apply else "ro"
                with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)) as db:
                    with db:
                        if self.apply:
                            db.execute("BEGIN IMMEDIATE")
                        exists = (
                            db.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                ("point_learning_legacy_migrations",),
                            ).fetchone()
                            is not None
                        )
                        rows = (
                            db.execute(
                                "SELECT COUNT(*) FROM point_learning_legacy_migrations"
                            ).fetchone()[0]
                            if exists
                            else 0
                        )
                        if self.apply:
                            db.execute("DROP TABLE IF EXISTS point_learning_legacy_migrations")
                total_rows += rows
                present += int(exists)
                print(json.dumps({"database": number, "present": exists, "rows": rows}))
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            print(json.dumps({"error": type(error).__name__}), file=sys.stderr)
            return 1
        print(
            json.dumps(
                {
                    "databases": len(self.databases),
                    "tables": present,
                    "rows": total_rows,
                    "mode": "apply" if self.apply else "dry-run",
                }
            )
        )
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Drop only the legacy registry table.")
    mode.add_argument("--dry-run", action="store_true", help="Read-only preview (the default).")
    args = parser.parse_args(argv)
    return LegacyRegistryCleanup(apply=args.apply).run()


if __name__ == "__main__":
    raise SystemExit(main())
