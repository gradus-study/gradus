# Modified by the Gradus project, 2026.
"""Real-store tests for workspace boundaries and asynchronous scope capture."""

from __future__ import annotations

import pytest

from deeptutor.multi_user.paths import get_account_path_service, user_context
from deeptutor.services.path_service import get_path_service
from deeptutor.services.workspace import WorkspaceError
from deeptutor.services.workspace.context import (
    current_workspace_id,
    resolve_workspace_scope,
    workspace_context,
)


@pytest.fixture
def account(tmp_path, monkeypatch, make_user):
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    user = make_user("scope-test", username="test", role="admin")
    with user_context(user):
        get_account_path_service().ensure_all_directories()
        yield get_account_path_service()


def test_explicit_workspace_scope_is_rejected(account):
    from deeptutor.services.workspace.context import (
        install_workspace_scope,
        resolve_workspace_scope,
    )

    with pytest.raises(WorkspaceError, match="no longer supported"):
        resolve_workspace_scope("ws_legacy")
    with pytest.raises(WorkspaceError, match="no longer supported"):
        install_workspace_scope("ws_legacy")
    with pytest.raises(WorkspaceError, match="no longer supported"):
        with workspace_context("ws_legacy"):
            pass


def test_default_scope_keeps_account_paths_and_empty_workspace_id(account):
    from deeptutor.learning.storage import LearningStore

    base = get_account_path_service()
    with workspace_context():
        assert current_workspace_id() == ""
        assert get_path_service().get_settings_dir() == base.get_settings_dir()
        assert get_path_service().get_chat_history_db() == base.get_chat_history_db()
        assert str(LearningStore().event_scope).startswith(
            str(base.get_workspace_dir() / "learning")
        )


def test_default_scope_is_the_only_resolvable_scope(account):
    scope = resolve_workspace_scope()
    assert scope.workspace_id == ""
    assert scope.content_root == account.get_workspace_dir()
    with pytest.raises(WorkspaceError, match="no longer supported"):
        resolve_workspace_scope("ws_missing")


def test_scoped_path_service_rejects_an_explicit_scope_after_account_validation(account):
    from deeptutor.services.path_service import PathService
    from deeptutor.services.workspace import context

    scope = context.WorkspaceScope("retired", account.workspace_root, account.get_workspace_dir())
    token = context._scope.set(scope)
    try:
        with pytest.raises(WorkspaceError, match="no longer supported"):
            context.scoped_path_service(PathService(workspace_root=account.workspace_root))
    finally:
        context._scope.reset(token)


def test_default_scope_does_not_consult_registration(account, monkeypatch):
    from deeptutor.services.workspace import ContentWorkspaceService
    from deeptutor.services.workspace.resources import current_resources, turn_resource_selection

    def unavailable(*args, **kwargs):
        raise AssertionError("Default scope must not consult workspace registration")

    monkeypatch.setattr(ContentWorkspaceService, "_catalog", unavailable)
    monkeypatch.setattr(ContentWorkspaceService, "assert_available", unavailable)
    with workspace_context() as scope:
        assert scope.content_root == account.get_workspace_dir()
        with turn_resource_selection(skills=["selected"], mcp=["one-server"]):
            resources = current_resources()
            assert resources.skills == ["selected"]
            assert resources.mcp == ["one-server"]
            assert resources.knowledge_bases is None


@pytest.mark.asyncio
async def test_default_scope_preserves_attachment_conversation_and_account_isolation(
    account, make_user
):
    from deeptutor.services.rag.attachment_store import get_attachment_store

    with workspace_context():
        store = get_attachment_store()
        await store.put(
            session_id="chat-one", attachment_id="file-one", filename="notes.txt", data=b"private"
        )
        path = store.resolve_path(
            session_id="chat-one", attachment_id="file-one", filename="notes.txt"
        )
        assert path is not None and path.read_bytes() == b"private"
        assert store.resolve_path(
            session_id="chat-two", attachment_id="file-one", filename="notes.txt"
        ) is None
        other = make_user("other-account")
        with user_context(other):
            assert get_path_service().get_workspace_dir() != account.get_workspace_dir()
            assert get_attachment_store().resolve_path(
                session_id="chat-one", attachment_id="file-one", filename="notes.txt"
            ) is None
        assert get_path_service().get_workspace_dir() == account.get_workspace_dir()
        assert path.read_bytes() == b"private"


@pytest.mark.parametrize("value", [None, "", " "])
def test_default_turn_request_is_allowed(value):
    from deeptutor.core.turn_request import TurnRequest

    assert TurnRequest(content="hello", workspace_id=value).workspace_id == value


def test_explicit_turn_request_is_rejected():
    from pydantic import ValidationError

    from deeptutor.core.turn_request import TurnRequest

    with pytest.raises(ValidationError, match="no longer supported"):
        TurnRequest(content="hello", workspace_id="ws_legacy")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("/files/a?dt_workspace=old&workspace=old&download=1#page=2",
         "/files/a?download=1#page=2"),
        ("/files/a?tag=one&tag=two", "/files/a?tag=one&tag=two"),
        ("https://outside.invalid/a?workspace=signed", "https://outside.invalid/a?workspace=signed"),
    ],
)
def test_file_urls_keep_other_parameters_without_workspace_selection(source, expected):
    from deeptutor.services.workspace.context import workspace_url

    assert workspace_url(source) == expected
