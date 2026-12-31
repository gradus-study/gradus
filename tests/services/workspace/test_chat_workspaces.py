# Modified by the Gradus project, 2026.
"""Default runtime workspace behavior used by chat turns."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.path_service import PathService
from deeptutor.services.session.workspace_runtime import ContentWorkspaceService, WorkspaceError


@pytest.fixture
def service(tmp_path, monkeypatch):
    from deeptutor.services.session.workspace_runtime import service as module

    paths = PathService(workspace_root=tmp_path / "runtime")
    paths.ensure_all_directories()
    monkeypatch.setattr(module, "get_path_service", lambda: paths)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", raising=False)
    return ContentWorkspaceService()


def test_chat_turns_use_the_account_default_runtime_directory(service):
    first = service.create_runtime_context(
        capability="chat", session_id="a/b", turn_id="one"
    )
    second = service.create_runtime_context(
        capability="chat", session_id="a/b", turn_id="two"
    )

    assert first.root == second.root == str(service.default_binding().root)
    assert first.output_dir != second.output_dir
    assert first.workspace_id == service.default_binding().workspace_id


def test_chat_rejects_a_retired_non_default_workspace_id(service):
    with pytest.raises(WorkspaceError, match="unavailable"):
        service.create_runtime_context(
            capability="chat",
            session_id="session",
            turn_id="turn",
            workspace_id="retired-workspace",
        )


def test_runtime_files_are_readable_and_cannot_escape_default_directory(service):
    binding = service.current_binding(ensure_output=True)
    file = binding.root / "notes.txt"
    file.write_text("account private note", encoding="utf-8")

    assert service.read_text(binding, "notes.txt")["content"] == "account private note"
    with pytest.raises(WorkspaceError, match="cannot leave"):
        service.resolve(binding, "../outside.txt")
