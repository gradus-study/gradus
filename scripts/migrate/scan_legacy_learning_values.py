"""Read-only inventory of legacy learning keys and source values.

Delete when: the SM-15 tightening of learning models has shipped.
"""

from __future__ import annotations

from collections import Counter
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

from deeptutor.learning.assessment import AssessmentRecord  # noqa: E402
from deeptutor.learning.db import LearningDatabase  # noqa: E402
from deeptutor.learning.migration import mastery_v2_root  # noqa: E402
from deeptutor.learning.models import (  # noqa: E402
    LearningEvidence,
    LearningModule,
    LearningProgress,
    PendingQuestion,
    ReviewStrategyTemplate,
)
from deeptutor.services.rag.student_storage import (  # noqa: E402
    account_storages,
    workspace_storages,
)

LEGACY_SOURCES = ("book", "partner_group", "cowriter")
SESSION_SOURCES = ("book", "partner_chat")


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


def _unexpected(value: Any, annotation: Any, path: str) -> Counter[tuple[str, str]]:
    found: Counter[tuple[str, str]] = Counter()
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType):
        option = next((item for item in args if _contains_model(item)), None)
        if option is not None:
            found.update(_unexpected(value, option, path))
        return found
    if origin in (list, tuple, set):
        if args and _contains_model(args[0]) and isinstance(value, (list, tuple, set)):
            for item in value:
                found.update(_unexpected(item, args[0], path))
        return found
    if origin is dict:
        if len(args) == 2 and _contains_model(args[1]) and isinstance(value, dict):
            for item in value.values():
                found.update(_unexpected(item, args[1], path))
        return found
    if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
        return found
    if not isinstance(value, dict):
        return found
    fields_by_name = annotation.model_fields
    declared = _declared_keys(annotation)
    for key, child in value.items():
        if key not in declared:
            found[(path, str(key))] += 1
            continue
        field = fields_by_name.get(key)
        if field is None:
            field = next(
                (candidate for candidate in fields_by_name.values() if candidate.alias == key),
                None,
            )
        if field is not None and _contains_model(field.annotation):
            found.update(_unexpected(child, field.annotation, f"{path}.{key}"))
    return found


def _connect(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _has_table(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _scan_json_column(
    db: sqlite3.Connection,
    table: str,
    column: str,
    model: type[BaseModel],
    *,
    model_path: str,
    parse_errors: list[int],
) -> list[dict[str, Any]]:
    if not _has_table(db, table):
        return []
    counts: Counter[tuple[str, str]] = Counter()
    for (raw,) in db.execute(f'SELECT "{column}" FROM "{table}"'):
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            parse_errors[0] += 1
            continue
        counts.update(_unexpected(value, model, model_path))
    return [
        {
            "table": table,
            "column": column,
            "model": model.__name__,
            "model_path": path,
            "extra_key": key,
            "count": count,
        }
        for (path, key), count in sorted(counts.items())
    ]


def _scan_learning(path: Path, parse_errors: list[int]) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    with closing(_connect(path)) as db:
        for table, column, model in (
            ("mastery_paths", "state_json", LearningProgress),
            ("mastery_interactions", "question_json", PendingQuestion),
            ("mastery_learning_evidence", "evidence_json", LearningEvidence),
            ("mastery_review_strategies", "strategy_json", ReviewStrategyTemplate),
        ):
            reports.extend(
                _scan_json_column(
                    db, table, column, model, model_path=model.__name__, parse_errors=parse_errors
                )
            )
        if _has_table(db, "mastery_events"):
            counts: Counter[tuple[str, str]] = Counter()
            for (raw,) in db.execute("SELECT payload_json FROM mastery_events"):
                try:
                    payload = json.loads(raw)
                except (TypeError, ValueError):
                    parse_errors[0] += 1
                    continue
                if isinstance(payload, dict) and isinstance(payload.get("modules"), list):
                    counts.update(
                        _unexpected(payload["modules"], LearningModule, "payload.modules")
                    )
            reports.extend(
                {
                    "table": "mastery_events",
                    "column": "payload_json",
                    "model": "LearningModule",
                    "model_path": path_name,
                    "extra_key": key,
                    "count": count,
                }
                for (path_name, key), count in sorted(counts.items())
            )
        reports.extend(_source_counts(db, "mastery_topic_sources", "kind", LEGACY_SOURCES))
        if _has_table(db, "tm_course_draft_versions"):
            source_counts: Counter[str] = Counter()
            for (raw,) in db.execute("SELECT snapshot_json FROM tm_course_draft_versions"):
                try:
                    snapshot = json.loads(raw)
                except (TypeError, ValueError):
                    parse_errors[0] += 1
                    continue
                sources = snapshot.get("sources", []) if isinstance(snapshot, dict) else []
                if isinstance(sources, list):
                    source_counts.update(
                        item.get("kind")
                        for item in sources
                        if isinstance(item, dict) and item.get("kind") in LEGACY_SOURCES
                    )
            reports.extend(
                {
                    "table": "tm_course_draft_versions",
                    "column": "snapshot_json.sources[].kind",
                    "kind": kind,
                    "count": source_counts[kind],
                }
                for kind in LEGACY_SOURCES
            )
    return reports


def _source_counts(
    db: sqlite3.Connection, table: str, column: str, kinds: tuple[str, ...]
) -> list[dict[str, Any]]:
    if not _has_table(db, table):
        return []
    counts = dict(db.execute(f'SELECT "{column}", COUNT(*) FROM "{table}" GROUP BY "{column}"'))
    return [
        {"table": table, "column": column, "kind": kind, "count": int(counts.get(kind, 0))}
        for kind in kinds
    ]


def _scan_session(path: Path, parse_errors: list[int]) -> list[dict[str, Any]]:
    with closing(_connect(path)) as db:
        reports = _scan_json_column(
            db,
            "assessment_attempts",
            "assessment_json",
            AssessmentRecord,
            model_path="AssessmentRecord",
            parse_errors=parse_errors,
        )
        for table in ("assessment_attempts", "notebook_entries"):
            reports.extend(_source_counts(db, table, "source", SESSION_SOURCES))
    return reports


def discover() -> tuple[list[Path], list[Path]]:
    learning: dict[tuple[int, int], Path] = {}
    sessions: dict[tuple[int, int], Path] = {}
    for account in account_storages():
        for _, paths in workspace_storages(account):
            learning_path = LearningDatabase(
                mastery_v2_root(paths.get_workspace_dir() / "learning"), initialize=False
            ).db_path
            for target, registry in (
                (learning_path, learning),
                (paths.get_chat_history_db(), sessions),
            ):
                try:
                    info = target.stat()
                except FileNotFoundError:
                    continue
                registry[(info.st_dev, info.st_ino)] = target.resolve()
    return list(learning.values()), list(sessions.values())


def scan_paths(learning_paths: list[Path], session_paths: list[Path]) -> list[dict[str, Any]]:
    parse_errors = [0]
    reports: list[dict[str, Any]] = []
    for path in learning_paths:
        reports.extend(_scan_learning(path, parse_errors))
    for path in session_paths:
        reports.extend(_scan_session(path, parse_errors))
    totals: Counter[tuple[tuple[str, Any], ...]] = Counter()
    for report in reports:
        key = tuple(sorted((name, value) for name, value in report.items() if name != "count"))
        totals[key] += report["count"]
    combined = [
        {**dict(key), "count": count}
        for key, count in sorted(totals.items(), key=lambda item: item[0])
        if count > 0
    ]
    combined.append(
        {
            "learning_databases": len(learning_paths),
            "session_databases": len(session_paths),
            "json_parse_failures": parse_errors[0],
        }
    )
    return combined


def main() -> int:
    try:
        learning_paths, session_paths = discover()
        for report in scan_paths(learning_paths, session_paths):
            print(json.dumps(report, sort_keys=True))
        return 0
    except Exception as error:
        print(json.dumps({"error": type(error).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
