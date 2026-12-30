# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.access.account import (
    get_current_user_or_none,
    reset_current_user,
    set_current_user,
)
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
    _invalid_upload_payload,
    _store_entry,
    _upload_payload,
    _uppercase_upload_payload,
)


def test_create_kb_does_not_require_llm_precheck(
    monkeypatch, tmp_path: Path, library_search
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    # Patch the source module, not the router's namespace: the router does not
    # import this symbol at all, so a `raising=False` patch on it would create
    # an attribute nobody reads and the guard would pass no matter what.
    monkeypatch.setattr(
        "deeptutor.services.llm.config.get_llm_config",
        lambda: (_ for _ in ()).throw(RuntimeError("should not be called")),
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={"name": "kb-new", "rag_provider": "library_search"},
            files=_upload_payload(),
        )

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "kb-new"
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    assert manager.config["knowledge_bases"]["kb-new"]["rag_provider"] == "library_search"
    assert manager.config["knowledge_bases"]["kb-new"]["needs_reindex"] is False
    assert manager.config["knowledge_bases"]["kb-new"]["status"] == "ready"
    from deeptutor.services.rag.library_search_readers import read_library_statuses

    kb_dir = manager.base_dir / "kb-new"
    status = read_library_statuses([kb_dir])[kb_dir]
    assert status["usable"] is True
    assert status["document_count"] == 1


def test_create_rejects_unknown_provider(monkeypatch, tmp_path: Path) -> None:
    """Unknown provider strings fail creation with HTTP 400 instead of defaulting."""
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={"name": "kb-unknown", "rag_provider": "no_such_engine"},
            files=_upload_payload(),
        )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "Unknown RAG provider" in detail
    assert "library_search" in detail
    assert "kb-unknown" not in manager.config["knowledge_bases"]


@pytest.mark.parametrize("form", [{}, {"rag_provider": ""}])
def test_create_defaults_new_kb_to_library_search(
    monkeypatch, tmp_path: Path, form, library_search
) -> None:
    """A new KB with no provider named gets library_search."""
    manager = knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={"name": "kb-default", **form},
            files=_upload_payload(),
        )

    assert response.status_code == 200
    assert manager.config["knowledge_bases"]["kb-default"]["rag_provider"] == "library_search"
    assert manager.config["knowledge_bases"]["kb-default"]["status"] == "ready"


def test_create_rejects_invalid_files_before_registering_kb(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={"name": "kb-invalid", "rag_provider": "library_search"},
            files=_invalid_upload_payload(),
        )

    assert response.status_code == 400
    assert "unsupported file type" in response.json()["detail"].lower()
    assert "kb-invalid" not in manager.config["knowledge_bases"]


def test_create_rejects_invalid_kb_name_before_registering_kb(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={"name": "bad/name", "rag_provider": "library_search"},
            files=_upload_payload(),
        )

    assert response.status_code == 400
    assert "reserved characters" in response.json()["detail"].lower()
    assert manager.config["knowledge_bases"] == {}


def test_create_normalizes_uploaded_extension_to_lowercase(monkeypatch, tmp_path: Path) -> None:
    knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases",
            data={"name": "kb-uppercase", "rag_provider": "library_search"},
            files=_uppercase_upload_payload(),
        )

    assert response.status_code == 200
    assert response.json()["files"] == ["报告.pdf"]
    assert (
        knowledge_router_module.current_kb_base_dir() / "kb-uppercase" / "raw" / "报告.pdf"
    ).exists()


@pytest.mark.parametrize(("role", "fail"), [("user", False), ("admin", True)])
def test_initialization_task_installs_owner_scope_and_restores_caller(
    monkeypatch, tmp_path: Path, role: str, fail: bool, make_user
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "kb", {"path": "kb", "status": "initializing"})
    raw_dir = manager.base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    owner = make_user(f"owner-{role}", role=role)
    ambient = make_user("ambient")

    async def process_documents():
        assert get_current_user_or_none() == owner
        if fail:
            raise RuntimeError("indexing failed")

    from deeptutor.knowledge.initializer import KnowledgeBaseInitializer

    initializer = KnowledgeBaseInitializer(
        "kb", base_dir=str(manager.base_dir), owner=owner, rag_provider="library_search"
    )
    initializer.process_documents = process_documents
    token = set_current_user(ambient)
    try:
        asyncio.run(
            knowledge_router_module.run_initialization_task(
                initializer, f"owner-scope-{role}-{fail}"
            )
        )
        assert get_current_user_or_none() == ambient
    finally:
        reset_current_user(token)


def test_upload_returns_409_when_kb_needs_reindex(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "legacy-kb",
        {
            "path": "legacy-kb",
            "rag_provider": "library_search",
            "needs_reindex": True,
            "status": "needs_reindex",
        },
    )
    (manager.base_dir / "legacy-kb").mkdir(parents=True, exist_ok=True)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/legacy-kb/upload", files=_upload_payload())

    assert response.status_code == 409
    assert "needs reindex" in response.json()["detail"].lower()


def test_upload_rejects_unknown_provider(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "ready-kb",
        {
            "path": "ready-kb",
            "rag_provider": "library_search",
            "needs_reindex": False,
            "status": "ready",
        },
    )
    (manager.base_dir / "ready-kb").mkdir(parents=True, exist_ok=True)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/ready-kb/upload",
            data={"rag_provider": "no_such_engine"},
            files=_upload_payload(),
        )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "Unknown RAG provider" in detail
    assert "library_search" in detail


def test_upload_ready_kb_returns_task_id(monkeypatch, tmp_path: Path, library_search) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "ready-kb",
        {
            "path": "ready-kb",
            "rag_provider": "library_search",
            "needs_reindex": False,
            "status": "ready",
        },
    )
    seed_library(
        manager.base_dir / "ready-kb",
        library_search.fresh_label(),
        {"existing.txt": "Synthetic existing library content."},
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/ready-kb/upload", files=_upload_payload())

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    assert (manager.base_dir / "ready-kb" / "raw" / "demo.txt").read_text() == "hello"
    assert manager._load_config()["knowledge_bases"]["ready-kb"]["status"] == "ready"


def test_upload_queues_real_processing_task_and_persists_start_state(
    monkeypatch, tmp_path: Path, library_search
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "ready-kb",
        {
            "path": "ready-kb",
            "rag_provider": "library_search",
            "needs_reindex": False,
            "status": "ready",
        },
    )
    (manager.base_dir / "ready-kb" / "metadata.json").write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}),
        encoding="utf-8",
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/ready-kb/upload", files=_upload_payload())

    assert response.status_code == 200
    entry = manager.config["knowledge_bases"]["ready-kb"]
    assert entry["status"] == "processing"
    assert entry["progress"]["stage"] == "starting"
    assert entry["progress"]["task_id"] == response.json()["task_id"]
