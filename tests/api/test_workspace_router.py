# Modified by the Gradus project, 2026.
"""Runtime file delivery routes; retired workspace management is not tested."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.access.account import account_context
from deeptutor.api.routers import workspace
from deeptutor.services.path_service import PathService
from deeptutor.services.session.workspace_runtime import ContentWorkspaceService
from tests._support.auth import signed_session_token


def test_workspace_item_endpoint_serves_the_published_snapshot(
    tmp_path, monkeypatch, mu_isolated_root, make_user
) -> None:
    paths = PathService(workspace_root=tmp_path / "runtime")
    paths.ensure_all_directories()
    service = ContentWorkspaceService()
    monkeypatch.setattr(
        "deeptutor.services.session.workspace_runtime.get_path_service", lambda: paths
    )
    monkeypatch.setattr(workspace, "get_content_workspace_service", lambda: service)
    app = FastAPI()
    app.include_router(workspace.files_router, prefix="/files/workspace-items")
    user = make_user("workspace-reader", username="workspace-reader")
    headers = {"Authorization": f"Bearer {signed_session_token(user.id)}"}
    with TestClient(app, headers=headers) as client:
        with account_context(user.id):
            binding = service.current_binding(ensure_output=True)
            source = binding.root / "notes.md"
            source.write_text("version one", encoding="utf-8")
            item = service.publish(binding, [{"path": "notes.md"}])[0]
            source.write_text("version two", encoding="utf-8")

        response = client.get(item.url)

    assert response.status_code == 200
    assert response.text == "version one"
    assert response.headers["etag"] == f'"{item.sha256}"'
    assert "inline" in response.headers["content-disposition"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"].startswith("sandbox;")
