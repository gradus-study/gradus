"""Workspace settings answer an unexpected failure without its text."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio

from fastapi import HTTPException
import pytest

from deeptutor.api.routers import workspace
from deeptutor.services.workspace import WorkspaceError

# Loaded before any test replaces ``data_activity``: a module first loaded while it
# is replaced would keep the replacement for every later test in the process.
import deeptutor.services.workspace.data_migration  # noqa: F401
import deeptutor.services.workspace.kb_move  # noqa: F401

_ERRORS = [
    (OSError(13, "Permission denied", "/srv/data/x"), None),
    (ValueError("Workspace catalog escapes /srv/data"), None),
    (WorkspaceError("Choose another folder."), "Choose another folder."),
]


class _Broken:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def refresh_system_snapshot(self):
        raise self.error


def _raiser(error: Exception):
    def broken(*args, **kwargs):
        raise error

    return broken


@pytest.mark.parametrize(("error", "shown"), _ERRORS)
@pytest.mark.parametrize("call", ["data", "migrate", "snapshot"])
def test_a_refused_operation_hides_unexpected_text(monkeypatch, caplog, error, shown, call) -> None:
    async def run():
        if call == "data":
            await workspace._data_operation(_raiser(error))
        elif call == "migrate":
            monkeypatch.setattr(
                "deeptutor.services.workspace.activity.data_activity", _raiser(error)
            )
            await workspace.migrate_workspace_root(workspace.WorkspaceMigrationPayload(path="x"))
        else:
            monkeypatch.setattr(workspace, "get_content_workspace_service", lambda: _Broken(error))
            await workspace.system_workspace_snapshot()

    with pytest.raises(HTTPException) as refused:
        asyncio.run(run())
    assert refused.value.status_code == 409
    if shown:
        assert refused.value.detail == shown
    else:
        assert "/srv" not in refused.value.detail
        assert "/srv/data" in caplog.text
