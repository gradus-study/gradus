# Modified by the Gradus project, 2026.
from __future__ import annotations

import os
from pathlib import Path
import stat

import pytest

from deeptutor.services.path_service import PathService


def test_public_output_filter_allows_chat_exec_artifacts(tmp_path: Path) -> None:
    service = PathService.get_instance()
    original_root = service._project_root
    original_user_dir = service._user_data_dir

    try:
        service._project_root = tmp_path
        service._user_data_dir = tmp_path / "data" / "user"

        allowed = (
            service._user_data_dir
            / "workspace"
            / "chat"
            / "chat"
            / "turn_1"
            / "exec"
            / "report.pdf"
        )
        allowed.parent.mkdir(parents=True, exist_ok=True)
        allowed.write_bytes(b"%PDF-1.4\n")

        private_script = allowed.with_name("build.py")
        private_script.write_text("print('internal')", encoding="utf-8")
        private_log = allowed.with_name("output.log")
        private_log.write_text("debug", encoding="utf-8")

        assert service.is_public_output_path("workspace/chat/chat/turn_1/exec/report.pdf") is True
        assert service.is_public_output_path("workspace/chat/chat/turn_1/exec/build.py") is False
        assert service.is_public_output_path("workspace/chat/chat/turn_1/exec/output.log") is False
    finally:
        service._project_root = original_root
        service._user_data_dir = original_user_dir


def test_task_workspace_maps_capabilities_into_workspace_chat(tmp_path: Path) -> None:
    service = PathService.get_instance()
    original_root = service._project_root
    original_user_dir = service._user_data_dir

    try:
        service._project_root = tmp_path
        service._user_data_dir = tmp_path / "data" / "user"

        assert service.get_task_workspace("chat", "turn_1") == (
            tmp_path / "data" / "user" / "workspace" / "chat" / "chat" / "turn_1"
        )
        assert service.get_task_workspace("deep_research", "turn_2") == (
            tmp_path / "data" / "user" / "workspace" / "chat" / "deep_research" / "turn_2"
        )
    finally:
        service._project_root = original_root
        service._user_data_dir = original_user_dir


def test_ensure_all_directories_leaves_existing_memory_files_untouched(tmp_path: Path) -> None:
    service = PathService.get_instance()
    original_root = service._project_root
    original_user_dir = service._user_data_dir
    original_workspace_root = service._workspace_root

    try:
        service._project_root = tmp_path
        service._workspace_root = tmp_path / "data"
        service._user_data_dir = tmp_path / "data" / "user"

        workspace_file = tmp_path / "data" / "user" / "workspace" / "memory" / "SUMMARY.md"
        data_file = tmp_path / "data" / "memory" / "L3" / "preferences.md"
        workspace_file.parent.mkdir(parents=True)
        data_file.parent.mkdir(parents=True)
        workspace_file.write_text("existing workspace memory", encoding="utf-8")
        data_file.write_text("existing account memory", encoding="utf-8")

        service.ensure_all_directories()

        assert workspace_file.read_text(encoding="utf-8") == "existing workspace memory"
        assert data_file.read_text(encoding="utf-8") == "existing account memory"
    finally:
        service._project_root = original_root
        service._workspace_root = original_workspace_root
        service._user_data_dir = original_user_dir


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not authoritative")
def test_ensure_all_directories_keeps_private_roots_owner_only(tmp_path: Path) -> None:
    service = PathService(workspace_root=tmp_path / "scope")

    service.ensure_all_directories()

    for path in (
        service.get_user_root(),
        service.get_settings_dir(),
        service.get_workspace_dir(),
        service.get_logs_dir(),
    ):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
