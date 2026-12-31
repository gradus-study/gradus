# Modified by the Gradus project, 2026.
"""Learning-service cache scope behavior."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from deeptutor.learning.db import _initialized_db_paths
from deeptutor.learning.service import LearningService
from deeptutor.multi_user import paths as path_context
from deeptutor.multi_user.paths import WorkspaceScope


def test_reset_scope_uses_the_default_workspace_context(
    monkeypatch, tmp_path: Path
) -> None:
    content_root = tmp_path / "content"
    content_root.mkdir()
    db_path = content_root / "learning" / "mastery" / "mastery.sqlite3"
    _initialized_db_paths.add(db_path.resolve())

    monkeypatch.setattr(
        "deeptutor.access.account.current_principal",
        lambda: SimpleNamespace(user_id="student-1"),
    )
    monkeypatch.setattr(
        path_context,
        "resolve_workspace_scope",
        lambda _workspace_id=None: WorkspaceScope("", tmp_path, content_root),
    )
    monkeypatch.setattr(
        "deeptutor.services.path_service.get_path_service",
        lambda: SimpleNamespace(get_workspace_dir=lambda: content_root),
    )
    try:
        LearningService.reset_scope("student-1", "")
        assert db_path.resolve() not in _initialized_db_paths
    finally:
        _initialized_db_paths.discard(db_path.resolve())
