"""Composition, explicit background scope and transfer entry points."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
import threading
from types import SimpleNamespace

import pytest

from deeptutor.services.session.deletion_lifecycle import (
    SessionDeletionLifecycle,
    compose_session_deletions,
)
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import SessionEvent
from deeptutor.services.session.ports import transfer_sessions
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.services.workspace.test_data_scope import account as account


def test_store_access_only_binds_consumers(account, monkeypatch):
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.session import get_session_store

    records = LearningStore()
    records.bind_session("scratch", "not-in-transcript", owns_path=True)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Store access must not perform deletion maintenance or open consumers")

    monkeypatch.setattr(SessionDeletionLifecycle, "maintain", unexpected)
    monkeypatch.setattr("deeptutor.learning.service.session_deletion_consumer", unexpected)
    monkeypatch.setattr("deeptutor.services.task_board.get_task_board_store", unexpected)
    monkeypatch.setattr(
        "deeptutor.services.storage.attachment_store.get_attachment_store", unexpected
    )
    store = get_session_store()
    monkeypatch.setattr(store.deletions, "reconcile", unexpected)
    assert get_session_store() is store
    assert records.exists("scratch")
    assert store.deletions.reconciled_at(subscriber_id="academic") is None


def test_maintenance_honours_persisted_per_consumer_reconciliation(account, monkeypatch):
    from deeptutor.services.path_service import get_path_service
    import deeptutor.services.session.deletion_lifecycle as lifecycle_module

    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda _name: True)
    path = get_path_service().get_chat_history_db()
    first = compose_session_deletions(SQLiteSessionStore(path))
    scans = []

    def reconcile(outbox, *, subscriber_id, **_kwargs):
        scans.append(subscriber_id)
        # Use the real outbox reconciliation with detached empty reference pages.
        return original(outbox, subscriber_id=subscriber_id)

    from deeptutor.services.session.deletion_outbox import SQLiteSessionDeletionOutbox

    original = SQLiteSessionDeletionOutbox.reconcile
    monkeypatch.setattr(SQLiteSessionDeletionOutbox, "reconcile", reconcile)
    for subscriber_id, consumer in first.registry.consumers():
        first.registry._consumers[subscriber_id] = replace(consumer, references=lambda *_args: ())
    first.maintain()
    assert scans == ["academic", "attachments", "attachment-parses", "task-board"]
    scans.clear()
    restarted = compose_session_deletions(SQLiteSessionStore(path))
    for subscriber_id, consumer in restarted.registry.consumers():
        restarted.registry._consumers[subscriber_id] = replace(
            consumer, references=lambda *_args: ()
        )
    restarted.maintain()
    assert scans == []
    with restarted.outbox._owner_connection() as conn:
        conn.execute(
            "UPDATE session_deletion_consumers SET reconciled_at=reconciled_at-86401 "
            "WHERE subscriber_id='academic'"
        )
    restarted.maintain()
    assert scans == ["academic"]
    scans.clear()
    now = lifecycle_module.time.time()
    monkeypatch.setattr(lifecycle_module.time, "time", lambda: now + 86401)
    restarted.maintain()
    assert scans == ["academic", "attachments", "attachment-parses", "task-board"]


def test_reenable_reconciliation_waits_for_maintenance(account, monkeypatch):
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.path_service import get_path_service

    enabled = [False]
    monkeypatch.setattr(
        "deeptutor.modules.catalog.module_enabled", lambda name: name == "mastery" and enabled[0]
    )
    store = SQLiteSessionStore(get_path_service().get_chat_history_db())
    lifecycle = compose_session_deletions(store)
    records = LearningStore()
    store._create_session_sync(session_id="deleted-while-disabled")
    records.bind_session("scratch", "deleted-while-disabled", owns_path=True)
    store._delete_session_sync("deleted-while-disabled")
    enabled[0] = True
    store._create_session_sync(session_id="next")
    store._delete_session_sync("next")
    assert records.exists("scratch")  # delivery cannot run a full scan on a write either
    assert store.deletions.reconciled_at(subscriber_id="academic") is None
    lifecycle.maintain()
    assert not records.exists("scratch")
    assert store.deletions.pending(subscriber_id="academic") == ()


def test_background_delivery_uses_captured_workspace_and_account(account, monkeypatch):
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.workspace.context import workspace_context

    workspaces = [account.create_workspace(name)["workspace_id"] for name in ("one", "two")]
    stores, learning = [], []
    request_state = ContextVar("unrelated_request_state", default="worker-default")
    token = request_state.set("expired-request")
    observed = []
    original = SessionDeletionLifecycle._attachments

    def attachments(lifecycle, event):
        observed.append(request_state.get())
        original(lifecycle, event)

    monkeypatch.setattr(SessionDeletionLifecycle, "_attachments", attachments)
    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda name: name == "mastery")
    for workspace_id in workspaces:
        with workspace_context(workspace_id):
            store = SQLiteSessionStore(get_path_service().get_chat_history_db())
            compose_session_deletions(store)
            store._create_session_sync(session_id="same")
            records = LearningStore()
            records.bind_session("scratch", "same", owns_path=True)
            stores.append(store)
            learning.append(records)
    request_state.reset(token)
    # ThreadPoolExecutor.submit deliberately does not copy the request ContextVars.
    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(stores[0]._delete_session_sync, "same").result(timeout=10)
    assert not learning[0].exists("scratch")
    assert learning[1].exists("scratch")
    assert stores[1]._get_session_sync("same") is not None
    assert observed == ["worker-default"]


@pytest.mark.asyncio
async def test_startup_maintenance_delivers_pending_deletions(account, monkeypatch):
    from deeptutor.app.container import ApplicationContainer, StoreProvider
    from deeptutor.learning.storage import LearningStore
    from deeptutor.multi_user.models import UserScope
    from deeptutor.multi_user.paths import get_account_path_service, user_context
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.workspace.context import workspace_context
    from tests.account_fixtures import stored_user

    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda name: name == "mastery")
    root = get_account_path_service().workspace_root
    users = [
        stored_user("scope-test", "test", "admin", UserScope("admin", "scope-test", root)),
        stored_user("second", "second", "user", UserScope("user", "second", root / "second")),
    ]
    records_and_paths = []
    for user in users:
        with user_context(user):
            from deeptutor.services.workspace import get_content_workspace_service

            workspace_id = get_content_workspace_service().create_workspace("other")["workspace_id"]
            for wid in ("", workspace_id):
                with workspace_context(wid):
                    path = get_path_service().get_chat_history_db()
                    original = SQLiteSessionStore(path)
                    original._create_session_sync(session_id="s")
                    records = LearningStore()
                    records.bind_session("scratch", "s", owns_path=True)
                    original._delete_session_sync("s")  # no lifecycle before the simulated crash
                    records_and_paths.append((records, path, original.deletions.scope))
    container = object.__new__(ApplicationContainer)
    container.store_provider = StoreProvider()
    monkeypatch.setattr(container, "_local_users", lambda: users)
    thread_ids = []
    maintain = SessionDeletionLifecycle.maintain

    def observed_maintenance(lifecycle, **kwargs):
        thread_ids.append(threading.get_ident())
        return maintain(lifecycle, **kwargs)

    monkeypatch.setattr(SessionDeletionLifecycle, "maintain", observed_maintenance)
    await container.recover_once(deletions_only=True)
    assert len(thread_ids) == 4
    assert threading.get_ident() not in thread_ids
    for records, path, scope in records_and_paths:
        assert not records.exists("scratch")
        restarted = SQLiteSessionStore(path, session_scope=scope)
        with restarted._connect() as conn:
            assert (
                conn.execute(
                    "SELECT acknowledged FROM session_deletion_delivery WHERE subscriber_id='academic'"
                ).fetchone()[0]
                == 1
            )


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
    assert destination.deletions.deleted_sessions().items == ()


@pytest.mark.asyncio
async def test_application_startup_runs_deletion_maintenance_before_return(account, monkeypatch):
    from deeptutor.app.container import ApplicationContainer

    container = object.__new__(ApplicationContainer)
    calls = []

    async def no_migration():
        return []

    async def recovery(*, deletions_only=False):
        calls.append(deletions_only)

    container.migrate_all_legacy_chats = no_migration
    container.migrate_all_workspace_preferences = no_migration
    monkeypatch.setattr(container, "_local_users", lambda: [])
    monkeypatch.setattr(container, "recover_once", recovery)
    await container.run_startup_data_migrations()
    assert calls == [True]


def test_periodic_maintenance_reconciles_references_after_retention(account, monkeypatch):
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.path_service import get_path_service

    enabled = [False]
    monkeypatch.setattr(
        "deeptutor.modules.catalog.module_enabled", lambda name: name == "mastery" and enabled[0]
    )
    store = SQLiteSessionStore(get_path_service().get_chat_history_db())
    lifecycle = compose_session_deletions(store)
    store._create_session_sync(session_id="s")
    learning = LearningStore()
    learning.bind_session("scratch", "s", owns_path=True)
    store._delete_session_sync("s")
    assert learning.exists("scratch")
    store.deletions.prune(before="9999")
    enabled[0] = True
    lifecycle.maintain()
    assert not learning.exists("scratch")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_phase", ["preferences", "binding"])
async def test_course_binding_rollback_uses_the_deletion_event(account, monkeypatch, failure_phase):
    from deeptutor.learning.course_binding import CourseBindingService
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.path_service import get_path_service

    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda name: name == "mastery")
    store = SQLiteSessionStore(get_path_service().get_chat_history_db())
    compose_session_deletions(store)
    records = LearningStore()
    service = CourseBindingService()
    course = SimpleNamespace(
        status="active", path_status="final", course_id="course", path_id="path"
    )

    async def course_store():
        return SimpleNamespace(get_course=lambda _id: course)

    async def change_binding(*_args, **_kwargs):
        raise RuntimeError("binding failed")

    update = store.update_session_preferences

    async def preferences(sid, values, **kwargs):
        records.bind_session("scratch", sid, owns_path=True)
        return False if failure_phase == "preferences" else await update(sid, values, **kwargs)

    monkeypatch.setattr(service, "store", course_store)
    monkeypatch.setattr(service, "change_binding", change_binding)
    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: store)
    monkeypatch.setattr(store, "update_session_preferences", preferences)
    with pytest.raises(RuntimeError):
        await service.create_learning_session("course")
    events = store.deletions.deleted_sessions().items
    assert len(events) == 1
    assert store._get_session_sync(events[0].session_id) is None
    assert not records.exists("scratch")
    assert store.deletions.pending(subscriber_id="academic") == ()


def test_task_links_are_removed_only_by_purge(account, monkeypatch):
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.task_board import CreateCard, LinkTasks, get_task_board_store

    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda _name: False)
    store = SQLiteSessionStore(get_path_service().get_chat_history_db())
    compose_session_deletions(store)
    board = get_task_board_store(migrate_legacy=False)
    card = board.create(CreateCard(title="Retained task")).cards[0]
    for sid in ("ordinary", "purged"):
        store._create_session_sync(session_id=sid)
        board.link_tasks(sid, LinkTasks(task_ids=[card.id]))
    store._delete_session_sync("ordinary")
    store._soft_delete_session_sync("purged")
    store._hard_delete_session_sync("purged")
    assert {link.session_id for link in board.read().session_links} == {"ordinary"}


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
