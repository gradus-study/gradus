"""Synthetic end-to-end point facts through the academic database and application."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import count
import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.learning.application import LearningApplication
from deeptutor.learning.course_store import BindingDraft
from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.learning_ingest import IngestRequest
from deeptutor.learning.models import (
    InteractionStatus,
    KnowledgePoint,
    LearningModule,
    MasteryInteraction,
    PendingQuestion,
)
from deeptutor.learning.point_learning import PointLearningPageExpired
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import SessionScope
from deeptutor.services.workspace.context import current_workspace_id

_SESSION_DB_IDS = count()


def create_legacy_turn_admissions(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS turn_admissions ("
        "user_id TEXT NOT NULL, workspace_id TEXT NOT NULL, admission_id TEXT NOT NULL, "
        "fingerprint TEXT NOT NULL, facts TEXT NOT NULL, "
        "PRIMARY KEY(user_id, workspace_id, admission_id))"
    )


@pytest.fixture
def world(tmp_path):
    store = LearningStore(scope=SessionScope(get_current_user().id, current_workspace_id()))
    app = store._application
    course, _, _ = app.create_course(
        discipline="math", canonical_name="Synthetic course", user_id=get_current_user().id
    )
    progress = app.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="m",
            name="Module",
            order=1,
            knowledge_points=[
                KnowledgePoint(id=f"kp-{i}", name=f"Point {i}", type="concept", module_id="m")
                for i in range(5)
            ],
        )
    ]
    progress.current_module_id = "m"
    app.save(progress)
    service = LearningService(store)
    return app, course, service


def point(kp="kp-0", relation="teach", coverage="partial", taught="A fact was taught"):
    return dict(
        kp_id=kp,
        relation=relation,
        coverage=coverage,
        learner_said="A question was asked",
        taught=taught,
    )


def request(
    world, points=None, *, turn="t1", session="s1", seq=0, navigation="continue", admit=True
):
    app, course, _ = world
    if admit:
        app.commit_turn(
            session_id=session,
            turn_id=turn,
            mode="study",
            draft=BindingDraft(
                state="bound", source="user_pick", course_id=course.course_id, confirmed=True
            ),
            proposal=None,
            jev=None,
        )
    points = [point()] if points is None else points
    kp = next(
        (p["kp_id"] for p in points if p["relation"] == "teach"),
        points[0]["kp_id"] if points else None,
    )
    return IngestRequest(
        session_id=session,
        turn_id=turn,
        course_id=course.course_id,
        learner_message="Synthetic question",
        user_id=get_current_user().id,
        workspace_id=current_workspace_id(),
        candidate_kp_ids=frozenset(f"kp-{i}" for i in range(5)),
        occurred_at=10,
        delivered_at=11,
        delivery_ref={"seq": 1},
        events=[
            {
                "schema": "tm.learning_event.v4",
                "session_id": session,
                "turn_id": turn,
                "course_id": course.course_id,
                "seq": seq,
                "event_type": "turn_focus",
                "kp_id": kp,
                "payload": {"points": points, "navigation": navigation if points else "none"},
            }
        ],
    )


def state(world, kp="kp-0"):
    return world[2].read_point_learning_states(world[1].course_id, [kp])[kp].state


@pytest.mark.parametrize(
    "coverage, before_state", [("partial", "in_progress"), ("complete", "taught")]
)
def test_deleting_a_session_revokes_its_records_but_keeps_mastery(world, coverage, before_state):
    app, course, service = world
    app.ingest(request(world, [point(coverage=coverage)], session="deleted", navigation="next"))
    app.ingest(
        request(world, [point("kp-1", coverage="complete")], session="survivor", turn="other-turn")
    )
    progress = app.load(course.path_id)
    progress.mastery_levels["kp-0"] = 0.75
    app.save(progress)
    before_mastery = app.load(course.path_id).mastery_levels.copy()
    assert (
        service.read_point_learning_states(course.course_id, ["kp-0"])["kp-0"].state == before_state
    )
    with app.transaction(course.path_id) as tx:
        tx.put_interaction(
            MasteryInteraction(
                interaction_id="interaction",
                path_id=course.path_id,
                question=PendingQuestion(question_id="question", knowledge_point_id="kp-0"),
                status=InteractionStatus.GRADED,
                session_id="deleted",
                turn_id="turn-0",
                user_answer="A learner answer",
                result={"result": "correct", "independent": True},
            )
        )
        tx.record_module_preview({"preview_id": "kept-preview"}, session_id="deleted")
    with app._db.connect() as conn:
        conn.execute(
            """
            UPDATE tm_turn_records
            SET deterministic_json = 'A question was asked', gist = 'A fact was taught',
                verbatim_json = 'A question was asked'
            WHERE session_id = 'deleted'
            """
        )

    app.detach_session(
        "deleted",
        user_id=get_current_user().id,
        workspace_id=current_workspace_id(),
    )

    assert (
        service.read_point_learning_states(course.course_id, ["kp-0"])["kp-0"].state == "untaught"
    )
    assert service.read_point_learning_states(course.course_id, ["kp-1"])["kp-1"].state == "taught"
    assert app.load(course.path_id).mastery_levels == before_mastery
    with app._db.connect() as conn:
        records = conn.execute(
            "SELECT learner_said, taught FROM point_learning_records WHERE session_id = ?",
            ("deleted",),
        ).fetchall()
        assert records == []
        interaction = conn.execute(
            "SELECT user_answer, status, result_json FROM mastery_interactions WHERE interaction_id = ?",
            ("interaction",),
        ).fetchone()
        assert interaction["user_answer"] == "[deleted]"
        assert interaction["status"] == "graded"
        assert json.loads(interaction["result_json"]) == {"result": "correct", "independent": True}
        navigation = conn.execute(
            "SELECT note FROM point_learning_navigation_facts WHERE session_id = ?",
            ("deleted",),
        ).fetchone()
        assert navigation is None
        event_rows = conn.execute(
            """
            SELECT event_type, payload_json
            FROM mastery_events
            WHERE session_id = ?
            """,
            ("deleted",),
        ).fetchall()
        assert event_rows and {row["event_type"] for row in event_rows} == {
            "progress.turn_focus",
            "progress.turn_focus_revoked",
            "path.modules_previewed",
        }
        assert all(
            "A question was asked" not in row["payload_json"]
            and "A fact was taught" not in row["payload_json"]
            for row in event_rows
        )
        assert [
            json.loads(row["payload_json"])
            for row in event_rows
            if row["event_type"] == "path.modules_previewed"
        ] == [{"preview_id": "kept-preview"}]
        turn = conn.execute(
            "SELECT deterministic_json, gist, verbatim_json FROM tm_turn_records WHERE session_id = ?",
            ("deleted",),
        ).fetchone()
        assert turn is None




def seed_session(path, session, turns=(), *, status="completed"):
    with sqlite3.connect(path) as conn:
        if session:
            conn.execute(
                "INSERT INTO sessions(id,title,created_at,updated_at) VALUES (?,'Synthetic',1,1)",
                (session,),
            )
        for turn in turns:
            conn.execute(
                "INSERT INTO turns(id,session_id,status,created_at,updated_at) VALUES (?,?,?,1,1)",
                (turn, session, status),
            )




def trace_database(monkeypatch, database):
    """Observe every statement at SQLite's boundary without replacing academic services."""
    import threading

    original = sqlite3.connect
    statements = []

    def connect(*args, **kwargs):
        connection = original(*args, **kwargs)
        if str(database.db_path) in str(args[0]):
            connection.set_trace_callback(
                lambda sql: statements.append((threading.get_ident(), sql.strip()))
            )
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    return statements


def trace_backups(monkeypatch):
    """Record real SQLite backup destinations at the driver boundary."""
    original = sqlite3.connect
    destinations = []

    class Connection(sqlite3.Connection):
        def backup(self, target, **kwargs):
            destinations.append(Path(target.execute("PRAGMA database_list").fetchone()[2]))
            return super().backup(target, **kwargs)

    def connect(*args, **kwargs):
        kwargs.setdefault("factory", Connection)
        return original(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return destinations


def account_sessions(user):
    """Initialize the real default reader's store for an explicitly stored account."""
    from deeptutor.multi_user.paths import get_account_path_service, user_context
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    with user_context(user):
        path = get_account_path_service().get_chat_history_db()
        SQLiteSessionStore(path, session_scope=SessionScope(user.id, ""))
    return path


def registered_workspace(name, root, kind="workspace"):
    """Seed a legacy workspace registration through its persisted catalog format."""
    from deeptutor.multi_user.paths import get_account_path_service

    root.mkdir(parents=True, exist_ok=True)
    catalog = get_account_path_service().get_runtime_state_dir() / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(catalog) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?,?)",
            (
                name,
                json.dumps(
                    {
                        "owner_id": get_current_user().scope.user_id,
                        "workspace_id": name,
                        "kind": kind,
                        "path": str(root),
                        "archived": False,
                        "display_name": name,
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                ),
            ),
        )


def workspace_sessions(name, root, session=None, turns=()):
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore
    from deeptutor.services.workspace.context import WorkspacePathService, WorkspaceScope

    registered_workspace(name, root)
    account = get_account_path_service()
    paths = WorkspacePathService(account, WorkspaceScope(name, account.workspace_root, root))
    store = SQLiteSessionStore(
        paths.get_chat_history_db(), session_scope=SessionScope(get_current_user().id, name)
    )
    seed_session(store.db_path, session, turns)
    return store.db_path


def prepare_cli_reader_scope(world, tmp_path, make_user):
    from deeptutor.multi_user.paths import user_context

    app, course, _ = world
    request(world)
    user, workspace = "cli-learner", "cli-workspace"
    legacy = {
        "kp-0": {
            "session_id": "s1",
            "turn_id": "t1",
            "coverage": "partial",
            "learner_said": "A question",
            "explanation_quote": "An explanation",
        }
    }
    with app._database.connect(initialize=False) as conn:
        conn.execute("UPDATE tm_courses SET user_id=? WHERE course_id=?", (user, course.course_id))
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.explained_objectives',json(?)) WHERE path_id=?",
            (json.dumps(legacy), course.path_id),
        )
    account = make_user(user)
    account_sessions(account)
    with user_context(account):
        workspace_sessions(workspace, tmp_path / workspace, "s1", ("t1",))
        workspace_sessions("another-workspace", tmp_path / "another-workspace")
        # The built-in workspaces are on the account's list too, but hold no sessions to read.
        for kind in ("system", "general"):
            registered_workspace(f"ws-{kind}", tmp_path / f"ws-{kind}", kind)
    return user, workspace


@pytest.mark.parametrize(
    "points,expected",
    [
        ([], "untaught"),
        ([point()], "in_progress"),
        ([point(coverage="complete")], "taught"),
        ([point(relation="qa")], "taught_qa"),
        ([point(relation="qa", coverage="complete")], "taught_qa"),
    ],
)
def test_four_states(world, points, expected):
    app, course, _ = world
    assert app.ingest(request(world, points)).status == "ok"
    assert state(world) == expected
    progress = app.load(course.path_id)
    assert ("kp-0" in progress.taught_points) == (expected in ("taught", "taught_qa"))
    assert progress.mastery_theta == {}


def test_full_history_and_deletion(world):
    app, course, service = world
    app.ingest(request(world, [point(coverage="complete", taught="First")]))
    app.ingest(request(world, [point(taught="Second")], turn="t2"))
    app.ingest(
        request(
            world,
            [point(relation="qa", coverage="complete", taught="Third")],
            turn="t3",
            session="s2",
        )
    )
    assert state(world) == "taught"
    page = service.read_point_learning_record(course.course_id, "kp-0", limit=1)
    assert page.state == "taught" and len(page.entries) == 1
    assert page.entries[0]["taught"] == "Third"
    older = service.read_point_learning_record(
        course.course_id, "kp-0", before=page.next_before, limit=1
    )
    assert older.entries[0]["taught"] == "Second"
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    assert state(world) == "in_progress"
    with pytest.raises(PointLearningPageExpired):
        service.read_point_learning_record(course.course_id, "kp-0", before=page.next_before)
    app.delete_turns(session_id="s1", turn_ids=["t2"])
    assert state(world) == "taught_qa"
    app.delete_turns(session_id="s2", turn_ids=["t3"])
    assert state(world) == "untaught"


@pytest.mark.parametrize("change", ["seq", "relation", "point", "reorder", "same"])
def test_first_focus_wins(world, change):
    app, course, _ = world
    req = request(world, [point(), point("kp-1", "qa")])
    app.ingest(req)
    version = app.load(course.path_id).version
    replay = replace(req, events=json.loads(json.dumps(req.events)))
    if change == "seq":
        replay.events[0]["seq"] = 7
    if change == "relation":
        replay.events[0]["payload"]["points"][0]["coverage"] = "complete"
    if change == "point":
        replay.events[0]["payload"]["points"].append(point("kp-2", "qa"))
    if change == "reorder":
        replay.events[0]["payload"]["points"].reverse()
    app.ingest(replay)
    assert app.load(course.path_id).version == version
    assert state(world, "kp-2") == "untaught"


def test_empty_focus_receipt(world):
    app, course, _ = world
    req = request(world, [])
    before = app.load(course.path_id).version
    app.ingest(req)
    app.ingest(request(world, [point()], admit=False, seq=3))
    assert state(world) == "untaught"
    assert app.load(course.path_id).version == before


@pytest.mark.parametrize("when", ["before", "after"])
def test_deletion_never_resurrects(world, when):
    app, course, _ = world
    req = request(world)
    if when == "after":
        app.ingest(req)
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    app.ingest(req)
    assert state(world) == "untaught"


def test_unknown_turn_deleted_before_admission(world):
    app, _, _ = world
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    assert app.ingest(request(world)).status == "failed"
    assert state(world) == "untaught"


def test_message_only_revocation_removes_record_without_message_id(world):
    app, course, _ = world
    app.ingest(request(world))
    with app._database.connect(initialize=False) as conn:
        conn.execute("UPDATE tm_turn_records SET message_id='assistant-1' WHERE turn_id='t1'")
        conn.execute("UPDATE point_learning_records SET message_id=NULL WHERE turn_id='t1'")
    with app._database.connect(initialize=False) as conn:
        with app._database.transaction(connection=conn):
            app.void_deleted_turns(
                conn,
                session_id="s1",
                turn_ids=[],
                user_id=get_current_user().id,
                workspace_id=current_workspace_id(),
                message_ids=["assistant-1"],
                change_event_id="delete-message-only",
            )
    assert state(world) == "untaught"
    with app._database.connect(initialize=False) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM point_learning_record_receipts "
                "WHERE change_event_id='delete-message-only' AND revoked_at IS NOT NULL"
            ).fetchone()[0]
            == 2
        )


def prepare_foreign_cleanup(world):
    app, course, _ = world
    app.bind_session(course.path_id, "s1")
    app.ingest(request(world, navigation="next"))
    scope = SessionScope("other-learner", "other-workspace")
    with app._database.connect(initialize=False) as conn:
        conn.execute("UPDATE tm_courses SET user_id=?", (scope.user_id,))
        for table in (
            "point_learning_records",
            "point_learning_record_receipts",
            "point_learning_navigation_facts",
        ):
            conn.execute(
                f"UPDATE {table} SET user_id=?,workspace_id=?", (scope.user_id, scope.workspace_id)
            )
        conn.execute("UPDATE tm_turn_records SET message_id='assistant-1' WHERE turn_id='t1'")
        assert conn.execute("SELECT message_id FROM point_learning_records").fetchone()[0] is None
    return scope


def cleanup_foreign_scope(app, scope, event):
    from deeptutor.services.session.events import SessionDeleted, TurnVoided

    if event == "detach":
        app._learning.detach_session("s1", user_id=scope.user_id, workspace_id=scope.workspace_id)
    elif event == "failed":
        from deeptutor.learning.learning_data import LearningDataStore

        with app._database.connect(initialize=False) as conn:
            with app._database.transaction(connection=conn):
                LearningDataStore.void_failed_turn(
                    conn,
                    turn_id="t1",
                    status="failed",
                    user_id=scope.user_id,
                    workspace_id=scope.workspace_id,
                )
    elif event == "session_deleted":
        app._learning.apply_session_deletion(
            SessionDeleted(
                "cleanup-1", scope.user_id, scope.workspace_id, "s1", "2026-12-08T00:00:00Z"
            )
        )
    else:
        change = TurnVoided(
            "cleanup-1",
            scope.user_id,
            scope.workspace_id,
            "s1",
            "2026-12-08T00:00:00Z",
            (),
            message_ids=("assistant-1",),
        )
        LearningApplication(app._database, scope=scope).void_turn(change)


@pytest.mark.parametrize("event", ["deleted", "regenerated", "session_deleted", "detach", "failed"])
def test_scoped_cleanup_ignores_ambient_identity(world, event, tmp_path):
    from deeptutor.services.workspace.context import WorkspaceScope, workspace_context

    app, course, _ = world
    scope = prepare_foreign_cleanup(world)
    # Both the signed-in account and the open workspace are someone else's.
    assert get_current_user().id != scope.user_id
    with workspace_context(WorkspaceScope("ambient", tmp_path, tmp_path / "ambient")):
        cleanup_foreign_scope(app, scope, event)
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM point_learning_records").fetchone()[0] == 0
        receipts = conn.execute(
            "SELECT user_id,workspace_id,ref_kind,ref_id,change_event_id "
            "FROM point_learning_record_receipts WHERE revoked_at IS NOT NULL"
        ).fetchall()
    assert receipts
    assert all(
        (r["user_id"], r["workspace_id"]) == (scope.user_id, scope.workspace_id) for r in receipts
    )
    if event not in ("detach", "failed"):
        assert all(r["change_event_id"] == "cleanup-1" for r in receipts)
    assert ("turn", "t1") in {(r["ref_kind"], r["ref_id"]) for r in receipts}
    progress = app.load(course.path_id)
    assert progress.current_kp_index == 0 and not progress.deferred_objectives


@pytest.mark.parametrize("delete_order", [("t1", "t2"), ("t2", "t1")])
def test_sequential_deletions_do_not_resurrect_cursor_or_deferral(world, delete_order):
    app, course, _ = world
    app.ingest(request(world, [point("kp-0", coverage="complete")], navigation="next"))
    app.ingest(request(world, [point("kp-1", coverage="partial")], turn="t2"))
    progress = app.load(course.path_id)
    assert progress.current_kp_index == 1
    assert "kp-0" in progress.deferred_objectives
    for turn in delete_order:
        app.delete_turns(session_id="s1", turn_ids=[turn])
    progress = app.load(course.path_id)
    assert progress.current_kp_index == 0
    assert "kp-0" not in progress.deferred_objectives


def test_navigation_first_teach_and_once(world):
    app, course, _ = world
    app.ingest(
        request(
            world,
            [
                point("kp-3", "qa"),
                point("kp-0", coverage="complete"),
                point("kp-2", coverage="complete"),
            ],
            navigation="next",
        )
    )
    progress = app.load(course.path_id)
    assert progress.current_kp_index == 1
    assert "kp-0" in progress.deferred_objectives
    app.ingest(request(world, [point("kp-4", coverage="complete")], turn="t2"))
    assert app.load(course.path_id).current_kp_index == 4
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    assert app.load(course.path_id).current_kp_index == 4


def test_preserve_later_navigation_fact(world):
    app, course, service = world
    app.ingest(request(world, [point(coverage="complete")]))
    request(world, turn="t2")
    service.navigate_objective(course.path_id, "kp-3", session_id="s1", turn_id="t2")
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    assert app.load(course.path_id).current_kp_index == 3


def test_removed_outline_point_retains_history(world):
    app, course, _ = world
    req = request(world)
    progress = app.load(course.path_id)
    progress.modules[0].knowledge_points.pop(0)
    app.save(progress)
    app.ingest(req)
    progress.modules[0].knowledge_points.insert(
        0, KnowledgePoint(id="kp-0", name="Restored", type="concept", module_id="m")
    )
    progress = app.load(course.path_id)
    assert not progress._point_records
    with app._database.connect(initialize=False) as conn:
        audit = conn.execute(
            "SELECT payload_json FROM mastery_events WHERE path_id=? "
            "AND event_type='progress.turn_focus'",
            (course.path_id,),
        ).fetchone()
    assert audit is None


def test_removed_main_never_becomes_a_replay_anchor(world):
    app, course, _ = world
    app.ingest(request(world, [point("kp-0")], turn="earlier"))
    progress = app.load(course.path_id)
    removed = progress.modules[0].knowledge_points.pop(3)
    app.save(progress)
    assert (
        app.ingest(request(world, [point("kp-3"), point("kp-2", "qa")], turn="stale")).status
        == "ok"
    )
    with app._database.connect(initialize=False, read_only=True) as conn:
        audit = conn.execute(
            "SELECT payload_json FROM mastery_events WHERE turn_id='stale' "
            "AND event_type='progress.turn_focus'"
        ).fetchone()
    assert json.loads(audit[0])["point"] is None
    progress = app.load(course.path_id)
    progress.modules[0].knowledge_points.insert(3, removed)
    app.save(progress)
    app.delete_turns(session_id="s1", turn_ids=["earlier"])
    assert app.load(course.path_id).current_kp_index == 0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(schema="tm.learning_event.v2"),
        lambda e: e.update(kp_id="kp-1"),
        lambda e: e["payload"]["points"][0].update(learner_said=""),
        lambda e: e["payload"]["points"][0].update(taught="a\nb"),
        lambda e: e["payload"]["points"][0].update(taught="x" * 201),
        lambda e: e["payload"]["points"][0].update(coverage="unknown"),
        lambda e: e["payload"]["points"].append(point()),
        lambda e: e["payload"]["points"].append(point("foreign")),
    ],
)
def test_invalid_focus_is_atomic(world, mutate):
    req = request(world)
    mutate(req.events[0])
    result = world[0].ingest(req)
    assert result.rejected_count > 0
    assert state(world) == "untaught"


def test_reset_removes_facts(world):
    app, course, service = world
    app.ingest(request(world))
    before = app.load(course.path_id).version
    service.reset_path(course.path_id)
    assert state(world) == "untaught"
    assert app.load(course.path_id).version == before + 1
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM point_learning_record_receipts").fetchone()[0] == 0
        )
        state_json = conn.execute("SELECT state_json FROM mastery_paths").fetchone()[0]
        assert "taught_points" not in state_json and "explained_objectives" not in state_json


def test_last_write_failure_rolls_back(world, monkeypatch):
    from deeptutor.learning.teaching_repository import TeachingRepository

    app, course, _ = world
    req = request(world)
    revision = app.load(course.path_id).version
    # Fail the final repository write to exercise rollback after earlier writes.
    monkeypatch.setattr(
        TeachingRepository,
        "_mark_turn",
        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("synthetic failure")),
    )
    assert app.ingest(req).status == "failed"
    assert state(world) == "untaught"
    assert app.load(course.path_id).version == revision



def test_schema_constraints_and_query_plan(world):
    app, _, _ = world
    app.ingest(request(world))
    with app._database.connect(initialize=False) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE point_learning_records SET coverage=NULL")
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT entry_type,relation,coverage FROM point_learning_records "
            "WHERE user_id=? AND workspace_id=? AND path_id=? AND kp_id=?",
            (get_current_user().id, current_workspace_id(), world[1].path_id, "kp-0"),
        ).fetchall()
        assert any("idx_point_state" in r["detail"] for r in plan)


def test_v3_move_vocabulary_controls_real_ingest(world):
    from deeptutor.learning.move_vocab import MoveVocabulary

    assert MoveVocabulary.SCHEMA_PATH.name == "tm.learning_event.v4.json"
    vocab = MoveVocabulary.vocabulary()
    assert vocab
    version, entry = next(iter(vocab.items()))
    move = next(iter(entry["moves"]))
    req = request(world)
    req.events = [
        {
            **req.events[0],
            "event_type": "move_executed",
            "payload": {},
            "phase": "performance",
            "move": move,
            "move_vocab_version": version,
        }
    ]
    assert world[0].ingest(req).events_count == 1
    bad = request(world, turn="invalid-move")
    bad.events = [{**req.events[0], "turn_id": "invalid-move", "move": "not_a_vendor_move"}]
    assert world[0].ingest(bad).rejected_count == 1


def prepare_stream_session(world):
    from deeptutor.learning.models import KnowledgeKind, KnowledgeWeight
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    app, course, _ = world
    sessions = SQLiteSessionStore()
    progress = app.load(course.path_id)
    for module in progress.modules:
        for kp in module.knowledge_points:
            kp.kind = KnowledgeKind.CONCEPT
            kp.weight = KnowledgeWeight.NORMAL
    app.save(progress)
    seed_session(sessions.db_path, "s1", ("t1",))
    with sqlite3.connect(sessions.db_path) as conn:
        conn.execute(
            "INSERT INTO messages(session_id,role,content,metadata_json,created_at) "
            "VALUES ('s1','user','A question',?,1)",
            (json.dumps({"turn_id": "t1"}),),
        )


def install_mastery_stream(monkeypatch, bus, event):
    import httpx

    monkeypatch.setenv("TM_SERVICE_URL", "http://localhost")
    monkeypatch.setenv("TM_SERVICE_TOKEN", "prefix-secret")

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (json.dumps({"type": "content", "data": {"content": "prefix"}}) + "\n").encode()
            assert not bus.public_content_snapshot(source="tm_mastery", stage="responding")
            yield (json.dumps({"type": "learning_event", "data": event}) + "\n").encode()
            yield b'{"type":"done","data":{"session_id":"s1","turn_id":"t1"}}\n'

    original = httpx.AsyncClient.__init__

    def response(request):
        payload = json.loads(request.content)
        snapshot = payload["metadata"]["deeptutor"]["mastery_snapshot"]
        assert snapshot["current"]["kp_id"] == "kp-0", snapshot
        return httpx.Response(
            200, headers={"content-type": "application/x-ndjson"}, stream=Stream()
        )

    def client(instance, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(response)
        original(instance, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", client)


@pytest.mark.asyncio
async def test_redactor_flush_records_delivery_in_real_database(world, monkeypatch):
    from deeptutor.adapters.tm_service import capability
    from deeptutor.core.context import UnifiedContext
    from deeptutor.learning.policy import learning_stage
    from deeptutor.runtime.stream_bus import StreamBus

    app, course, _ = world
    prepare_stream_session(world)
    bus = StreamBus(assign_seq=True)
    install_mastery_stream(monkeypatch, bus, request(world).events[0])
    context = UnifiedContext(
        session_id="s1",
        user_message="A question",
        metadata={
            "turn_id": "t1",
            "mastery_mode": True,
            "course": {
                "status": "bound",
                "course_id": course.course_id,
                "path_id": course.path_id,
            },
        },
    )
    await capability.TmMasteryCapability().run(context, bus)
    with app._database.connect(initialize=False, read_only=True) as conn:
        row = conn.execute(
            "SELECT delivered_at,delivery_ref_json FROM point_learning_records"
        ).fetchone()
    assert row is not None and row["delivered_at"] is not None
    assert json.loads(row["delivery_ref_json"]) == {
        "turn_id": "t1",
        "content_delivered_at": row["delivered_at"],
    }
    assert learning_stage(app.load(course.path_id), "kp-0") == "partially_explained"


def test_foreign_scope_rejected(world):
    req = replace(request(world), user_id="foreign-user")
    assert world[0].ingest(req).error == "scope_mismatch"
    assert state(world) == "untaught"


def test_multi_point_and_current_candidate(world):
    app, _, service = world
    app.ingest(
        request(
            world,
            [
                point(f"kp-{i}", "teach" if i % 2 else "qa", "complete" if i % 2 else "partial")
                for i in range(4)
            ],
        )
    )
    states = service.read_point_learning_states(world[1].course_id, [f"kp-{i}" for i in range(4)])
    assert [s.state for s in states.values()] == ["taught_qa", "taught", "taught_qa", "taught"]


def test_concurrent_replay(world):
    from contextvars import copy_context

    app, course, service = world
    req = request(world)
    contexts = [copy_context() for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: c.run(app.ingest, req), contexts))
    assert all(r.status == "ok" for r in results)
    assert len(service.read_point_learning_record(course.course_id, "kp-0").entries) == 1


def test_background_point_operations_carry_the_owner(world):
    from deeptutor.access.account import get_current_user_or_none
    from deeptutor.learning.path_repository import PathRepository
    from deeptutor.learning.teaching_repository import TeachingRepository

    app, course, service = world
    req = request(world)
    scope = app.scope

    def background():
        from deeptutor.access.account import Unauthenticated

        assert get_current_user_or_none() is None
        unscoped = LearningService(LearningStore.__new__(LearningStore))
        with pytest.raises(Unauthenticated):
            unscoped._point_scope
        with pytest.raises(TypeError, match="scope"):
            LearningApplication(app._database)
        with app._database.connect() as conn:
            repository = PathRepository(conn)
            with pytest.raises(ValueError, match="explicit user_id and workspace_id"):
                repository.load(course.path_id)
            progress = repository.load(
                course.path_id, user_id=scope.user_id, workspace_id=scope.workspace_id
            )
            with pytest.raises(TypeError, match="user_id.*workspace_id"):
                TeachingRepository(conn).project_points(progress)
            with pytest.raises(ValueError, match="explicit user_id"):
                repository.project_progress(progress, user_id="", workspace_id="")
        store = LearningStore(app._root, scope=scope)
        assert store.load(course.path_id).book_id == course.path_id
        assert app.ingest(req).status == "ok"
        assert (
            LearningService(store)
            .read_point_learning_states(course.course_id, ["kp-0"])["kp-0"]
            .state
            == "in_progress"
        )
        assert app.load(course.path_id).book_id == course.path_id
        assert app.load_with_learning_evidence(course.path_id, "kp-0")[0] is not None
        assert app.list_topic_snapshots()
        return service.read_point_learning_record(course.course_id, "kp-0")

    with ThreadPoolExecutor(max_workers=1) as pool:
        assert len(pool.submit(background).result(timeout=10).entries) == 1
