# Modified by the Gradus project, 2026.
"""Account-level stores stay shared; workspace-bound work stays in its workspace."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.multi_user.paths import get_current_path_service
from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.workspace.context import workspace_context
from tests.services.workspace.test_data_scope import account as account


def test_knowledge_library_lists_only_the_viewing_workspace(account, monkeypatch):
    from deeptutor.access import knowledge as knowledge_access
    from deeptutor.services.workspace import knowledge

    catalog = [
        {"id": "account:kb:general", "name": "general", "workspace_id": ""},
        {"id": "workspace:ws_a:kb:physics", "name": "physics", "workspace_id": "ws_a"},
    ]
    monkeypatch.setattr(knowledge, "knowledge_catalog", lambda: catalog)
    request = knowledge.library_request.set(True)
    try:
        for viewer, expected in (
            ("", ["general"]),
            ("ws_a", ["physics"]),
            (None, ["general", "physics"]),
        ):
            token = knowledge.library_viewer.set(viewer)
            try:
                names = [row["name"] for row in knowledge_access.list_visible_knowledge_bases()]
            finally:
                knowledge.library_viewer.reset(token)
            assert names == expected
    finally:
        knowledge.library_request.reset(request)


def test_dashboard_rows_name_the_request_workspace(account):
    from deeptutor.api.routers import dashboard

    async def read():
        return [{"id": 1}]

    rows = asyncio.run(dashboard._workspace_rows(read))
    assert rows == [{"id": 1, "content_workspace_id": "", "content_workspace_name": ""}]


def test_personas_are_shared_and_adopt_personas_written_in_a_workspace(account):
    from deeptutor.services.persona import service as persona_service

    legacy = get_current_path_service().get_workspace_dir() / "personas" / "coach"
    legacy.mkdir(parents=True)
    (legacy / "PERSONA.md").write_text(
        "---\nname: coach\ndescription: Brisk\n---\nBe brisk.\n", encoding="utf-8"
    )
    persona_service._instances.clear()
    names = [item.name for item in persona_service.get_persona_service().list_personas()]
    assert "coach" in names
    assert legacy.exists()
