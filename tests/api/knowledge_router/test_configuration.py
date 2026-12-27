# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from deeptutor.services.rag.factory import RETIRED_PROVIDER_MESSAGE
from tests._knowledge_router_import import import_knowledge_router
from tests.account_fixtures import auth_headers
from tests.rag_fixtures import seed_ready_fts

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
    _write_ready_cheap_first_version,
)


@pytest.mark.parametrize("legacy", ["raganything", "pageindex"])
def test_update_config_normalizes_retired_provider(monkeypatch, tmp_path: Path, legacy) -> None:
    """Retired `rag_provider` values are accepted and stored as cheap_first."""
    catalog = _config_library(monkeypatch, tmp_path)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/demo/config",
            json={"rag_provider": legacy, "description": "changed"},
        )

    assert response.status_code == 200, response.text
    entry = json.loads(catalog.read_text())["knowledge_bases"]["demo"]
    assert entry["rag_provider"] == "cheap_first"
    assert entry["description"] == "changed"


def test_update_config_rejects_provider_change_for_ready_index(monkeypatch, tmp_path: Path) -> None:
    catalog = _config_library(monkeypatch, tmp_path)
    _write_ready_cheap_first_version(catalog.parent / "demo")
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/demo/config",
            json={"rag_provider": "lightrag-server"},
        )

    assert response.status_code == 409
    assert "ready cheap_first index" in response.json()["detail"]
    entry = json.loads(catalog.read_text())["knowledge_bases"]["demo"]
    assert entry["rag_provider"] == "cheap_first"


def test_rag_providers_marks_linkable() -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        providers = client.get("/api/knowledge-bases/rag-providers").json()["providers"]
    by_id = {p["id"]: p for p in providers}
    # Self-contained local indexes can be linked in place; remote engines and
    # LightRAG Server (remote, no local folder) can't.
    assert by_id["cheap_first"]["linkable"] is True
    assert by_id["lightrag-server"]["linkable"] is False


def test_probe_folder_endpoint_finds_ready_index(tmp_path: Path) -> None:
    version = tmp_path / "version-1"
    version.mkdir()
    (version / "docstore.json").write_text("{}", encoding="utf-8")
    (version / "index_store.json").write_text("{}", encoding="utf-8")
    (version / "meta.json").write_text(
        json.dumps({"version": "version-1", "signature": "x", "layout": "flat"}),
        encoding="utf-8",
    )
    seed_ready_fts(version)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/probe-folder",
            json={"folder_path": str(tmp_path), "rag_provider": "cheap_first"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["version"] == "version-1"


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


@pytest.mark.parametrize("retired", ["lightrag", "graphrag"])
def test_a_library_on_a_retired_engine_is_kept_and_refused_with_the_rebuild_message(
    monkeypatch, tmp_path: Path, retired: str
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "old-kb",
        {"path": "old-kb", "status": "error", "rag_provider": retired},
    )
    (knowledge_router_module.current_kb_base_dir() / "old-kb" / "raw").mkdir(parents=True)
    calls = []

    async def run_task(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(knowledge_router_module, "run_reindex_task", run_task)
    monkeypatch.setattr(knowledge_router_module, "run_upload_processing_task", run_task)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        responses = [
            client.post("/api/knowledge-bases/old-kb/retry"),
            client.post("/api/knowledge-bases/old-kb/reindex"),
            client.post("/api/knowledge-bases/old-kb/upload", files=_upload_payload()),
        ]

    for response in responses:
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == RETIRED_PROVIDER_MESSAGE
    assert calls == []
    entry = manager.config["knowledge_bases"]["old-kb"]
    assert entry["rag_provider"] == retired
    assert entry["status"] == "error"


@pytest.mark.parametrize("retired", ["lightrag", "graphrag"])
def test_new_libraries_cannot_choose_a_retired_engine(monkeypatch, tmp_path: Path, retired) -> None:
    manager = knowledge_router_module.current_kb_manager()
    catalog = _config_library(monkeypatch, tmp_path)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        created = client.post(
            "/api/knowledge-bases",
            data={"name": "kb-new", "rag_provider": retired},
            files=_upload_payload(),
        )
        switched = client.put("/api/knowledge-bases/demo/config", json={"rag_provider": retired})

    assert created.status_code == 409
    assert created.json()["detail"] == RETIRED_PROVIDER_MESSAGE
    assert "kb-new" not in manager.config.get("knowledge_bases", {})
    assert switched.status_code == 409
    assert switched.json()["detail"] == RETIRED_PROVIDER_MESSAGE
    assert json.loads(catalog.read_text())["knowledge_bases"]["demo"]["rag_provider"] == (
        "cheap_first"
    )
