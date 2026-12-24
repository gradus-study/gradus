# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio

from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import mastery_path, sessions, workspace
from deeptutor.api.routers.auth import _install_request_workspace
from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.workspace.activity import WorkspaceActivityMiddleware
from deeptutor.services.workspace.context import workspace_context
from tests.services.workspace.test_data_scope import account as account


@pytest.fixture
def scoped_client(account):
    async def select(request: Request):
        _install_request_workspace(request)

    app = FastAPI(dependencies=[Depends(select)])
    app.add_middleware(WorkspaceActivityMiddleware)
    app.include_router(mastery_path.router, prefix="/api/mastery-paths")
    app.include_router(sessions.router, prefix="/api/sessions")
    app.include_router(workspace.settings_router, prefix="/api/settings/workspace")
    with TestClient(app) as client:
        yield client


def test_http_lists_direct_access_and_sessions_are_isolated(account, scoped_client):
    client = scoped_client
    a = account.create_workspace("A")["workspace_id"]
    b = account.create_workspace("B")["workspace_id"]
    headers = {"X-DeepTutor-Workspace": a}
    topic = client.post(
        "/api/mastery-paths/topics",
        headers=headers,
        json={"name": "Private path", "goal": "Learn vectors"},
    )
    assert topic.status_code == 200, topic.text
    topic_id = topic.json()["path_id"]
    with workspace_context(a):
        session = asyncio.run(get_sqlite_session_store().create_session("Private conversation"))
    for endpoint in (
        f"/api/mastery-paths/topics/{topic_id}",
        f"/api/sessions/{session['id']}",
    ):
        response = client.get(endpoint, headers=headers)
        assert response.status_code == 200, response.text
        for wid in ("", b):
            response = client.get(endpoint, headers={"X-DeepTutor-Workspace": wid})
            assert response.status_code == 404, (endpoint, response.text)
def test_recovery_settings_remain_available_with_invalid_active_workspace(account, scoped_client):
    response = scoped_client.get("/api/settings/workspace/data/operations?dt_workspace=ws_missing")
    assert response.status_code == 200, response.text
