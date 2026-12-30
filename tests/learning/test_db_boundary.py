"""Academic persistence has no exceptions to the database and repository boundaries."""

import ast
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

import pytest

from tests.learning.db_boundary import (
    ALL_CONNECTION_METHODS,
    CONNECTION_FRAMES,
    CONNECTION_METHODS,
    DATABASE_FACTORIES,
    DATABASE_USERS,
    additions,
    guarded_connect,
    production_violations,
    scan,
)

ALLOWLIST = Path(__file__).with_name("db_boundary_allowlist.json")


@pytest.mark.parametrize(
    "table,owner",
    [
        ("turn_record_refs", "turn_record"),
        ("condition_pairs", "condition_pair"),
        ("condition_similarity_jobs", "condition_similarity"),
    ],
)
def test_record_tables_have_one_writer_and_cannot_open_or_commit_database(table, owner):
    source = f'conn.execute("DELETE FROM {table}")'
    assert not scan(source, f"deeptutor/learning/{owner}_repository.py")
    assert not scan(source, "deeptutor/learning/db.py")
    assert f"writer:{table}" in {
        item.rule for item in scan(source, "deeptutor/learning/teaching_repository.py")
    }
    assert {
        item.rule
        for item in scan(
            'import sqlite3\nsqlite3.connect("mastery.sqlite3")\nconn.commit()',
            f"deeptutor/learning/{owner}_repository.py",
        )
    } >= {"physical-open", "repository-lifecycle"}


@pytest.mark.parametrize(
    "table",
    [
        "learning_traits",
        "learning_trait_evidence",
        "learning_trait_evidence_turns",
        "learning_trait_removals",
        "learning_trait_removal_sessions",
    ],
)
def test_trait_tables_are_written_only_by_trait_store(table):
    source = f'conn.execute("DELETE FROM {table}")'
    assert not scan(source, "deeptutor/learning/trait_store.py")
    assert not scan(source, "deeptutor/learning/db.py")
    assert f"writer:{table}" in {
        violation.rule for violation in scan(source, "deeptutor/learning/condition_store.py")
    }


@pytest.mark.parametrize("table", ["student_off_course_turns", "off_course_learning_records"])
def test_unbound_learning_tables_are_written_only_by_teaching_repository(table):
    source = f'conn.execute("DELETE FROM {table}")'
    assert not scan(source, "deeptutor/learning/teaching_repository.py")
    assert not scan(source, "deeptutor/learning/db.py")
    assert f"writer:{table}" in {
        violation.rule for violation in scan(source, "deeptutor/learning/condition_store.py")
    }


def test_connection_and_factory_surface_is_guarded():
    root = Path(__file__).resolve().parents[2]
    factories = set()
    for path in DATABASE_USERS:
        tree = ast.parse((root / path).read_text())
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef) or cls.name not in CONNECTION_METHODS:
                continue
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef) or method.returns is None:
                    continue
                returns = ast.unparse(method.returns)
                if "sqlite3.Connection" in returns:
                    assert method.name in CONNECTION_METHODS[cls.name]
                    assert (path, f"{cls.name}.{method.name}") in CONNECTION_FRAMES
                if cls.name == "LearningDatabase" and returns == "LearningDatabase":
                    factories.add(method.name)
    assert factories == DATABASE_FACTORIES


def test_strict_database_boundary():
    allowed = json.loads(ALLOWLIST.read_text())
    assert allowed == [], "academic persistence exceptions are no longer permitted"
    violations = production_violations()
    assert not additions(violations, allowed)
    assert {v.key for v in violations} == {entry["key"] for entry in allowed}, (
        "remove resolved entries"
    )
    assert sorted((v.key, v.line) for v in violations) == sorted(
        (entry["key"], entry["line"]) for entry in allowed
    )


@pytest.mark.parametrize(
    "condition",
    [
        'path.name == "mastery.sqlite3" and enabled',
        'other.name == "mastery.sqlite3"',
    ],
)
def test_generic_dispatch_must_exclude_every_academic_path(condition):
    source = (
        "import sqlite3\n"
        "def _empty_scaffold(path, other, enabled):\n"
        f"    if {condition}:\n"
        "        return\n"
        "    return sqlite3.connect(path)\n"
    )
    assert scan(source, "deeptutor/services/workspace/data_migration.py")


@pytest.mark.parametrize(
    "body",
    [
        'if destination.name == "mastery.sqlite3": return\nsqlite3.connect(snapshot)',
        'if path.name == "mastery.sqlite3": return\nsqlite3.connect(destination)',
        'if path.name == "mastery.sqlite3": return\npath = other\nsqlite3.connect(path)',
        'if path.name == "mastery.sqlite3": return\npath /= other\nsqlite3.connect(path)',
        'if path.name == "mastery.sqlite3": return\nif enabled: path = other\nsqlite3.connect(path)',
        'if path.name == "mastery.sqlite3": return\nelse: path = other\nsqlite3.connect(path)',
        'if path.name == "mastery.sqlite3": return\nelse:\n    path = other\n    sqlite3.connect(path)',
    ],
)
def test_generic_dispatch_cannot_cross_variables_or_reassignment(body):
    source = (
        "import sqlite3\n"
        "def _restore_database(path, snapshot, destination, other, enabled):\n"
        + "\n".join("    " + line for line in body.splitlines())
    )
    assert "physical-open" in {
        v.rule for v in scan(source, "deeptutor/services/workspace/data_migration.py")
    }


@pytest.mark.parametrize(
    "path", ["deeptutor/api/routers/courses.py", "deeptutor/learning/qbank/store.py"]
)
@pytest.mark.parametrize(
    "source,rule",
    [
        *[
            (f"{setup}\n{call}", "database-access")
            for setup, receiver in [
                (
                    "from deeptutor.learning.db import LearningDatabase\n"
                    "h = LearningDatabase.for_path(p)",
                    "h",
                ),
                ("from deeptutor.learning.db import LearningDatabase as DB", "DB.for_path(p)"),
                (
                    "from deeptutor.learning.db import LearningDatabase as DB\n"
                    "factory = DB.for_path\nh = factory(p)",
                    "h",
                ),
                ("from deeptutor.learning.db import LearningDatabase as DB\nAlias = DB", "Alias()"),
            ]
            for call in [
                f"{receiver}.{method}()"
                for method in (
                    "connect",
                    "transaction",
                    "maintenance_transaction",
                    "store_connection",
                )
            ]
            + [f"opener = {receiver}.maintenance_transaction\nopener()"]
        ],
        (
            "import sqlite3\nh = LearningDatabase.for_path(p)\nsqlite3.connect(h.db_path)",
            "physical-open",
        ),
        *[
            (f"{receiver}.{method}()", "database-access")
            for receiver in [
                "store._application",
                "LearningApplication(database)",
                "CourseStore(store)",
                "LearningDataStore(store)",
            ]
            for method in ("_read", "_write")
        ],
        (
            "from deeptutor.learning.course_store import CourseStore as CS\n"
            "store = CS(learning)\nread = store._read\nread()",
            "database-access",
        ),
    ],
)
def test_stage_2b_connection_bypasses_fail(source, rule, path):
    assert rule in {v.rule for v in scan(source, path)}


@pytest.mark.parametrize(
    "path,receiver",
    [
        ("deeptutor/api/routers/courses.py", "get_database()"),
        ("deeptutor/learning/path_repository.py", "get_database()"),
        ("deeptutor/learning/path_repository.py", "factory()"),
    ],
)
@pytest.mark.parametrize("method", sorted(ALL_CONNECTION_METHODS))
def test_unresolved_connection_receivers_fail(path, receiver, method):
    rule = "store-open" if method == "_connect" else "database-access"
    assert [v.rule for v in scan(f"{receiver}.{method}()", path)] == [rule]


@pytest.mark.parametrize(
    "source",
    [
        "from typing import Any\ndef f(learning_database: Any):\n    learning_database.connect()",
        "from typing import Any\ndef f(database: Any):\n    database.transaction()",
        "from typing import Any\nclass S:\n    def __init__(self, db: Any):\n        self.database = db\n"
        "    def f(self):\n        self.database.connect()",
        "def f(x):\n    (x or get_database()).connect()",
        "def f(x, cond):\n    (get_database() if cond else x).connect()",
    ],
)
def test_placeholder_receivers_keep_the_source_text(source):
    # An annotation or a parameter name must not hide a database receiver.
    assert "database-access" in [v.rule for v in scan(source, "deeptutor/api/routers/courses.py")]


@pytest.mark.parametrize(
    "source",
    [
        "import sqlite3 as s\ns.connect('mastery.sqlite3')",
        "from sqlite3 import connect as c\nc('file:mastery.sqlite3?mode=ro', uri=True)",
        "import aiosqlite as s\ns.connect('mastery.sqlite3')",
        "import apsw as s\ns.Connection('mastery.sqlite3')",
        "store.learning_store._connect()",
        "self.stores()[1]._connect()",
        "factory()._connect()",
    ],
)
def test_new_openers_fail(source):
    violations = scan(source, "deeptutor/api/routers/courses.py")
    assert additions(violations, [])
    # Copying an existing violation must also fail.
    assert additions(violations * 2, [{"key": v.key} for v in violations])


@pytest.mark.parametrize(
    "source,rule",
    [
        ("LearningDatabase().connect()", "database-access"),
        ("LearningDatabase().transaction()", "database-access"),
        ("db = LearningDatabase(); db.connect()", "database-access"),
        ("db = LearningDatabase(); db.transaction()", "database-access"),
        (
            "from deeptutor.learning.db import LearningDatabase as DB\n"
            "class Service:\n"
            "    def __init__(self): self.handle = DB()\n"
            "    def read(self): return self.handle.connect()",
            "database-access",
        ),
        ("svc._repo._connect()", "store-open"),
        ("factory()._connect()", "store-open"),
        ("import sqlite3\nsqlite3.connect(LearningDatabase().db_path)", "physical-open"),
        (
            "import sqlite3\nfrom deeptutor.learning.db import LearningDatabase as DB\n"
            "sqlite3.connect(DB.default_db_path())",
            "physical-open",
        ),
        (
            "import sqlite3\n"
            "sqlite3.connect(f'file:{LearningDatabase().db_path}?mode=ro', uri=True)",
            "physical-open",
        ),
        (
            'import sqlite3\nDB_NAME = "mastery.sqlite3"\n'
            "def f(root): return sqlite3.connect(root / DB_NAME)",
            "physical-open",
        ),
        (
            'import sqlite3\ndef path(root): return root / "mastery.sqlite3"\n'
            "def f(root): return sqlite3.connect(path(root))",
            "physical-open",
        ),
        ('import sqlite3\nopen_db = sqlite3.connect; open_db("mastery.sqlite3")', "physical-open"),
        ('from sqlite3 import dbapi2 as s\ns.connect("mastery.sqlite3")', "physical-open"),
        ('import sqlite3.dbapi2 as s\ns.connect("mastery.sqlite3")', "physical-open"),
        ('import sqlite3\nsqlite3.dbapi2.connect("mastery.sqlite3")', "physical-open"),
    ],
)
def test_review_bypasses_fail_outside_learning(source, rule):
    assert rule in {v.rule for v in scan(source, "deeptutor/api/routers/courses.py")}


@pytest.mark.parametrize(
    "source,path,rule",
    [
        *[
            (
                "import sqlite3\nstore = self._course_store()\n" + call,
                "deeptutor/api/routers/course_map.py",
                rule,
            )
            for call, rule in [
                ("store.learning_store._db.connect()", "database-access"),
                ("store.learning_store._database.transaction()", "database-access"),
                ("sqlite3.connect(store.learning_store.db_path)", "physical-open"),
            ]
        ],
        *[
            (
                "import sqlite3\n" + call,
                "deeptutor/adapters/tm_service/snapshot.py",
                rule,
            )
            for call, rule in [
                ("self._learning_store()._db.connect()", "database-access"),
                ("self._learning_store()._database.transaction()", "database-access"),
                ("sqlite3.connect(self._learning_store().db_path)", "physical-open"),
            ]
        ],
        *[
            (
                "from typing import Any\nimport sqlite3\ndef f(mastery_store: Any):\n    " + call,
                "deeptutor/learning/qbank/store.py",
                rule,
            )
            for call, rule in [
                ("mastery_store._db.connect()", "database-access"),
                ("mastery_store._database.connect()", "database-access"),
                ("sqlite3.connect(mastery_store.db_path)", "physical-open"),
            ]
        ],
        *[
            (
                f"def f({receiver}): {receiver}.connect()",
                "deeptutor/api/routers/courses.py",
                "database-access",
            )
            for receiver in ("learning_database", "learning_DataBase", "LEARNING_DATABASE")
        ],
        *[
            (
                f"import sqlite3\ndef f({receiver}): sqlite3.connect({receiver}.db_path)",
                "deeptutor/api/routers/courses.py",
                "physical-open",
            )
            for receiver in ("learning_store", "_learning_store", "mastery_store")
        ],
        *[
            (
                f"handle = factory()\nhandle.{attribute}.{method}()",
                "deeptutor/api/routers/courses.py",
                "database-access",
            )
            for attribute in ("_db", "_database")
            for method in ("connect", "transaction")
        ],
    ],
)
def test_neon_receiver_fallbacks(source, path, rule):
    assert rule in {v.rule for v in scan(source, path)}


@pytest.mark.parametrize(
    "setup,method,rule",
    [
        ("db = LearningDatabase()", "connect", "database-access"),
        ("db = LearningDatabase()", "transaction", "database-access"),
        ("db = LearningStore()", "_connect", "store-open"),
        ("db = self._learning_store()._db", "connect", "database-access"),
        ("db = self._learning_store()._database", "transaction", "database-access"),
        ("db = self._learning_store()", "_connect", "store-open"),
    ],
)
def test_neon_method_aliases(setup, method, rule):
    source = f"{setup}; open_conn = db.{method}; open_conn()"
    violations = scan(source, "deeptutor/api/routers/courses.py")
    assert [v.rule for v in violations] == [rule]
    assert "id='open_conn'" in violations[0].statement


@pytest.mark.parametrize(
    "expression",
    [
        '"INSERT INTO mastery_paths VALUES (1)" if cond else "ROLLBACK"',
        '"ANALYZE" if cond else "SAVEPOINT sp"',
        *[
            f'"ANALYZE" if cond else "{sql}"'
            for sql in (
                "RELEASE sp",
                "BEGIN",
                "COMMIT",
                "CREATE TABLE refs (id TEXT)",
                "ALTER TABLE refs ADD COLUMN value TEXT",
                "DROP TABLE refs",
            )
        ],
    ],
)
@pytest.mark.parametrize("assign", [False, True])
def test_neon_repository_sql_candidates(expression, assign):
    source = f"sql = {expression}\nconn.execute(sql)" if assign else f"conn.execute({expression})"
    violations = scan(source, "deeptutor/learning/path_repository.py")
    assert [v.rule for v in violations] == ["repository-lifecycle"]


@pytest.mark.parametrize(
    "source,rule",
    [
        ('sql = "UPDATE tm_courses SET revision = 1"; conn.execute(sql)', "writer:tm_courses"),
        (
            'SQL = "UPDATE tm_courses SET revision = 1"\n'
            "def update(conn):\n    sql = SQL\n    conn.execute(sql)",
            "writer:tm_courses",
        ),
        *[
            (f'conn.execute("{sql}")', "repository-lifecycle")
            for sql in ("SAVEPOINT sp", "RELEASE sp", "BEGIN", "COMMIT", "ROLLBACK")
        ],
        ('SQL = "SAVEPOINT sp"\nconn.execute(SQL)', "repository-lifecycle"),
    ],
)
def test_review_repository_bypasses(source, rule):
    assert rule in {v.rule for v in scan(source, "deeptutor/services/practice/path_repository.py")}


@pytest.mark.parametrize(
    "source",
    [
        "connection.commit()",
        "connection.execute('BEGIN IMMEDIATE')",
        "connection.execute('CREATE TEMP TABLE refs (id TEXT)')",
        "from deeptutor.learning.db import LearningDatabase",
        "import deeptutor.learning.db as db",
        "from deeptutor.learning import storage",
        "def __init__(self, db_path): pass",
        "connection.execute('UPDATE tm_courses SET revision = 1')",
        "connection.execute('DELETE FROM mastery_schema_migrations')",
    ],
)
def test_repository_cannot_own_lifecycle_or_other_tables(source):
    assert scan(source, "deeptutor/learning/path_repository.py")


def test_unrelated_databases_pass():
    assert not scan(
        "import sqlite3 as s\ns.connect('qb.sqlite3')\ns.connect('chat_history.db')",
        "deeptutor/learning/qbank/store.py",
    )


def test_unrelated_connector_alias_passes():
    assert not scan(
        "import sqlite3\n"
        "class QuestionBankStore:\n"
        '    def __init__(self, root): self.db_path = root / "qb.sqlite3"\n'
        "    def _connect(self): return sqlite3.connect(self.db_path)\n"
        "    def read(self):\n"
        "        open_conn = self._connect\n"
        "        return open_conn()\n",
        "deeptutor/learning/qbank/store.py",
    )


def test_comments_docstrings_and_unrelated_paths_never_classify_connections():
    source = (
        '"""not in a learner\'s mastery.sqlite3; LearningDatabase learning.db"""\n'
        "import sqlite3\n"
        "# LearningStore().db_path\n"
        "def f(root):\n"
        '    db = root / "mastery.sqlite3"\n'
        "    sqlite3.connect(db)\n"
        '    db = root / "reading" / "_catalog.sqlite3"\n'
        "    sqlite3.connect(db)\n"
        '    sqlite3.connect(root / "qb.sqlite3")\n'
        '    sqlite3.connect(root / "mastery.sqlite3" / "qb.sqlite3")\n'
        '    db = root / "mastery.sqlite3"; db = root / "qb.sqlite3"; sqlite3.connect(db)\n'
    )
    violations = scan(source, "deeptutor/services/workspace/dependencies.py")
    assert [(v.line, v.rule) for v in violations] == [(6, "physical-open")]
    assert not scan(
        '"""not in a learner\'s mastery.sqlite3"""\n'
        "import sqlite3\n"
        "class QuestionBankStore:\n"
        '    def __init__(self, root): self.db_path = root / "qb.sqlite3"\n'
        "    def _connect(self): return sqlite3.connect(self.db_path)\n"
        "    def read(self): self._connect()\n",
        "deeptutor/learning/qbank/store.py",
    )


def test_allowlist_has_no_question_bank_or_reading_catalog_entries():
    allowed = json.loads(ALLOWLIST.read_text())
    assert not any("qbank/store.py:" in entry["key"] for entry in allowed)
    dependencies = [
        entry
        for entry in allowed
        if entry["key"].startswith("deeptutor/services/workspace/dependencies.py:")
    ]
    assert not dependencies


def test_store_db_path_flow_is_academic():
    assert scan(
        "import sqlite3\nclass LearningStore:\n"
        "    def _connect(self): return sqlite3.connect(self.db_path)",
        "deeptutor/learning/storage.py",
    )


def test_runtime_guard_catches_generic_paths_and_uris(tmp_path, monkeypatch):
    root = tmp_path / "dir#?%"
    root.mkdir()
    paths = {root / name for name in ("mastery.sqlite3", "v1", "backup", "snapshot")}
    for path in paths:
        sqlite3.connect(path).close()
    guard = guarded_connect(sqlite3.connect, paths, set())
    monkeypatch.setattr(sqlite3, "connect", guard)
    monkeypatch.setattr(sqlite3.dbapi2, "connect", guard)
    for path in paths:
        with pytest.raises(AssertionError, match="academic physical open"):
            sqlite3.connect(path)
        with pytest.raises(AssertionError, match="academic physical open"):
            sqlite3.connect(f"file:{quote(path.as_posix(), safe='/')}?mode=ro", uri=True)
    sqlite3.connect(tmp_path / "qb.sqlite3").close()


@pytest.mark.parametrize("factory", ["connect", "Connection", "dbapi2"])
def test_runtime_guard_catches_opaque_paths(tmp_path, monkeypatch, factory):
    source = "import sqlite3\ndef f(path): return sqlite3.connect(path)"
    assert not scan(source, "deeptutor/services/workspace/new_probe.py")
    path = tmp_path / "snapshot"
    sqlite3.connect(path).close()
    original = sqlite3.Connection if factory == "Connection" else sqlite3.connect
    guard = guarded_connect(original, {path}, set())
    namespace = sqlite3.dbapi2 if factory == "dbapi2" else sqlite3
    name = "connect" if factory == "dbapi2" else factory
    monkeypatch.setattr(namespace, name, guard)

    def probe(opaque_path):
        return getattr(namespace, name)(opaque_path)

    with pytest.raises(AssertionError, match="academic physical open"):
        probe(path)
    probe(tmp_path / "qb.sqlite3").close()


@pytest.mark.parametrize(
    "expression",
    [
        "db.connect()",
        "db.transaction()",
        "db.maintenance_transaction()",
        "db.store_connection(store)",
        "store._application._read()",
        "store._application._write()",
        "courses._read()",
        "courses._write()",
        "teaching._read()",
        "teaching._write()",
        "opener()",
        "sqlite3.connect(db.db_path)",
    ],
)
def test_runtime_guard_follows_connection_wrappers(tmp_path, monkeypatch, expression):
    from deeptutor.learning.course_store import CourseStore
    from deeptutor.learning.db import LearningDatabase
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.storage import LearningStore

    store = LearningStore(tmp_path / "learning")
    db = LearningDatabase.for_path(store.db_path)
    namespace = {
        "sqlite3": sqlite3,
        "db": db,
        "store": store,
        "courses": CourseStore(store),
        "teaching": LearningDataStore(store),
        "opener": db.connect,
    }
    monkeypatch.setattr(
        sqlite3, "connect", guarded_connect(sqlite3.connect, {store.db_path}, set())
    )
    # Compile as a production non-owner so a test-only stack exemption cannot pass.
    code = compile(
        f"with {expression} as conn:\n    conn.execute('SELECT 1')",
        str(Path(__file__).resolve().parents[2] / "deeptutor/api/routers/courses.py"),
        "exec",
    )
    with pytest.raises(AssertionError, match="academic physical open"):
        exec(code, namespace)


def test_runtime_guard_allows_domain_transactions(tmp_path, monkeypatch):
    from deeptutor.learning.models import KnowledgePoint, KnowledgeType, LearningModule
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore, LearningTransaction

    store = LearningStore(tmp_path / "learning")
    service = LearningService(store)
    monkeypatch.setattr(
        sqlite3, "connect", guarded_connect(sqlite3.connect, {store.db_path}, set())
    )
    progress = service.get_or_create("path-1")
    module = LearningModule(
        id="m1",
        name="Module",
        order=0,
        knowledge_points=[
            KnowledgePoint(id="kp1", name="Point", type=KnowledgeType.CONCEPT, module_id="m1")
        ],
    )
    preview, proposed = service.preview_module_revision(
        "path-1", [module], expected_revision=progress.version, session_id="session-1"
    )
    assert proposed.modules == [module]
    committed, receipt = service.commit_module_revision(
        "path-1", preview["preview_id"], session_id="session-1"
    )
    assert committed.modules == proposed.modules
    assert receipt["applied_revision"] == committed.version
    with store.transaction("path-1") as tx:
        assert isinstance(tx, LearningTransaction)
        assert tx.progress.modules == committed.modules


@pytest.mark.parametrize(
    "snapshot_name,destination_name",
    [("mastery.sqlite3", "restored.sqlite3"), ("snapshot.sqlite3", "mastery.sqlite3")],
)
def test_restore_dispatch_checks_both_opened_files(
    tmp_path, monkeypatch, snapshot_name, destination_name
):
    from deeptutor.services.workspace.data_migration import _restore_database

    snapshot = tmp_path / "source" / snapshot_name
    snapshot.parent.mkdir()
    destination = tmp_path / "destination" / destination_name
    original = sqlite3.connect
    with original(snapshot) as conn:
        conn.execute("CREATE TABLE sample (value TEXT)")
        conn.execute("INSERT INTO sample VALUES ('preserved')")
    monkeypatch.setattr(
        sqlite3, "connect", guarded_connect(original, {snapshot, destination}, set())
    )
    _restore_database(snapshot, destination)
    with original(destination) as conn:
        assert conn.execute("SELECT value FROM sample").fetchall() == [("preserved",)]


def test_runtime_guard_workspace_scaffold_backup_rewrite_restore(tmp_path, monkeypatch):
    from deeptutor.services.workspace import data_migration

    live = tmp_path / "live"
    live.mkdir()
    database = live / "mastery.sqlite3"
    backup = tmp_path / "snapshot" / "mastery.sqlite3"
    restored = tmp_path / "restored" / "mastery.sqlite3"
    fixture_connect = sqlite3.connect
    with fixture_connect(database) as connection:
        connection.execute("CREATE TABLE mastery_paths (path_id TEXT)")
        connection.execute("CREATE TABLE tm_courses (course_id TEXT)")
        connection.execute("CREATE TABLE mastery_schema_migrations (name TEXT)")
        connection.execute("CREATE TABLE sample (url TEXT)")
    allowed = _runtime_allowlist()
    monkeypatch.setattr(
        sqlite3, "connect", guarded_connect(sqlite3.connect, {database, backup, restored}, allowed)
    )
    assert data_migration._empty_scaffold(live)
    with fixture_connect(database) as connection:
        connection.execute("INSERT INTO sample VALUES ('/files/outputs/example?dt_workspace=old')")
    assert not data_migration._empty_scaffold(live)
    assert data_migration._snapshot(live, backup.parent)
    data_migration._rebind_feature_urls(live, "new")
    with fixture_connect(database) as connection:
        assert (
            connection.execute("SELECT url FROM sample").fetchone()[0] == "/files/outputs/example"
        )
    data_migration._restore_database(backup, restored)
    with fixture_connect(restored) as connection:
        assert (
            connection.execute("SELECT url FROM sample").fetchone()[0].endswith("dt_workspace=old")
        )


def test_workspace_academic_backup_preserves_integrity_error(tmp_path, monkeypatch):
    from deeptutor.learning.db import LearningBackupIntegrityError, LearningDatabase
    from deeptutor.services.workspace import data_migration
    from deeptutor.services.workspace.models import WorkspaceError

    database = tmp_path / "mastery.sqlite3"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE sample (url TEXT)")
    finally:
        connection.close()

    def failed_integrity_check(self, destination):
        raise LearningBackupIntegrityError("Academic database backup failed integrity check")

    monkeypatch.setattr(LearningDatabase, "backup_to", failed_integrity_check)
    with pytest.raises(WorkspaceError, match=r"^Database verification failed: mastery\.sqlite3$"):
        data_migration._snapshot(database, tmp_path / "snapshot")


def _runtime_allowlist():
    allowed = set()
    for entry in json.loads(ALLOWLIST.read_text()):
        path, function, rule_and_digest = entry["key"].split(":", 2)
        rule, _digest = rule_and_digest.rsplit(":", 1)
        if rule == "physical-open":
            allowed.add((path, function, entry["line"]))
    return allowed


@pytest.mark.parametrize("empty_discipline_alias", [False, True])
def test_alias_probes_preserve_empty_discipline(tmp_path, monkeypatch, empty_discipline_alias):
    from deeptutor.learning.course_models import CourseNameKey
    from deeptutor.learning.course_store import CourseStore
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    store = LearningStore(tmp_path / "learning" / "mastery")
    courses = CourseStore(store)
    math, _, _ = courses.create_course(canonical_name="Signals", discipline="math")
    empty = None
    if empty_discipline_alias:
        empty, _, _ = courses.create_course(canonical_name="Signals", discipline="other")
        # Historical rows can have an empty discipline even though new input rejects it.
        with sqlite3.connect(store.db_path) as conn:
            conn.execute(
                "UPDATE tm_courses SET discipline = '' WHERE course_id = ?", (empty.course_id,)
            )
            conn.execute(
                "UPDATE tm_course_aliases SET discipline = '' WHERE course_id = ?",
                (empty.course_id,),
            )
    monkeypatch.setattr(
        sqlite3, "connect", guarded_connect(sqlite3.connect, {store.db_path}, set())
    )
    service = LearningService.for_database(store.db_path)
    key = CourseNameKey.of("Signals")
    matches = service.alias_matches(key)
    math_matches = service.alias_matches(key, discipline="math")
    empty_matches = service.alias_matches(key, discipline="")
    assert [row["course_id"] for row in math_matches] == [math.course_id]
    assert [row["course_id"] for row in empty_matches] == ([empty.course_id] if empty else [])
    assert len(matches) == 1 + int(empty_discipline_alias)
    assert all(
        set(row) == {"course_id", "path_id", "discipline", "status", "path_status", "source"}
        for row in matches + math_matches + empty_matches
    )
    assert service.has_alias(key, discipline="math") is True
    assert service.has_alias(key, discipline="") is empty_discipline_alias
