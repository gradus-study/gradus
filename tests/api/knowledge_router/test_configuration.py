# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests._knowledge_router_import import import_knowledge_router
from tests._support.library_seed import seed_library
from tests.account_fixtures import auth_headers

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover - optional dependency in lightweight envs
    FastAPI = None
    TestClient = None

pytestmark = pytest.mark.skipif(
    FastAPI is None or TestClient is None, reason="fastapi not installed"
)

if FastAPI is not None and TestClient is not None:
    knowledge_router_module = import_knowledge_router()
    router = knowledge_router_module.router
else:  # pragma: no cover - optional dependency in lightweight envs
    knowledge_router_module = None
    router = None


from tests.api.knowledge_router.support import (
    _build_app,
    _config_library,
    _install_http_transport,
    _store_entry,
    _upload_payload,
)


@pytest.mark.parametrize("invalid", ["no_such_engine", ""])
def test_update_config_rejects_unknown_provider(monkeypatch, tmp_path: Path, invalid) -> None:
    """Unknown or blank `rag_provider` values are rejected with HTTP 400."""
    catalog = _config_library(monkeypatch, tmp_path)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/demo/config",
            json={"rag_provider": invalid, "description": "changed"},
        )

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "Unknown RAG provider" in detail
    assert "library_search" in detail
    entry = json.loads(catalog.read_text())["knowledge_bases"]["demo"]
    assert entry["rag_provider"] == "library_search"
    assert entry.get("description") != "changed"


def test_update_config_normalizes_provider_case_and_whitespace(monkeypatch, tmp_path: Path) -> None:
    """Case and surrounding whitespace on a known provider are normalized."""
    catalog = _config_library(monkeypatch, tmp_path)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/demo/config",
            json={"rag_provider": "  LIBRARY_SEARCH  ", "description": "changed"},
        )

    assert response.status_code == 200, response.text
    entry = json.loads(catalog.read_text())["knowledge_bases"]["demo"]
    assert entry["rag_provider"] == "library_search"
    assert entry["description"] == "changed"


def test_update_config_rejects_provider_change_for_ready_index(
    monkeypatch, tmp_path: Path, library_search
) -> None:
    catalog = _config_library(monkeypatch, tmp_path)
    seed_library(
        catalog.parent / "demo",
        library_search.fresh_label(),
        {"book.txt": "Synthetic ready library content."},
    )
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/demo/config",
            json={"rag_provider": "lightrag-server"},
        )

    assert response.status_code == 409
    assert "ready library_search index" in response.json()["detail"]
    entry = json.loads(catalog.read_text())["knowledge_bases"]["demo"]
    assert entry["rag_provider"] == "library_search"


def test_rag_providers_marks_linkable() -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        providers = client.get("/api/knowledge-bases/rag-providers").json()["providers"]
    by_id = {p["id"]: p for p in providers}
    # Self-contained local indexes can be linked in place; remote engines and
    # LightRAG Server (remote, no local folder) can't.
    assert by_id["library_search"]["linkable"] is True
    assert by_id["lightrag-server"]["linkable"] is False


def test_probe_folder_endpoint_finds_ready_index(tmp_path: Path, library_search) -> None:
    seed_library(
        tmp_path,
        library_search.fresh_label(),
        {"notes.txt": "Synthetic linked-library content."},
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/probe-folder",
            json={"folder_path": str(tmp_path), "rag_provider": "library_search"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["doc_count"] == 1


def test_probe_and_connect_folder_reject_unknown_provider(tmp_path: Path) -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        probed = client.post(
            "/api/knowledge-bases/probe-folder",
            json={"folder_path": str(tmp_path), "rag_provider": "no_such_engine"},
        )
        connected = client.post(
            "/api/knowledge-bases/connect-folder",
            json={
                "name": "linked-notes",
                "folder_path": str(tmp_path),
                "rag_provider": "no_such_engine",
            },
        )

    assert probed.status_code == 400
    assert "Unknown RAG provider" in probed.json()["detail"]
    assert connected.status_code == 400
    assert "Unknown RAG provider" in connected.json()["detail"]


def test_an_admin_connects_a_folder_with_a_ready_index(tmp_path: Path, library_search) -> None:
    folder = tmp_path / "built-index"
    seed_library(
        folder,
        library_search.fresh_label(),
        {"book.txt": "Synthetic connected library content."},
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/connect-folder",
            json={
                "name": "linked-notes",
                "folder_path": str(folder),
                "rag_provider": "library_search",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "connected"
    assert body["rag_provider"] == "library_search"
    assert body["external_path"] == str(folder.resolve())
    entry = knowledge_router_module.current_kb_manager().config["knowledge_bases"]["linked-notes"]
    assert entry["type"] == "linked"
    assert entry["external_path"] == str(folder.resolve())
    assert entry["last_indexed_count"] == 1  # The seeded index holds one document.


def test_lightrag_server_defaults_are_redacted_and_reused_for_probe(
    monkeypatch, tmp_path: Path
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/auth-status":
            return httpx.Response(
                200,
                json={"auth_configured": True, "core_version": "1.0", "api_version": "1"},
            )
        assert request.url.path == "/documents/pipeline_status"
        return httpx.Response(200, json={"status": "ok"})

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))

    with TestClient(_build_app(), headers=auth_headers()) as client:
        saved = client.put(
            "/api/knowledge-bases/rag-pipelines/lightrag-server/config",
            json={"server_url": "http://localhost:9621/", "api_key": "private-key"},
        )
        assert saved.status_code == 200
        assert saved.json() == {
            "server_url": "http://localhost:9621",
            "api_key_set": True,
            "configured": True,
        }
        assert "private-key" not in saved.text

        probed = client.post(
            "/api/knowledge-bases/probe-lightrag-server",
            json={
                "server_url": "http://localhost:9621",
                "use_saved_api_key": True,
            },
        )

    assert probed.status_code == 200
    assert probed.json()["ok"] is True
    assert [request.url.path for request in requests] == [
        "/auth-status",
        "/documents/pipeline_status",
    ]
    assert requests[1].headers["X-API-Key"] == "private-key"
