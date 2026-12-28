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
                "schema": "tm.learning_event.v3",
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


def session_reader(tmp_path, session=None, turns=(), *, turn_session=None, turn_status="completed"):
    """Seed synthetic legacy identities in a real isolated session database."""
    from deeptutor.services.session.port_adapters import AsyncSessionReader
    from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    store = SQLiteSessionStore(
        tmp_path / f"sessions-{next(_SESSION_DB_IDS)}.sqlite3",
        session_scope=SessionScope(get_current_user().id, current_workspace_id()),
    )
    if turn_session is not None and turn_session != session:
        seed_session(store.db_path, session)
        seed_session(store.db_path, turn_session, turns, status=turn_status)
    else:
        seed_session(store.db_path, session, turns, status=turn_status)
    return AsyncSessionReader(SQLiteSessionReader(store.db_path))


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


def empty_reader(tmp_path):
    return session_reader(tmp_path)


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


@pytest.mark.asyncio
async def test_migration_verifiable_only_and_idempotent(world, tmp_path):
    app, course, service = world
    request(world)
    request(world, turn="t2")
    reader = session_reader(tmp_path, "s1", ("t1", "t2"))
    legacy = {
        "kp-0": {
            "session_id": "s1",
            "turn_id": "t1",
            "coverage": "partial",
            "learner_said": "An original question",
            "explanation_quote": "A delivered fact",
            "delivery": {"turn_id": "t1", "delivered_at": 12.5, "delivery_ref": {"segment": 2}},
        },
        "kp-1": {"summary": "Legacy done", "coverage": "migrated"},
    }
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.explained_objectives',json(?)) WHERE path_id=?",
            (json.dumps(legacy), course.path_id),
        )
        prior = {"kp-0": {**legacy["kp-0"], "mode": "teach", "session_id": "s1", "turn_id": "t1"}}
        prior["kp-0"].pop("delivery")
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.taught_points',json(?)) WHERE path_id=?",
            (json.dumps(prior), course.path_id),
        )
    original = app._database.db_path.read_bytes()
    scope = {"user_id": get_current_user().id}
    readers = {current_workspace_id(): reader}
    dry = await app.migrate_point_learning_records(readers, **scope)
    assert len(dry["accepted"]) == 1 and len(dry["preserved"]) == 1
    assert not dry["applied"]
    assert app._database.db_path.read_bytes() == original
    report = await app.migrate_point_learning_records(
        readers, **scope, apply=True, backup_path=tmp_path / "backup.sqlite3"
    )
    assert report["applied"] and state(world) == "in_progress"
    with app._database.connect(initialize=False, read_only=True) as conn:
        migrated = conn.execute(
            "SELECT delivered_at,delivery_ref_json FROM point_learning_records"
        ).fetchone()
    assert migrated["delivered_at"] == 12.5
    assert json.loads(migrated["delivery_ref_json"]) == {"segment": 2}
    assert state(world, "kp-1") == "untaught"
    await app.migrate_point_learning_records(
        readers, **scope, apply=True, backup_path=tmp_path / "backup2.sqlite3"
    )
    assert not (tmp_path / "backup2.sqlite3").exists()
    assert len(service.read_point_learning_record(course.course_id, "kp-0").entries) == 1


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


@pytest.mark.asyncio
async def test_migration_explicit_scope_and_native_delivery(world, tmp_path):

    app, course, _ = world
    request(world)
    user, workspace = "migration-learner", "migration-workspace"
    delivery = {
        "session_id": "s1",
        "turn_id": "t1",
        "event_seq_range": [2, 3],
        "event_timestamp_range": [12.0, 13.0],
    }
    legacy = {
        "kp-0": {
            "coverage": "partial",
            "learner_said": "Original question",
            "explanation_quote": "Delivered explanation",
            "delivery": delivery,
        }
    }
    with app._database.connect(initialize=False) as conn:
        conn.execute("UPDATE tm_courses SET user_id=? WHERE course_id=?", (user, course.course_id))
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.explained_objectives',json(?)) WHERE path_id=?",
            (json.dumps(legacy), course.path_id),
        )
    reader = session_reader(tmp_path, "s1", ("t1",))
    report = await app.migrate_point_learning_records(
        {"": empty_reader(tmp_path), workspace: reader},
        user_id=user,
        apply=True,
        backup_path=tmp_path / "scoped-backup.sqlite3",
    )
    assert report["applied"] and len(report["accepted"]) == 1
    with app._database.connect(initialize=False, read_only=True) as conn:
        row = conn.execute("SELECT * FROM point_learning_records").fetchone()
    assert (row["user_id"], row["workspace_id"], row["delivered_at"]) == (user, workspace, 13.0)
    assert json.loads(row["delivery_ref_json"]) == delivery


def prepare_legacy_owners(world):
    app, first, _ = world
    request(world)
    request(world, turn="t-other-workspace", session="s-other-workspace")
    with app._database.connect(initialize=False) as conn:
        conn.execute(
            "INSERT INTO mastery_schema_migrations(name,applied_at) VALUES (?,?)",
            ("point_learning_legacy_v1", 0.0),
        )
    second, _, _ = app.create_course(
        discipline="math", canonical_name="Second learner", user_id="learner-b"
    )
    unowned, _, _ = app.create_course(
        discipline="math", canonical_name="Unknown learner", user_id=""
    )
    progress = app.load(second.path_id)
    progress.modules = app.load(first.path_id).modules
    app.save(progress)
    app.commit_turn(
        session_id="s2",
        turn_id="t2",
        mode="study",
        draft=BindingDraft(
            state="bound", source="user_pick", course_id=second.course_id, confirmed=True
        ),
        proposal=None,
        jev=None,
    )
    for course, session, turn in ((first, "s1", "t1"), (second, "s2", "t2"), (unowned, "s1", "t1")):
        legacy = {
            "kp-0": {
                "session_id": session,
                "turn_id": turn,
                "coverage": "complete",
                "learner_said": "Original question",
                "explanation_quote": "Verifiable fact",
            },
            "kp-1": {"summary": "Unverifiable legacy mark", "coverage": "migrated"},
        }
        if course == first:
            other_workspace_mark = {
                "kp-2": {
                    **legacy["kp-0"],
                    "mode": "teach",
                    "session_id": "s-other-workspace",
                    "turn_id": "t-other-workspace",
                }
            }
            with app._database.connect(initialize=False) as conn:
                conn.execute(
                    "UPDATE mastery_paths SET state_json=json_set(state_json, "
                    "'$.taught_points',json(?)) WHERE path_id=?",
                    (json.dumps(other_workspace_mark), course.path_id),
                )
        with app._database.connect(initialize=False) as conn:
            conn.execute("DELETE FROM point_learning_legacy_migrations")
            conn.execute(
                "UPDATE mastery_paths SET state_json=json_set(state_json, "
                "'$.explained_objectives',json(?)) WHERE path_id=?",
                (json.dumps(legacy), course.path_id),
            )
    return second, unowned


@pytest.mark.asyncio
async def test_legacy_migration_covers_all_user_workspaces_and_leaves_other_owners(world, tmp_path):
    app, first, _ = world
    second, unowned = prepare_legacy_owners(world)

    def reader_for(session, turn):
        return session_reader(tmp_path, session, (turn,))

    workspace_a, workspace_b = "workspace-a", "workspace-b"
    readers = {
        "": empty_reader(tmp_path),
        workspace_a: reader_for("s1", "t1"),
        workspace_b: reader_for("s-other-workspace", "t-other-workspace"),
    }
    scope_a = {"user_id": get_current_user().id}
    with app._database.connect(initialize=False, read_only=True) as conn:
        untouched = {
            row["path_id"]: (row["state_json"], row["revision"])
            for row in conn.execute(
                "SELECT path_id,state_json,revision FROM mastery_paths WHERE path_id IN (?,?)",
                (second.path_id, unowned.path_id),
            )
        }
    dry = await app.migrate_point_learning_records(readers, **scope_a)
    assert dry["unowned"] == [{"path_id": unowned.path_id, "course_id": unowned.course_id}]
    assert len(dry["accepted"]) == 2 and len(dry["preserved"]) == 1
    first_report = await app.migrate_point_learning_records(
        readers, **scope_a, apply=True, backup_path=tmp_path / "a.sqlite3"
    )
    assert first_report["applied"]
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert {
            (row["turn_id"], row["workspace_id"])
            for row in conn.execute(
                "SELECT turn_id,workspace_id FROM point_learning_records WHERE user_id=?",
                (scope_a["user_id"],),
            )
        } == {("t1", workspace_a), ("t-other-workspace", workspace_b)}
        assert {
            tuple(row)
            for row in conn.execute(
                "SELECT ref_id,workspace_id FROM point_learning_record_receipts WHERE user_id=?",
                (scope_a["user_id"],),
            )
        } == {("t1", workspace_a), ("t-other-workspace", workspace_b)}
        for path_id, original in untouched.items():
            row = conn.execute(
                "SELECT state_json,revision FROM mastery_paths WHERE path_id=?", (path_id,)
            ).fetchone()
            assert (row["state_json"], row["revision"]) == original
        assert (
            conn.execute("SELECT COUNT(*) FROM point_learning_legacy_migrations").fetchone()[0] == 1
        )
    rerun = await app.migrate_point_learning_records(readers, **scope_a, apply=True)
    assert rerun["already_applied"] and not rerun["applied"]
    other_workspace = await app.migrate_point_learning_records(
        {"": empty_reader(tmp_path), "another-workspace": reader_for("s1", "t1")}, **scope_a
    )
    assert other_workspace["already_applied"]


@pytest.mark.asyncio
async def test_second_owner_migration_preserves_its_legacy_backup(world, tmp_path):
    app, _, _ = world
    second, _ = prepare_legacy_owners(world)
    workspace_a = "workspace-a"
    scope_b = {"user_id": "learner-b"}
    await app.migrate_point_learning_records(
        {
            "": empty_reader(tmp_path),
            workspace_a: session_reader(tmp_path, "s1", ("t1",)),
            "workspace-b": session_reader(tmp_path, "s-other-workspace", ("t-other-workspace",)),
        },
        user_id=get_current_user().id,
        apply=True,
        backup_path=tmp_path / "a.sqlite3",
    )
    backup_b = tmp_path / "b.sqlite3"
    second_report = await app.migrate_point_learning_records(
        {"": empty_reader(tmp_path), workspace_a: session_reader(tmp_path, "s2", ("t2",))},
        **scope_b,
        apply=True,
        backup_path=backup_b,
    )
    assert second_report["applied"]
    assert len(second_report["accepted"]) == len(second_report["preserved"]) == 1
    with sqlite3.connect(backup_b) as conn:
        backed_up = json.loads(
            conn.execute(
                "SELECT state_json FROM mastery_paths WHERE path_id=?", (second.path_id,)
            ).fetchone()[0]
        )
    assert backed_up["explained_objectives"]["kp-1"]["summary"] == "Unverifiable legacy mark"
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM point_learning_records WHERE user_id=? AND workspace_id=?",
                (scope_b["user_id"], workspace_a),
            ).fetchone()[0]
            == 1
        )


def test_migration_cli_selects_explicit_reader_scope(world, tmp_path, monkeypatch, make_user):
    import sys

    from scripts.migrate import point_learning_record as cli

    app, _, _ = world
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(tmp_path))
    user, workspace = prepare_cli_reader_scope(world, tmp_path, make_user)
    report_path = tmp_path / "cli-report.json"
    args = [
        "migrate",
        "--database",
        str(app._database.db_path),
        "--report",
        str(report_path),
        "--dry-run",
        "--user-id",
        user,
    ]
    monkeypatch.setattr(sys, "argv", args[:-2])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    monkeypatch.setattr(sys, "argv", [*args, "--workspace-id", workspace])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    report = json.loads(report_path.read_text())
    assert len(report["accepted"]) == 1 and not report["applied"]
    assert report["accepted"][0]["workspace_id"] == workspace
    assert report["accepted"][0]["turn_id"] == "t1"


def test_migration_markers_are_per_user(world):
    app, _, _ = world
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.executemany(
            "INSERT INTO point_learning_legacy_migrations VALUES (?,?)",
            [
                ("learner-a", 1.0),
                ("learner-b", 3.0),
            ],
        )
        LearningDatabase._point_learning_schema(conn)
        assert [
            row["name"]
            for row in conn.execute("PRAGMA table_info(point_learning_legacy_migrations)")
        ] == ["user_id", "applied_at"]
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT user_id,applied_at FROM point_learning_legacy_migrations ORDER BY user_id"
            )
        ] == [("learner-a", 1.0), ("learner-b", 3.0)]


@pytest.mark.parametrize(
    "marker,legacy,expected",
    [
        (True, True, "in_progress"),
        (False, True, "migration_pending"),
        (False, False, "in_progress"),
    ],
)
@pytest.mark.asyncio
async def test_point_read_gate_is_per_user(world, monkeypatch, marker, legacy, expected):
    from deeptutor.api.routers import mastery_path

    app, course, service = world
    app.ingest(request(world))
    other, _, _ = app.create_course(
        discipline="math", canonical_name="Other course", user_id=get_current_user().id
    )
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        # Another user's successful migration must not open this user's gate.
        app._database.record_point_legacy_migration(conn, user_id="someone-else")
        if marker:
            app._database.record_point_legacy_migration(conn, user_id=get_current_user().id)
        if legacy:
            conn.execute(
                "UPDATE mastery_paths SET state_json=json_set(state_json, "
                "'$.taught_points',json(?)) WHERE path_id=?",
                (json.dumps({"kp-1": {"mode": "teach"}}), other.path_id),
            )
        else:
            conn.execute("DELETE FROM tm_events WHERE event_type='turn_focus'")
            conn.execute(
                "DELETE FROM mastery_events WHERE event_type IN "
                "('objective.explained','progress.turn_focus')"
            )
        conn.execute("DELETE FROM mastery_schema_migrations WHERE name='point_learning_records_v1'")
        LearningDatabase._point_learning_schema(conn)
        assert conn.execute(
            "SELECT 1 FROM mastery_schema_migrations WHERE name='point_learning_records_v1'"
        ).fetchone()
    original = app._database.db_path.read_bytes()
    assert state(world) == expected
    page = service.read_point_learning_record(course.course_id, "kp-0")
    assert page.state == expected
    assert len(page.entries) == (0 if expected == "migration_pending" else 1)
    assert not page.taught
    assert app.load(course.path_id).point_learning_states["kp-0"] == expected
    if expected == "migration_pending":
        assert not app.load(course.path_id).explained_objectives
    result = await mastery_path.get_progress_map(course.path_id)
    assert result["map"]["modules"][0]["knowledge_points"][0]["teaching_state"] == expected
    if marker or legacy:
        assert app._database.db_path.read_bytes() == original


@pytest.mark.asyncio
async def test_migration_requires_default_reader(world, tmp_path):
    with pytest.raises(ValueError, match="default"):
        await world[0].migrate_point_learning_records(
            {"another-workspace": empty_reader(tmp_path)}, user_id=get_current_user().id
        )


@pytest.mark.asyncio
async def test_migration_rejects_turn_verified_in_multiple_workspaces(world, tmp_path):
    app, course, _ = world
    request(world)
    legacy = {
        "kp-0": {
            "session_id": "s1",
            "turn_id": "t1",
            "relation": "teach",
            "coverage": "complete",
            "learner_said": "Question",
            "taught": "Fact",
        }
    }
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.taught_points',json(?)) WHERE path_id=?",
            (json.dumps(legacy), course.path_id),
        )
    reader = session_reader(tmp_path, "s1", ("t1",))
    readers = {"": reader, "duplicate": reader}
    original = app._database.db_path.read_bytes()
    report = await app.migrate_point_learning_records(readers, user_id=get_current_user().id)
    assert report["conflicts"][0]["reason"] == "ambiguous_original_workspace"
    assert not report["accepted"]
    backup = tmp_path / "conflict.sqlite3"
    with pytest.raises(ValueError, match="Conflicting"):
        await app.migrate_point_learning_records(
            readers, user_id=get_current_user().id, apply=True, backup_path=backup
        )
    assert not backup.exists()
    assert app._database.db_path.read_bytes() == original


@pytest.mark.asyncio
async def test_migration_revokes_only_in_session_workspace(world, tmp_path):
    app, _, _ = world
    request(world)
    request(world, turn="t2", session="s2")
    with app._database.connect(initialize=False) as conn:
        create_legacy_turn_admissions(conn)
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.execute("UPDATE tm_turn_records SET status='superseded' WHERE turn_id IN ('t1','t2')")
        for workspace in ("workspace-a",):
            conn.execute(
                "INSERT INTO turn_admissions VALUES (?,?,?,?,?)",
                (
                    get_current_user().id,
                    workspace,
                    "old-receipt",
                    json.dumps(
                        {
                            "change": {
                                "session_id": "s1",
                                "turn_ids": ["old-turn"],
                                "message_ids": ["old-message"],
                            }
                        }
                    ),
                    "{}",
                ),
            )

    def reader_for(session):
        return session_reader(tmp_path, session)

    await app.migrate_point_learning_records(
        {
            "": empty_reader(tmp_path),
            "workspace-a": reader_for("s1"),
            "workspace-b": reader_for("s2"),
        },
        user_id=get_current_user().id,
        apply=True,
        backup_path=tmp_path / "revoked.sqlite3",
    )
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert {
            tuple(row)
            for row in conn.execute(
                "SELECT workspace_id,session_id,ref_id FROM point_learning_record_receipts "
                "WHERE revoked_at IS NOT NULL"
            )
        } == {
            ("workspace-a", "s1", "t1"),
            ("workspace-b", "s2", "t2"),
        }


@pytest.mark.parametrize("broken_workspace", ["", "unavailable"])
@pytest.mark.parametrize("failure", ["construction", "probe"])
def test_cli_unavailable_workspace_refuses_before_write(
    world, tmp_path, monkeypatch, broken_workspace, failure
):
    import sys

    from scripts.migrate import point_learning_record as cli

    app, course, _ = world
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(tmp_path))
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.taught_points',json(?)) WHERE path_id=?",
            (json.dumps({"kp-0": {"mode": "teach"}}), course.path_id),
        )
    paths = {
        "": account_sessions(get_current_user()),
        "unavailable": workspace_sessions("unavailable", tmp_path / "unavailable"),
    }
    fail_session_storage(monkeypatch, paths[broken_workspace], failure)
    backup, report = tmp_path / "backup.sqlite3", tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "migrate",
            "--database",
            str(app._database.db_path),
            "--user-id",
            get_current_user().id,
            "--apply",
            "--backup",
            str(backup),
            "--report",
            str(report),
        ],
    )
    original = app._database.db_path.read_bytes()
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert f"Workspace {broken_workspace!r}" in json.loads(report.read_text())["error"]
    assert app._database.db_path.read_bytes() == original
    assert not backup.exists()
    assert not backup.with_name(f"{backup.stem}.{get_current_user().id}{backup.suffix}").exists()
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM point_learning_legacy_migrations").fetchone()[0] == 0
        )


def fail_session_storage(monkeypatch, target, failure):
    """Fail connection construction or the first real session query at SQLite's boundary."""
    original = sqlite3.connect

    class Connection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if "FROM sessions" in sql:
                raise sqlite3.OperationalError("storage unreadable")
            return super().execute(sql, *args, **kwargs)

    def connect(*args, **kwargs):
        if str(target) in str(args[0]):
            if failure == "construction":
                raise sqlite3.OperationalError("storage moved")
            kwargs["factory"] = Connection
        return original(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)


def prepare_batch_owners(world, make_user):
    app, first, _ = world
    with app._database.connect(initialize=False) as conn:
        conn.execute("UPDATE tm_courses SET user_id='a' WHERE course_id=?", (first.course_id,))
    for user in ("b", "c", ""):
        app.create_course(discipline="math", canonical_name=f"User {user}", user_id=user)
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
    return {user: account_sessions(make_user(user)) for user in ("a", "b", "c")}


def trace_batch_readers(monkeypatch, session_paths, backup, failure):
    original_connect = getattr(sqlite3.connect, "batch_base", sqlite3.connect)
    calls = []

    def connect(*args, **kwargs):
        for user, path in session_paths.items():
            if str(path) in str(args[0]):
                if not calls or calls[-1] != user:
                    calls.append(user)
                if backup:
                    assert backup.exists()
                if failure and user == "b":
                    # A failed storage open interrupts the real batch between owners.
                    raise sqlite3.OperationalError("synthetic workspace failure")
        return original_connect(*args, **kwargs)

    connect.batch_base = original_connect
    monkeypatch.setattr(sqlite3, "connect", connect)
    return calls


@pytest.mark.parametrize("apply,fail", [(False, False), (True, False), (False, True), (True, True)])
def test_cli_all_users_sequential_stop_and_report(
    world, tmp_path, monkeypatch, make_user, apply, fail
):
    import sys

    from scripts.migrate import point_learning_record as cli

    app, _, _ = world
    session_paths = prepare_batch_owners(world, make_user)
    backup_calls = trace_backups(monkeypatch)
    calls = trace_batch_readers(
        monkeypatch, session_paths, tmp_path / "backup.sqlite3" if apply else None, fail
    )
    report = tmp_path / "all-users.json"
    args = [
        "migrate",
        "--database",
        str(app._database.db_path),
        "--all-users",
        "--report",
        str(report),
        "--apply" if apply else "--dry-run",
    ]
    if apply:
        args += ["--backup", str(tmp_path / "backup.sqlite3")]
    monkeypatch.setattr(sys, "argv", args)
    if fail:
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 1
    else:
        cli.main()
    payload = json.loads(report.read_text())
    assert payload["completed_users"] == (["a"] if fail else ["a", "b", "c"])
    assert calls == (["a", "b"] if fail else ["a", "b", "c"])
    assert all(row["applied"] == apply for row in payload["users"].values())
    assert len(backup_calls) == int(apply)
    assert all(
        app.point_migration_applied(user) == (apply and user in payload["completed_users"])
        for user in ("a", "b", "c")
    )
    if fail:
        assert payload["failed_user"] == "b"
    if apply:
        destination = tmp_path / "backup.sqlite3"
        with sqlite3.connect(destination) as conn:
            assert (
                conn.execute("SELECT COUNT(*) FROM point_learning_legacy_migrations").fetchone()[0]
                == 0
            )
        if fail:
            before = destination.read_bytes()
            trace_batch_readers(monkeypatch, session_paths, destination, False)
            args[args.index("--report") + 1] = str(tmp_path / "retry.json")
            monkeypatch.setattr(sys, "argv", args)
            cli.main()
            assert len(backup_calls) == 1
            assert destination.read_bytes() == before


def test_cli_user_selectors_are_exclusive(world, tmp_path, monkeypatch):
    import sys

    from scripts.migrate import point_learning_record as cli

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "migrate",
            "--database",
            str(world[0]._database.db_path),
            "--user-id",
            "a",
            "--all-users",
            "--dry-run",
            "--report",
            str(tmp_path / "report.json"),
        ],
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2


@pytest.mark.asyncio
async def test_migration_rechecks_user_marker_inside_write_transaction(
    world, tmp_path, monkeypatch
):
    app, _, _ = world
    user = get_current_user().id
    with app._database.connect(initialize=False) as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
    original_backup = app._database.backup_to

    def concurrent_apply(destination):
        original_backup(destination)
        with app._write() as conn:
            app._database.record_point_legacy_migration(conn, user_id=user)

    # Pause after the real backup so a competing migration wins before the write.
    monkeypatch.setattr(app._database, "backup_to", concurrent_apply)
    report = await app.migrate_point_learning_records(
        {"": empty_reader(tmp_path)},
        user_id=user,
        apply=True,
        backup_path=tmp_path / "race.sqlite3",
    )
    assert report["already_applied"] and not report["applied"]


@pytest.mark.parametrize("source", ["tm_events", "objective.explained", "progress.turn_focus"])
@pytest.mark.asyncio
async def test_event_only_legacy_sources_gate_reads_until_migration(world, tmp_path, source):
    app, course, service = world
    request(world)
    user = get_current_user().id
    with app._write() as conn:
        create_legacy_turn_admissions(conn)
        conn.execute("DELETE FROM point_learning_legacy_migrations WHERE user_id=?", (user,))
        if source == "tm_events":
            conn.execute(
                "INSERT INTO tm_events(event_id,schema,producer,user_id,path_id,session_id,"
                "turn_id,seq,kp_id,event_type,payload_json,created_at) "
                "VALUES ('legacy','tm.learning_event.v3','tm',?,?, 's1','t1',0,'kp-0',"
                "'turn_focus',?,10)",
                (user, course.path_id, json.dumps({"points": [point()]})),
            )
        else:
            conn.execute(
                "INSERT INTO mastery_events(path_id,revision,event_type,payload_json,"
                "session_id,turn_id,created_at) VALUES (?,1,?,?,'s1','t1',10)",
                (course.path_id, source, json.dumps(point())),
            )
    assert state(world) == "migration_pending"
    assert app.load(course.path_id).point_learning_states["kp-0"] == "migration_pending"
    assert not service.read_point_learning_record(course.course_id, "kp-0").entries
    reader = session_reader(tmp_path, "s1", ("t1",))
    report = await app.migrate_point_learning_records(
        {"": reader}, user_id=user, apply=True, backup_path=tmp_path / "legacy.sqlite3"
    )
    assert report["applied"] and len(report["accepted"]) == 1
    assert state(world) == "in_progress"
    assert len(service.read_point_learning_record(course.course_id, "kp-0").entries) == 1


@pytest.mark.parametrize("reader", ["load", "point_records"])
def test_clean_user_gate_is_stamped_once(world, monkeypatch, reader):
    app, course, _ = world
    user = get_current_user().id
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations WHERE user_id=?", (user,))
    statements = trace_database(monkeypatch, app._database)

    def queries():
        return [
            sql for _, sql in statements if sql.startswith("SELECT 1 FROM (") and "json_each" in sql
        ]

    load = (lambda: app.load(course.path_id)) if reader == "load" else (lambda: state(world))
    load()
    assert queries() and all(f"'{user}'" in sql for sql in queries())
    first_queries = queries()
    assert app.point_migration_applied(user)
    load()
    assert queries() == first_queries


def test_first_course_clean_marker_is_idempotent_and_transactional(world, monkeypatch):
    app, _, _ = world
    user = "new-course-owner"
    with app._database.connect(initialize=False) as conn:
        # Abort after the clean-user stamp, at the same alias write that used to fail.
        conn.execute(
            "CREATE TRIGGER fail_course BEFORE INSERT ON tm_course_aliases "
            "BEGIN SELECT RAISE(ABORT, 'synthetic course failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic course failure"):
        app.create_course(discipline="math", canonical_name="Rolled back", user_id=user)
    assert not app.point_migration_applied(user)
    with app._database.connect(initialize=False) as conn:
        conn.execute("DROP TRIGGER fail_course")
    app.create_course(discipline="math", canonical_name="New owner first course", user_id=user)
    assert app.point_migration_applied(user)
    statements = trace_database(monkeypatch, app._database)
    app.create_course(discipline="math", canonical_name="New owner second course", user_id=user)
    assert not any("explained_objectives" in sql for _, sql in statements)


@pytest.mark.asyncio
async def test_retired_admission_receipts_are_ignored_by_migration(world, tmp_path):
    app, _, _ = world
    user = get_current_user().id
    with app._write() as conn:
        create_legacy_turn_admissions(conn)
        conn.execute("DELETE FROM point_learning_legacy_migrations WHERE user_id=?", (user,))
        conn.execute(
            "INSERT INTO turn_admissions VALUES (?,?,?,?,?)",
            (
                user,
                "wrong-workspace",
                "revoke-admission",
                json.dumps({"change": {"session_id": "s1", "turn_ids": ["t1"]}}),
                "{}",
            ),
        )
    holder = session_reader(tmp_path, "s1")
    readers = {
        "": empty_reader(tmp_path),
        "holding-workspace": holder,
        "wrong-workspace": empty_reader(tmp_path),
    }
    before = app._database.db_path.read_bytes()
    report = await app.migrate_point_learning_records(readers, user_id=user)
    assert report["conflicts"] == []
    assert app._database.db_path.read_bytes() == before


@pytest.mark.parametrize("fail_first", [False, True])
def test_cli_single_user_backup_name_skip_and_retry(world, tmp_path, monkeypatch, fail_first):
    import sys
    from unittest.mock import Mock

    from deeptutor.learning.path_repository import PathRepository
    from scripts.migrate import point_learning_record as cli

    app, _, _ = world
    user = get_current_user().id
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations WHERE user_id=?", (user,))
    account_sessions(get_current_user())
    original_strip = PathRepository.strip_legacy_point_fields
    if fail_first:
        # Interrupt the real apply transaction after the durable backup, before stripping legacy fields.
        monkeypatch.setattr(
            PathRepository,
            "strip_legacy_point_fields",
            Mock(side_effect=ValueError("synthetic apply failure")),
        )
    backup_calls = trace_backups(monkeypatch)
    args = [
        "migrate",
        "--database",
        str(app._database.db_path),
        "--user-id",
        user,
        "--apply",
        "--backup",
        str(tmp_path / "backup.sqlite3"),
        "--report",
    ]
    monkeypatch.setattr(sys, "argv", [*args, str(tmp_path / "first.json")])
    if fail_first:
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 1
        assert not app.point_migration_applied(user)
        monkeypatch.setattr(PathRepository, "strip_legacy_point_fields", original_strip)
    else:
        cli.main()
    destination = tmp_path / f"backup.{user}.sqlite3"
    before = destination.read_bytes()
    monkeypatch.setattr(sys, "argv", [*args, str(tmp_path / "second.json")])
    cli.main()
    assert backup_calls == [destination.with_name(destination.name + ".partial")]
    assert destination.read_bytes() == before
    assert app.point_migration_applied(user)
    payload = json.loads((tmp_path / "second.json").read_text())
    assert payload["applied"] == fail_first
    if not fail_first:
        assert payload["already_applied"]


@pytest.mark.parametrize("apply", [False, True])
def test_cli_all_users_skips_disabled_and_deleted(world, tmp_path, monkeypatch, make_user, apply):
    import sys

    from deeptutor.multi_user import identity
    from scripts.migrate import point_learning_record as cli

    app, course, _ = world
    with app._write() as conn:
        conn.execute(
            "UPDATE tm_courses SET user_id='active' WHERE course_id=?", (course.course_id,)
        )
    for user in ("disabled", "deleted"):
        app.create_course(discipline="math", canonical_name=user, user_id=user)
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
    active = make_user("active")
    make_user("disabled")
    users = identity.load_users()
    users["disabled"]["disabled"] = True
    identity._write_users(users)
    account_sessions(active)
    backup = tmp_path / "batch.sqlite3"
    backup_calls = trace_backups(monkeypatch)
    report = tmp_path / "report.json"
    args = [
        "migrate",
        "--database",
        str(app._database.db_path),
        "--all-users",
        "--report",
        str(report),
        "--apply" if apply else "--dry-run",
    ]
    if apply:
        args += ["--backup", str(backup)]
    monkeypatch.setattr(sys, "argv", args)
    before = app._database.db_path.read_bytes()
    with sqlite3.connect(app._database.db_path) as conn:
        before_dump = tuple(conn.iterdump())
    cli.main()
    payload = json.loads(report.read_text())
    assert payload["skipped_inactive"] == ["deleted", "disabled"]
    assert payload["completed_users"] == ["active"]
    assert set(payload["users"]) == {"active"}
    assert len(backup_calls) == int(apply)
    assert app.point_migration_applied("active") == apply
    assert not app.point_migration_applied("disabled")
    assert not app.point_migration_applied("deleted")
    if not apply:
        assert app._database.db_path.read_bytes() == before
    else:
        with sqlite3.connect(backup) as conn:
            assert tuple(conn.iterdump()) == before_dump


def test_cli_all_users_already_applied_takes_no_backup(world, tmp_path, monkeypatch, make_user):
    import sys

    from scripts.migrate import point_learning_record as cli

    app, _, _ = world
    app.create_course(discipline="math", canonical_name="Another marked owner", user_id="marked")
    make_user("marked")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "migrate",
            "--database",
            str(app._database.db_path),
            "--all-users",
            "--apply",
            "--backup",
            str(tmp_path / "unused.sqlite3"),
            "--report",
            str(tmp_path / "report.json"),
        ],
    )
    cli.main()
    assert not (tmp_path / "unused.sqlite3").exists()
    payload = json.loads((tmp_path / "report.json").read_text())
    assert set(payload["completed_users"]) == {get_current_user().id, "marked"}
    assert all(row["already_applied"] for row in payload["users"].values())


def test_migration_user_uses_the_authoritative_lookup(explicit_account, make_user):
    from deeptutor.access.account import Unauthenticated
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID
    from scripts.migrate import point_learning_record as cli

    assert cli.migration_user(explicit_account.id) == explicit_account
    make_user("disabled")
    from deeptutor.multi_user import identity

    users = identity.load_users()
    users["disabled"]["disabled"] = True
    identity._write_users(users)
    for user_id in ("disabled", "deleted"):
        with pytest.raises(cli.InactiveMigrationUser) as error:
            cli.migration_user(user_id)
        assert isinstance(error.value.__cause__, Unauthenticated)
    assert cli.migration_user(LOCAL_ADMIN_ID) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["invalid", "zero_byte", "empty_sqlite", "missing_migrations"])
async def test_migration_refuses_an_unusable_existing_backup(world, tmp_path, kind):
    from deeptutor.learning.db import LearningBackupIntegrityError

    app, _, _ = world
    user = get_current_user().id
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations WHERE user_id=?", (user,))
    backup = tmp_path / "invalid.sqlite3"
    if kind == "invalid":
        backup.write_text("Not a SQLite snapshot")
    elif kind == "zero_byte":
        backup.touch()
    elif kind == "missing_migrations":
        app._database.backup_to(backup)
        with sqlite3.connect(backup) as conn:
            conn.execute("DROP TABLE mastery_schema_migrations")
    else:
        with sqlite3.connect(backup) as conn:
            conn.execute("PRAGMA user_version=1")
    backup_before = backup.read_bytes()
    before = app._database.db_path.read_bytes()
    with pytest.raises(LearningBackupIntegrityError):
        await app.migrate_point_learning_records(
            {"": empty_reader(tmp_path)}, user_id=user, apply=True, backup_path=backup
        )
    assert app._database.db_path.read_bytes() == before
    assert backup.read_bytes() == backup_before


def trace_backup_validation(monkeypatch, partial, destination, before, failure):
    from deeptutor.learning.db import LearningBackupIntegrityError

    original_connect = sqlite3.connect
    validated = []

    class Connection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == "PRAGMA integrity_check":
                assert partial.exists() and destination.read_bytes() == before
                if failure == "validation":
                    # Interrupt the real integrity check at the SQLite driver boundary.
                    raise LearningBackupIntegrityError("injected validation failure")
            cursor = super().execute(sql, *args, **kwargs)
            if sql == "SELECT name FROM sqlite_master WHERE type='table'":
                validated.append(True)
            return cursor

    def connect(path, *args, **kwargs):
        if Path(path) == partial:
            kwargs["factory"] = Connection
        return original_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return validated


@pytest.mark.parametrize(
    "failure", ["copy", "validation", "file_sync", "directory_sync", "publish", None]
)
def test_backup_publishes_only_a_validated_copy(world, tmp_path, monkeypatch, failure):
    import stat

    from deeptutor.learning import db
    from deeptutor.learning.db import LearningBackupIntegrityError

    database = world[0]._database
    destination = tmp_path / "backup.sqlite3"
    partial = destination.with_name(destination.name + ".partial")
    database.backup_to(destination)
    before = destination.read_bytes()
    original_replace = db.os.replace
    original_fsync = db.os.fsync
    validated = trace_backup_validation(monkeypatch, partial, destination, before, failure)
    synced = []

    def publish(source, target):
        assert source == partial and target == destination and validated
        assert synced == ["file_sync", "directory_sync"]
        if failure == "publish":
            raise OSError("injected publish failure")
        original_replace(source, target)

    def sync(fd):
        kind = "directory_sync" if stat.S_ISDIR(db.os.fstat(fd).st_mode) else "file_sync"
        if kind == failure:
            raise OSError("injected sync failure")
        original_fsync(fd)
        synced.append(kind)

    monkeypatch.setattr(db.os, "replace", publish)
    monkeypatch.setattr(db.os, "fsync", sync)
    if failure == "copy":
        # An empty source passes SQLite integrity but has no academic schema.
        database = LearningDatabase(tmp_path / "empty", initialize=False)
        (tmp_path / "empty").mkdir()
        with sqlite3.connect(database.db_path) as conn:
            conn.execute("PRAGMA user_version=1")
    if failure:
        with pytest.raises((LearningBackupIntegrityError, OSError)):
            database.backup_to(destination)
        assert destination.read_bytes() == before
    else:
        database.backup_to(destination)
        assert validated == [True]
    assert not partial.exists()


@pytest.mark.parametrize("reader", ["states", "record", "load", "evidence"])
def test_stamped_point_reads_never_open_a_write_transaction(world, monkeypatch, reader):
    app, course, service = world
    assert app.point_migration_applied(app.scope.user_id)
    statements = trace_database(monkeypatch, app._database)
    if reader == "states":
        service.read_point_learning_states(course.course_id, ["kp-0"])
    elif reader == "record":
        service.read_point_learning_record(course.course_id, "kp-0")
    elif reader == "load":
        app.load(course.path_id)
    else:
        app.load_with_learning_evidence(course.path_id, "kp-0")
    modes = [sql for _, sql in statements if sql.startswith("BEGIN")]
    assert modes and all(mode in ("BEGIN", "BEGIN DEFERRED") for mode in modes)
    assert not any(
        sql.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")) for _, sql in statements
    )


@pytest.mark.no_account
@pytest.mark.parametrize("all_users", [False, True])
@pytest.mark.parametrize("apply", [False, True])
def test_cli_migrates_shared_admin_without_an_account(
    tmp_path, monkeypatch, mu_isolated_root, all_users, apply
):
    import sys
    from unittest.mock import Mock

    from deeptutor.access.account import Unauthenticated
    from scripts.migrate import point_learning_record as cli

    with pytest.raises(Unauthenticated):
        get_current_user()
    database = LearningDatabase(tmp_path / "academic")
    store = LearningStore(tmp_path / "academic", scope=SessionScope("local-admin", ""))
    app = store._application
    course, _, _ = app.create_course(
        discipline="math", canonical_name="Shared admin course", user_id="local-admin"
    )
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
    report = tmp_path / "report.json"
    args = [
        "migrate",
        "--database",
        str(database.db_path),
        "--report",
        str(report),
        "--apply" if apply else "--dry-run",
    ]
    args += ["--all-users"] if all_users else ["--user-id", "local-admin"]
    if apply:
        args += ["--backup", str(tmp_path / "backup.sqlite3")]
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    payload = json.loads(report.read_text())
    if all_users:
        assert payload["completed_users"] == ["local-admin"]
        assert payload["skipped_inactive"] == []
        payload = payload["users"]["local-admin"]
    assert payload["owner_kind"] == "shared_admin_workspace"
    assert payload["applied"] == apply
    assert app.point_migration_applied("local-admin") == apply
    assert app.get_course(course.course_id) is not None
    with pytest.raises(Unauthenticated):
        get_current_user()


@pytest.mark.parametrize("explicit_scope", [False, True])
def test_verified_admin_reads_share_the_storage_owner_marker(
    tmp_path, explicit_account, explicit_scope
):
    assert explicit_account.is_admin
    scope = SessionScope(explicit_account.id, current_workspace_id())
    store = LearningStore(tmp_path, scope=scope if explicit_scope else None)
    assert store.scope == SessionScope(explicit_account.id, current_workspace_id())
    course, _, _ = store._application.create_course(
        discipline="math", canonical_name="Shared admin read", user_id="local-admin"
    )
    assert store._application.point_migration_applied("local-admin")
    assert LearningService(store).read_point_learning_states(course.course_id, []) == {}


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_shared_admin_migration_uses_admin_workspace_readers(
    tmp_path, monkeypatch, mu_isolated_root
):
    from deeptutor.multi_user.paths import get_admin_path_service
    from deeptutor.services.session.ports import shared_admin_migration_readers
    from deeptutor.services.workspace.context import WorkspacePathService, WorkspaceScope

    paths = get_admin_path_service()
    root = tmp_path / "registered-admin"
    root.mkdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    catalog = paths.get_runtime_state_dir() / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(catalog) as conn:
        conn.execute("CREATE TABLE workspaces (id TEXT PRIMARY KEY, payload TEXT)")
        for owner, name, location in (
            ("local-admin", "admin-ws", root),
            ("someone-else", "foreign-ws", foreign),
        ):
            conn.execute(
                "INSERT INTO workspaces VALUES (?,?)",
                (
                    name,
                    json.dumps(
                        {
                            "owner_id": owner,
                            "workspace_id": name,
                            "kind": "workspace",
                            "path": str(location),
                        }
                    ),
                ),
            )
    scoped = WorkspacePathService(paths, WorkspaceScope("admin-ws", paths.workspace_root, root))
    for service, session in ((paths, "default-session"), (scoped, "registered-session")):
        db_path = service.get_chat_history_db()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "CREATE TABLE sessions (id TEXT, title TEXT, created_at REAL, updated_at REAL)"
            )
            conn.execute("INSERT INTO sessions VALUES (?, 'Synthetic', 1, 1)", (session,))
    readers = await shared_admin_migration_readers()
    assert set(readers) == {"", "admin-ws"}
    assert (await readers[""].get_session("default-session"))["id"] == "default-session"
    assert (await readers["admin-ws"].get_session("registered-session"))[
        "id"
    ] == "registered-session"
    assert await readers[""].get_session("registered-session") is None


def test_clean_user_stamp_rechecks_after_the_read_transaction(world, monkeypatch):
    from contextlib import contextmanager

    app, course, _ = world
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
    original = app._database.transaction
    raced = []

    @contextmanager
    def transaction(**kwargs):
        if kwargs.get("mode", "IMMEDIATE") == "IMMEDIATE" and not raced:
            # The read snapshot has ended; a legacy writer wins before stamping.
            assert not kwargs["connection"].in_transaction
            with app._database.connect() as other:
                other.execute(
                    "UPDATE mastery_paths SET state_json=json_set(state_json, "
                    "'$.explained_objectives',json(?)) WHERE path_id=?",
                    (json.dumps({"kp-0": {"coverage": "migrated"}}), course.path_id),
                )
            raced.append(True)
        with original(**kwargs) as conn:
            yield conn

    # Inject precisely between the read and write transactions, not inside either.
    monkeypatch.setattr(app._database, "transaction", transaction)
    assert state(world) == "untaught"
    assert raced and not app.point_migration_applied(app.scope.user_id)
    assert state(world) == "migration_pending"


def test_v3_move_vocabulary_controls_real_ingest(world):
    from deeptutor.learning.move_vocab import MoveVocabulary

    assert MoveVocabulary.SCHEMA_PATH.name == "tm.learning_event.v3.json"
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn_session", "turn_status", "accepted"),
    [("s1", "completed", True), ("s2", "completed", False), ("s1", "active", False)],
    ids=["completed-own-turn", "another-session", "unfinished-turn"],
)
async def test_migration_requires_a_completed_turn_in_the_original_session(
    world, tmp_path, turn_session, turn_status, accepted
):
    app, course, _ = world
    request(world)
    legacy = {
        "kp-0": {
            "session_id": "s1",
            "turn_id": "t1",
            "relation": "teach",
            "coverage": "complete",
            "learner_said": "Synthetic question",
            "explanation_quote": "Synthetic explanation",
        }
    }
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.explained_objectives',json(?)) WHERE path_id=?",
            (json.dumps(legacy), course.path_id),
        )
    reader = session_reader(
        tmp_path, "s1", ("t1",), turn_session=turn_session, turn_status=turn_status
    )
    report = await app.migrate_point_learning_records(
        {"": empty_reader(tmp_path), current_workspace_id(): reader},
        user_id=get_current_user().id,
        apply=True,
        backup_path=tmp_path / "backup.sqlite3",
    )
    assert report["applied"] is True
    assert report["conflicts"] == []
    if accepted:
        assert report["preserved"] == []
        assert len(report["accepted"]) == 1
        assert report["accepted"][0]["turn_id"] == "t1"
    else:
        assert report["accepted"] == []
        assert [item["reason"] for item in report["preserved"]] == ["unverifiable_original"]
        assert report["preserved"][0]["source"]["value"] == legacy["kp-0"]
    with app._database.connect(initialize=False, read_only=True) as conn:
        rows = conn.execute(
            "SELECT session_id,turn_id,kp_id,taught FROM point_learning_records"
        ).fetchall()
    assert [tuple(row) for row in rows] == (
        [("s1", "t1", "kp-0", "Synthetic explanation")] if accepted else []
    )


@pytest.mark.asyncio
async def test_point_migration_rejects_a_database_change_after_planning(
    world, tmp_path, monkeypatch
):
    from deeptutor.learning.point_migration import PointMigrationPlanner

    app, course, _ = world
    request(world)
    legacy = {
        "kp-0": {
            "session_id": "s1",
            "turn_id": "t1",
            "relation": "teach",
            "coverage": "complete",
            "learner_said": "Synthetic question",
            "explanation_quote": "Synthetic explanation",
        }
    }
    with app._write() as conn:
        conn.execute("DELETE FROM point_learning_legacy_migrations")
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json, "
            "'$.explained_objectives',json(?)) WHERE path_id=?",
            (json.dumps(legacy), course.path_id),
        )
    reader = session_reader(tmp_path, "s1", ("t1",))
    readers = {"": empty_reader(tmp_path), current_workspace_id(): reader}
    original_plan = PointMigrationPlanner.plan
    changed = False

    async def plan_then_change(*args, **kwargs):
        nonlocal changed
        report = await original_plan(*args, **kwargs)
        if not changed:
            changed = True
            with app._write() as conn:
                conn.execute(
                    "UPDATE mastery_paths SET revision=revision+1 WHERE path_id=?",
                    (course.path_id,),
                )
        return report

    monkeypatch.setattr(PointMigrationPlanner, "plan", plan_then_change)

    with pytest.raises(ValueError, match="Library changed"):
        await app.migrate_point_learning_records(
            readers,
            user_id=get_current_user().id,
            apply=True,
            backup_path=tmp_path / "changed.sqlite3",
        )
    with app._database.connect(initialize=False, read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM point_learning_records").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM point_learning_legacy_migrations WHERE user_id=?",
                (get_current_user().id,),
            ).fetchone()[0]
            == 0
        )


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


def test_clean_user_stamp_serializes_with_a_concurrent_writer(world, monkeypatch):
    from threading import Event

    from deeptutor.learning.teaching_repository import TeachingRepository

    app, course, service = world
    with app._write() as conn:
        conn.execute(
            "DELETE FROM point_learning_legacy_migrations WHERE user_id=?", (app.scope.user_id,)
        )
    checked = Event()
    writer_started = Event()
    writer_finished = Event()
    original = TeachingRepository.has_legacy_point_sources

    def check(repository, user_id):
        result = original(repository, user_id)
        checked.set()
        assert writer_started.wait(5)
        writer_finished.wait(0.2)
        return result

    def writer():
        assert checked.wait(5)
        writer_started.set()
        with app._write() as conn:
            conn.execute(
                "UPDATE mastery_paths SET updated_at=updated_at+1 WHERE path_id=?",
                (course.path_id,),
            )
        writer_finished.set()

    # Hold the completed scan open so a real competing SQLite writer overlaps it.
    monkeypatch.setattr(TeachingRepository, "has_legacy_point_sources", check)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_writer = pool.submit(writer)
        states = pool.submit(service.read_point_learning_states, course.course_id, ["kp-0"])
        assert states.result(timeout=10)["kp-0"].state == "untaught"
        pending_writer.result(timeout=10)
    assert app.point_migration_applied(app.scope.user_id)
