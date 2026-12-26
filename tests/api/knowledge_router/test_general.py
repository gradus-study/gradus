# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import json

import pytest

import deeptutor.services.rag.pipelines.ima.config as ima_config_module
from tests._knowledge_router_import import import_knowledge_router
from tests.account_fixtures import auth_headers

try:
    from fastapi import FastAPI, HTTPException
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
)


def test_knowledge_source_error_translation_is_consistent_and_sanitized() -> None:
    translate = knowledge_router_module._knowledge_source_errors

    with pytest.raises(HTTPException) as invalid:
        with translate("demo", validation_status=400):
            raise ValueError("invalid source")
    assert invalid.value.status_code == 400
    assert invalid.value.detail == "invalid source"

    with pytest.raises(HTTPException) as missing:
        with translate("demo"):
            raise ValueError("implementation-specific text")
    assert missing.value.status_code == 404
    assert missing.value.detail == "KB 'demo' not found"

    expected = HTTPException(status_code=409, detail="busy")
    with pytest.raises(HTTPException) as preserved:
        with translate("demo"):
            raise expected
    assert preserved.value is expected

    with pytest.raises(HTTPException) as unexpected:
        with translate("demo"):
            raise RuntimeError("internal secret")
    assert unexpected.value.status_code == 500
    assert unexpected.value.detail == "Knowledge source operation failed"


def test_rag_providers_lists_available_engines(monkeypatch) -> None:
    monkeypatch.setattr(ima_config_module, "is_ima_configured", lambda: True)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/rag-providers")

    assert response.status_code == 200
    payload = response.json()
    by_id = {p["id"]: p for p in payload["providers"]}
    assert set(by_id) == {
        "cheap_first",
        "graphrag",
        "lightrag",
        "lightrag-server",
        "ima",
        "weknora",
        "tm_fts",
        "cheap_first",
    }
    # CheapFirst works out of the box; GraphRAG and
    # LightRAG are optional local engines (no API key, configured = installed).
    assert by_id["cheap_first"]["requires_api_key"] is False
    assert by_id["graphrag"]["requires_api_key"] is False
    assert by_id["lightrag"]["requires_api_key"] is False
    # LightRAG Server is a thin HTTP client: always available, no API key gate
    # (the per-KB endpoint is configured at connect time).
    assert by_id["lightrag-server"]["requires_api_key"] is False
    assert by_id["lightrag-server"]["configured"] is True
    assert by_id["weknora"]["requires_api_key"] is True
    assert by_id["weknora"]["configured"] is True
    assert by_id["cheap_first"]["requires_api_key"] is False
    assert by_id["cheap_first"]["configured"] is True
    # IMA is a thin HTTPS client with no install, but it does need an account
    # credential pair — configured here by the patched account settings.
    assert by_id["ima"]["requires_api_key"] is True
    assert by_id["ima"]["configured"] is True
    # Mode-aware engines advertise their retrieval modes; vector engines don't.
    assert "hybrid" in by_id["lightrag"]["modes"]
    assert "mix" in by_id["lightrag-server"]["modes"]
    assert not by_id["cheap_first"].get("modes")
    # IMA exposes a single retrieval call, so it advertises no modes.
    assert not by_id["ima"].get("modes")


def test_set_rag_provider_mode_persists_validates_and_reflects() -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        ok = client.put("/api/knowledge-bases/rag-providers/lightrag/mode", json={"mode": "MIX"})
        assert ok.status_code == 200
        assert ok.json()["mode"] == "mix"  # normalized

        providers = client.get("/api/knowledge-bases/rag-providers").json()["providers"]
        by_id = {p["id"]: p for p in providers}
        assert by_id["lightrag"]["default_mode"] == "mix"

        # Invalid mode for the engine → 400; mode-less engine → 404.
        assert (
            client.put(
                "/api/knowledge-bases/rag-providers/lightrag/mode", json={"mode": "bogus"}
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/knowledge-bases/rag-providers/cheap_first/mode", json={"mode": "x"}
            ).status_code
            == 404
        )


def test_supported_file_types_returns_upload_policy() -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/supported-file-types")

    assert response.status_code == 200
    payload = response.json()
    assert ".pdf" in payload["extensions"]
    assert ".docx" in payload["extensions"]
    assert ".xlsx" in payload["extensions"]
    assert ".pptx" in payload["extensions"]
    assert ".md" in payload["extensions"]
    assert ".png" in payload["extensions"]
    assert not set(payload["extensions"]) & {
        ".pages",
        ".mp4",
        ".dclg.xml",
        ".tar.gz",
        ".ipynb",
        ".key",
        ".vsdx",
        ".sqlite3",
    }
    assert ".cbz" not in payload["extensions"]  # dropped with PyMuPDF4LLM
    assert payload["max_file_size_bytes"] > 0
    assert "max_pdf_size_bytes" not in payload
    assert ".pdf" in payload["accept"]
    assert ".docx" in payload["accept"]
    assert ".png" in payload["accept"]
    assert "image/png" in payload["accept"]
    assert payload["allow_any_extension"] is False


def test_supported_file_types_can_delegate_all_extensions(monkeypatch) -> None:
    monkeypatch.setattr(
        knowledge_router_module.FileTypeRouter,
        "active_parser_accepts_any_format",
        classmethod(lambda cls: True),
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/supported-file-types")

    assert response.status_code == 200
    payload = response.json()
    assert payload["allow_any_extension"] is True
    assert payload["extensions"] == []
    assert payload["accept"] == ""


def test_graphrag_model_compatibility_probes_candidate_without_switching(
    monkeypatch,
) -> None:
    captured: dict[str, str] = {}

    async def _probe(profile_id: str, model_id: str) -> dict:
        captured.update({"profile_id": profile_id, "model_id": model_id})
        return {
            "status": "compatible",
            "compatible": True,
            "code": "graphrag_model_compatible",
            "message": "The model returned valid GraphRAG structured output.",
            "model": "gpt-4o-mini",
            "binding": "openai",
            "retryable": False,
        }

    monkeypatch.setattr(
        knowledge_router_module,
        "_probe_graphrag_model_compatibility",
        _probe,
        raising=False,
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/rag-pipelines/graphrag/model-compatibility",
            json={"profile_id": "profile-a", "model_id": "model-b"},
        )

    assert response.status_code == 200
    assert captured == {"profile_id": "profile-a", "model_id": "model-b"}
    assert response.json() == {
        "status": "compatible",
        "compatible": True,
        "code": "graphrag_model_compatible",
        "message": "The model returned valid GraphRAG structured output.",
        "model": "gpt-4o-mini",
        "binding": "openai",
        "retryable": False,
    }


def test_graphrag_model_compatibility_hides_unexpected_provider_details(
    monkeypatch,
) -> None:
    async def _probe(_profile_id: str, _model_id: str) -> dict:
        raise RuntimeError("provider leaked sk-secret-must-not-reach-client")

    monkeypatch.setattr(
        knowledge_router_module,
        "_probe_graphrag_model_compatibility",
        _probe,
        raising=False,
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/rag-pipelines/graphrag/model-compatibility",
            json={"profile_id": "profile-a", "model_id": "model-b"},
        )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "GraphRAG compatibility could not be tested because of an internal error."
    )
    assert "sk-secret" not in response.text


@pytest.mark.asyncio
async def test_slow_catalog_read_leaves_event_loop_responsive(monkeypatch):
    """The single-worker API can serve other work during disk probes (#1711)."""
    from contextvars import ContextVar
    from threading import Event

    started, release = Event(), Event()
    request_scope = ContextVar("test_catalog_scope", default="missing")

    def slow_list():
        assert request_scope.get() == "workspace-user"
        started.set()
        assert release.wait(timeout=2)
        return []

    monkeypatch.setattr(knowledge_router_module, "_list_knowledge_bases", slow_list)
    token = request_scope.set("workspace-user")
    task = asyncio.create_task(knowledge_router_module.list_knowledge_bases())
    try:
        await asyncio.wait_for(asyncio.to_thread(started.wait), timeout=1)
        # This await must run while the filesystem worker is still blocked.
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        request_scope.reset(token)
    assert await task == []


@pytest.mark.asyncio
async def test_health_counts_registry_without_constructing_index_manager(tmp_path, monkeypatch):
    config = knowledge_router_module.current_kb_manager().config_file
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"knowledge_bases": {"one": {}, "two": {}}}))
    result = await knowledge_router_module.health_check()
    assert result["status"] == "ok"
    assert result["knowledge_bases_count"] == 2


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/knowledge-bases/missing-kb"),
        ("DELETE", "/api/knowledge-bases/missing-kb"),
        ("PUT", "/api/knowledge-bases/default/missing-kb"),
        ("GET", "/api/knowledge-bases/missing-kb/progress"),
        ("POST", "/api/knowledge-bases/missing-kb/progress/clear"),
        ("POST", "/api/knowledge-bases/missing-kb/reindex"),
        ("POST", "/api/knowledge-bases/missing-kb/retry"),
        ("GET", "/api/knowledge-bases/missing-kb/linked-folders"),
        ("DELETE", "/api/knowledge-bases/missing-kb/linked-folders/x"),
        ("POST", "/api/knowledge-bases/missing-kb/sync-folder/x"),
        ("GET", "/api/knowledge-bases/missing-kb/github-sources"),
        ("DELETE", "/api/knowledge-bases/missing-kb/github-source/x"),
        ("POST", "/api/knowledge-bases/missing-kb/sync-github"),
    ],
)
def test_missing_kb_returns_404_instead_of_500(method: str, path: str) -> None:
    """The resolver raises ``AccessError``; the routes' re-raise guards must let it
    reach the app handler instead of their ``except Exception`` turning it into 500."""
    from deeptutor.api.main import app

    response = TestClient(app, raise_server_exceptions=False, headers=auth_headers()).request(
        method, path, json={}
    )

    assert response.status_code == 404, response.text
