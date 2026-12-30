"""Composition, explicit background scope and transfer entry points."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, ContextVar
from pathlib import Path
import shutil
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from deeptutor.access.account import account_context, current_principal, registered_users
from deeptutor.learning.storage import LearningStore
from deeptutor.services.mcp.session_state import delete_loaded_tools
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag import search_attachment_chunks
from deeptutor.services.session import get_session_store
from deeptutor.services.session.attachments import (
    get_attachment_store,
    resolve_attachment_original,
)
from deeptutor.services.session.deletion_lifecycle import (
    SessionDeletionLifecycle,
    compose_session_deletions,
)
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import SessionDeleted, SessionEvent
from deeptutor.services.session.ports import transfer_sessions
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.workspace.context import current_workspace_id, workspace_context
from tests._support.conversation_files import Conversation, pdf_of
from tests._support.lessons import Course, Pages
from tests.services.workspace.test_data_scope import account as account

pytestmark = pytest.mark.usefixtures("library_search")

DAY = 86400


def recorded_deletions(store: SQLiteSessionStore) -> tuple[SessionDeleted, ...]:
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT event_id, user_id, workspace_id, session_id, occurred_at "
            "FROM session_deletion_outbox ORDER BY sequence"
        ).fetchall()
    return tuple(SessionDeleted(*row) for row in rows)


def test_loaded_tool_cleanup_ignores_empty_ids_and_unavailable_filesystem(account, monkeypatch):
    delete_loaded_tools("")

    def fail_unlink(_path, *, missing_ok=False):
        raise OSError("filesystem unavailable")

    monkeypatch.setattr(Path, "unlink", fail_unlink)
    delete_loaded_tools("session")


@pytest.mark.asyncio
async def test_loaded_tools_are_forgotten_by_ordinary_delete_and_purge(account, modules):
    from deeptutor.services.mcp.session_state import load_loaded_tools, record_loaded_tools

    # The tool state belongs to no module, so this works without any of them.
    for module in ("mastery", "co-writer", "knowledge"):
        modules("disable", module)
    store = get_session_store()
    for session_id in ("ordinary", "purged"):
        await store.create_session(session_id=session_id)
        record_loaded_tools(session_id, {"search_web"})
        assert load_loaded_tools(session_id) == {"search_web"}
    assert await store.delete_session("ordinary")
    with store._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='purged'")
    assert await store.hard_delete_session("purged")
    assert load_loaded_tools("ordinary") == load_loaded_tools("purged") == set()


def account_id() -> str:
    return current_principal().user_id


async def conversation(session_id: str, store: SQLiteSessionStore | None = None) -> None:
    """A conversation with a file, and with a scratch path that only it can see."""
    await (store or get_session_store()).create_session(session_id=session_id)
    await get_attachment_store().put(
        session_id=session_id,
        attachment_id=f"doc-{session_id}-{current_workspace_id() or 'general'}",
        filename="notes.txt",
        data=b"notes",
    )
    LearningStore().bind_session(f"scratch-{session_id}", session_id, owns_path=True)


def remains(session_id: str) -> tuple[bool, bool]:
    """Whether the learning records and the file of the conversation are still there."""
    return (
        LearningStore().exists(f"scratch-{session_id}"),
        resolve_attachment_original(
            session_id,
            f"doc-{session_id}-{current_workspace_id() or 'general'}",
            "notes.txt",
        )
        is not None,
    )


class Removals:
    """The disk removes folders, and each removal is noted with what ``note`` returns there."""

    def __init__(self, monkeypatch, note) -> None:
        self.notes: list = []
        remove = shutil.rmtree

        def rmtree(path, *args, **options):
            self.notes.append(note())
            return remove(path, *args, **options)

        monkeypatch.setattr(shutil, "rmtree", rmtree)


def test_store_access_only_binds_consumers(account, monkeypatch):
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.session import get_session_store

    records = LearningStore()
    records.bind_session("scratch", "not-in-transcript", owns_path=True)

    # Every request opens the store, so a single one of these calls would be work on each request.
    def unexpected(*_args, **_kwargs):
        pytest.fail("Store access must not perform deletion maintenance or open consumers")

    monkeypatch.setattr(SessionDeletionLifecycle, "maintain", unexpected)
    monkeypatch.setattr("deeptutor.learning.service.session_deletion_consumer", unexpected)
    monkeypatch.setattr("deeptutor.services.rag.attachment_store.get_attachment_store", unexpected)
    store = get_session_store()
    monkeypatch.setattr(store.deletions, "reconcile", unexpected)
    assert get_session_store() is store
    assert records.exists("scratch")
    assert store.deletions.reconciled_at(subscriber_id="academic") is None


def test_maintenance_honours_persisted_per_consumer_reconciliation(account, monkeypatch):
    from deeptutor.services.session import deletion_lifecycle
    from deeptutor.services.session.deletion_outbox import SQLiteSessionDeletionOutbox

    now = [1_700_000_000.0]
    monkeypatch.setattr(deletion_lifecycle, "time", SimpleNamespace(time=lambda: now[0]))
    path = get_path_service().get_chat_history_db()
    scans = []
    original = SQLiteSessionDeletionOutbox.reconcile

    # An empty scan leaves no other trace that tells the consumers apart.
    def reconcile(outbox, *, subscriber_id, **options):
        scans.append(subscriber_id)
        return original(outbox, subscriber_id=subscriber_id, **options)

    monkeypatch.setattr(SQLiteSessionDeletionOutbox, "reconcile", reconcile)
    initial = compose_session_deletions(SQLiteSessionStore(path))
    initial.outbox._clock = lambda: now[0]
    initial.maintain()
    assert scans == ["academic", "attachments", "loaded-tools", "attachment-parses"]
    scans.clear()
    restarted = compose_session_deletions(SQLiteSessionStore(path))
    restarted.outbox._clock = lambda: now[0]
    restarted.maintain()
    assert scans == []
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE session_deletion_consumers SET reconciled_at=reconciled_at-? "
            "WHERE subscriber_id='academic'",
            (DAY + 1,),
        )
    conn.close()
    restarted.maintain()
    assert scans == ["academic"]
    scans.clear()
    now[0] += DAY + 1
    restarted.maintain()
    assert scans == ["academic", "attachments", "loaded-tools", "attachment-parses"]


@pytest.mark.asyncio
async def test_reenable_reconciliation_waits_for_maintenance(account, modules):
    store = get_session_store()
    await conversation("deleted-while-disabled")
    modules("disable", "mastery")
    assert await store.delete_session("deleted-while-disabled")
    assert remains("deleted-while-disabled") == (True, False)
    modules("enable", "mastery")
    await conversation("next")
    assert await store.delete_session("next")
    # Delivery cannot run a full scan on a write either.
    assert remains("deleted-while-disabled") == (True, False)
    assert store.deletions.reconciled_at(subscriber_id="academic") is None
    store.deletion_lifecycle.maintain()
    assert remains("deleted-while-disabled") == remains("next") == (False, False)
    assert store.deletions.pending(subscriber_id="academic") == ()


@pytest.mark.asyncio
async def test_periodic_maintenance_reconciles_references_after_retention(account, modules):
    """The deletion itself is no longer kept when the modules that missed it come back."""
    store = get_session_store()
    await conversation("s")
    file = Conversation(account_id(), "s", "turn")
    await file.send_file(
        "long.pdf", pdf_of(["The window is one period long."] * 21), file_id="long"
    )
    assert search_attachment_chunks("s", "period") != []
    for module in ("mastery", "co-writer", "knowledge"):
        modules("disable", module)
    assert await store.delete_session("s")
    assert remains("s") == (True, False)
    assert store.deletions.prune(before="9999") == 1
    assert recorded_deletions(store) == ()
    modules("enable", "mastery")
    assert file.record("long") is not None
    store.deletion_lifecycle.maintain()
    assert remains("s") == (False, False)
    assert file.record("long") is None
    assert search_attachment_chunks("s", "period") == []


@pytest.mark.asyncio
async def test_maintenance_removes_files_without_a_conversation(account):
    files = get_attachment_store()
    for owner in ("lost", "question-notebook-1"):
        await files.put(
            session_id=owner,
            attachment_id=f"doc-{owner}-{current_workspace_id() or 'general'}",
            filename="notes.txt",
            data=b"notes",
        )
    await conversation("live")
    get_session_store().deletion_lifecycle.maintain()
    assert remains("lost") == (False, False)
    assert remains("live") == (True, True)
    # Pictures in the question notebook belong to no conversation.
    assert remains("question-notebook-1") == (False, True)


@pytest.mark.asyncio
async def test_background_delivery_uses_captured_workspace_and_account(account, monkeypatch):
    workspaces = [account.create_workspace(name)["workspace_id"] for name in ("one", "two")]
    request_state = ContextVar("unrelated_request_state", default="worker-default")
    token = request_state.set("expired-request")
    removals = Removals(monkeypatch, request_state.get)
    for workspace_id in workspaces:
        with workspace_context(workspace_id):
            await conversation("same")
    with workspace_context(workspaces[0]):
        store = get_session_store()
    request_state.reset(token)
    # The worker knows nothing of the request, on Python versions whose threads inherit it too.
    with ThreadPoolExecutor(max_workers=1) as executor:
        deletion = executor.submit(Context().run, store._delete_session_sync, "same")
        assert deletion.result(timeout=10)
    assert removals.notes == []
    with workspace_context(workspaces[0]):
        assert remains("same") == (False, False)
    with workspace_context(workspaces[1]):
        assert remains("same") == (True, True)
        assert await get_session_store().get_session("same") is not None


async def crash_after_deletion(session_id: str) -> SQLiteSessionStore:
    """The server ends between a deletion and its delivery: nobody listened yet."""
    store = SQLiteSessionStore(get_path_service().get_chat_history_db())
    await conversation(session_id, store)
    assert await store.delete_session(session_id)
    assert remains(session_id) == (True, True)
    return store


def delivered(store: SQLiteSessionStore) -> dict[str, int]:
    with sqlite3.connect(store.db_path) as conn:
        rows = conn.execute(
            "SELECT subscriber_id, acknowledged FROM session_deletion_delivery WHERE user_id=?"
            " AND workspace_id=?",
            (store.deletions.scope.user_id, store.deletions.scope.workspace_id),
        ).fetchall()
    conn.close()
    return dict(rows)


@pytest.mark.asyncio
async def test_startup_maintenance_delivers_pending_deletions(account, monkeypatch, make_user):
    from deeptutor.app.container import ApplicationContainer
    from deeptutor.services.workspace import get_content_workspace_service

    make_user("second")
    assert {"scope-test", "second"} <= {user.id for user in registered_users()}
    crashed = []
    for user_id in ("scope-test", "second"):
        with account_context(user_id):
            other = get_content_workspace_service().create_workspace("other")["workspace_id"]
            for workspace_id in ("", other):
                with workspace_context(workspace_id):
                    # Two administrators share their files, so the names must differ.
                    session_id = f"{user_id}-s"
                    crashed.append(
                        (user_id, workspace_id, session_id, await crash_after_deletion(session_id))
                    )
    removals = Removals(monkeypatch, threading.get_ident)

    await ApplicationContainer.build().recover_once(deletions_only=True)

    assert len(removals.notes) == 0
    # The server answers other requests meanwhile.
    assert threading.get_ident() not in removals.notes
    for user_id, workspace_id, session_id, store in crashed:
        with account_context(user_id), workspace_context(workspace_id):
            assert remains(session_id) == (False, False)
        assert delivered(store) == {
            "academic": 1,
            "attachments": 1,
            "attachment-parses": 1,
            "loaded-tools": 1,
        }


def test_transfer_records_source_event_after_verified_destination(tmp_path):
    source = SQLiteSessionStore(tmp_path / "source.db")
    destination = SQLiteSessionStore(tmp_path / "destination.db")
    source._create_session_sync(session_id="s")
    observed = []

    def cleanup(event):
        assert source._get_session_sync("s") is None
        assert destination._get_session_sync("s") is not None
        observed.append(event)

    source.deletions.registry.subscribe(SessionEvent.deleted, cleanup, subscriber_id="academic")
    source.deletions.set_consumer_enabled(subscriber_id="academic", enabled=True)
    assert (
        transfer_sessions(
            source.db_path, destination.db_path, ["s"], "target", deletions=source.deletions
        )
        == 1
    )
    assert len(observed) == 1
    assert observed[0].workspace_id == source.deletions.scope.workspace_id
    assert recorded_deletions(destination) == ()


@pytest.mark.asyncio
async def test_application_startup_runs_deletion_maintenance_before_return(account):
    from deeptutor.app.container import ApplicationContainer

    await crash_after_deletion("deleted")
    store = get_session_store()
    await store.create_session(session_id="interrupted")
    turn = await store.create_turn("interrupted")
    container = ApplicationContainer.build()

    await container.run_startup_data_migrations()

    assert remains("deleted") == (False, False)
    # Turns of the last process are recovered later, by the one worker that leads.
    assert (await store.get_turn(turn["id"]))["status"] == "running"
    await container.recover_once()
    assert (await store.get_turn(turn["id"]))["status"] == "failed"


#: The database refuses one step of opening a conversation about a course.
FAILURES = {
    "preferences": (
        "sessions",
        "CREATE TRIGGER refused BEFORE UPDATE OF preferences_json ON sessions"
        " BEGIN SELECT RAISE(IGNORE); END",
        RuntimeError,
        "could not be prepared",
    ),
    "binding": (
        "learning",
        "CREATE TRIGGER refused BEFORE INSERT ON tm_session_courses"
        " BEGIN SELECT RAISE(ABORT, 'no room for the binding'); END",
        sqlite3.IntegrityError,
        "no room for the binding",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_phase", ["preferences", "binding"])
async def test_course_binding_rollback_uses_the_deletion_event(account, failure_phase):
    course = await Course.create(Pages(account_id()), "Signals", ["point"])
    database, trigger, error, message = FAILURES[failure_phase]
    store = get_session_store()
    path = store.db_path if database == "sessions" else LearningStore().db_path
    with sqlite3.connect(path) as conn:
        conn.execute(trigger)
    conn.close()

    with pytest.raises(error, match=message):
        await course.conversation()

    [event] = recorded_deletions(store)
    assert await store.list_sessions() == []
    assert delivered(store) == {
        "academic": 1,
        "attachments": 1,
        "attachment-parses": 1,
        "loaded-tools": 1,
    }
    assert store.deletions.pending(subscriber_id="academic") == ()


def test_registry_rejects_conflicting_registration_and_foreign_payload(tmp_path):
    store = SQLiteSessionStore(tmp_path / "store.db")
    registry = store.deletions.registry
    seen = []
    registry.subscribe(SessionEvent.deleted, seen.append, subscriber_id="one")
    registry.subscribe(SessionEvent.deleted, seen.append, subscriber_id="one")
    with pytest.raises(ValueError, match="Conflicting"):
        registry.subscribe(SessionEvent.deleted, lambda _e: None, subscriber_id="one")
    registry.dispatch(SessionEvent.deleted, deleted_event(registry.scope, "s"), subscriber_id="one")
    assert len(seen) == 1
