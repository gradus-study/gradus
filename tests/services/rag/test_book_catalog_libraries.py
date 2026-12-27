# MIT-licensed project file (not derived from DeepTutor sources).
"""The startup sweep finds every library that the app can serve."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.multi_user.paths import get_current_path_service, user_context
from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild
from deeptutor.services.workspace import ContentWorkspaceService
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


def _make_workspace_kb(user: Any, display_name: str, kb_name: str) -> tuple[Path, Path]:
    """Create a real content workspace and its private knowledge-base folder."""
    with user_context(user):
        row = ContentWorkspaceService().create_workspace(display_name)
        with workspace_context(row["workspace_id"]):
            kb_root = get_current_path_service().get_knowledge_bases_root()
    (kb_root / kb_name).mkdir(parents=True)
    return Path(row["path"]), kb_root


def test_library_resources_follow_a_catalog_managed_root(admin_root, tmp_path) -> None:
    """A catalog root override is resolved through the workspace service."""
    managed_root = tmp_path / "managed-workspaces"
    with ContentWorkspaceService()._catalog_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO metadata VALUES ('root', ?)",
            (json.dumps(str(managed_root)),),
        )

    path, kb_root = _make_workspace_kb(get_current_user(), "Catalog root books", "managed-root-kb")

    assert path.parent == managed_root
    assert ("managed-root-kb", kb_root) in _found()


def test_library_resources_cover_account_user_workspace_libraries(admin_root, make_user) -> None:
    """The startup sweep must see every KB root the app can serve."""
    user = make_user("u1")
    (admin_root / "knowledge_bases" / "admin-kb").mkdir(parents=True)
    (admin_root / "users" / "u1" / "knowledge_bases" / "user-kb").mkdir(parents=True)
    admin_workspace, admin_workspace_kb = _make_workspace_kb(
        get_current_user(), "Admin books", "admin-workspace-kb"
    )
    user_workspace, user_workspace_kb = _make_workspace_kb(user, "User books", "user-workspace-kb")

    # The service stores workspace data under the content root's private tree.
    assert admin_workspace_kb.parent.name == "data"
    assert admin_workspace_kb.parents[1].name == ".deeptutor"
    assert admin_workspace_kb.parents[2] == admin_workspace
    assert user_workspace_kb.parents[2] == user_workspace

    assert _found() == {
        ("admin-kb", admin_root / "knowledge_bases"),
        ("user-kb", admin_root / "users" / "u1" / "knowledge_bases"),
        ("admin-workspace-kb", admin_workspace_kb),
        ("user-workspace-kb", user_workspace_kb),
    }
