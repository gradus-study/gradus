# Modified by the Gradus project, 2026.
"""Real-store tests for workspace boundaries and asynchronous scope capture."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.multi_user.paths import get_account_path_service, user_context
from deeptutor.services.path_service import get_path_service
from deeptutor.services.workspace import ContentWorkspaceService, WorkspaceError
from deeptutor.services.workspace.context import workspace_context


@pytest.fixture
def account(tmp_path, monkeypatch, make_user):
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    user = make_user("scope-test", username="test", role="admin")
    with user_context(user):
        get_account_path_service().ensure_all_directories()
        yield ContentWorkspaceService()


def test_feature_paths_and_cache_identity_are_isolated_but_settings_are_global(account):
    from deeptutor.learning.storage import LearningStore

    base = get_account_path_service()
    a, b = account.create_workspace("A"), account.create_workspace("B")
    seen = []
    for wid in ("", a["workspace_id"], b["workspace_id"]):
        with workspace_context(wid):
            paths = get_path_service()
            assert paths.get_settings_dir() == base.get_settings_dir()
            assert account._catalog_file() == base.get_runtime_state_dir() / "workspaces.sqlite3"
            seen.append(
                (
                    paths.get_chat_history_db(),
                    LearningStore().event_scope,
                )
            )
    assert len({row[0] for row in seen}) == 3
    assert len({row[1] for row in seen}) == 3
    assert seen[0][0] == base.get_chat_history_db()


@pytest.mark.asyncio
async def test_sessions_and_turns_are_not_accessible_from_other_workspaces(account):
    from deeptutor.services.session import get_sqlite_session_store

    a = account.create_workspace("A")["workspace_id"]
    with workspace_context(a):
        store = get_sqlite_session_store()
        session = await store.create_session()
        turn = await store.create_turn(session["id"])
        await store.add_message(session["id"], "user", "private")
        assert session["preferences"]["workspace_id"] == a
    with workspace_context():
        other = get_sqlite_session_store()
        assert await other.get_session(session["id"]) is None
        assert await other.get_turn(turn["id"]) is None
        assert await other.get_messages(session["id"]) == []


@pytest.mark.asyncio
async def test_chat_attachment_originals_are_evidence_owned_across_workspaces(account):
    from deeptutor.services.rag.attachment_catalog import catalog_root
    from deeptutor.services.rag.attachment_store import get_attachment_store

    selected = account.create_workspace("Selected")["workspace_id"]
    locations = []
    for index, workspace_id in enumerate(("", selected)):
        with workspace_context(workspace_id):
            store = get_attachment_store()
            assert store.root == catalog_root() / "originals"
            await store.put(
                session_id="chat-one",
                attachment_id=f"new-{index}",
                filename="current-notes.txt",
                data=b"current attachment",
            )
            original = store.resolve_path(
                session_id="chat-one",
                attachment_id=f"new-{index}",
                filename="current-notes.txt",
            )
            assert original is not None and original.read_bytes() == b"current attachment"
            locations.append(original)
    assert locations[0] != locations[1]
    assert all(path.parent.parent == catalog_root() / "originals" for path in locations)


@pytest.mark.asyncio
async def test_background_task_and_thread_keep_original_workspace(account):
    a, b = account.create_workspace("A"), account.create_workspace("B")
    ready = asyncio.Event()

    async def work():
        await ready.wait()
        path = await asyncio.to_thread(lambda: get_path_service().get_co_writer_dir())
        path.mkdir(parents=True, exist_ok=True)
        (path / "finished.txt").write_text("A")
        return path

    with workspace_context(a["workspace_id"]):
        task = asyncio.create_task(work())
    with workspace_context(b["workspace_id"]):
        ready.set()
        original = await task
        assert original != get_path_service().get_co_writer_dir()
        assert not (get_path_service().get_co_writer_dir() / "finished.txt").exists()


def test_invalid_scope_never_falls_back_to_default(account, make_user):
    with pytest.raises(WorkspaceError):
        with workspace_context("ws_missing"):
            pass
    with pytest.raises(WorkspaceError):
        with workspace_context(account.system_binding().workspace_id):
            pass
    row = account.create_workspace("A")
    with workspace_context(row["workspace_id"]):
        other = make_user("other")
        with user_context(other):
            assert get_path_service().workspace_root == other.scope.root
        assert get_path_service().scope.workspace_id == row["workspace_id"]
