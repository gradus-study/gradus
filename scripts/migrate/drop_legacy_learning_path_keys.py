"""Remove only obsolete keys from persisted learning paths.

Delete when: production cleanup is complete and the rollback period has ended.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from types import UnionType
from typing import Any, Union, get_args, get_origin
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pydantic import BaseModel  # noqa: E402

from deeptutor.learning.db import LearningDatabase  # noqa: E402
from deeptutor.learning.migration import mastery_v2_root  # noqa: E402
from deeptutor.learning.models import KnowledgePoint, LearningProgress  # noqa: E402
from deeptutor.services.rag.student_storage import (  # noqa: E402
    account_storages,
    workspace_storages,
)

TARGET_KEYS = {
    LearningProgress: frozenset({"explained_objectives", "taught_points"}),
    KnowledgePoint: frozenset({"mode", "required_visual_tasks"}),
}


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


def _walk(value: Any, annotation: Any) -> int:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType):
        option = next((item for item in args if _contains_model(item)), None)
        return _walk(value, option) if option is not None else 0
    if origin in (list, tuple, set):
        if args and _contains_model(args[0]) and isinstance(value, (list, tuple, set)):
            return sum(_walk(item, args[0]) for item in value)
        return 0
    if origin is dict:
        if len(args) == 2 and _contains_model(args[1]) and isinstance(value, dict):
            return sum(_walk(item, args[1]) for item in value.values())
        return 0
    if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
        return 0
    if not isinstance(value, dict):
        return 0

    declared = _declared_keys(annotation)
    target_keys = TARGET_KEYS.get(annotation, frozenset())
    removed = sum(1 for key in target_keys if key not in declared and key in value)
    for key in list(value):
        if key not in declared:
            continue
        field = annotation.model_fields.get(key)
        if field is None:
            field = next(
                (candidate for candidate in annotation.model_fields.values()
                 if candidate.alias == key),
                None,
            )
        if field is not None and _contains_model(field.annotation):
            removed += _walk(value[key], field.annotation)
    for key in target_keys:
        if key not in declared:
            value.pop(key, None)
    return removed


def _connect(path: Path, *, apply: bool) -> sqlite3.Connection:
    mode = "rw" if apply else "ro"
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode={mode}"
    db = sqlite3.connect(uri, uri=True)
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
        try:
            self.discover()
            for number, path in enumerate(self.databases, 1):
                changed_rows = removed_keys = parse_errors = 0
                with closing(_connect(path, apply=self.apply)) as db:
                    with db:
                        if self.apply:
                            db.execute("BEGIN IMMEDIATE")
                        exists = db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            ("mastery_paths",),
                        ).fetchone() is not None
                        if exists:
                            for rowid, raw in db.execute(
                                "SELECT rowid, state_json FROM mastery_paths"
                            ).fetchall():
                                try:
                                    state = json.loads(raw)
                                except (TypeError, ValueError):
                                    parse_errors += 1
                                    continue
                                removed = _walk(state, LearningProgress)
                                if removed:
                                    changed_rows += 1
                                    removed_keys += removed
                                    if self.apply:
                                        db.execute(
                                            "UPDATE mastery_paths SET state_json=? WHERE rowid=?",
                                            (json.dumps(state, ensure_ascii=False), rowid),
                                        )
                total_rows += changed_rows
                total_keys += removed_keys
                total_parse_errors += parse_errors
                print(json.dumps({
                    "database": number,
                    "rows_changed": changed_rows,
                    "keys_removed": removed_keys,
                    "json_parse_failures": parse_errors,
                }))
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            print(json.dumps({"error": type(error).__name__}), file=sys.stderr)
            return 1
        print(json.dumps({
            "databases": len(self.databases),
            "rows_changed": total_rows,
            "keys_removed": total_keys,
            "json_parse_failures": total_parse_errors,
            "mode": "apply" if self.apply else "dry-run",
        }))
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Remove the four legacy keys.")
    mode.add_argument("--dry-run", action="store_true", help="Read-only preview (the default).")
    args = parser.parse_args(argv)
    return LegacyLearningPathCleanup(apply=args.apply).run()


if __name__ == "__main__":
    raise SystemExit(main())
