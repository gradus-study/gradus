"""Migration tests on temporary synthetic session and academic databases."""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
)
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.teaching_repository import LEGACY_CURSOR_SESSION_ID, TeachingRepository
from deeptutor.learning.turn_focus import TurnFocusProjection
from deeptutor.services.session import legacy_academic_tables as session_tables
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from scripts.migrate import academic_tables as migration

USER = "u-synthetic"


def make_session_db(path: Path, *, intents: tuple[str, ...] = ("completed",)) -> None:
    store = SQLiteSessionStore(path)

    async def seed() -> None:
        for session_id, prefs in {
            "s-book": {"book_references": [{"book_id": "course-path"}]},
            "s-explicit": {
                "book_references": [{"book_id": "course-path"}],
                "mastery_path_id": "keep",
            },
            "s-nopath": {"book_references": [{"book_id": "missing"}]},
        }.items():
            await store.create_session(title=session_id, session_id=session_id)
            await store.update_session_preferences(session_id, prefs)

    asyncio.run(seed())
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE turn_change_intents (sequence INTEGER PRIMARY KEY, user_id TEXT, "
            "workspace_id TEXT, event_id TEXT, session_id TEXT, payload TEXT, state TEXT)"
        )
        for index, state in enumerate(intents, start=1):
            conn.execute(
                "INSERT INTO turn_change_intents VALUES (?,?,?,?,?,?,?)",
                (index, USER, "", f"e{index}", "s-book", "{}", state),
            )


def make_academic_db(user_dir: Path) -> Path:
    root = user_dir / "workspace" / "learning" / "mastery"
    store = LearningStore(root=root)
    progress = LearningProgress(book_id="course-path")
    progress.modules = [
        LearningModule(
            id=module_id,
            name=module_id,
            order=order,
            knowledge_points=[
                KnowledgePoint(
                    id=f"{module_id}-k{i}",
                    name=f"{module_id}{i}",
                    type=KnowledgeType.MEMORY,
                    module_id=module_id,
                )
                for i in range(3)
            ],
        )
        for order, module_id in enumerate(("m1", "m2"))
    ]
    store.save(progress)
    store.save(LearningProgress(book_id="legacy-plan"))
    with closing(sqlite3.connect(store.db_path)) as conn, conn:
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json,"
            "'$.current_module_id','m2','$.current_kp_index',1) WHERE path_id='course-path'"
        )
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json,"
            "'$.current_module_id','','$.current_kp_index',0) WHERE path_id='legacy-plan'"
        )
        conn.execute(
            "INSERT INTO tm_courses (course_id,user_id,discipline,canonical_name,name_key,path_id,"
            "created_at,updated_at) VALUES ('crs-1',?,'math','Course','course','course-path',1,1)",
            (USER,),
        )
        conn.execute("CREATE TABLE turn_admissions (user_id TEXT, admission_id TEXT)")
        conn.execute("INSERT INTO turn_admissions VALUES ('u','a')")
        conn.execute(
            "DELETE FROM mastery_schema_migrations WHERE name='tm_course_bookref_pin_v1_pass'"
        )
    return store.db_path


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    data = tmp_path / "data"
    user_dir = data / "user"
    session_db = user_dir / "chat_history.db"
    make_session_db(session_db)
    academic_db = make_academic_db(user_dir)

    content = tmp_path / "content"
    ws_user = content / ".deeptutor" / "data" / "user"
    ws_user.mkdir(parents=True)
    with closing(sqlite3.connect(ws_user / "chat_history.db")) as conn, conn:
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, preferences_json TEXT, deleted_at REAL)"
        )
    runtime = user_dir / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(runtime / "workspaces.sqlite3")) as conn, conn:
        conn.execute("CREATE TABLE workspaces (payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?)",
            (json.dumps({"kind": "workspace", "workspace_id": "ws-1", "path": str(content)}),),
        )
    return {
        "data": data,
        "session": session_db,
        "academic": academic_db,
        "ws_session": ws_user / "chat_history.db",
        "ws_academic": migration.academic_path(ws_user),
    }


def dump(path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path)) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        return {
            table: sorted(map(repr, conn.execute(f'SELECT * FROM "{table}"').fetchall()))
            for table in tables
        }


def cursor_of(path: Path, path_id: str, workspace_id: str = "") -> str:
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        progress = PathRepository(conn).load(path_id, project=False)
        TeachingRepository(conn).project_points(progress, user_id=USER, workspace_id=workspace_id)
        return TurnFocusProjection.derive_cursor(progress)


def state_of(path: Path, path_id: str) -> dict:
    with closing(sqlite3.connect(path)) as conn:
        return json.loads(
            conn.execute(
                "SELECT state_json FROM mastery_paths WHERE path_id=?", (path_id,)
            ).fetchone()[0]
        )


def files_under(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def run(capsys, *args: str) -> tuple[int, str, str]:
    code = migration.main(list(args))
    output = capsys.readouterr()
    return code, output.out, output.err


def counts(output: str) -> dict[str, int]:
    return {key: int(value) for key, value in (line.split(": ") for line in output.strip().splitlines())}


@pytest.fixture(autouse=True)
def data_root(monkeypatch, world):
    monkeypatch.setattr(migration, "get_runtime_data_root", lambda: world["data"])


def test_dry_run_counts_changes_without_writing(world, capsys):
    before = files_under(world["data"].parent)
    code, output, _ = run(capsys)
    result = counts(output)
    assert code == 0
    assert result["accounts_scanned"] == 1
    assert result["session_databases"] == 2
    assert result["academic_databases"] == 1
    assert result["turn_admissions_to_drop"] == 1
    assert result["turn_change_intents_to_drop"] == 1
    assert result["cursor_facts_to_add"] == 1
    assert result["cursors_to_strip"] == 1
    assert result["cursors_unowned_kept"] == 1
    assert result["bookref_pins_to_apply"] == 1
    assert result["accounts_applied"] == 0
    assert files_under(world["data"].parent) == before


def test_apply_moves_academic_state_and_is_idempotent(world, capsys):
    assert cursor_of(world["academic"], "course-path") == "m1-k0"
    with closing(sqlite3.connect(world["session"])) as conn:
        updated_before = dict(conn.execute("SELECT id, updated_at FROM sessions"))
    code, output, _ = run(capsys, "--apply")
    assert code == 0 and counts(output)["accounts_applied"] == 1

    with closing(sqlite3.connect(world["academic"])) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "turn_admissions" not in names
        markers = {row[0] for row in conn.execute("SELECT name FROM mastery_schema_migrations")}
        assert "tm_course_bookref_pin_v1_pass" in markers
        facts = conn.execute(
            "SELECT user_id, workspace_id, course_id, kp_id, navigation, session_id "
            "FROM point_learning_navigation_facts"
        ).fetchall()
    assert facts == [(USER, "", "crs-1", "m2-k1", "jump", LEGACY_CURSOR_SESSION_ID)]
    assert cursor_of(world["academic"], "course-path") == "m2-k1"
    assert "current_kp_index" not in state_of(world["academic"], "course-path")
    assert state_of(world["academic"], "legacy-plan")["current_module_id"] == ""

    with closing(sqlite3.connect(world["session"])) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "turn_change_intents" not in names
        prefs = {
            session_id: json.loads(raw)
            for session_id, raw in conn.execute("SELECT id, preferences_json FROM sessions")
        }
        assert dict(conn.execute("SELECT id, updated_at FROM sessions")) == updated_before
    assert prefs["s-book"]["mastery_path_id"] == "course-path"
    assert prefs["s-explicit"]["mastery_path_id"] == "keep"
    assert "mastery_path_id" not in prefs["s-nopath"]

    assert list(world["data"].glob("academic-tables-*.journal.json"))
    backups = sorted(world["data"].rglob("*.academic-tables-*.bak"))
    assert len(backups) == 2
    snapshot = files_under(world["data"].parent)
    code, output, _ = run(capsys, "--apply")
    second = counts(output)
    assert code == 0 and second["databases_to_change"] == 0 and second["accounts_applied"] == 0
    assert files_under(world["data"].parent).keys() == snapshot.keys()


def test_unfinished_intents_keep_their_table(world, capsys):
    with closing(sqlite3.connect(world["session"])) as conn, conn:
        conn.execute(
            "INSERT INTO turn_change_intents VALUES (2,?,?,?,?,?,?)",
            (USER, "", "e2", "s-book", "{}", "prepared"),
        )
    code, output, _ = run(capsys, "--apply")
    assert code == 0 and counts(output)["turn_change_intents_unfinished"] == 1
    with closing(sqlite3.connect(world["session"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM turn_change_intents").fetchone()[0] == 2


def test_failure_restores_every_database_of_the_account(world, capsys, monkeypatch):
    session_before, academic_before = dump(world["session"]), dump(world["academic"])

    def fail(conn):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(session_tables, "drop_turn_change_intents", fail)
    code, output, error = run(capsys, "--apply")
    assert code == 1 and "failed_phase: apply" in error and output == ""
    assert dump(world["session"]) == session_before
    assert dump(world["academic"]) == academic_before
    journal = json.loads(next(world["data"].glob("academic-tables-*.journal.json")).read_text())
    assert journal["accounts"][0]["status"] == "restored"


def test_rollback_restores_and_refuses_after_new_writes(world, capsys):
    session_before, academic_before = dump(world["session"]), dump(world["academic"])
    assert run(capsys, "--apply")[0] == 0
    journal = next(world["data"].glob("academic-tables-*.journal.json"))
    code, output, _ = run(capsys, "--rollback", str(journal))
    assert code == 0 and output.strip() == "accounts_rolled_back: 1"
    assert dump(world["session"]) == session_before
    assert dump(world["academic"]) == academic_before
    assert not world["ws_academic"].exists()
    assert run(capsys, "--apply")[0] == 0
    journal = max(world["data"].glob("academic-tables-*.journal.json"))
    with closing(sqlite3.connect(world["academic"])) as conn, conn:
        conn.execute(
            "INSERT INTO tm_courses (course_id,user_id,discipline,canonical_name,name_key,path_id,"
            "created_at,updated_at) VALUES ('crs-new',?,'math','New','new','course-path-new',2,2)",
            (USER,),
        )
    code, _, error = run(capsys, "--rollback", str(journal))
    assert code == 2 and "changed_after_apply" in error


def test_reserved_session_ids_are_refused_and_never_revoked(world, capsys):
    store = SQLiteSessionStore(world["session"])
    with pytest.raises(ValueError):
        asyncio.run(store.create_session(session_id=LEGACY_CURSOR_SESSION_ID))
    with pytest.raises(ValueError):
        asyncio.run(store.ensure_notebook_session(LEGACY_CURSOR_SESSION_ID, "x"))
    assert run(capsys, "--apply")[0] == 0
    learning = LearningStore(root=world["academic"].parent)
    assert (
        learning._application.detach_session(
            LEGACY_CURSOR_SESSION_ID, user_id=USER, workspace_id=""
        )
        == []
    )
    with closing(sqlite3.connect(world["academic"])) as conn, conn:
        conn.row_factory = sqlite3.Row
        revoked = TeachingRepository(conn).revoke_points(
            user_id=USER,
            workspace_id="",
            session_id=LEGACY_CURSOR_SESSION_ID,
            turn_ids=[f"{LEGACY_CURSOR_SESSION_ID}:course-path"],
            now=1.0,
        )
    assert revoked == (set(), set())
    assert cursor_of(world["academic"], "course-path") == "m2-k1"


@pytest.mark.parametrize("target", ["file", "parent"])
def test_symlinked_academic_path_refuses_the_account(world, capsys, tmp_path, target):
    outside = tmp_path / "outside"
    outside.mkdir()
    ws_learning = world["ws_academic"].parent
    if target == "file":
        external = outside / "mastery.sqlite3"
        with closing(sqlite3.connect(external)) as conn, conn:
            conn.execute("CREATE TABLE marker (value TEXT)")
        ws_learning.mkdir(parents=True)
        world["ws_academic"].symlink_to(external)
    else:
        ws_learning.parent.mkdir(parents=True)
        ws_learning.symlink_to(outside, target_is_directory=True)
    before_outside = files_under(outside)
    before = files_under(world["data"].parent)
    code, output, _ = run(capsys)
    assert code == 3 and counts(output)["accounts_refused"] == 1
    code, output, _ = run(capsys, "--apply")
    assert code == 3 and counts(output)["accounts_applied"] == 0
    assert files_under(outside) == before_outside
    assert files_under(world["data"].parent) == before


def _add_navigation(path: Path, kp_id: str, occurred_at: float) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO point_learning_navigation_facts (user_id,workspace_id,course_id,path_id,"
            "kp_id,session_id,turn_id,navigation,occurred_at,created_at) "
            "VALUES (?,'','crs-1','course-path',?,'s-book','t-new','jump',?,?)",
            (USER, kp_id, occurred_at, occurred_at),
        )


def test_backfill_never_overrides_newer_navigation(world, capsys):
    _add_navigation(world["academic"], "m1-k2", 100.0)
    assert cursor_of(world["academic"], "course-path") == "m1-k2"
    code, output, _ = run(capsys, "--apply")
    assert code == 0 and counts(output)["cursor_facts_before_newer_facts"] == 1
    assert cursor_of(world["academic"], "course-path") == "m1-k2"
    with closing(sqlite3.connect(world["academic"])) as conn:
        (when,) = conn.execute(
            "SELECT occurred_at FROM point_learning_navigation_facts WHERE session_id=?",
            (LEGACY_CURSOR_SESSION_ID,),
        ).fetchone()
    assert when < 100.0
    assert "current_kp_index" not in state_of(world["academic"], "course-path")


def test_post_commit_failure_restores_and_interrupted_rollback_resumes(
    world, capsys, monkeypatch
):
    session_before, academic_before = dump(world["session"]), dump(world["academic"])

    def broken_checksum(path, kind):
        raise OSError("checksum unavailable")

    monkeypatch.setattr(migration, "checksum", broken_checksum)
    code, _, error = run(capsys, "--apply")
    assert code == 1 and "failed_phase: apply" in error
    assert dump(world["session"]) == session_before
    assert dump(world["academic"]) == academic_before
    # Start the second half from a clean data root so the journal below is the new one.
    for stale in world["data"].glob("academic-tables-*.journal.json"):
        stale.unlink()
    for backup in world["data"].rglob("*.academic-tables-*.bak"):
        backup.unlink()
    monkeypatch.undo()
    monkeypatch.setattr(migration, "get_runtime_data_root", lambda: world["data"])

    assert run(capsys, "--apply")[0] == 0
    journal = next(world["data"].glob("academic-tables-*.journal.json"))
    real_restore = migration.restore_entries
    seen = []

    def killed(databases):
        seen.append(json.loads(journal.read_text())["accounts"][0]["status"])
        real_restore(databases[:1])
        raise KeyboardInterrupt

    monkeypatch.setattr(migration, "restore_entries", killed)
    assert run(capsys, "--rollback", str(journal))[0] == 1
    assert seen == ["restoring"]
    monkeypatch.setattr(migration, "restore_entries", real_restore)
    code, output, _ = run(capsys, "--rollback", str(journal))
    assert code == 0 and output.strip() == "accounts_rolled_back: 1"
    assert dump(world["session"]) == session_before
    assert dump(world["academic"]) == academic_before
    assert not world["ws_academic"].exists()
