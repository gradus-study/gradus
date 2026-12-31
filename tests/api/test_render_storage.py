# Modified by the Gradus project, 2026.
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import account_context
from deeptutor.api.routers import workspace
from deeptutor.services.path_service import PathService
from deeptutor.services.session.workspace_runtime import ContentWorkspaceService
from tests._support.auth import signed_session_token


@pytest.fixture
def workspace_api(tmp_path, monkeypatch, mu_isolated_root, make_user):
    paths = PathService(workspace_root=tmp_path / "runtime")
    paths.ensure_all_directories()
    service = ContentWorkspaceService()
    monkeypatch.setattr(
        "deeptutor.services.session.workspace_runtime.get_path_service", lambda: paths
    )
    app = FastAPI()
    app.include_router(workspace.files_router, prefix="/files/workspace-items")
    user = make_user("render-reader", username="render-reader")
    headers = {"Authorization": f"Bearer {signed_session_token(user.id)}"}
    with TestClient(app, headers=headers) as client:
        with account_context(user.id):
            yield client, service


@pytest.fixture
def chat_output_api(workspace_api):
    client, service = workspace_api
    binding = service.current_binding(ensure_output=True)
    relative = "outputs/chat/session/turn_one/exec/outputs/chat/session/turn_one/gap-lock.html"
    output = service.resolve(binding, relative, write=True)
    output.parent.mkdir(parents=True)
    output.write_text("<html>gap lock diagram</html>")
    item = service.publish(binding, [{"path": relative}])[0]
    item = replace(item, url=urlsplit(item.url).path)
    return client, service, item, output


def test_chat_output_file_actions_preserve_the_attachment(chat_output_api):
    client, _, item, output = chat_output_api
    response = client.get(item.url + "/file-storage")
    assert response.status_code == 200, response.json()
    preview = response.json()
    assert preview["file_path"] == str(output)
    assert preview["file_bytes"] == output.stat().st_size
    deleted = client.post(
        item.url + "/remove-generated-output",
        json={"fingerprint": preview["fingerprint"]},
    )
    assert deleted.status_code == 200, deleted.json()
    assert not output.exists()
    assert client.get(item.url).content == b"<html>gap lock diagram</html>"


def test_direct_chat_output_file_actions_preserve_the_attachment(chat_output_api):
    client, service, _, _ = chat_output_api
    binding = service.current_binding()
    relative = "outputs/chat/session/turn_run-123/showme-next-key-lock-range.html"
    output = service.resolve(binding, relative, write=True)
    output.parent.mkdir(parents=True)
    output.write_text("<html>next-key-lock</html>")
    item = service.publish(binding, [{"path": relative}])[0]
    item = replace(item, url=urlsplit(item.url).path)
    preview_response = client.get(item.url + "/file-storage")
    assert preview_response.status_code == 200, preview_response.json()
    preview = preview_response.json()
    assert preview["file_path"] == str(output)
    deleted = client.post(
        item.url + "/remove-generated-output",
        json={"fingerprint": preview["fingerprint"]},
    )
    assert deleted.status_code == 200, deleted.json()
    assert not output.exists()
    assert client.get(item.url).content == b"<html>next-key-lock</html>"


def test_exec_turn_output_file_actions_preserve_the_attachment(chat_output_api):
    client, service, _, _ = chat_output_api
    binding = service.current_binding()
    relative = "outputs/chat/session/turn_run-456/exec/lp-replay-simulator.html"
    output = service.resolve(binding, relative, write=True)
    output.parent.mkdir(parents=True)
    output.write_text("<html>LP replay</html>")
    item = service.publish(binding, [{"path": relative}])[0]
    item = replace(item, url=urlsplit(item.url).path)
    response = client.get(item.url + "/file-storage")
    assert response.status_code == 200, response.json()
    assert response.json()["file_path"] == str(output)


def test_chat_output_removal_refuses_changed_files(chat_output_api):
    client, _, item, output = chat_output_api
    preview = client.get(item.url + "/file-storage").json()
    output.write_text("changed after preview")
    response = client.post(
        item.url + "/remove-generated-output",
        json={"fingerprint": preview["fingerprint"]},
    )
    assert response.status_code == 409
    assert output.exists()


def test_chat_output_removal_refuses_active_turns(chat_output_api, monkeypatch):
    from deeptutor.services import session

    client, _, item, output = chat_output_api
    store = SimpleNamespace(list_nonterminal_turns=AsyncMock(return_value=[{"id": "running"}]))
    monkeypatch.setattr(session, "get_session_store", lambda: store)
    preview = client.get(item.url + "/file-storage").json()
    response = client.post(
        item.url + "/remove-generated-output",
        json={"fingerprint": preview["fingerprint"]},
    )
    assert response.status_code == 409
    assert output.exists()


def test_chat_output_actions_reject_other_paths(chat_output_api):
    client, service, item, output = chat_output_api
    binding = service.current_binding()
    other = binding.root / "notes.md"
    other.write_text("private")
    unrelated = service.publish(binding, [{"path": "notes.md"}])[0]
    assert client.get(unrelated.url + "/file-storage").status_code == 404
    assert client.post(item.url + "/reveal-generated-output").status_code == 403
    assert output.exists()


def test_chat_output_reveal_requires_local_browser(chat_output_api, monkeypatch):
    from deeptutor.api.routers import render_storage

    client, _, item, _ = chat_output_api
    run = Mock()
    monkeypatch.setattr(render_storage.subprocess, "run", run)
    monkeypatch.setattr(render_storage.sys, "platform", "darwin")
    local = TestClient(
        client.app,
        base_url="http://localhost",
        client=("127.0.0.1", 1234),
        headers=dict(client.headers),
    )
    assert local.post(item.url + "/reveal-generated-output").status_code == 403
    response = local.post(
        item.url + "/reveal-generated-output", headers={"origin": "http://localhost:3782"}
    )
    assert response.status_code == 200
    assert run.call_args.args[0][:2] == ["open", "-R"]
    assert run.call_args.args[0][-1].endswith("/gap-lock.html")

    # The header alone neither makes a remote page local nor is ignored when it says remote.
    for host, frontend_host in (("app.example", "localhost"), ("localhost", "app.example")):
        refused = local.post(
            item.url + "/reveal-generated-output",
            headers={
                "host": host,
                "x-deeptutor-frontend-host": frontend_host,
                "origin": "http://localhost:3782",
            },
        )
        assert refused.status_code == 403


def test_chat_output_actions_reject_symlinked_paths(chat_output_api, tmp_path: Path):
    client, _, item, output = chat_output_api
    external = tmp_path / "outside.html"
    external.write_text("leave intact")
    output.unlink()
    output.symlink_to(external)
    assert client.get(item.url + "/file-storage").status_code == 404
    assert external.read_text() == "leave intact"


def test_a_file_error_does_not_name_the_server_path(chat_output_api, monkeypatch):
    from deeptutor.api.routers import render_storage

    client, _, item, _ = chat_output_api

    def broken(*_args):
        raise PermissionError(13, "Permission denied", "/srv/data/outputs/x.html")

    monkeypatch.setattr(render_storage, "inspect_chat_exec_output", broken)
    monkeypatch.setattr(render_storage, "remove_chat_exec_output", broken)
    preview = client.get(item.url + "/file-storage")
    removed = client.post(item.url + "/remove-generated-output", json={"fingerprint": "0" * 64})
    assert (preview.status_code, removed.status_code) == (404, 409)
    for response in (preview, removed):
        assert "/srv" not in response.json()["detail"]
        assert "Reference: " in response.json()["detail"]
