"""Migration tests use only temporary synthetic session databases."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from scripts.migrate import double_backslash as migration

pytestmark = pytest.mark.no_account

BROKEN = r"Private synthetic answer: \\(x+1\\) \\[\begin{bmatrix}1\\(2)\end{bmatrix}\\]"
FIXED = r"Private synthetic answer: \(x+1\) \[\begin{bmatrix}1\\(2)\end{bmatrix}\]"


def make_database(path: Path, *, wal: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, deleted_at REAL, title TEXT);
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,
            events_json TEXT, metadata_json TEXT, attachments_json TEXT, parent_message_id INTEGER
        );
        CREATE TABLE turns (id TEXT PRIMARY KEY, assistant_message_id INTEGER);
        CREATE TABLE turn_events (turn_id TEXT, seq INTEGER, content TEXT, metadata_json TEXT);
        INSERT INTO sessions VALUES ('s1', NULL, 'Synthetic title'), ('s2', 1, 'Recycled');
    """)
    for message_id, role, content in [
        (1, "user", BROKEN),
        (2, "assistant", BROKEN),
        (3, "system", BROKEN),
        (4, "tool", BROKEN),
        (5, "assistant", r"Already \(x\)"),
        (6, "assistant", r"`\\(code\\)` and unmatched \\["),
        (7, "assistant", r"\\(alternate branch\\)"),
    ]:
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                "s2" if message_id == 7 else "s1",
                role,
                content,
                '[{"type":"tool_call","content":"opaque"}]',
                '{"opaque":"value"}',
                '[{"url":"opaque"}]',
                1 if message_id in (2, 7) else None,
            ),
        )
    conn.execute("INSERT INTO turns VALUES ('t1', 2)")
    conn.execute("INSERT INTO turn_events VALUES ('t1', 1, ?, '{}')", (BROKEN,))
    conn.commit()
    return conn


def dump(path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path)) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("sessions", "messages", "turns", "turn_events")
        }


def files_under(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


def test_default_dry_run_prints_only_counts_and_does_not_write(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    path = tmp_path / "data" / "user" / "chat_history.db"
    make_database(path, wal=True).close()
    before = files_under(tmp_path)

    assert migration.main([]) == 0
    assert capsys.readouterr() == (
        "sessions_scanned: 2\nmessages_scanned: 4\nmessages_that_would_change: 2\nmessages_skipped_with_code: 0\n",
        "",
    )
    assert files_under(tmp_path) == before


def test_apply_preserves_other_fields_and_backups_then_is_idempotent(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    path = tmp_path / "data" / "user" / "chat_history.db"
    make_database(path).close()
    before = dump(path)

    assert migration.main(["--apply"]) == 0
    assert capsys.readouterr() == (
        "sessions_scanned: 2\nmessages_scanned: 4\nmessages_that_would_change: 2\nmessages_skipped_with_code: 0\n",
        "",
    )
    backups = list(path.parent.glob("chat_history.db.double-backslash-*.bak"))
    assert len(backups) == 1
    assert dump(backups[0]) == before
    assert backups[0].stat().st_mode & 0o777 == 0o600
    after = dump(path)
    expected = dict(before)
    expected["messages"] = [
        (
            *row[:3],
            FIXED if row[0] == 2 else (r"\(alternate branch\)" if row[0] == 7 else row[3]),
            *row[4:],
        )
        for row in before["messages"]
    ]
    assert after == expected

    assert migration.main(["--apply"]) == 0
    assert capsys.readouterr() == (
        "sessions_scanned: 2\nmessages_scanned: 4\nmessages_that_would_change: 0\nmessages_skipped_with_code: 0\n",
        "",
    )
    assert dump(path) == after
    assert list(path.parent.glob("chat_history.db.double-backslash-*.bak")) == backups


def test_committed_wal_answers_are_scanned_and_in_backup(tmp_path):
    path = tmp_path / "user" / "chat_history.db"
    with closing(make_database(path, wal=True)) as writer:
        assert path.with_name(path.name + "-wal").stat().st_size > 0
        before = files_under(tmp_path)
        assert migration.migrate(tmp_path).messages_that_would_change == 2
        assert files_under(tmp_path) == before
        assert migration.migrate(tmp_path, apply=True).messages_that_would_change == 2
        (backup,) = path.parent.glob("*.bak")
        assert dump(backup)["messages"][1][3] == BROKEN
        assert dump(path)["messages"][1][3] == FIXED
        assert writer.execute("SELECT content FROM messages WHERE id=2").fetchone() == (FIXED,)


def test_all_accounts_and_registered_workspaces_are_discovered_once(tmp_path):
    account = tmp_path / "users" / "alice"
    for root in (tmp_path, account):
        make_database(root / "user" / "chat_history.db").close()
    workspace = tmp_path / "external-workspace"
    private = workspace / ".deeptutor" / "data" / "user" / "chat_history.db"
    make_database(private).close()
    catalog = account / "user" / ".runtime" / "workspaces.sqlite3"
    catalog.parent.mkdir()
    with closing(sqlite3.connect(catalog)) as conn, conn:
        conn.execute("CREATE TABLE workspaces (id TEXT PRIMARY KEY, payload TEXT)")
        for key, kind in (("w1", "workspace"), ("w2", "workspace"), ("system", "system")):
            conn.execute(
                "INSERT INTO workspaces VALUES (?, ?)",
                (
                    key,
                    json.dumps({"kind": kind, "path": str(workspace), "archived": True}),
                ),
            )
    before = files_under(tmp_path)
    assert migration.migrate(tmp_path) == migration.Counts(6, 12, 6)
    assert files_under(tmp_path) == before
    assert migration.migrate(tmp_path, apply=True) == migration.Counts(6, 12, 6)
    assert len(list(tmp_path.rglob("*.bak"))) == 3
    assert migration.migrate(tmp_path, apply=True) == migration.Counts(6, 12, 0)


def test_backup_failure_refuses_every_database_without_leaking_text(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    paths = [
        tmp_path / "data" / "user" / "chat_history.db",
        tmp_path / "data" / "users" / "alice" / "user" / "chat_history.db",
    ]
    for path in paths:
        make_database(path).close()
    before = [dump(path) for path in paths]
    real_backup = migration.backup_database
    calls = []

    def backup(path):
        calls.append(path)
        if len(calls) == 2:
            raise PermissionError(BROKEN)
        return real_backup(path)

    monkeypatch.setattr(migration, "backup_database", backup)
    assert migration.main(["--apply"]) == 1
    assert capsys.readouterr() == ("", "migration_errors: 1\n")
    assert [dump(path) for path in paths] == before


def test_backup_creation_failure_prevents_write(tmp_path, monkeypatch):
    path = tmp_path / "user" / "chat_history.db"
    make_database(path).close()
    before = dump(path)

    real_open = migration.os.open
    attempts = []

    def fail(path, *args, **kwargs):
        if str(path).endswith(".bak"):
            attempts.append(path)
            raise PermissionError("Synthetic unwritable backup directory")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(migration.os, "open", fail)
    with pytest.raises(PermissionError):
        migration.migrate(tmp_path, apply=True)
    assert len(attempts) == 1
    assert dump(path) == before


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("malformed", ["events_json", "metadata_json"])
def test_malformed_events_in_database_b_leave_database_a_unchanged(
    tmp_path, monkeypatch, capsys, apply, malformed
):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    paths = [
        tmp_path / "data" / "user" / "chat_history.db",
        tmp_path / "data" / "users" / "alice" / "user" / "chat_history.db",
    ]
    for path in paths:
        make_database(path).close()
    with closing(sqlite3.connect(paths[1])) as conn, conn:
        if malformed == "events_json":
            conn.execute("UPDATE messages SET events_json=? WHERE id=2", (BROKEN,))
        else:
            conn.execute("UPDATE turn_events SET metadata_json=?", (BROKEN,))
    before = files_under(tmp_path)

    def refuse_backup(path):
        pytest.fail("Planning must fail before any backup")

    monkeypatch.setattr(migration, "backup_database", refuse_backup)
    assert migration.main(["--apply"] if apply else ["--dry-run"]) == 1
    assert capsys.readouterr() == ("", "migration_errors: 1\n")
    assert files_under(tmp_path) == before


@pytest.mark.parametrize("failure", ["before_write", "during_write", "after_commit"])
@pytest.mark.parametrize("wal", [False, True])
def test_write_failure_restores_every_attempted_database(
    tmp_path, monkeypatch, capsys, request, failure, wal
):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    paths = [
        tmp_path / "data" / "user" / "chat_history.db",
        tmp_path / "data" / "users" / "alice" / "user" / "chat_history.db",
    ]
    for path in paths:
        conn = make_database(path, wal=wal)
        request.addfinalizer(conn.close)
        with conn:
            metadata = json.dumps({"assistant_content_offset": len(BROKEN)})
            conn.execute(
                "UPDATE messages SET events_json=? WHERE id=2",
                (json.dumps([{"metadata": json.loads(metadata)}]),),
            )
            conn.execute("UPDATE turn_events SET metadata_json=?", (metadata,))
    if failure == "during_write":
        with closing(sqlite3.connect(paths[1])) as conn:
            conn.executescript("""
                CREATE TRIGGER refuse_repair BEFORE UPDATE OF content ON messages
                WHEN NEW.id=7 BEGIN SELECT RAISE(ABORT, 'Private synthetic failure'); END;
            """)
    before = [dump(path) for path in paths]
    real_apply = migration.apply_database
    restored = []
    real_restore = migration.restore_database

    def apply(plan):
        assert len(list(tmp_path.rglob("*.bak"))) == 2
        if plan.path == paths[1] and failure == "before_write":
            raise RuntimeError(BROKEN)
        real_apply(plan)
        if plan.path == paths[1] and failure == "after_commit":
            raise RuntimeError(BROKEN)

    def restore(path, backup):
        restored.append(path)
        real_restore(path, backup)

    monkeypatch.setattr(migration, "apply_database", apply)
    monkeypatch.setattr(migration, "restore_database", restore)
    assert migration.main(["--apply"]) == 1
    assert capsys.readouterr() == ("", "migration_errors: 1\n")
    assert restored == list(reversed(paths))
    assert [dump(path) for path in paths] == before
    assert [dump(next(path.parent.glob("*.bak"))) for path in paths] == before


@pytest.mark.parametrize(
    "link_part",
    ["users/alice/user/chat_history.db", "users/alice/user", "users/alice", "users", "."],
)
def test_discovery_skips_account_symlinks_and_leaves_external_databases_untouched(
    tmp_path, link_part
):
    data_root = tmp_path / "data"
    outside = tmp_path / "unrelated"
    make_database(outside / "user" / "chat_history.db").close()
    make_database(outside / "users" / "alice" / "user" / "chat_history.db").close()
    link = data_root / link_part
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside / link_part)
    expected = []
    if link_part != ".":
        safe = data_root / "user" / "chat_history.db"
        make_database(safe).close()
        expected.append(safe)
    before = files_under(outside)
    assert migration.discover_databases(data_root) == expected
    assert migration.migrate(data_root, apply=True) == migration.Counts(
        2 * len(expected), 4 * len(expected), 2 * len(expected)
    )
    assert files_under(outside) == before


@pytest.mark.parametrize(
    "link_part",
    [
        ".deeptutor/data/user/chat_history.db",
        ".deeptutor/data/user",
        ".deeptutor/data",
        ".deeptutor",
        ".",
    ],
)
def test_discovery_skips_registered_workspace_symlinks(tmp_path, link_part):
    data_root = tmp_path / "data"
    workspace = tmp_path / "workspace"
    outside = tmp_path / "unrelated"
    make_database(outside / ".deeptutor" / "data" / "user" / "chat_history.db").close()
    link = workspace / link_part
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside / link_part)
    catalog = data_root / "user" / ".runtime" / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True)
    with closing(sqlite3.connect(catalog)) as conn, conn:
        conn.execute("CREATE TABLE workspaces (payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?)",
            (json.dumps({"kind": "workspace", "path": str(workspace)}),),
        )
    before = files_under(tmp_path)
    assert migration.discover_databases(data_root) == []
    assert migration.migrate(data_root, apply=True) == migration.Counts()
    assert files_under(tmp_path) == before


def test_confined_file_rejects_paths_that_resolve_outside_the_root(tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    outside = tmp_path / "unrelated" / "user" / "chat_history.db"
    make_database(outside).close()
    assert (
        migration.confined_file(data_root / ".." / "unrelated" / "user" / outside.name, data_root)
        is None
    )


@pytest.mark.parametrize("redirected", ["workspace_parent", "catalog_file", "catalog_parent"])
def test_discovery_does_not_follow_symlinks_to_workspace_data(tmp_path, redirected):
    data_root = tmp_path / "data"
    workspace_parent = data_root / "workspaces"
    outside = tmp_path / "unrelated"
    workspace = outside / "workspace"
    make_database(workspace / ".deeptutor" / "data" / "user" / "chat_history.db").close()
    catalog = data_root / "user" / ".runtime" / "workspaces.sqlite3"
    if redirected == "workspace_parent":
        workspace_parent.parent.mkdir(parents=True)
        workspace_parent.symlink_to(outside)
        registered = workspace_parent / "workspace"
        real_catalog = catalog
    else:
        registered = workspace
        real_catalog = outside / ".runtime" / "workspaces.sqlite3"
        if redirected == "catalog_file":
            catalog.parent.mkdir(parents=True)
            catalog.symlink_to(real_catalog)
        else:
            catalog.parent.parent.mkdir(parents=True)
            catalog.parent.symlink_to(real_catalog.parent)
    real_catalog.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(real_catalog)) as conn, conn:
        conn.execute("CREATE TABLE workspaces (payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?)",
            (json.dumps({"kind": "workspace", "path": str(registered)}),),
        )
    before = files_under(tmp_path)
    assert migration.discover_databases(data_root) == []
    assert migration.migrate(data_root, apply=True) == migration.Counts()
    assert files_under(tmp_path) == before


def test_layout_offsets_follow_repaired_answer_without_changing_payloads(tmp_path):
    path = tmp_path / "user" / "chat_history.db"
    original = "示例🙂 " + BROKEN + "\nNext paragraph"
    normalized = "示例🙂 " + FIXED + "\nNext paragraph"
    offset = original.index("\n")
    new_offset = normalized.index("\n")
    metadata = {"assistant_content_offset": offset, "opaque": BROKEN}
    events = [
        {"type": "tool_call", "content": BROKEN, "metadata": metadata},
        {"type": "tool_call", "metadata": {"assistant_content_offset": 0}},
        {"type": "tool_call", "metadata": {"assistant_content_offset": True}},
        {"type": "tool_call", "metadata": {"assistant_content_offset": len(original) + 1}},
    ]
    with closing(make_database(path)) as conn, conn:
        conn.execute(
            "UPDATE messages SET content=?, events_json=? WHERE id=2",
            (original, json.dumps(events)),
        )
        conn.execute(
            "UPDATE turn_events SET metadata_json=? WHERE turn_id='t1'",
            (json.dumps(metadata),),
        )
    before = dump(path)
    assert migration.migrate(tmp_path, apply=True).messages_that_would_change == 2
    after = dump(path)
    assert after["messages"][1][3] == normalized
    expected_events = json.loads(json.dumps(events))
    expected_events[0]["metadata"]["assistant_content_offset"] = new_offset
    assert json.loads(after["messages"][1][4]) == expected_events
    assert after["turn_events"][0][:3] == before["turn_events"][0][:3]
    assert json.loads(after["turn_events"][0][3]) == {
        "assistant_content_offset": new_offset,
        "opaque": BROKEN,
    }
    assert migration.migrate(tmp_path, apply=True).messages_that_would_change == 0
    assert dump(path) == after


def test_stale_scan_rolls_back_the_database_transaction(tmp_path):
    path = tmp_path / "user" / "chat_history.db"
    make_database(path).close()
    plan = migration.plan_database(path, migration.Counts())
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE messages SET content='Concurrent edit' WHERE id=7")
    with pytest.raises(ValueError, match="changed after scan"):
        migration.apply_database(plan)
    after = dump(path)
    assert after["messages"][1][3] == BROKEN
    assert after["messages"][6][3] == "Concurrent edit"


def test_stale_event_scan_rolls_back_content_and_legacy_offset_changes(tmp_path):
    path = tmp_path / "user" / "chat_history.db"
    metadata = {"assistant_content_offset": len(BROKEN)}
    with closing(make_database(path)) as conn, conn:
        conn.execute(
            "UPDATE messages SET events_json=? WHERE id=2",
            (json.dumps([{"metadata": metadata}]),),
        )
        conn.execute("UPDATE turn_events SET metadata_json=?", (json.dumps(metadata),))
    plan = migration.plan_database(path, migration.Counts())
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE turn_events SET metadata_json='{}'")
    before = dump(path)
    with pytest.raises(ValueError, match="Event changed after scan"):
        migration.apply_database(plan)
    assert dump(path) == before


def test_missing_databases_are_not_created(tmp_path):
    assert migration.migrate(tmp_path, apply=True) == migration.Counts()
    assert list(tmp_path.iterdir()) == []


def test_container_module_entrypoint_prints_only_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    make_database(tmp_path / "data" / "user" / "chat_history.db").close()
    result = subprocess.run(
        [sys.executable, "-m", "scripts.migrate.double_backslash", "--dry-run"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0
    assert result.stdout == (
        "sessions_scanned: 2\nmessages_scanned: 4\nmessages_that_would_change: 2\nmessages_skipped_with_code: 0\n"
    )
    assert result.stderr == ""


@pytest.mark.asyncio
async def test_current_store_reads_repaired_presentation_and_event_offsets(
    tmp_path, explicit_account
):
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    store = SQLiteSessionStore(tmp_path / "user" / "chat_history.db")
    session = await store.create_session(title="Synthetic presentation")
    await store.add_message(session["id"], role="user", content=BROKEN)
    turn = await store.create_turn(session["id"], capability="tm_mastery")
    message_id = await store.add_message(
        session["id"],
        role="assistant",
        content=BROKEN,
        capability="tm_mastery",
    )
    await store.link_turn_message(turn["id"], message_id)
    await store.append_turn_event(
        turn["id"],
        {
            "type": "tool_call",
            "source": "test",
            "stage": "",
            "content": BROKEN,
            "metadata": {"assistant_content_offset": len(BROKEN)},
            "timestamp": 1.0,
        },
    )
    await store.update_turn_status(turn["id"], "completed")

    assert migration.migrate(tmp_path, apply=True) == migration.Counts(1, 1, 1)
    history = await store.get_session_with_messages(session["id"])
    assert history["messages"][0]["content"] == BROKEN
    answer = history["messages"][1]
    assert answer["content"] == FIXED
    assert answer["capability"] == "tm_mastery"
    assert answer["events"][0]["content"] == BROKEN
    assert answer["events"][0]["metadata"]["assistant_content_offset"] == len(FIXED)
    assert migration.migrate(tmp_path, apply=True) == migration.Counts(1, 1, 0)


@pytest.mark.parametrize(
    "content",
    [
        "~~~markdown\n- ~~~\n\\\\(literal\\\\)\n~~~",
        "> ~~~\n> \\\\(literal\\\\)\n> ~~~",
        "<pre><!-- </pre> --> \\\\(literal\\\\)</pre>",
        '<pre><span title="</pre>"> \\\\(literal\\\\)</span></pre>',
        "text \\\\(x\\\\) then ```\ncode\n```",
    ],
)
def test_answers_with_any_code_marker_are_skipped_and_counted(tmp_path, content):
    path = tmp_path / "chat_history.db"
    with closing(make_database(path)) as conn:
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM turn_events")
        conn.execute(
            "INSERT INTO messages VALUES (10, 's1', 'assistant', ?, NULL, NULL, NULL, NULL)",
            (content,),
        )
        conn.commit()
    counts = Counts = migration.Counts()
    plan = migration.plan_database(path, counts)
    assert plan.replacements == []
    assert counts.messages_skipped_with_code == 1
    assert Counts.messages_that_would_change == 0
