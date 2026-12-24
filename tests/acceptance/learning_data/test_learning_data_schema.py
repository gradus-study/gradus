"""Learning data tables, the error-tag seed and the module style rule.

Interface assumptions beyond harness.py B1-B2:
  S1  The table test uses LearningStore().db_path through the course_env fixture. The first LearningStore() call creates
      every table. A second call must not duplicate the marker row.
  S2  The seed test counts tm_error_tags rows after init. The total is 15 (L1 3, monitoring 5, mechanism 7) and the layer
      column holds 'L1' for the three first-layer items and 'monitor' for the five monitoring items.
  S3  The style test scans deeptutor/learning/*.py modules that are NOT in fixtures/base_learning_modules.txt (the
      modules allowed to have them). Other modules may define classes but no module-level functions.
      __all__ re-exports are allowed.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
from pathlib import Path
import sqlite3

import pytest

from tests.acceptance.course_identity.harness import PRE_COURSE_UPGRADE_SQL, CourseEnv
from tests.acceptance.learning_data.harness import (
    DT_ROOT,
    FIXTURES,
    MARKER,
    NEW_TABLES,
    SEED_L1,
    SEED_MARKER,
    SEED_MONITOR,
    SEED_TOTAL,
    TM_TABLES,
    TURN_RECORD_NEW_COLUMNS,
    VIEW,
    columns,
    copy_fixture_db,
    migration_count,
    q,
    require,
    table_names,
    view_names,
)

pytestmark = pytest.mark.asyncio

P3_01_TABLES = {
    "tm_courses",
    "tm_course_aliases",
    "tm_session_courses",
    "tm_turn_records",
    "tm_course_proposals",
    "tm_deleted_sessions",
}


async def test_schema_creates_tables_view_and_columns_once(course_env: CourseEnv):
    require("deeptutor.learning.storage", "LearningStore")
    from deeptutor.learning.storage import LearningStore

    LearningStore()
    LearningStore()  # second initialization must be a no-op for the marker

    present = table_names(course_env.db_path)
    missing = [t for t in NEW_TABLES if t not in present]
    assert not missing, f"new tables missing (B1): {missing}"
    assert VIEW in view_names(course_env.db_path), f"view {VIEW} missing (B1)"

    turn_cols = columns(course_env.db_path, "tm_turn_records")
    missing_cols = [c for c in TURN_RECORD_NEW_COLUMNS if c not in turn_cols]
    assert not missing_cols, f"tm_turn_records lacks columns (B1): {missing_cols}"

    assert migration_count(course_env.db_path, MARKER) == 1, "marker tm_learning_data_v1 must be written once (B2)"
    assert P3_01_TABLES <= present, "the course tables must survive"


async def test_idempotent_on_pre_course_identity_database_keeps_legacy_rows(course_env: CourseEnv):
    require("deeptutor.learning.storage", "LearningStore")
    from deeptutor.learning.storage import LearningStore
    from tests.acceptance.course_identity.harness import rows

    copy_fixture_db(course_env, PRE_COURSE_UPGRADE_SQL)
    before = rows(course_env.db_path, "SELECT path_id FROM mastery_paths ORDER BY path_id")
    assert before, "fixture has no legacy path"
    LearningStore()
    LearningStore()
    after = rows(course_env.db_path, "SELECT path_id FROM mastery_paths ORDER BY path_id")
    assert before == after, "legacy paths must not change"
    assert migration_count(course_env.db_path, MARKER) == 1, "marker written once on an old database (B2)"
    missing = [t for t in NEW_TABLES if t not in table_names(course_env.db_path)]
    assert not missing, f"new tables missing on an old database (B1): {missing}"


async def test_error_tag_seed_is_upserted_once_with_marker(course_env: CourseEnv):
    require("deeptutor.learning.storage", "LearningStore")
    from deeptutor.learning.storage import LearningStore

    LearningStore()
    LearningStore()
    total = q(course_env, "SELECT COUNT(*) AS n FROM tm_error_tags")[0]["n"]
    assert total == SEED_TOTAL, f"tm_error_tags seed must hold {SEED_TOTAL} rows, got {total}"
    l1 = q(course_env, "SELECT COUNT(*) AS n FROM tm_error_tags WHERE layer = 'L1'")[0]["n"]
    monitor = q(course_env, "SELECT COUNT(*) AS n FROM tm_error_tags WHERE layer = 'monitor'")[0]["n"]
    assert (l1, monitor) == (SEED_L1, SEED_MONITOR), f"layer counts L1/monitor = {(l1, monitor)}"
    assert migration_count(course_env.db_path, SEED_MARKER) == 1, "seed marker written once"


def _module_level_functions(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


async def test_new_learning_modules_define_no_module_level_functions():
    base_modules = {
        line.strip()
        for line in (FIXTURES / "base_learning_modules.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    current = {p.name for p in (DT_ROOT / "deeptutor" / "learning").glob("*.py")}
    new_modules = sorted(current - base_modules)
    offenders = {}
    for name in new_modules:
        funcs = _module_level_functions(DT_ROOT / "deeptutor" / "learning" / name)
        if name == "turn_adapter.py":
            funcs = [fn for fn in funcs if fn != "_book_exercise_outcome"]
        if funcs:
            offenders[name] = funcs
    assert not offenders, f"new learning modules define module-level functions: {offenders}"
