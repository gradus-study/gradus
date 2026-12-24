"""Keep session storage exceptions exact without exempting transcript operations."""

import json

import pytest

from scripts.checks import session_storage
from scripts.checks.context_scope import ROOT
from scripts.checks.session_storage import storage_sites
from tests.checks.test_import_boundaries import SESSION_RULE

pytestmark = pytest.mark.no_account
BASELINE = ROOT / "tests/checks/session_storage_baseline.json"
# The reviewed operations. The editable baseline may only shrink below this set.
APPROVED = {
    "deeptutor/api/routers/practice.py:_entry:69996d9eb4fbf599",
    "deeptutor/api/routers/practice.py:import_commit:e831a2071620ad85",
    "deeptutor/api/routers/practice.py:import_preview:bbce9a56f5756f66",
    "deeptutor/api/routers/practice.py:practice_analytics:940b6cf8aad39c96",
    "deeptutor/api/routers/practice.py:practice_question:7bc08830efd74a06",
    "deeptutor/api/routers/practice.py:queue:b006d65c31fa0e17",
    "deeptutor/api/routers/practice.py:review:1d9258cd3c0b16d9",
    "deeptutor/api/routers/practice.py:summary:225dab599bd93487",
    "deeptutor/learning/assessment.py:reconcile_linked_assessments:f3aefd6f9568a090",
    "deeptutor/learning/assessment.py:record_assessment:8fc9e229cf3cbdbf",
    "deeptutor/learning/notebook_library.py:NotebookLibrary.notebook_entries:07bf5b1da018afab",
    "deeptutor/learning/notebook_library.py:NotebookLibrary.notebook_navigation:1926ccdd42f91170",
    "deeptutor/learning/topic_materials.py:_load_question_bank_material:19be3f01940e7acb",
    "deeptutor/learning/topic_materials.py:_session_store:9663cfb8dc36cd49",
    "deeptutor/services/practice/analytics.py:analytics:eeaba42c0f3eb802",
    "deeptutor/services/practice/analytics.py:calendar_timestamps:3247754332f37941",
    "deeptutor/services/practice/storage.py:PracticeStore.commit_import:c7ea184f4da7e793",
    "deeptutor/services/practice/storage.py:PracticeStore.connect:aef808e2066b5ea3",
    "deeptutor/services/practice/storage.py:PracticeStore.is_visible:3b73b1ea2cdb1a55",
    "deeptutor/services/practice/storage.py:PracticeStore.overview:4164bb8ed988879f",
    "deeptutor/services/practice/storage.py:PracticeStore.queue:2075e820d8f82d99",
    "deeptutor/services/practice/storage.py:PracticeStore.review:59ad40fa393ab630",
    "deeptutor/services/practice/storage.py:PracticeStore.stage_import:d31084c35d9fc776",
    "deeptutor/services/practice/storage.py:PracticeStore.state:8950bbd50bb1f38f",
    "deeptutor/services/practice/storage.py:initialize_practice:e339d3716278eef4",
    "deeptutor/services/workspace/dependencies.py:_question_sessions:cea686ef457b7a4a",
    "deeptutor/services/workspace/dependencies.py:_with_historical_references:331cef646360a966",
}


def test_session_storage_baseline():
    def under(module, roots):
        return any(module == root or module.startswith(root + ".") for root in roots)

    sites = set()
    for path in (ROOT / "deeptutor").rglob("*.py"):
        if "tests" in path.parts:
            continue
        relative = path.relative_to(ROOT).as_posix()
        module = relative[:-3].replace("/", ".").removesuffix(".__init__")
        academic = under(module, SESSION_RULE["academic_modules"]) and not under(
            module, SESSION_RULE["academic_exclusions"]
        )
        if academic or under(module, ["deeptutor.services.workspace"]):
            sites.update(site.key for site in storage_sites(path.read_text(), relative))
    baseline = json.loads(BASELINE.read_text())
    approved = set(baseline["sites"])
    assert baseline["reason"]
    assert len(approved) == len(baseline["sites"]) == 27
    assert approved <= APPROVED
    assert not sites - approved, f"New or changed storage operations: {sorted(sites - approved)}"
    assert not approved - sites, f"Remove stale storage exceptions: {sorted(approved - sites)}"


@pytest.mark.parametrize(
    "source",
    [
        'db.execute("SELECT * FROM messages")',
        'db.execute(f"SELECT {columns} FROM messages")',
        "import sqlite3 as s\ndef read(paths):\n s.connect(paths.get_chat_history_db())",
        "from sqlite3 import connect as open_db\ndef read(paths):\n open_db(paths.get_chat_history_db())",
        'from deeptutor.services.session import get_sqlite_session_store as store\nstore().get_messages("s")',
        "from deeptutor.services.session.source_inventory import _load_question_entry as load\nload(store, 1)",
    ],
)
def test_new_sql_and_legacy_call_sites_fail(source):
    assert storage_sites(source, "deeptutor/learning/new_module.py")


@pytest.mark.parametrize("method", ["execute", "executemany", "executescript"])
@pytest.mark.parametrize(
    "sql",
    [
        "'WITH m AS (SELECT * FROM messages) SELECT * FROM m'",
        "'/* transcript */ SELECT * FROM messages'",
        "'SELECT * FROM ' + 'messages'",
        "'SELECT * FROM mes' + 'sages'",
        "'SELECT ' + columns + ' FROM messages'",
        "'SELECT * FROM ' 'messages'",
        'f"SELECT {columns} FROM messages"',
        'f"{operation} messages"',
        'f"SELECT {columns}" + " FROM messages"',
        '"REPLACE INTO messages VALUES (?)"',
        '"UPSERT messages VALUES (?)"',
        # Execution context must also catch fragments without a SQL keyword.
        'prefix + "messages"',
        '"messages"',
    ],
)
def test_sql_literal_bypasses_fail(method, sql):
    assert storage_sites(f"db.{method}({sql})", "deeptutor/learning/new_module.py")


@pytest.mark.parametrize(
    "sql",
    [
        '"/* transcript */ SELECT * FROM messages"',
        '"WITH m AS (SELECT * FROM messages) SELECT * FROM m"',
        '"/* transcript */ with m as (select * from messages) select * from m"',
        '"SELECT " + columns + " FROM messages"',
        'f"SELECT {columns}" + " FROM messages"',
        '"UPDATE messages " + changes',
        '"/* transcript */ UPDATE messages SET content=?"',
        '"REPLACE INTO messages VALUES (?)"',
        '"UPSERT messages VALUES (?)"',
    ],
)
def test_sql_literals_outside_execute_fail(sql):
    assert storage_sites(f"query = {sql}", "deeptutor/learning/new_module.py")


@pytest.mark.parametrize(
    "table",
    [
        "turn_submissions",
        "notebook_entry_categories",
        "session_deletion_outbox",
        "practice_review_state",
        "practice_review_events",
        "practice_imports",
    ],
)
def test_schema_tables_fail(table):
    assert storage_sites(f'db.execute("SELECT * FROM {table}")', "deeptutor/learning/new_module.py")


def test_new_schema_table_is_automatically_covered(tmp_path, monkeypatch):
    schema = tmp_path / "sqlite_store.py"
    source = (ROOT / "deeptutor/services/session/sqlite_store.py").read_text()
    schema.write_text(source, encoding="utf-8")
    monkeypatch.setattr(session_storage, "_SCHEMA_PATHS", (schema,))
    query = 'db.execute("SELECT * FROM future_session_records")'
    assert not storage_sites(query, "deeptutor/learning/new_module.py")

    schema.write_text(
        source + '\nDDL = "CREATE TABLE IF NOT EXISTS future_session_records (id TEXT)"\n',
        encoding="utf-8",
    )
    assert storage_sites(query, "deeptutor/learning/new_module.py")


def test_notebook_exception_does_not_cover_a_transcript_call():
    path = "deeptutor/learning/topic_materials.py"
    source = (ROOT / path).read_text()
    approved = {site.key for site in storage_sites(source, path)}
    changed = source.replace(
        "return get_sqlite_session_store()",
        'store = get_sqlite_session_store()\n    store.get_messages("s")\n    return store',
    )
    assert {site.key for site in storage_sites(changed, path)} - approved
    # Moving the exception to a new caller is also an addition, even with identical SQL.
    changed = source + "\ndef transcript():\n    return _session_store()\n"
    assert {site.key for site in storage_sites(changed, path)} - approved


@pytest.mark.parametrize(
    "source,allowed",
    [
        (
            """import sqlite3
def generic(path):
    if path.name == "chat_history.db":
        session_workspace_operations().rebind_urls(path, "target")
        return
    sqlite3.connect(path)
""",
            True,
        ),
        (
            """import sqlite3
def generic(path):
    if path.name == "chat_history.db":
        session_workspace_operations().rebind_urls(path, "target")
    sqlite3.connect(path)
""",
            False,
        ),
        (
            """import sqlite3
def generic(path):
    if path.name == "chat_history.db":
        session_workspace_operations().rebind_urls(path, "target")
        return
    path = other
    sqlite3.connect(path)
""",
            False,
        ),
        (
            """import sqlite3
def restore(snapshot, destination):
    if "chat_history.db" in {snapshot.name, destination.name}:
        session_workspace_operations().backup(snapshot, destination)
        return
    sqlite3.connect(snapshot)
    sqlite3.connect(destination)
""",
            True,
        ),
        (
            """import sqlite3
def generic(path, other):
    if path.name == "chat_history.db":
        session_workspace_operations().rebind_urls(path, "target")
        return
    sqlite3.connect(other)
""",
            False,
        ),
    ],
)
def test_workspace_generic_sql_requires_owner_dispatch(source, allowed):
    assert bool(storage_sites(source, "deeptutor/services/workspace/data_migration.py")) != allowed


def test_comments_and_unrelated_sql_pass():
    assert not storage_sites(
        '# SELECT * FROM messages\n"""SELECT * FROM sessions"""\n'
        'text = "Discuss updates in future sessions"\n'
        'notice = "Refresh with mastery_status. Earlier turns are historical."\n'
        'receipt = "The profile update was not saved for future sessions."\n'
        'db.execute("SELECT * FROM tm_courses")\n',
        "deeptutor/learning/new_module.py",
    )
