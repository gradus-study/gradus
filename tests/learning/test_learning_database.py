"""Lifecycle and rollback checks over synthetic academic records."""

from contextlib import contextmanager
import sqlite3

import pytest

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.models import LearningEvidence, LearningProgress, TopicMetadata, TopicSource
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.storage import LearningStore


@pytest.mark.parametrize("location", ["", "v2", "staged"])
@pytest.mark.parametrize("existing", [False, True])
def test_workspace_rechecks_databases_published_while_waiting_for_lock(
    tmp_path, monkeypatch, location, existing
):
    from deeptutor.learning import db

    root = tmp_path / "learning"
    directory = {
        "": root,
        "v2": db.mastery_v2_root(root),
        "staged": root / db._ARCHIVE_DIR_NAME / db._STAGING_NAME,
    }[location]
    published = {}
    database = directory / "mastery.sqlite3"
    if existing:
        directory.mkdir(parents=True)
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE tm_answer_exposures (document_id TEXT)")

    @contextmanager
    def after_wait(cls, locked_root):
        assert locked_root == root
        directory.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TABLE IF EXISTS tm_answer_exposures")
            connection.execute("CREATE TABLE tm_answer_exposures (document_key TEXT)")
            connection.execute("INSERT INTO tm_answer_exposures VALUES ('old.pdf')")
        published.update(
            (path.relative_to(root), path.read_bytes())
            for path in root.rglob("*")
            if path.is_file()
        )
        yield

    # Deterministically publish at lock acquisition, without sleeps or a race.
    from deeptutor.learning.db import _WorkspaceMigration

    monkeypatch.setattr(_WorkspaceMigration, "_process_lock", classmethod(after_wait))
    with pytest.raises(RuntimeError, match="coordinated document id migration"):
        LearningDatabase.prepare_mastery_v2_root(root)
    assert {
        path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()
    } == published


@pytest.mark.parametrize("location", ["", "v2", "staged"])
def test_workspace_migration_refuses_path_references_before_archiving(tmp_path, location):
    from deeptutor.learning import db

    root = tmp_path / "learning"
    directories = {
        "": root,
        "v2": db.mastery_v2_root(root),
        "staged": root / db._ARCHIVE_DIR_NAME / db._STAGING_NAME,
    }
    directory = directories[location]
    directory.mkdir(parents=True)
    database = directory / "mastery.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE tm_answer_exposures (document_key TEXT)")
        connection.execute("INSERT INTO tm_answer_exposures VALUES ('synthetic/old.pdf')")
    paths_before = {path.relative_to(root) for path in root.rglob("*")}
    before = {
        path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }

    with pytest.raises(RuntimeError, match="coordinated document id migration"):
        LearningDatabase.prepare_mastery_v2_root(root)

    assert {
        path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()
    } == before
    assert {path.relative_to(root) for path in root.rglob("*")} == paths_before
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT * FROM tm_answer_exposures").fetchall() == [
            ("synthetic/old.pdf",)
        ]


@pytest.mark.no_account
def test_explicit_root_and_v1_migration_need_no_account(tmp_path):
    from deeptutor.access.account import Unauthenticated, get_current_user
    from deeptutor.learning.course_store import CourseStore
    from deeptutor.learning.service import LearningService

    with pytest.raises(Unauthenticated):
        get_current_user()
    root = tmp_path / "legacy"
    root.mkdir()
    (root / "course.json").write_text(LearningProgress(book_id="course").model_dump_json())
    migrated = LearningDatabase.prepare_mastery_v2_root(root)
    store = LearningStore(migrated)
    assert store.db_path.exists()
    assert CourseStore(store).list_courses() == []
    with LearningService(store).import_probe() as probe:
        state, _ = probe.imported_path_state("course", "unused")
    assert state is not None
    with pytest.raises(Unauthenticated):
        store.scope


def test_noninitializing_connections_keep_the_probe_flag(tmp_path, monkeypatch):
    root = tmp_path / "absent"
    database = LearningDatabase(root, initialize=False)
    assert database.db_path == root / "mastery.sqlite3"
    assert not root.exists()
    root.mkdir()
    sqlite3.connect(database.db_path).close()

    def unexpected_initialization(*args):
        raise AssertionError("a noninitializing probe attempted a migration")

    monkeypatch.setattr(LearningDatabase, "ensure_initialized", unexpected_initialization)
    with database.connect() as connection:
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == []
    with database.connect(read_only=True, busy_timeout_ms=-1) as connection:
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


@pytest.mark.parametrize("existing_table", [False, True])
def test_turn_admissions_is_preserved_but_not_created(tmp_path, existing_table):
    root = tmp_path / ("existing" if existing_table else "fresh")
    root.mkdir()
    database = LearningDatabase(root, initialize=False)
    if existing_table:
        with sqlite3.connect(database.db_path) as conn:
            conn.execute(
                "CREATE TABLE turn_admissions (user_id TEXT, workspace_id TEXT, "
                "admission_id TEXT, fingerprint TEXT, facts TEXT, "
                "PRIMARY KEY(user_id, workspace_id, admission_id))"
            )
            conn.execute("INSERT INTO turn_admissions VALUES ('u','w','a','f','{}')")

    initialized = LearningDatabase(root)
    with initialized.connect() as conn:
        exists = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_admissions'"
            ).fetchone()
            is not None
        )
        assert exists is existing_table
        if existing_table:
            assert tuple(conn.execute("SELECT * FROM turn_admissions").fetchone()) == (
                "u",
                "w",
                "a",
                "f",
                "{}",
            )


@pytest.mark.parametrize(
    "mode,expected", [(None, ["one", "two"]), ("IMMEDIATE", []), ("DEFERRED", [])]
)
def test_transaction_modes_keep_autocommit_and_rollback(tmp_path, mode, expected):
    database = LearningDatabase(tmp_path, initialize=False)
    with database.connect() as connection:
        connection.execute("CREATE TABLE probe (value TEXT)")
    with pytest.raises(RuntimeError, match="last write"):
        with database.transaction(mode=mode) as connection:
            connection.execute("INSERT INTO probe VALUES ('one')")
            connection.execute("INSERT INTO probe VALUES ('two')")
            raise RuntimeError("last write")
    with database.connect() as connection:
        assert [row[0] for row in connection.execute("SELECT value FROM probe")] == expected


def test_callback_final_event_failure_rolls_back_state_and_sources(tmp_path, monkeypatch):
    store = LearningStore(tmp_path)
    progress = LearningProgress(book_id="course", name="before")
    store.save(progress)
    before = store.load("course").model_dump()
    events = store.list_events("course")
    source = TopicSource(id="source", kind="file", source_id="notes.pdf", label="Notes")
    signals = []
    monkeypatch.setattr(
        "deeptutor.learning.event_hub.publish_topic_signal", lambda *a, **kw: signals.append(a)
    )

    def fail_final_event(*args, **kwargs):
        raise RuntimeError("final audit insert")

    monkeypatch.setattr(PathRepository, "path_transaction_insert_events", fail_final_event)
    with pytest.raises(RuntimeError, match="final audit insert"):
        with store.transaction("course") as tx:
            tx.progress.name = "after"
            tx.progress.learning_evidence.append(
                LearningEvidence(knowledge_point_id="kp", result="correct")
            )
            tx.put_topic(TopicMetadata(path_id="course", goal="changed"), [source])
    assert store.load("course").model_dump() == before
    assert store.get_topic("course").sources == []
    assert store.list_learning_evidence("course") == []
    assert store.list_events("course") == events
    assert signals == []


def test_save_final_event_failure_keeps_cas_revision_and_projection(tmp_path, monkeypatch):
    store = LearningStore(tmp_path)
    progress = LearningProgress(book_id="course")
    store.save(progress)
    revision = progress.version
    progress.learning_evidence.append(LearningEvidence(knowledge_point_id="kp", result="correct"))

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("audit unavailable")

    monkeypatch.setattr(PathRepository, "path_save_insert_events", fail)
    with pytest.raises(sqlite3.OperationalError, match="audit unavailable"):
        store.save(progress)
    assert progress.version == store.load("course").version == revision
    assert store.list_learning_evidence("course") == []


def test_storage_cache_reset_aliases_are_preserved():
    from deeptutor.learning import db, storage

    assert storage._initialized_db_paths is db._initialized_db_paths
    assert storage._schema_lock is db._schema_lock


def test_backup_restore_and_scaffold_probe_preserve_committed_wal(tmp_path):
    database = LearningDatabase(tmp_path / "live", initialize=False)
    database.db_path.parent.mkdir()
    with database.connect() as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE mastery_paths (path_id TEXT)")
        connection.execute("CREATE TABLE tm_courses (course_id TEXT)")
        connection.execute("CREATE TABLE mastery_schema_migrations (name TEXT)")
        connection.execute("CREATE TABLE probe (value TEXT)")
        assert database.is_empty_scaffold()
        connection.execute("INSERT INTO probe VALUES ('committed')")
        backup = tmp_path / "snapshot" / "mastery.sqlite3"
        database.backup_to(backup)
        connection.execute("DELETE FROM probe")
    assert database.is_empty_scaffold()
    database.restore_from(backup)
    assert not database.is_empty_scaffold()
    with database.connect(read_only=True) as connection:
        assert connection.execute("SELECT value FROM probe").fetchone()[0] == "committed"


@pytest.mark.parametrize("directory", ["dir#1", "dir?1", "dir%23", "dir#?%1"])
@pytest.mark.parametrize("operation", ["scaffold", "counts", "backup"])
def test_uri_paths_preserve_scaffold_counts_and_backup(tmp_path, directory, operation):
    database = LearningDatabase(tmp_path / directory, initialize=False)
    database.db_path.parent.mkdir()
    with database.connect() as connection:
        connection.execute("CREATE TABLE mastery_paths (path_id TEXT)")
        if operation == "backup":
            connection.execute("CREATE TABLE tm_courses (course_id TEXT)")
            connection.execute("CREATE TABLE mastery_schema_migrations (name TEXT)")
        connection.execute("INSERT INTO mastery_paths VALUES ('record')")
    files = set(tmp_path.rglob("*"))
    if operation == "scaffold":
        assert not database.is_empty_scaffold()
    elif operation == "counts":
        with database.connect(initialize=False, read_only=True) as connection:
            assert connection.execute("SELECT COUNT(*) FROM mastery_paths").fetchone()[0] == 1
    else:
        snapshot = tmp_path / "backup#?%" / "mastery.sqlite3"
        database.backup_to(snapshot)
        with sqlite3.connect(snapshot) as connection:
            assert connection.execute("SELECT path_id FROM mastery_paths").fetchall() == [
                ("record",)
            ]
        files |= {snapshot.parent, snapshot}
    assert set(tmp_path.rglob("*")) == files


@pytest.mark.parametrize("fail", [False, True])
def test_borrowed_outer_transaction_is_never_finalized(tmp_path, fail):
    database = LearningDatabase(tmp_path, initialize=False)
    with database.connect() as connection:
        connection.execute("CREATE TABLE probe (value TEXT)")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO probe VALUES ('outer')")
        try:
            with database.transaction(mode=None, connection=connection):
                connection.execute("INSERT INTO probe VALUES ('inner')")
                if fail:
                    raise RuntimeError("inner failure")
        except RuntimeError:
            assert fail
        assert connection.in_transaction
        assert connection.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 2
        connection.rollback()
        assert connection.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 0


@pytest.mark.parametrize("mode", ["IMMEDIATE", "DEFERRED"])
def test_nested_begin_reports_error_without_touching_outer_transaction(tmp_path, mode):
    database = LearningDatabase(tmp_path, initialize=False)
    with database.connect() as connection:
        connection.execute("CREATE TABLE probe (value TEXT)")
        connection.execute("BEGIN")
        connection.execute("INSERT INTO probe VALUES ('outer')")
        with pytest.raises(sqlite3.OperationalError, match="already in a transaction"):
            with database.transaction(mode=mode, connection=connection):
                pytest.fail("nested BEGIN must not yield")
        assert connection.in_transaction
        assert connection.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 1
        connection.rollback()


@pytest.mark.parametrize("pragma", ["foreign_keys", "busy_timeout"])
@pytest.mark.parametrize("error", [sqlite3.DatabaseError, sqlite3.OperationalError])
def test_pragma_failure_closes_connection(tmp_path, monkeypatch, pragma, error):
    database = LearningDatabase(tmp_path, initialize=False)

    class FailingConnection(sqlite3.Connection):
        closed = False

        def execute(self, sql, *args):
            if pragma in sql:
                raise error("PRAGMA failed")
            return super().execute(sql, *args)

        def close(self):
            self.closed = True
            super().close()

    connection = sqlite3.connect(database.db_path, factory=FailingConnection)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connection)
    with pytest.raises(error, match="PRAGMA failed"):
        with database.connect():
            pytest.fail("PRAGMA failure must not yield")
    assert connection.closed


def test_restore_invalidates_all_initialization_caches(tmp_path):
    from deeptutor.learning.db import _initialized_db_paths

    database = LearningDatabase(tmp_path / "live")
    peer = LearningDatabase(database.db_path.parent)
    key = database.db_path.resolve()
    snapshot = tmp_path / "old.sqlite3"
    with sqlite3.connect(snapshot) as connection:
        connection.execute("CREATE TABLE legacy_record (value TEXT)")
        connection.execute("INSERT INTO legacy_record VALUES ('keep')")
    database.restore_from(snapshot)
    assert key not in _initialized_db_paths
    assert not database._initialized
    assert not peer._initialized
    with peer.connect() as connection:
        assert connection.execute("SELECT value FROM legacy_record").fetchone()[0] == "keep"
        assert connection.execute(
            "SELECT 1 FROM mastery_schema_migrations WHERE name='learning_evidence_projection_v1'"
        ).fetchone()


def test_get_topic_missing_path_loads_only_once(tmp_path, monkeypatch):
    store = LearningStore(tmp_path)
    calls = []
    original = store._connect

    def counted_connect(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "_connect", counted_connect)
    assert store.get_topic("missing") is None
    assert len(calls) == 1


def test_get_topic_mismatch_precedes_connection_and_initialization(tmp_path, monkeypatch):
    store = LearningStore(tmp_path / "absent", initialize=False)
    monkeypatch.setattr(store, "_connect", lambda: pytest.fail("unexpected connection"))
    with pytest.raises(ValueError, match="progress does not belong"):
        store.get_topic("requested", progress=LearningProgress(book_id="other"))
    assert not store.db_path.parent.exists()
