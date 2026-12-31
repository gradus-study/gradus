"""Real-store coverage for the published session ports."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.services.session.port_adapters import (
    AsyncSessionReader,
    SessionCommands,
    SessionHistory,
)
from deeptutor.services.session.ports import SessionPreferences, SystemNotice
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.fixture
def store(tmp_path):
    return SQLiteSessionStore(tmp_path / "chat.db")


@pytest.mark.asyncio
async def test_reads_visibility_order_and_detachment(store):
    commands = SessionCommands(store)
    sync = SQLiteSessionReader(store.db_path)
    reader = AsyncSessionReader(sync)
    await commands.create_session(session_id="native")
    await commands.create_session(session_id="imported_test")
    await commands.create_session(session_id="recycled")
    with store._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='recycled'")
    first = await store.add_message("native", "user", "earlier ID, later clock")
    second = await store.add_message("native", "assistant", "later ID, earlier clock")
    with store._connect() as conn:
        conn.execute("UPDATE messages SET created_at=100 WHERE id=?", (first,))
        conn.execute("UPDATE messages SET created_at=50 WHERE id=?", (second,))
    assert [r["id"] for r in await reader.list_sessions()] == ["native"]
    assert len(sync.list_sessions(include_imported=True, include_deleted=True)) == 3
    assert (await reader.get_session("recycled"))["deleted_at"]
    assert [r["id"] for r in sync.get_messages("native")] == [second, first]
    assert (await reader.get_last_message("native"))["id"] == first
    assert [a.session_id for a in sync.activity(start=0, end=101)] == ["native"]
    await commands.update_preferences(
        "native", SessionPreferences({"unknown": {"x": 1}}), touch=False
    )
    snapshot = (await reader.get_session("native"))["preferences"]
    snapshot.values["unknown"]["x"] = 2
    assert (await reader.get_session("native"))["preferences"].values["unknown"]["x"] == 1
    with pytest.raises(ValueError):
        sync.list_sessions(limit=1001)
    assert await reader.get_session("absent") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("projection", ["get_session", "get_session_summaries", "list_sessions"])
async def test_sqlite_summary_projections_preserve_deleted_at(store, projection):
    await store.create_session(session_id="active")
    await store.create_session(session_id="recycled")
    with store._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='recycled'")
    with store._connect() as conn:
        deleted_at = conn.execute("SELECT deleted_at FROM sessions WHERE id='recycled'").fetchone()[
            0
        ]
    assert deleted_at
    reader = SQLiteSessionReader(store.db_path)

    if projection == "get_session":
        rows = [reader.get_session(sid) for sid in ("active", "recycled")]
    elif projection == "get_session_summaries":
        rows = reader.get_session_summaries(("active", "recycled"))
    else:
        rows = reader.list_sessions(include_deleted=True)
        assert [row["id"] for row in reader.list_sessions()] == ["active"]

    by_id = {row["id"]: row for row in rows}
    assert by_id["active"]["deleted_at"] is None
    assert by_id["recycled"]["deleted_at"] == deleted_at


@pytest.mark.asyncio
async def test_summary_cas_branch_replay_regression_and_timestamp(store):
    await store.create_session(session_id="s")
    root = await store.add_message("s", "user", "root", parent_message_id=None)
    left = await store.add_message("s", "assistant", "left", parent_message_id=root)
    right = await store.add_message("s", "assistant", "right", parent_message_id=root)
    history = SessionHistory(store)
    before = (await store.get_session("s"))["updated_at"]

    async def save(text, target, expected, leaf):
        return await history.save_summary(
            "s",
            summary=text,
            up_to_message_id=target,
            expected_watermark=expected,
            leaf_message_id=leaf,
        )

    assert await save("left summary", left, None, left)
    assert await save("left summary", left, None, left)
    assert not await save("regression", root, left, left)
    assert not await save("wrong branch", left, left, right)
    assert not await save("stale", right, root, right)
    assert await save("fresh right rebuild", right, left, right)
    assert (await store.get_session("s"))["updated_at"] == before
    await store.create_session(session_id="race")
    race_root = await store.add_message("race", "user", "root", parent_message_id=None)
    race_left = await store.add_message("race", "assistant", "left", parent_message_id=race_root)
    race_right = await store.add_message("race", "assistant", "right", parent_message_id=race_root)
    assert await history.save_summary(
        "race",
        summary="root summary",
        up_to_message_id=race_root,
        expected_watermark=None,
        leaf_message_id=race_root,
    )

    async def race_save(text, target, leaf):
        return await history.save_summary(
            "race",
            summary=text,
            up_to_message_id=target,
            expected_watermark=race_root,
            leaf_message_id=leaf,
        )

    results = await asyncio.gather(
        race_save("winner A", race_left, race_left),
        race_save("winner B", race_right, race_right),
    )
    assert sorted(results) == [False, True]
    branch = await AsyncSessionReader(SQLiteSessionReader(store.db_path)).get_messages_for_context(
        "s", leaf_message_id=left
    )
    assert [row["id"] for row in branch] == [root, left]


@pytest.mark.asyncio
async def test_notice_dedup_and_replay_exclusion(store):
    commands, history = SessionCommands(store), SessionHistory(store)
    await commands.create_session(session_id="s")
    notice = SystemNotice("draft_edit_summary", "clean summary", "path", version=2)
    first, second = await asyncio.gather(
        commands.append_system_notice("s", notice), commands.append_system_notice("s", notice)
    )
    assert first == second
    rows = await store.get_messages("s")
    assert len(rows) == 1
    assert history.expand_message_context(rows[0]) == ()
    assert history.replay(rows) == ()
    assert await commands.append_system_notice("absent", notice) is None
    assert await commands.update_preferences("absent", SessionPreferences({})) is False


@pytest.mark.asyncio
async def test_create_session_replay_is_idempotent_in_default_workspace_scope(store):
    from deeptutor.multi_user.paths import WorkspaceScope, workspace_context

    workspace = WorkspaceScope("", store.db_path.parent, store.db_path.parent)
    with workspace_context(workspace):
        commands = SessionCommands(store)
        first = await commands.create_session(session_id="replayed")
        second = await commands.create_session(session_id="replayed")
    assert first["id"] == second["id"] == "replayed"


def test_absent_sync_reader_never_initializes(tmp_path):
    path = tmp_path / "absent.db"
    reader = SQLiteSessionReader(path)
    assert reader.list_sessions() == reader.get_messages("s") == ()
    assert reader.get_session("s") is None
    assert not path.exists()
