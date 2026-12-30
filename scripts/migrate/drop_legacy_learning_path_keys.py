"""Remove keys not recognized by the current models from persisted learning paths.

Delete when: production cleanup is complete and the rollback period has ended.

Every path containing unrecognized model keys is rewritten through PathRepository;
all such keys are removed, and its revision and updated_at advance to migration time.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import UnionType
from typing import Any, Union, get_args, get_origin
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pydantic import BaseModel  # noqa: E402

from deeptutor.learning.db import LearningDatabase  # noqa: E402
from deeptutor.learning.migration import mastery_v2_root  # noqa: E402
from deeptutor.learning.models import LearningProgress  # noqa: E402
from deeptutor.learning.path_repository import PathRepository  # noqa: E402
from deeptutor.services.rag.student_storage import (  # noqa: E402
    account_storages,
    workspace_storages,
)


def _contains_model(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        return any(_contains_model(arg) for arg in get_args(annotation))
    if origin in (list, tuple, set, dict):
        return any(_contains_model(arg) for arg in get_args(annotation))
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def _declared_keys(model: type[BaseModel]) -> set[str]:
    keys: set[str] = set()
    for name, field in model.model_fields.items():
        keys.add(name)
        if field.alias:
            keys.add(field.alias)
        validation_alias = field.validation_alias
        if isinstance(validation_alias, str):
            keys.add(validation_alias)
        elif validation_alias is not None and hasattr(validation_alias, "choices"):
            keys.update(item for item in validation_alias.choices if isinstance(item, str))
    return keys


def _walk(value: Any, annotation: Any) -> Counter[str]:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType):
        option = next((item for item in args if _contains_model(item)), None)
        return _walk(value, option) if option is not None else Counter()
    if origin in (list, tuple, set):
        if args and _contains_model(args[0]) and isinstance(value, (list, tuple, set)):
            return sum((_walk(item, args[0]) for item in value), Counter())
        return Counter()
    if origin is dict:
        if len(args) == 2 and _contains_model(args[1]) and isinstance(value, dict):
            return sum((_walk(item, args[1]) for item in value.values()), Counter())
        return Counter()
    if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
        return Counter()
    if not isinstance(value, dict):
        return Counter()

    declared = _declared_keys(annotation)
    removed = Counter(key for key in value if key not in declared)
    for key in list(value):
        if key not in declared:
            value.pop(key)
            continue
        field = annotation.model_fields.get(key)
        if field is None:
            field = next(
                (candidate for candidate in annotation.model_fields.values()
                 if candidate.alias == key),
                None,
            )
        if field is not None and _contains_model(field.annotation):
            removed.update(_walk(value[key], field.annotation))
    return removed


def _connect(path: Path, *, apply: bool) -> sqlite3.Connection:
    mode = "rw" if apply else "ro"
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode={mode}"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    if not apply:
        db.execute("PRAGMA query_only=ON")
    return db


class LegacyLearningPathCleanup:
    """Discover existing learning stores without creating schemas."""

    def __init__(self, *, apply: bool = False) -> None:
        self.apply = apply
        self.databases: list[Path] = []

    def discover(self) -> None:
        seen: set[tuple[int, int]] = set()
        self.databases.clear()
        for account in account_storages():
            for _, paths in workspace_storages(account):
                path = LearningDatabase(
                    mastery_v2_root(paths.get_workspace_dir() / "learning"),
                    initialize=False,
                ).db_path.resolve()
                try:
                    info = path.stat()
                except FileNotFoundError:
                    continue
                identity = (info.st_dev, info.st_ino)
                if identity not in seen:
                    seen.add(identity)
                    self.databases.append(path)

    def run(self) -> int:
        total_rows = total_keys = total_parse_errors = 0
        total_key_counts: Counter[str] = Counter()
        try:
            self.discover()
            for number, path in enumerate(self.databases, 1):
                changed_rows = removed_keys = parse_errors = 0
                key_counts: Counter[str] = Counter()
                with closing(_connect(path, apply=self.apply)) as db:
                    if self.apply:
                        db.execute("BEGIN IMMEDIATE")
                    try:
                        exists = db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            ("mastery_paths",),
                        ).fetchone() is not None
                        if exists:
                            for path_id, raw, revision in db.execute(
                                "SELECT path_id, state_json, revision FROM mastery_paths"
                            ).fetchall():
                                try:
                                    state = json.loads(raw)
                                except (TypeError, ValueError):
                                    parse_errors += 1
                                    continue
                                removed = _walk(state, LearningProgress)
                                if removed:
                                    changed_rows += 1
                                    removed_keys += sum(removed.values())
                                    key_counts.update(removed)
                                    if self.apply:
                                        # Validate the cleaned state before the repository writes it.
                                        progress = PathRepository._progress_from_row(
                                            {
                                                "state_json": json.dumps(state, ensure_ascii=False),
                                                "revision": revision,
                                            }
                                        )
                                        PathRepository(db).save(
                                            progress,
                                            expected_revision=progress.version,
                                            now=time.time(),
                                        )
                        if self.apply:
                            db.commit()
                    except BaseException:
                        if self.apply:
                            db.rollback()
                        raise
                total_rows += changed_rows
                total_keys += removed_keys
                total_parse_errors += parse_errors
                total_key_counts.update(key_counts)
                print(json.dumps({
                    "database": number,
                    "rows_changed": changed_rows,
                    "keys_removed": removed_keys,
                    "key_counts": dict(sorted(key_counts.items())),
                    "json_parse_failures": parse_errors,
                }))
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            print(json.dumps({"error": type(error).__name__}), file=sys.stderr)
            return 1
        print(json.dumps({
            "databases": len(self.databases),
            "rows_changed": total_rows,
            "keys_removed": total_keys,
            "key_counts": dict(sorted(total_key_counts.items())),
            "json_parse_failures": total_parse_errors,
            "mode": "apply" if self.apply else "dry-run",
        }))
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Remove unrecognized model keys.")
    mode.add_argument("--dry-run", action="store_true", help="Read-only preview (the default).")
    args = parser.parse_args(argv)
    return LegacyLearningPathCleanup(apply=args.apply).run()


if __name__ == "__main__":
    raise SystemExit(main())
