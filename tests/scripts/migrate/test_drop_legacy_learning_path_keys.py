"""The path cleanup previews safely and rewrites only paths with unknown model keys."""

import hashlib
import json
import sqlite3

from pydantic import ValidationError
import pytest

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.models import LearningProgress
from deeptutor.learning.path_repository import PathRepository
from scripts.migrate import drop_legacy_learning_path_keys as migration


def _store(tmp_path):
    database = LearningDatabase(tmp_path / "learning")
    state = {
        "book_id": "changed",
        "created_at": 1.0,
        "explained_objectives": ["legacy"],
        "taught_points": ["legacy"],
        "unknown_root_key": {"sample": "not retained"},
        "modules": [
            {
                "id": "module",
                "name": "Synthetic module",
                "order": 1,
                "module_unknown": True,
                "knowledge_points": [
                    {
                        "id": "point",
                        "name": "Synthetic point",
                        "type": "concept",
                        "module_id": "module",
                        "mode": "legacy",
                        "required_visual_tasks": ["legacy"],
                        "point_unknown": True,
                    }
                ],
            }
        ],
    }
    with database.connect(initialize=False) as db:
        db.execute(
            "INSERT INTO mastery_paths "
            "(path_id, state_json, revision, created_at, updated_at, owner_session_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("changed", json.dumps(state), 4, 1.0, 2.0, ""),
        )
        db.execute(
            "INSERT INTO mastery_paths "
            "(path_id, state_json, revision, created_at, updated_at, owner_session_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "unchanged",
                json.dumps({"book_id": "unchanged"}),
                6,
                1.0,
                2.0,
                "",
            ),
        )
        db.execute(
            "INSERT INTO mastery_paths "
            "(path_id, state_json, revision, created_at, updated_at, owner_session_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("broken", "{not-json", 8, 1.0, 2.0, ""),
        )
    return database.db_path, state


def _invoke(monkeypatch, path, arguments):
    monkeypatch.setattr(
        migration.LegacyLearningPathCleanup,
        "discover",
        lambda self: setattr(self, "databases", [path]),
    )
    return migration.main(arguments)


def _rows(path):
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT path_id, state_json, revision, updated_at FROM mastery_paths ORDER BY path_id"
        ).fetchall()


def _report(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_preview_is_read_only_and_reports_old_key_counts(tmp_path, monkeypatch, capsys):
    path, _ = _store(tmp_path)
    before = hashlib.sha256(path.read_bytes()).digest()

    assert _invoke(monkeypatch, path, []) == 0

    assert hashlib.sha256(path.read_bytes()).digest() == before
    report = _report(capsys)
    assert report[0]["rows_changed"] == 1
    assert report[0]["key_counts"] == {
        "explained_objectives": 1,
        "mode": 1,
        "required_visual_tasks": 1,
        "taught_points": 1,
        "module_unknown": 1,
        "point_unknown": 1,
        "unknown_root_key": 1,
    }
    assert report[0]["json_parse_failures"] == 1
    assert report[1]["key_counts"] == report[0]["key_counts"]


def test_apply_removes_all_unknown_keys_and_preserves_loaded_progress(
    tmp_path, monkeypatch, capsys
):
    path, _ = _store(tmp_path)
    database = LearningDatabase.for_path(path)
    with database.connect(initialize=False) as db:
        with pytest.raises(ValidationError, match="unknown_root_key"):
            PathRepository(db).load("changed", project=False)

    monkeypatch.setattr(migration.time, "time", lambda: 1234.5)
    assert _invoke(monkeypatch, path, ["--apply"]) == 0
    _report(capsys)

    rows = {row[0]: row[1:] for row in _rows(path)}
    changed_json, changed_revision, changed_at = rows["changed"]
    changed = json.loads(changed_json)
    assert "explained_objectives" not in changed
    assert "taught_points" not in changed
    assert "unknown_root_key" not in changed
    module = changed["modules"][0]
    assert "module_unknown" not in module
    point = module["knowledge_points"][0]
    assert "mode" not in point
    assert "required_visual_tasks" not in point
    assert "point_unknown" not in point
    assert changed_revision == 5
    assert changed_at == 1234.5
    with database.connect(initialize=False) as db:
        after = PathRepository(db).load("changed", project=False)
    assert after is not None
    assert after.book_id == "changed"
    assert after.created_at == 1.0
    assert after.modules[0].knowledge_points[0].name == "Synthetic point"
    assert after.modules[0].name == "Synthetic module"

    assert rows["unchanged"][1:] == (6, 2.0)
    assert rows["broken"][0] == "{not-json"
    assert rows["broken"][1:] == (8, 2.0)


def test_repeated_apply_reports_zero_changed_paths(tmp_path, monkeypatch, capsys):
    path, _ = _store(tmp_path)
    assert _invoke(monkeypatch, path, ["--apply"]) == 0
    _report(capsys)

    assert _invoke(monkeypatch, path, ["--apply"]) == 0

    report = _report(capsys)
    assert report[0]["rows_changed"] == 0
    assert report[0]["keys_removed"] == 0
    assert report[0]["key_counts"] == {}
    assert report[0]["json_parse_failures"] == 1
    assert report[1]["rows_changed"] == 0


def test_invalid_remaining_state_rolls_back_cleanup(tmp_path, monkeypatch, capsys):
    path, _ = _store(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE mastery_paths SET state_json=json_remove(state_json, '$.book_id') "
            "WHERE path_id='changed'"
        )
    before = _rows(path)

    assert _invoke(monkeypatch, path, ["--apply"]) == 1

    assert _rows(path) == before
    assert json.loads(capsys.readouterr().err)["error"] == "ValidationError"
