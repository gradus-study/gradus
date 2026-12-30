"""The offline cleanup removes only the obsolete registry from synthetic learning stores."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.migration import mastery_v2_root
from deeptutor.multi_user import paths
from deeptutor.services.path_service import PathService
from deeptutor.services.workspace.context import WorkspacePathService, WorkspaceScope
from scripts.migrate.drop_point_learning_legacy_migrations import main


class TestLegacyRegistryCleanup:
    @pytest.fixture(autouse=True)
    def isolated(self, isolated_home, monkeypatch):
        self.home = paths.ADMIN_WORKSPACE_ROOT.parent
        monkeypatch.setattr(paths, "USERS_ROOT", paths.ADMIN_WORKSPACE_ROOT / "users")
        self.admin = PathService(paths.ADMIN_WORKSPACE_ROOT)
        self.database = self.create_store(self.admin, legacy=True)

    def create_store(self, service, *, legacy):
        root = mastery_v2_root(service.get_workspace_dir() / "learning")
        database = LearningDatabase(root)
        with closing(sqlite3.connect(database.db_path)) as db, db:
            db.executescript("""
                INSERT INTO mastery_paths VALUES ('path', '{}', 1, 1, 1, '');
                INSERT INTO mastery_events
                    (path_id, revision, event_type, created_at)
                    VALUES ('path', 1, 'synthetic', 1);
                INSERT INTO tm_events
                    (event_id, schema, producer, turn_id, seq, event_type)
                    VALUES ('synthetic-event', 'synthetic-schema', 'tm', 'turn', 1, 'turn_focus');
                INSERT INTO point_learning_records
                    (entry_key, user_id, workspace_id, course_id, path_id, kp_id,
                     entry_type, session_id, turn_id, source_ref, answer_ref, origin,
                     occurred_at, created_at)
                    VALUES ('entry', 'synthetic-owner', '', 'course', 'path', 'point',
                            'answer', 'session', 'turn', 'source', 'answer', 'native', 1, 1);
                INSERT INTO condition_records
                    (user_id, workspace_id, knowledge_point_id, conditions_version,
                     condition_number, condition_text, result, independent, learner_quote,
                     evidence_description, session_id, turn_id, turn_date, turn_at,
                     assessed_at, next_check)
                    VALUES ('synthetic-owner', '', 'point', 'v1', '1', 'Add two numbers',
                            'met', 'independent', 'Two plus three is five', 'Addition',
                            'session', 'turn', '2000-01-01', 1, 1, 'Subtract two numbers');
            """)
            if legacy:
                db.executescript("""
                    CREATE TABLE point_learning_legacy_migrations (
                        user_id TEXT PRIMARY KEY NOT NULL, applied_at REAL NOT NULL
                    );
                    INSERT INTO point_learning_legacy_migrations
                        VALUES ('synthetic-owner', 1), ('synthetic-other', 2);
                """)
        return database.db_path

    def snapshot(self, path):
        with closing(sqlite3.connect(path)) as db:
            tables = [
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
            ]
            return {
                table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
                for table in tables
            }

    def output(self, capsys):
        captured = capsys.readouterr()
        assert captured.err == ""
        assert "synthetic" not in captured.out
        assert str(self.home) not in captured.out
        return [json.loads(line) for line in captured.out.splitlines()]

    def test_apply_removes_only_legacy_table_and_preserves_all_other_rows(self, capsys):
        before = self.snapshot(self.database)
        del before["point_learning_legacy_migrations"]

        assert main(["--apply"]) == 0

        assert self.snapshot(self.database) == before
        assert self.output(capsys) == [
            {"database": 1, "present": True, "rows": 2},
            {"databases": 1, "tables": 1, "rows": 2, "mode": "apply"},
        ]

    @pytest.mark.parametrize("arguments", [[], ["--dry-run"]])
    def test_preview_counts_rows_without_changing_files(self, arguments, capsys):
        before = self.snapshot(self.database)
        files = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

        assert main(arguments) == 0

        assert self.snapshot(self.database) == before
        assert {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()} == files
        assert self.output(capsys) == [
            {"database": 1, "present": True, "rows": 2},
            {"databases": 1, "tables": 1, "rows": 2, "mode": "dry-run"},
        ]

    def test_second_apply_reports_zero_and_preserves_rows(self, capsys):
        assert main(["--apply"]) == 0
        capsys.readouterr()
        before = self.snapshot(self.database)

        assert main(["--apply"]) == 0

        assert self.snapshot(self.database) == before
        assert self.output(capsys) == [
            {"database": 1, "present": False, "rows": 0},
            {"databases": 1, "tables": 0, "rows": 0, "mode": "apply"},
        ]

    def test_new_store_has_no_legacy_table_and_cleanup_is_a_noop(self, capsys):
        new = self.create_store(PathService(paths.USERS_ROOT / "synthetic-new"), legacy=False)
        before = self.snapshot(new)
        assert "point_learning_legacy_migrations" not in before

        assert main(["--apply"]) == 0

        assert self.snapshot(new) == before
        assert self.output(capsys)[-1] == {
            "databases": 2,
            "tables": 1,
            "rows": 2,
            "mode": "apply",
        }

    @pytest.mark.parametrize("arguments", [[], ["--apply"]])
    def test_account_without_learning_store_is_skipped_without_creating_one(
        self, arguments, capsys
    ):
        account = paths.USERS_ROOT / "synthetic-unused"
        account.mkdir(parents=True)
        before = sorted(account.rglob("*"))

        assert main(arguments) == 0

        assert sorted(account.rglob("*")) == before == []
        assert self.output(capsys)[-1] == {
            "databases": 1,
            "tables": 1,
            "rows": 2,
            "mode": "apply" if arguments else "dry-run",
        }

    def test_discovery_includes_students_and_archived_workspaces_only_once(self, capsys):
        student = PathService(paths.USERS_ROOT / "synthetic-student")
        student_db = self.create_store(student, legacy=True)
        content = self.home / "synthetic-content"
        content.mkdir()
        workspace = WorkspacePathService(
            student, WorkspaceScope("synthetic-workspace", student.workspace_root, content, True)
        )
        workspace_db = self.create_store(workspace, legacy=True)
        catalog = student.get_runtime_state_dir() / "workspaces.sqlite3"
        catalog.parent.mkdir(parents=True)
        with closing(sqlite3.connect(catalog)) as db, db:
            db.execute("CREATE TABLE workspaces (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            for label in ("one", "alias"):
                db.execute(
                    "INSERT INTO workspaces VALUES (?, ?)",
                    (
                        label,
                        json.dumps(
                            {
                                "owner_id": "synthetic-student",
                                "kind": "workspace",
                                "path": str(content),
                                "workspace_id": label,
                                "archived": True,
                            }
                        ),
                    ),
                )
        # A hard link has a different path but still represents the same physical database.
        alias = PathService(paths.USERS_ROOT / "synthetic-alias")
        alias_root = mastery_v2_root(alias.get_workspace_dir() / "learning")
        alias_root.mkdir(parents=True)
        os.link(self.database, alias_root / "mastery.sqlite3")
        unrelated = self.home / "unrelated" / "mastery.sqlite3"
        unrelated.parent.mkdir()
        unrelated.write_bytes(b"not a learning store")

        assert main(["--apply"]) == 0

        for database in (self.database, student_db, workspace_db):
            assert "point_learning_legacy_migrations" not in self.snapshot(database)
        assert unrelated.read_bytes() == b"not a learning store"
        assert self.output(capsys)[-1] == {
            "databases": 3,
            "tables": 3,
            "rows": 6,
            "mode": "apply",
        }

    def test_unreadable_catalog_fails_without_exposing_paths_or_dropping_tables(self, capsys):
        catalog = self.admin.get_runtime_state_dir() / "workspaces.sqlite3"
        catalog.parent.mkdir(parents=True)
        catalog.write_bytes(b"broken synthetic catalog")
        before = self.snapshot(self.database)

        assert main(["--apply"]) == 1

        assert self.snapshot(self.database) == before
        captured = capsys.readouterr()
        assert captured.out == ""
        assert json.loads(captured.err) == {"error": "StorageUnreadable"}

    def test_script_entrypoint_defaults_to_preview(self):
        script = Path(__file__).resolve().parents[3] / (
            "scripts/migrate/drop_point_learning_legacy_migrations.py"
        )
        before = self.snapshot(self.database)
        result = subprocess.run(
            [sys.executable, str(script)],
            env={**os.environ, "DEEPTUTOR_HOME": str(self.home), "PYTHON_DOTENV_DISABLED": "1"},
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stderr == ""
        assert json.loads(result.stdout.splitlines()[-1]) == {
            "databases": 1,
            "tables": 1,
            "rows": 2,
            "mode": "dry-run",
        }
        assert self.snapshot(self.database) == before
