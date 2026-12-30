# MIT-licensed project file (not derived from DeepTutor sources).
"""The startup sweep finds every library that the app can serve."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.multi_user.paths import get_current_path_service, user_context
from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild
from deeptutor.services.workspace import WorkspaceError
from deeptutor.services.workspace.context import workspace_context


@pytest.fixture
def admin_root(explicit_account, mu_isolated_root, monkeypatch) -> Path:
    """The storage of the administrator, without settings from outside the test."""
    from deeptutor.multi_user import paths

    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", raising=False)
    return paths.ADMIN_WORKSPACE_ROOT


def _found() -> set[tuple[str, Path]]:
    return {
        (resource.name, Path(resource.base_dir))
        for resource in BookCatalogPrebuild.library_resources()
    }


def _make_account_kb(user: Any, kb_name: str) -> Path:
    """Create a library in the account's unchanged default storage."""
    with user_context(user):
        with workspace_context():
            kb_root = get_current_path_service().get_knowledge_bases_root()
    (kb_root / kb_name).mkdir(parents=True)
    return kb_root


def test_library_resources_use_default_root_without_registration(admin_root, monkeypatch) -> None:
    from deeptutor.services.workspace import ContentWorkspaceService

    def forbidden(*args, **kwargs):
        pytest.fail("Default library enumeration must not consult workspace registration")

    monkeypatch.setattr(ContentWorkspaceService, "_catalog_connection", forbidden)
    kb_root = _make_account_kb(get_current_user(), "managed-root-kb")
    assert kb_root == admin_root / "knowledge_bases"
    assert ("managed-root-kb", kb_root) in _found()


def test_library_resources_cover_account_user_workspace_libraries(admin_root, make_user) -> None:
    """The startup sweep must see every KB root the app can serve."""
    user = make_user("u1")
    (admin_root / "knowledge_bases" / "admin-kb").mkdir(parents=True)
    (admin_root / "users" / "u1" / "knowledge_bases" / "user-kb").mkdir(parents=True)
    admin_workspace_kb = _make_account_kb(get_current_user(), "admin-default-kb")
    user_workspace_kb = _make_account_kb(user, "user-default-kb")
    assert admin_workspace_kb == admin_root / "knowledge_bases"
    assert user_workspace_kb == admin_root / "users" / "u1" / "knowledge_bases"
    with pytest.raises(WorkspaceError, match="no longer supported"):
        with workspace_context("legacy"):
            pass

    assert _found() == {
        ("admin-kb", admin_root / "knowledge_bases"),
        ("user-kb", admin_root / "users" / "u1" / "knowledge_bases"),
        ("admin-default-kb", admin_workspace_kb),
        ("user-default-kb", user_workspace_kb),
    }
