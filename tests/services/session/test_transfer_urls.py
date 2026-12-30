# Modified by the Gradus project, 2026.
from pathlib import Path

import pytest

from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.transfer import _rebind_local_urls, transfer_sessions
from deeptutor.services.workspace.models import WorkspaceError


def test_transfer_removes_retired_workspace_selectors_only_from_local_file_urls() -> None:
    text = (
        "Open /files/attachments/a.pdf?workspace=old&keep=yes&dt_workspace=retired "
        "or https://example.test/files/attachments/b.pdf?workspace=external."
    )

    assert _rebind_local_urls(text) == (
        "Open /files/attachments/a.pdf?keep=yes "
        "or https://example.test/files/attachments/b.pdf?workspace=external."
    )


def test_transfer_conflict_keeps_source_and_reports_destination_problem(tmp_path: Path) -> None:
    source = SQLiteSessionStore(tmp_path / "source.db")
    destination = SQLiteSessionStore(tmp_path / "destination.db")
    source._create_session_sync(session_id="move-me")
    destination._create_session_sync(session_id="move-me")

    with pytest.raises(WorkspaceError, match="destination contains conflicting"):
        transfer_sessions(source.db_path, destination.db_path, ["move-me"], "target")

    assert source._get_session_sync("move-me") is not None
