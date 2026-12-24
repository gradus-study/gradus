"""Question-bank storage gates: schema, migration, item ids, upsert, and stale marking.

Interfaces pinned by this gate set (the implementation follows them; a disagreement is raised in the PR, not edited
into a gate):

Package ``deeptutor/learning/qbank/``
  schema.py
    ensure_schema(conn: sqlite3.Connection) -> None
      Idempotent. Creates tables qb_sources, qb_items, qb_solutions, qb_item_kps and view qb_item_gradable
      (its column item_id). The migration marker text 'qb_schema_v1' is stored in exactly one cell of some table.
  store.py
    ITEM_ID_VERSION = 1
    item_id_for(source_id, number_label, variant="") -> str
      sha256("source_id|number_label|variant") hexdigest, first 32 characters. Frozen with ITEM_ID_VERSION.
    default_db_path() -> Path
      get_admin_path_service().get_workspace_dir() / "question_bank" / "qb.sqlite3"
    QuestionBankStore(path: Path)
      Creates the parent directory and the schema on construction.
      add_source(source_id, *, name, kind, kb_name=None, document_key=None, enabled=False, ...) -> None
        Writes qb_sources. enabled defaults to 0.
      upsert_batch(source_id, items: list[dict], solutions: list[dict]) -> None
        Insert-or-update keyed by item_id. Re-running the same batch changes no row count.
        Item keys: number_label, chapter_key, chapter_label, section, ordinal, stem, qtype, is_proof,
          verifiability, difficulty (None allowed), answer_status, kind, status, document_key, source_digest,
          block_ids (list), page, kp_labels (list of str), options (list of {label, body}); variant optional.
        Solution keys: number_label, origin, text, final_answer, accepted_answers (list), verification_status
          ('pending' | 'verified' | 'failed'), method, report; variant optional.
        Items land in qb_items (columns source_id, item_id, number_label, stem, status, document_key,
          source_digest, ...), solutions in qb_solutions, kp labels in qb_item_kps (item_id, kp_label, ...).
      mark_stale(document_key, new_digest) -> None
        Active items of that document whose source_digest differs from new_digest become 'stale'. Nothing is deleted.
  service.py
    SelectQuery(kb_names, document_keys, chapter_keys, kp_labels, qtypes, difficulty, kinds, gradable_only,
                exclude_item_ids, allow_repeat, limit, seed, order)
      kinds defaults to ("exercise",); gradable_only defaults to False; limit has no default.
    QuestionBankService(store).select(query) -> SelectResult
    ItemView (dataclass): item_id, source_id, source_kind, source_name, kb_name, document_key, chapter_key,
      chapter_label, number_label, ordinal, stem, options, qtype, is_proof, verifiability, difficulty,
      answer_status, kp_labels. It has no answer field.
    SelectResult (dataclass): items, total, reason
    to_pending_question(item, solution=None) -> PendingQuestion        (module-level function)
    seen_exercise_ids(mastery_store, path_id) -> set[str]               (module-level function)
  Visibility: a source with kb_name is visible iff deeptutor.multi_user.knowledge_access.resolve_kb(kb_name)
    returns without raising (looked up as a module attribute at call time; any exception means not visible).
    A source without kb_name is visible when enabled.

Question-bank data lives in ``<workspace>/question_bank/qb.sqlite3``. Unrelated to mastery.sqlite3.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import warnings

import pytest

from tests.acceptance.question_bank.harness import (
    CHOICE_OPTIONS,
    SRC_A,
    SRC_B,
    add_source,
    connect,
    expected_item_id,
    item,
    new_store,
    qb_db_path,
    qbank_module,
    solution,
)

GOLDEN_ITEM_ID = "91dc514228fcefcb29b8175e253b281a"  # sha256("src-synth-a|1.1|")[:32], frozen at ITEM_ID_VERSION 1
EXPECTED_TABLES = {"qb_sources", "qb_items", "qb_solutions", "qb_item_kps"}
MARKER = "qb_schema_v1"


def _schema_objects(path: Path) -> dict[str, str]:
    with connect(path) as conn:
        rows = conn.execute("SELECT name, type FROM sqlite_master").fetchall()
    return {name: kind for name, kind in rows}


def _sql_snapshot(path: Path) -> list[tuple[str, str, str]]:
    with connect(path) as conn:
        return sorted(conn.execute("SELECT type, name, COALESCE(sql, '') FROM sqlite_master").fetchall())


def _count(path: Path, sql: str, params: tuple = ()) -> int:
    with connect(path) as conn:
        return conn.execute(sql, params).fetchone()[0]


def _checkpointed_sha256(path: Path) -> str:
    """Hash the main database file after a WAL checkpoint, so pending WAL frames cannot skew the comparison."""
    with connect(path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_store_creates_the_four_tables_and_the_gradable_view(tmp_path: Path) -> None:
    db = qb_db_path(tmp_path)
    new_store(tmp_path)

    objects = _schema_objects(db)
    assert EXPECTED_TABLES <= {name for name, kind in objects.items() if kind == "table"}
    assert objects.get("qb_item_gradable") == "view"


def test_ensure_schema_twice_changes_nothing_and_keeps_one_marker(tmp_path: Path) -> None:
    schema = qbank_module("schema")
    db = tmp_path / "fresh.sqlite3"

    with connect(db) as conn:
        schema.ensure_schema(conn)
        conn.commit()
    first = _sql_snapshot(db)
    with connect(db) as conn:
        schema.ensure_schema(conn)
        conn.commit()

    assert _sql_snapshot(db) == first
    with connect(db) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        markers = 0
        for table in tables:
            for row in conn.execute(f'SELECT * FROM "{table}"'):
                markers += sum(1 for cell in row if cell == MARKER)
    assert markers == 1


def test_ensure_schema_keeps_existing_rows(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    store.upsert_batch(SRC_A, [item("1.1")], [solution("1.1")])
    db = qb_db_path(tmp_path)
    before = _count(db, "SELECT COUNT(*) FROM qb_items")

    schema = qbank_module("schema")
    with connect(db) as conn:
        schema.ensure_schema(conn)
        conn.commit()

    assert _count(db, "SELECT COUNT(*) FROM qb_items") == before == 1
    assert _count(db, "SELECT COUNT(*) FROM qb_sources") == 1


def test_ensure_schema_drops_the_legacy_licence_flags_and_keeps_rows(tmp_path: Path) -> None:
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT,"
            " ai_restricted INTEGER NOT NULL DEFAULT 0,"
            " redistributable INTEGER NOT NULL DEFAULT 0,"
            " non_commercial INTEGER NOT NULL DEFAULT 0,"
            " share_alike INTEGER NOT NULL DEFAULT 0,"
            " enabled INTEGER NOT NULL DEFAULT 0,"
            " created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, kb_name, document_key, ai_restricted,"
            " redistributable, non_commercial, share_alike, enabled, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 'kb-a', 'legacy.pdf', 1, 1, 1, 1, 1, 1, 1)"
        )

    legacy_columns = ("ai_restricted", "redistributable", "non_commercial", "share_alike")
    with connect(db) as conn:
        qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        row = conn.execute("SELECT source_id, name, kind FROM qb_sources WHERE source_id = 'legacy'").fetchone()

    assert not set(legacy_columns) & columns
    assert tuple(row) == ("legacy", "SYNTH legacy", "textbook")


def test_an_old_sqlite_keeps_the_unused_column_and_the_bank_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite before 3.35 has no DROP COLUMN: the bank must still open with the (unread) column left behind."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT,"
            " ai_restricted INTEGER NOT NULL DEFAULT 0,"
            " redistributable INTEGER NOT NULL DEFAULT 0,"
            " non_commercial INTEGER NOT NULL DEFAULT 0,"
            " share_alike INTEGER NOT NULL DEFAULT 0,"
            " enabled INTEGER NOT NULL DEFAULT 0,"
            " created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, kb_name, document_key, ai_restricted,"
            " redistributable, non_commercial, share_alike, enabled, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 'kb-a', 'legacy.pdf', 1, 1, 1, 1, 1, 1, 1)"
        )

    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 1))
    with connect(db) as conn:
        with pytest.warns(RuntimeWarning, match="predates"):
            qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        row = conn.execute("SELECT source_id, name FROM qb_sources").fetchone()

    assert set(("ai_restricted", "redistributable", "non_commercial", "share_alike")) <= columns
    assert tuple(row) == ("legacy", "SYNTH legacy")


def test_a_legacy_index_on_a_dropped_column_is_dropped_with_it(tmp_path: Path) -> None:
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " ai_restricted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute("CREATE INDEX idx_qb_sources_restricted ON qb_sources(ai_restricted)")
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, ai_restricted, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 1, 1)"
        )

    with connect(db) as conn:
        qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        row = conn.execute("SELECT source_id FROM qb_sources").fetchone()

    assert "ai_restricted" not in columns
    assert "idx_qb_sources_restricted" not in objects
    assert tuple(row) == ("legacy",)


def test_an_index_on_another_table_that_mentions_a_dropped_column_survives(tmp_path: Path) -> None:
    """Only an index on the altered table goes with the column: a same-named column elsewhere is unrelated."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " share_alike INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE legacy_other (other_id TEXT PRIMARY KEY, share_alike INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute("CREATE INDEX idx_legacy_other_share_alike ON legacy_other(share_alike)")
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, share_alike, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 1, 1)"
        )

    with connect(db) as conn:
        qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        columns_other = {row[1] for row in conn.execute("PRAGMA table_info(legacy_other)")}

    assert "share_alike" not in columns
    assert "share_alike" in columns_other
    assert "idx_legacy_other_share_alike" in objects


def test_an_index_on_a_longer_same_table_name_survives(tmp_path: Path) -> None:
    """A longer identifier on the altered table is not a reference to the column being dropped."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " share_alike INTEGER NOT NULL DEFAULT 0, share_alike_notes TEXT NOT NULL DEFAULT '',"
            " created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute("CREATE INDEX idx_qb_sources_share_alike_notes ON qb_sources(share_alike_notes)")
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, share_alike, share_alike_notes, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 'SYNTH note', 1, 1)"
        )

    with connect(db) as conn:
        qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}

    assert "share_alike" not in columns
    assert "share_alike_notes" in columns
    assert "idx_qb_sources_share_alike_notes" in objects


def test_a_view_on_another_table_does_not_block_a_dropped_column(tmp_path: Path) -> None:
    """A view that never reads the altered table is not a dependent, even when its SQL names the column word."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " share_alike INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE legacy_other (other_id TEXT PRIMARY KEY, share_alike INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE VIEW legacy_other_share_alike AS SELECT other_id FROM legacy_other WHERE share_alike = 1"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, share_alike, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 1, 1)"
        )

    with connect(db) as conn:
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}

    assert "share_alike" not in columns
    assert "legacy_other_share_alike" in objects


def test_a_view_that_names_a_dropped_column_keeps_the_column_and_the_bank_usable(
    tmp_path: Path,
) -> None:
    """A view is the database owner's object: the migration warns and keeps the column instead of failing."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " non_commercial INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE VIEW legacy_non_commercial AS SELECT source_id FROM qb_sources WHERE non_commercial = 1"
        )
        conn.execute("CREATE INDEX idx_qb_sources_non_commercial ON qb_sources(non_commercial)")
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, non_commercial, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 1, 1)"
        )

    with connect(db) as conn:
        with pytest.warns(RuntimeWarning, match="non_commercial"):
            qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        rows = conn.execute("SELECT source_id FROM legacy_non_commercial").fetchall()

    assert "non_commercial" in columns
    # The blocked column stays, so its index must stay too: dropping it first would leave the bank changed.
    assert "idx_qb_sources_non_commercial" in objects
    assert [tuple(row) for row in rows] == [("legacy",)]


def test_a_table_check_that_names_a_dropped_column_keeps_the_column_and_its_index(
    tmp_path: Path,
) -> None:
    """SQLite refuses the drop only after it runs; the index removed for it is restored with it."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " non_commercial INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL,"
            " CHECK (non_commercial IN (0, 1)))"
        )
        conn.execute("CREATE INDEX idx_qb_sources_non_commercial ON qb_sources(non_commercial)")
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, non_commercial, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 1, 1)"
        )

    with connect(db) as conn:
        with pytest.warns(RuntimeWarning, match="non_commercial"):
            qbank_module("schema").ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
        objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        row = conn.execute("SELECT source_id, non_commercial FROM qb_sources").fetchone()

    assert "non_commercial" in columns
    # The CHECK keeps the column, so the index must survive the refused drop: no half-migrated bank.
    assert "idx_qb_sources_non_commercial" in objects
    assert tuple(row) == ("legacy", 1)


def test_ensure_schema_is_idempotent_after_a_blocked_legacy_drop(tmp_path: Path) -> None:
    """A second run leaves the partly migrated bank unchanged: the kept column and its index survive both runs."""
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " ai_restricted INTEGER NOT NULL DEFAULT 0,"
            " non_commercial INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute("CREATE INDEX idx_qb_sources_restricted ON qb_sources(ai_restricted)")
        conn.execute("CREATE INDEX idx_qb_sources_non_commercial ON qb_sources(non_commercial)")
        conn.execute(
            "CREATE VIEW legacy_non_commercial AS SELECT source_id FROM qb_sources WHERE non_commercial = 1"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, ai_restricted, non_commercial, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 1, 1, 1, 1)"
        )

    schema = qbank_module("schema")
    with connect(db) as conn:
        with pytest.warns(RuntimeWarning, match="schema objects reference it"):
            schema.ensure_schema(conn)
        conn.commit()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
    first = _sql_snapshot(db)
    objects = {name for name, kind in _schema_objects(db).items() if kind == "index"}

    with connect(db) as conn:
        with pytest.warns(RuntimeWarning, match="schema objects reference it"):
            schema.ensure_schema(conn)
        conn.commit()

    assert "ai_restricted" not in columns and "non_commercial" in columns
    assert "idx_qb_sources_restricted" not in objects
    assert "idx_qb_sources_non_commercial" in objects
    assert _sql_snapshot(db) == first


def test_existing_mastery_database_is_untouched_by_the_question_bank(tmp_path: Path) -> None:
    from deeptutor.learning.storage import LearningStore

    mastery = LearningStore(root=tmp_path / "learning").db_path
    before = _checkpointed_sha256(mastery)

    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    store.upsert_batch(SRC_A, [item("1.1")], [solution("1.1")])
    store.mark_stale("doc-a", "digest-2")
    with connect(qb_db_path(tmp_path)) as conn:
        qbank_module("schema").ensure_schema(conn)
        conn.commit()

    assert mastery != qb_db_path(tmp_path)
    assert _checkpointed_sha256(mastery) == before


def test_item_id_follows_the_frozen_formula_and_version(tmp_path: Path) -> None:
    store_mod = qbank_module("store")

    assert store_mod.ITEM_ID_VERSION == 1
    assert store_mod.item_id_for("src-synth-a", "1.1") == GOLDEN_ITEM_ID
    assert store_mod.item_id_for("src-synth-a", "1.1", "b") == expected_item_id("src-synth-a", "1.1", "b")
    assert store_mod.item_id_for("src-synth-a", "1.1") != store_mod.item_id_for("src-synth-a", "1.2")
    assert len(store_mod.item_id_for("src-synth-a", "1.1")) == 32

    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    store.upsert_batch(SRC_A, [item("1.1")], [solution("1.1")])
    with connect(qb_db_path(tmp_path)) as conn:
        stored = conn.execute("SELECT item_id FROM qb_items WHERE source_id = ? AND number_label = ?", (SRC_A, "1.1")).fetchone()[0]
    assert stored == store_mod.item_id_for(SRC_A, "1.1") == expected_item_id(SRC_A, "1.1")


def test_default_path_is_under_the_admin_workspace(tmp_path: Path) -> None:
    from deeptutor.multi_user.paths import get_admin_path_service

    store_mod = qbank_module("store")
    expected = get_admin_path_service().get_workspace_dir() / "question_bank" / "qb.sqlite3"
    assert store_mod.default_db_path() == expected


def test_upsert_twice_keeps_row_counts(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    items = [
        item("1.1", kp_labels=["kp-1", "kp-2"], options=CHOICE_OPTIONS),
        item("1.2", kp_labels=["kp-1"]),
    ]
    solutions = [solution("1.1"), solution("1.2", origin="ai_generated")]

    store.upsert_batch(SRC_A, items, solutions)
    store.upsert_batch(SRC_A, items, solutions)

    db = qb_db_path(tmp_path)
    assert _count(db, "SELECT COUNT(*) FROM qb_items") == 2
    assert _count(db, "SELECT COUNT(*) FROM qb_solutions") == 2
    assert _count(db, "SELECT COUNT(*) FROM qb_item_kps") == 3


def test_upsert_updates_a_changed_stem_in_place(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    store.upsert_batch(SRC_A, [item("1.1", stem="SYNTH stem first")], [])
    store.upsert_batch(SRC_A, [item("1.1", stem="SYNTH stem second")], [])

    db = qb_db_path(tmp_path)
    assert _count(db, "SELECT COUNT(*) FROM qb_items") == 1
    with connect(db) as conn:
        stem = conn.execute("SELECT stem FROM qb_items WHERE item_id = ?", (expected_item_id(SRC_A, "1.1"),)).fetchone()[0]
    assert stem == "SYNTH stem second"


def test_mark_stale_flips_only_active_items_with_a_different_digest(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    add_source(store, SRC_B, kind="companion", kb_name="kb-b", document_key="doc-b")
    store.upsert_batch(
        SRC_A,
        [
            item("1.1", source_digest="digest-1"),
            item("1.2", source_digest="digest-1"),
            item("1.3", source_digest="digest-2"),
        ],
        [],
    )
    store.upsert_batch(SRC_B, [item("1.1", document_key="doc-b", source_digest="digest-1")], [])

    store.mark_stale("doc-a", "digest-2")

    db = qb_db_path(tmp_path)
    with connect(db) as conn:
        status = dict(
            conn.execute("SELECT number_label, status FROM qb_items WHERE source_id = ?", (SRC_A,)).fetchall()
        )
        other = conn.execute("SELECT status FROM qb_items WHERE source_id = ?", (SRC_B,)).fetchone()[0]
    assert status == {"1.1": "stale", "1.2": "stale", "1.3": "active"}
    assert other == "active"
    assert _count(db, "SELECT COUNT(*) FROM qb_items") == 4


def test_mark_stale_never_deletes_rows(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    store.upsert_batch(SRC_A, [item("1.1"), item("1.2", status="retired")], [solution("1.1")])

    store.mark_stale("doc-a", "digest-9")
    store.mark_stale("doc-a", "digest-9")

    db = qb_db_path(tmp_path)
    assert _count(db, "SELECT COUNT(*) FROM qb_items") == 2
    assert _count(db, "SELECT COUNT(*) FROM qb_solutions") == 1
    with connect(db) as conn:
        retired = conn.execute("SELECT status FROM qb_items WHERE number_label = '1.2'").fetchone()[0]
    assert retired == "retired"

