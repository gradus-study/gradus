# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

import deeptutor.services.session as session_package
import deeptutor.services.session.turn_runtime as turn_runtime_module
from tests.account_fixtures import stored_user
from tests.services.workspace.test_data_scope import account as account


@pytest.mark.asyncio
async def test_scoped_async_reader_batches_session_summaries(account, monkeypatch):
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.session.reader_factory import AccountSessionReaderFactory
    from deeptutor.services.session.sqlite_reader import SQLiteSessionReader

    store = session_package.get_sqlite_session_store()
    await store.create_session(session_id="first")
    await store.create_session(session_id="second")
    await store.add_message("first", "user", "batch preview")
    reader = AccountSessionReaderFactory(account=get_account_path_service()).reader("")

    with patch.object(
        SQLiteSessionReader,
        "get_session_summaries",
        autospec=True,
        side_effect=SQLiteSessionReader.get_session_summaries,
    ) as batch:
        rows = await reader.get_session_summaries(("first", "missing", "second", "first"))
    batch.assert_called_once()
    assert batch.call_args.args[1] == ("first", "missing", "second", "first")

    assert len(rows) == 2
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {"first", "second"}
    assert by_id["first"]["message_count"] == 1
    assert by_id["first"]["last_message"] == "batch preview"
    assert by_id["second"]["message_count"] == 0
    assert await reader.get_session_summaries(()) == ()
    with pytest.raises(ValueError, match="1..1000"):
        await reader.get_session_summaries(("first",) * 1001)


@pytest.mark.asyncio
async def test_batch_summary_missing_file_is_not_a_missing_session(account):
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.session.ports import session_source_reader
    from deeptutor.services.session.reader_factory import AccountSessionReaderFactory

    store = session_package.get_sqlite_session_store()
    await store.create_session(session_id="existing")
    await store.begin_turn("existing", turn_id="existing-turn")
    await store.add_message("existing", "user", "Synthetic source question")
    reader = AccountSessionReaderFactory(account=get_account_path_service()).reader("")
    strict = session_source_reader()
    assert await reader.get_session_summaries(("missing",)) == ()
    assert await strict.get_session_summaries(("missing",)) == ()
    queries = {
        "get_session_summaries": ("existing",),
        "get_messages_for_context": "existing",
        "get_messages": "existing",
        "get_turn": "existing-turn",
    }
    path = Path(store.db_path)
    saved = path.with_suffix(".temporarily-offline")
    path.rename(saved)
    try:
        assert await reader.get_session_summaries(()) == ()
        assert await strict.get_session_summaries(()) == ()
        for method, argument in queries.items():
            assert await getattr(reader, method)(argument) == (None if method == "get_turn" else ())
            with pytest.raises(sqlite3.OperationalError):
                await getattr(strict, method)(argument)
        assert not path.exists()
    finally:
        saved.rename(path)
    assert [row["id"] for row in await reader.get_session_summaries(("existing",))] == ["existing"]
    for method, argument in queries.items():
        assert await getattr(strict, method)(argument)


@pytest.mark.asyncio
async def test_cold_source_reader_missing_database_never_initializes_store(account):
    from deeptutor.services.session.ports import session_source_reader
    from deeptutor.services.session.sqlite_store import _instances

    path = account.get_chat_history_db()
    assert not path.exists()
    cached = set(_instances)
    reader = session_source_reader()
    for method, argument in {
        "get_session_summaries": ("existing",),
        "get_messages_for_context": "existing",
        "get_messages": "existing",
        "get_turn": "existing-turn",
    }.items():
        with pytest.raises(sqlite3.OperationalError):
            await getattr(reader, method)(argument)
    assert not path.exists()
    assert set(_instances) == cached


@pytest.mark.asyncio
@pytest.mark.parametrize("source_verification", [False, True])
async def test_injected_reader_factory_restores_captured_user_and_workspace(
    account, tmp_path, monkeypatch, source_verification
):
    from deeptutor.access.account import current_principal
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.multi_user.paths import get_account_path_service, user_context
    from deeptutor.services.session.reader_factory import AccountSessionReaderFactory
    from deeptutor.services.workspace.context import get_workspace_scope

    factory = AccountSessionReaderFactory(
        account=get_account_path_service(), source_verification=source_verification
    )
    store = session_package.get_session_store()
    await store.create_session(session_id="private", title="Captured session")
    sync_reader = factory.sync_reader("")
    reader = factory.reader("")
    assert sync_reader.get_session("private")["title"] == "Captured session"
    assert (await reader.get_session("private"))["title"] == "Captured session"
    assert get_workspace_scope() is None

    other = stored_user("other", "other", "user", UserScope("user", "other", tmp_path / "other"))
    with user_context(other):
        await session_package.get_session_store().create_session(
            session_id="private", title="Other account"
        )
        assert sync_reader.get_session("private")["title"] == "Captured session"
        assert (await reader.get_session("private"))["title"] == "Captured session"
        assert (await reader.get_session_summaries(("private",)))[0]["title"] == "Captured session"
        assert current_principal().user_id == other.id
        assert get_workspace_scope() is None


def test_injected_reader_factory_rejects_missing_workspace_binding(account, monkeypatch):
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.session.reader_factory import AccountSessionReaderFactory
    factory = AccountSessionReaderFactory(account=get_account_path_service())
    with pytest.raises(ValueError, match="Explicit content workspaces are no longer supported"):
        factory.reader("ws_missing")


def test_foreign_explicit_path_does_not_poison_learner_cache(account, tmp_path, monkeypatch):
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.multi_user.paths import user_context
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.session.events import SessionScope

    learner_paths = get_path_service()
    other = stored_user(
        "other",
        "other",
        "user",
        UserScope("user", "other", tmp_path / "other"),
    )
    with user_context(other):
        foreign = session_package.get_sqlite_session_store_for(learner_paths)
    learner = session_package.get_session_store()
    assert learner is not foreign
    assert learner.deletions.scope == SessionScope("scope-test", "")
    assert session_package.get_session_store() is learner
    with user_context(other):
        explicit = session_package.get_sqlite_session_store_for(
            learner_paths, session_scope=SessionScope("scope-test", "")
        )
    assert explicit is learner


def test_sqlite_cache_is_keyed_by_session_scope(account, tmp_path, monkeypatch):
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.multi_user.paths import user_context
    from deeptutor.services.path_service import PathService
    from deeptutor.services.session import sqlite_store
    from deeptutor.services.session.events import SessionScope

    paths = PathService(tmp_path / "shared-path")
    monkeypatch.setattr(sqlite_store, "get_path_service", lambda: paths)
    first = session_package.get_sqlite_session_store()
    other = stored_user("other", "other", "user", UserScope("user", "other", tmp_path / "other"))
    with user_context(other):
        second = session_package.get_sqlite_session_store()
        assert session_package.get_sqlite_session_store() is second
    assert first is not second
    assert first.db_path == second.db_path
    assert first.deletions.scope == SessionScope("scope-test", "")
    assert second.deletions.scope == SessionScope("other", "")
    assert session_package.get_sqlite_session_store() is first


def test_sqlite_store_and_runtime_factories_are_stable(
    monkeypatch,
) -> None:
    """One SQLite scope must resolve to one process-local runtime."""

    turn_runtime_module._runtime_instances.clear()

    first_store = session_package.get_session_store()
    second_store = session_package.get_session_store()
    first_runtime = turn_runtime_module.get_turn_runtime_manager()
    second_runtime = turn_runtime_module.get_turn_runtime_manager()

    assert first_store is second_store
    assert first_runtime is second_runtime
    assert first_runtime.store is first_store
    assert len(turn_runtime_module._runtime_instances) == 1
