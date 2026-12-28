# MIT-licensed project file (not derived from DeepTutor sources).
"""Log lines stored by older turns never leave the session store again."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest

from deeptutor.app.container import RuntimeRegistry
from deeptutor.app.service import TurnApplicationService
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.services.session.runtime_test_helpers import turn_application_service
from tests.services.workspace.test_data_scope import account as account

REPLAY_FIXTURE = Path(__file__).resolve().parents[3] / "web/tests/fixtures/replayed-log-lines.json"
SECRET = "POST http://10.20.30.40:8080/v1 for another account"
RAW = {
    "type": "progress",
    "source": "chat",
    "stage": "exploring",
    "content": SECRET,
    "metadata": {"call_id": "c1", "trace_kind": "raw_log", "trace_layer": "raw"},
}
KEPT = {**RAW, "content": "Retrieving", "metadata": {"call_id": "c1", "trace_kind": "status"}}
DONE = {"type": "done", "source": "chat", "content": "", "metadata": {"status": "completed"}}


async def _old_turn(store: SQLiteSessionStore) -> tuple[str, str, int, int]:
    """One canonical turn and one legacy message, both with stored log lines."""
    session = await store.create_session()
    turn = await store.create_turn(session["id"])
    await store.append_events(turn["id"], [RAW, KEPT, RAW, RAW, DONE, RAW])
    reply = await store.add_message(session["id"], "assistant", "answer")
    await store.link_turn_message(turn["id"], reply)
    await store.update_turn_status(turn["id"], "completed")
    legacy = await store.add_message(
        session["id"], "assistant", "old answer", events=[RAW, KEPT, {**DONE, "seq": 3}]
    )
    return session["id"], turn["id"], int(reply), int(legacy)


@pytest.mark.asyncio
async def test_session_reads_drop_stored_log_lines(tmp_path):
    store = SQLiteSessionStore(tmp_path / "chat.db")
    session_id, turn_id, reply, legacy = await _old_turn(store)

    messages = await store.get_messages(session_id)
    views = {
        "messages": messages,
        "last": await store.get_last_message(session_id),
        "path": await store.get_messages_for_context(session_id, legacy),
        "events": await store.get_turn_events(turn_id),
        "trace": await store.get_message_trace(session_id, reply),
    }
    for name, view in views.items():
        assert SECRET not in repr(view), name
    assert [event["seq"] for event in views["trace"]["events"]] == [2, 5]
    # Replay reads this one, and the browser cannot step over a missing seq.
    assert [event["seq"] for event in views["events"]] == [1, 2, 3, 4, 5, 6]
    # The browser compares these with the events it holds to know it is done.
    trace = {message["id"]: message["trace"] for message in messages}
    assert trace[reply]["total"] == 2
    assert trace[legacy]["total"] == 2

    # Nothing was rewritten: the rows are still in the database.
    with closing(sqlite3.connect(tmp_path / "chat.db")) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM turn_events WHERE content = ?", (SECRET,)
        ).fetchone() == (4,)


@pytest.mark.asyncio
async def test_trace_pages_reach_the_end_without_log_lines(tmp_path):
    store = SQLiteSessionStore(tmp_path / "chat.db")
    session_id, _turn_id, reply, _legacy = await _old_turn(store)

    seen, after = [], 0
    for _ in range(10):
        page = await store.get_message_trace(session_id, reply, after, 1)
        seen.extend(page["events"])
        if page["complete"]:
            break
        assert page["next_seq"] > after
        after = page["next_seq"]
    assert [event["seq"] for event in seen] == [2, 5]
    assert page["total"] == 2


@pytest.mark.asyncio
async def test_replay_and_resume_blank_log_lines(tmp_path):
    store = SQLiteSessionStore(tmp_path / "chat.db")
    _session_id, turn_id, _reply, _legacy = await _old_turn(store)

    for after in (0, 1, 2):
        runtime = TurnRuntimeManager(store)
        service = turn_application_service(runtime)
        events = [e async for e in service.subscribe_turn(turn_id, after)]
        assert SECRET not in repr(events)
        assert [event["seq"] for event in events] == list(range(after + 1, 7))


def _replay_turn(gap: int) -> list[dict]:
    raw = [RAW] * gap
    events = [KEPT, *raw, KEPT, RAW, {**DONE, "metadata": {"status": "failed"}}]
    return [
        {**event, "stage": "exploring", "seq": seq, "timestamp": float(seq)}
        for seq, event in enumerate(events, 1)
    ]


async def _replayed(tmp_path, gap: int, source: str) -> list[dict]:
    """Subscribe the way the WebSocket does, to one old turn kept in ``source``."""
    store = SQLiteSessionStore(tmp_path / f"{source}-{gap}.db")
    coordinator = MemoryCoordinator(lease_ttl_seconds=30)

    class Stores:
        def get(self):
            return store

    service = TurnApplicationService(Stores(), RuntimeRegistry(coordinator, "worker"), coordinator)
    session = await store.ensure_session(None)
    lease = await coordinator.acquire_turn("turn-1", session["id"], "worker")
    await store.begin_turn(
        session["id"],
        turn_id=lease.turn_id,
        owner_id=lease.owner_id,
        fencing_token=lease.fencing_token,
    )
    events = [{**event, "session_id": session["id"]} for event in _replay_turn(gap)]
    if source == "stream":
        for event in events:
            await coordinator.publish_event(lease.turn_id, event)
    else:
        await store.append_events(lease.turn_id, events, fencing_token=lease.fencing_token)
    replayed = [event async for event in service.subscribe_turn(lease.turn_id)]
    return [{**event, "session_id": "session-1"} for event in replayed]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["store", "stream"])
async def test_replay_matches_what_the_browser_test_reads(tmp_path, source):
    """``web/tests/replayed-log-lines.test.ts`` feeds this fixture to the real client."""
    # The client buffers a gap of up to 32 and handles a longer one differently.
    replayed = {
        "short": await _replayed(tmp_path, 2, source),
        "long": await _replayed(tmp_path, 40, source),
    }
    assert SECRET not in repr(replayed)
    assert replayed == json.loads(REPLAY_FIXTURE.read_text())


@pytest.mark.asyncio
async def test_exported_archive_drops_log_lines(account):
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.session import get_sqlite_session_store
    from deeptutor.services.workspace.context import workspace_context
    from deeptutor.services.workspace.data_migration import export_data, export_path

    with workspace_context():
        await _old_turn(get_sqlite_session_store())
        name = get_path_service().get_chat_history_db().name
        source = get_path_service().get_chat_history_db()
    exported = export_data("", ["chat"])

    copy = source.with_name("exported-copy.db")
    with zipfile.ZipFile(export_path(exported["id"])) as archive:
        copy.write_bytes(archive.read(f"sessions/{name}"))
    assert SECRET.encode() not in copy.read_bytes()
    with closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("SELECT seq FROM turn_events ORDER BY seq").fetchall() == [(2,), (5,)]
        legacy = conn.execute("SELECT events_json FROM messages ORDER BY id DESC LIMIT 1")
        assert [e["content"] for e in json.loads(legacy.fetchone()[0])] == ["Retrieving", ""]
    # The account's own database is left as it was.
    with closing(sqlite3.connect(source)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM turn_events").fetchone() == (6,)


@pytest.mark.asyncio
@pytest.mark.parametrize("old_schema", [False, True])
async def test_exported_old_conversation_database_drops_log_lines(account, old_schema):
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.workspace.data_migration import export_data, export_path

    source = get_account_path_service().workspace_root / "chat_history.db"
    if old_schema:
        with closing(sqlite3.connect(source)) as conn, conn:
            conn.execute("CREATE TABLE messages (id INTEGER, content TEXT)")
            conn.execute("INSERT INTO messages VALUES (1, 'kept')")
    else:
        await _old_turn(SQLiteSessionStore(source))
    before = source.read_bytes()

    exported = export_data("", ["historical_chat"])

    with zipfile.ZipFile(export_path(exported["id"])) as archive:
        data = archive.read("historical_chat/chat_history.db")
        manifest = json.loads(archive.read("manifest.json"))
    assert SECRET.encode() not in data
    assert (b"kept" if old_schema else b"Retrieving") in data
    digest = manifest["sha256"]["historical_chat"]["chat_history.db"]
    assert digest == hashlib.sha256(data).hexdigest()
    assert source.read_bytes() == before
