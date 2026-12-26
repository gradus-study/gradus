# Modified by the Gradus project, 2026.
from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import deeptutor.services.config as config_module
from deeptutor.services.config.runtime_settings import RuntimeSettingsService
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
    _FakeInitializer,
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
            json={"rag_provider": "graphrag"},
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
    assert by_id["graphrag"]["linkable"] is True
    assert by_id["lightrag"]["linkable"] is True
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


def test_create_mode_aware_kb_persists_per_kb_search_mode(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.indexing_policy.bind_target",
        lambda snapshot, _kb_dir, **_kwargs: snapshot,
    )
    manager = knowledge_router_module.current_kb_manager()
    snapshot = SimpleNamespace(
        persisted_policy=lambda: {
            "policy": "pinned",
            "selection": {"profile_id": "profile-1", "model_id": "model-1"},
            "descriptor": {"model": "safe-model"},
            "fingerprint": "a" * 64,
            "vision_available": True,
        }
    )
    monkeypatch.setattr(knowledge_router_module, "KnowledgeBaseInitializer", _FakeInitializer)
    preflight = importlib.import_module("deeptutor.services.rag.preflight")
    monkeypatch.setattr(preflight, "engine_preflight", lambda _provider: {"ok": True, "checks": []})
    lightrag_config = importlib.import_module("deeptutor.services.rag.pipelines.lightrag.config")
    monkeypatch.setattr(lightrag_config, "is_lightrag_available", lambda: True)
    monkeypatch.setattr(
        knowledge_router_module,
        "_freeze_default_indexing_llm",
        lambda: snapshot,
    )

    async def _noop_init_task(*_args, **_kwargs):
        return None

    monkeypatch.setattr(knowledge_router_module, "run_initialization_task", _noop_init_task)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={
                "name": "kb-light",
                "rag_provider": "lightrag",
                "search_mode": "hybrid",
            },
            files=_upload_payload(),
        )

    assert response.status_code == 200
    assert manager.config["knowledge_bases"]["kb-light"]["search_mode"] == "hybrid"


def test_create_empty_lightrag_kb_does_not_persist_creation_time_policy(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.indexing_policy.bind_target",
        lambda snapshot, _kb_dir, **_kwargs: snapshot,
    )
    manager = knowledge_router_module.current_kb_manager()
    snapshot = SimpleNamespace(
        persisted_policy=lambda: {
            "policy": "pinned",
            "selection": {"profile_id": "profile-1", "model_id": "model-1"},
            "descriptor": {"model": "safe-model"},
            "fingerprint": "a" * 64,
            "vision_available": True,
        }
    )
    monkeypatch.setattr(knowledge_router_module, "KnowledgeBaseInitializer", _FakeInitializer)
    monkeypatch.setattr(knowledge_router_module, "_assert_provider_ready", lambda _provider: None)
    monkeypatch.setattr(knowledge_router_module, "_freeze_default_indexing_llm", lambda: snapshot)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={
                "name": "kb-pending",
                "rag_provider": "lightrag",
            },
        )

    assert response.status_code == 200
    assert response.json()["task_id"] is None
    assert "pending_indexing_policy" not in manager.config["knowledge_bases"]["kb-pending"]
    assert not list((manager.base_dir / "kb-pending").glob("version-*"))


def test_create_rejects_indexing_selection_for_other_provider_before_registration(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={
                "name": "wrong-provider",
                "rag_provider": "cheap_first",
                "indexing_llm": json.dumps({"profile_id": "profile-1", "model_id": "model-1"}),
            },
        )

    assert response.status_code == 400
    assert manager.config["knowledge_bases"] == {}


def test_empty_lightrag_kb_rejects_obsolete_pending_model_edits(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "empty",
        {
            "rag_provider": "lightrag",
            "status": "ready",
            "progress": {"stage": "completed"},
        },
    )
    (manager.base_dir / "empty" / "raw").mkdir(parents=True)
    policy = {
        "policy": "pending_pinned",
        "selection": {
            "profile_id": "profile-1",
            "model_id": "model-1",
            "reasoning_effort": "none",
        },
        "descriptor": {"model": "safe-model", "reasoning_effort": "none"},
        "fingerprint": "b" * 64,
        "vision_available": False,
    }
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.storage.latest_published_root",
        lambda _kb_dir: None,
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.indexing_policy.pending_policy_for_selection",
        lambda selection: policy if selection["reasoning_effort"] == "none" else None,
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/empty/indexing-policy",
            json={
                "profile_id": "profile-1",
                "model_id": "model-1",
                "reasoning_effort": "none",
            },
        )

    assert response.status_code == 409
    assert "Settings" in response.json()["detail"]
    assert "pending_indexing_policy" not in manager.config["knowledge_bases"]["empty"]


@pytest.mark.parametrize("reason", ["published", "documents", "active"])
def test_pending_indexing_policy_update_rejects_ineligible_kb(
    monkeypatch, tmp_path: Path, reason: str
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    entry = {"rag_provider": "lightrag", "status": "ready"}
    _store_entry(manager, "kb", entry)
    raw_dir = manager.base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    if reason == "documents":
        (raw_dir / "doc.txt").write_text("content", encoding="utf-8")
    if reason == "active":
        entry.update({"status": "processing", "progress": {"stage": "processing_file"}})
    if reason == "published":
        version = manager.base_dir / "kb" / "version-1"
        version.mkdir()
        (version / "kv_store_doc_status.json").write_text(
            json.dumps({"synthetic": {"status": "processed"}}), encoding="utf-8"
        )
        (version / "meta.json").write_text(
            json.dumps(
                {
                    "provider": "lightrag",
                    "version": "version-1",
                    "signature": "lightrag",
                    "state": "published",
                    "lightrag_adapter_schema": 2,
                    "lightrag_package_version": "1.5.7",
                    "parser_bridge_schema": 1,
                }
            ),
            encoding="utf-8",
        )
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/kb/indexing-policy",
            json={"profile_id": "profile-1", "model_id": "model-1"},
        )

    assert response.status_code == 409
    assert "pending_indexing_policy" not in entry


def test_reindex_passes_frozen_lightrag_snapshot_to_background_task(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "kb",
        {
            "path": "kb",
            "rag_provider": "lightrag",
            "status": "ready",
        },
    )
    (manager.base_dir / "kb" / "raw").mkdir(parents=True)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.indexing_policy.bind_target",
        lambda snapshot, _kb_dir, **_kwargs: snapshot,
    )
    snapshot = object()
    captured: dict[str, object] = {}

    async def capture_task(*_args, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(knowledge_router_module, "_assert_provider_ready", lambda _provider: None)
    monkeypatch.setattr(
        knowledge_router_module,
        "_freeze_default_indexing_llm",
        lambda: snapshot,
    )
    monkeypatch.setattr(knowledge_router_module, "run_reindex_task", capture_task)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.indexing_policy.public_rebuild_config",
        lambda accepted, selection=None: (
            {"fingerprint": "confirmed"} if accepted is snapshot else {}
        ),
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/reindex",
            data={"config_fingerprint": "confirmed"},
        )

    assert response.status_code == 200
    assert captured["indexing_snapshot"] is snapshot


def test_lightrag_config_endpoint_round_trips_the_indexing_knobs(
    monkeypatch, tmp_path: Path
) -> None:
    """The contract the settings UI edits: GET exposes the knobs, PUT keeps them.

    EngineDetail's LightRAG form reads every field off this payload and sends
    all five back on save, so a field the router drops is a field the UI
    silently cannot change.
    """
    from deeptutor.services.config.runtime_settings import RuntimeSettingsService

    service = RuntimeSettingsService(tmp_path, process_env={})
    monkeypatch.setattr(
        "deeptutor.services.config.get_runtime_settings_service",
        lambda: service,
    )

    client = TestClient(_build_app(), headers=auth_headers())

    initial = client.get("/api/knowledge-bases/rag-pipelines/lightrag/config")
    assert initial.status_code == 200
    for key in ("top_k", "response_type", "max_concurrent_files", "llm_model_max_async"):
        assert key in initial.json(), f"{key} missing from the payload the UI reads"

    saved = client.put(
        "/api/knowledge-bases/rag-pipelines/lightrag/config",
        json={
            "top_k": 42,
            "response_type": "Single Paragraph",
            "max_concurrent_files": 4,
            "llm_model_max_async": 8,
            "entity_extract_max_gleaning": 2,
        },
    )
    assert saved.status_code == 200
    assert saved.json()["max_concurrent_files"] == 4
    assert saved.json()["llm_model_max_async"] == 8
    assert saved.json()["entity_extract_max_gleaning"] == 2

    # And they survive a reload rather than living only in the response.
    again = client.get("/api/knowledge-bases/rag-pipelines/lightrag/config").json()
    assert again["max_concurrent_files"] == 4
    assert again["entity_extract_max_gleaning"] == 2
    assert again["top_k"] == 42


def test_lightrag_server_defaults_are_redacted_and_reused_for_probe(
    monkeypatch, tmp_path: Path
) -> None:
    service = RuntimeSettingsService(tmp_path, process_env={})
    monkeypatch.setattr(config_module, "get_runtime_settings_service", lambda: service)
    monkeypatch.setattr(
        config_module, "load_lightrag_server_settings", service.load_lightrag_server
    )

    calls: list[tuple[str, str]] = []

    class Result:
        ok = True

        def to_dict(self) -> dict:
            return {
                "ok": True,
                "base_url": "http://localhost:9621",
                "reachable": True,
                "auth_required": True,
                "auth_ok": True,
                "core_version": "1.0",
                "api_version": "1",
                "error": None,
            }

    async def fake_probe(server_url: str, api_key: str, *, public_only: bool):
        assert public_only is False  # an administrator
        calls.append((server_url, api_key))
        return Result()

    probe_module = importlib.import_module("deeptutor.services.rag.pipelines.lightrag_server.probe")
    monkeypatch.setattr(probe_module, "probe_server", fake_probe)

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
    assert calls == [("http://localhost:9621", "private-key")]


def test_lightrag_config_validates_dedicated_llm_selection(monkeypatch, tmp_path: Path) -> None:
    from deeptutor.services.config.model_catalog import ModelCatalogService

    settings_service = RuntimeSettingsService(tmp_path, process_env={})
    settings_service.save_lightrag({"version": 1})
    catalog_service = ModelCatalogService(tmp_path / "model_catalog.json")
    catalog_service.save(
        {
            "services": {
                "llm": {
                    "active_profile_id": "profile-1",
                    "active_model_id": "model-1",
                    "profiles": [
                        {
                            "id": "profile-1",
                            "name": "Dedicated",
                            "binding": "openai",
                            "base_url": "https://api.openai.com/v1",
                            "api_key": "secret",
                            "models": [{"id": "model-1", "name": "Model", "model": "gpt-4o"}],
                        }
                    ],
                }
            }
        }
    )
    monkeypatch.setattr(config_module, "get_runtime_settings_service", lambda: settings_service)
    monkeypatch.setattr(config_module, "get_model_catalog_service", lambda: catalog_service)

    client = TestClient(_build_app(), headers=auth_headers())
    saved = client.put(
        "/api/knowledge-bases/rag-pipelines/lightrag/config",
        json={"llm_profile_id": "profile-1", "llm_model_id": "model-1"},
    )
    assert saved.status_code == 200

    unknown = client.put(
        "/api/knowledge-bases/rag-pipelines/lightrag/config",
        json={"llm_model_id": "missing"},
    )
    assert unknown.status_code == 422

    cleared = client.put(
        "/api/knowledge-bases/rag-pipelines/lightrag/config",
        json={"llm_profile_id": "", "llm_model_id": ""},
    )
    assert cleared.status_code == 200


@pytest.mark.parametrize("role, expected", [("user", 403), ("admin", 200)])
def test_shared_lightrag_settings_require_admin_over_http(monkeypatch, tmp_path, role, expected):
    auth = importlib.import_module("deeptutor.api.routers.auth")
    service = RuntimeSettingsService(tmp_path, process_env={})
    monkeypatch.setattr(config_module, "get_runtime_settings_service", lambda: service)
    app = _build_app()

    async def authenticated():
        return SimpleNamespace(role=role)

    app.dependency_overrides[auth.require_auth] = authenticated
    before = service.load_lightrag()
    response = TestClient(app).put(
        "/api/knowledge-bases/rag-pipelines/lightrag/config", json={"top_k": 31}
    )
    assert response.status_code == expected
    assert service.load_lightrag()["top_k"] == (31 if role == "admin" else before["top_k"])


def test_lightrag_role_settings_validate_before_save(monkeypatch, tmp_path):
    from deeptutor.services.rag.pipelines.lightrag import roles

    service = RuntimeSettingsService(tmp_path, process_env={})
    monkeypatch.setattr(config_module, "get_runtime_settings_service", lambda: service)
    observed = []

    def validate(models):
        observed.append(models)
        if models.base.model_id == "deleted":
            raise ValueError("Selected model is unavailable.")

    monkeypatch.setattr(roles, "validate_models", validate)
    client = TestClient(_build_app(), headers=auth_headers())
    url = "/api/knowledge-bases/rag-pipelines/lightrag/config"
    fresh = client.get(url).json()
    assert fresh["version"] == 2
    assert (
        client.put(url, json={"llm_profile_id": "public", "llm_model_id": "ok"}).status_code == 422
    )
    assert client.get(url).json() == fresh
    models = {
        "base": {"profile_id": "public", "model_id": "ok"},
        "query": {"mode": "inherit", "reasoning_effort": "adaptive"},
    }
    response = client.put(url, json={"role_models": models})
    assert response.status_code == 200
    before = client.get(url).json()
    assert before["role_models"]["query"]["reasoning_effort"] == "adaptive"
    assert before["role_models"]["vlm"]["mode"] == "disabled"
    assert len(observed) == 1
    for invalid in (
        {"role_models": {**models, "base": {"profile_id": "public", "model_id": "deleted"}}},
        {"role_models": {**models, "vlm": {"mode": "disabled", "selection": models["base"]}}},
        {"role_models": None},
        {"llm_profile_id": "other", "llm_model_id": "other"},
    ):
        assert client.put(url, json=invalid).status_code == 422
        assert client.get(url).json() == before


def test_lightrag_retry_requires_confirmed_rebuild(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "failed-kb",
        {
            "path": "failed-kb",
            "status": "error",
            "rag_provider": "lightrag",
        },
    )
    calls = []

    async def reindex(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(knowledge_router_module, "reindex_knowledge_base", reindex)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/failed-kb/retry")
    assert response.status_code == 409
    assert "confirm" in response.json()["detail"]
    assert calls == []
    assert manager.config["knowledge_bases"]["failed-kb"]["status"] == "error"
