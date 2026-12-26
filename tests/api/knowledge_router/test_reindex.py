# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.access.account import (
    get_current_user,
)
from tests._knowledge_router_import import import_knowledge_router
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
    _store_entry,
    _write_ready_cheap_first_version,
)


def test_reindex_accepts_default_alias(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "actual-kb",
        {
            "path": "actual-kb",
            "status": "ready",
        },
    )

    class _Signature:
        def hash(self) -> str:
            return "sig"

    embedding_signature = importlib.import_module("deeptutor.services.rag.embedding_signature")
    index_versioning = importlib.import_module("deeptutor.services.rag.index_versioning")
    monkeypatch.setattr(
        embedding_signature, "signature_from_embedding_config", lambda: _Signature()
    )
    monkeypatch.setattr(index_versioning, "find_matching_version", lambda *_args, **_kwargs: None)

    async def _noop_reindex_task(*_args, **_kwargs):
        return None

    monkeypatch.setattr(knowledge_router_module, "run_reindex_task", _noop_reindex_task)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/default/reindex")

    assert response.status_code == 200
    body = response.json()
    assert body["noop"] is False
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    assert manager.config["knowledge_bases"]["actual-kb"]["status"] == "initializing"


def test_reindex_error_status_bypasses_existing_match_noop(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "failed-kb",
        {
            "path": "failed-kb",
            "status": "error",
            "progress": {"stage": "error", "message": "previous indexing failed"},
        },
    )

    class _Signature:
        def hash(self) -> str:
            return "sig"

    embedding_signature = importlib.import_module("deeptutor.services.rag.embedding_signature")
    index_versioning = importlib.import_module("deeptutor.services.rag.index_versioning")
    monkeypatch.setattr(
        embedding_signature, "signature_from_embedding_config", lambda: _Signature()
    )
    monkeypatch.setattr(
        index_versioning,
        "find_matching_version",
        lambda *_args, **_kwargs: {"layout": "flat", "ready": True},
    )

    async def _noop_reindex_task(*_args, **_kwargs):
        return None

    monkeypatch.setattr(knowledge_router_module, "run_reindex_task", _noop_reindex_task)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/failed-kb/reindex")

    assert response.status_code == 200
    body = response.json()
    assert body["noop"] is False
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    assert manager.config["knowledge_bases"]["failed-kb"]["status"] == "initializing"


@pytest.mark.parametrize("embedding_changed", [False, True])
def test_reindex_task_persists_completed_progress(
    monkeypatch, tmp_path: Path, embedding_changed: bool
) -> None:
    from deeptutor.services.embedding.config import EmbeddingConfig
    from deeptutor.services.rag.pipelines.lightrag import storage

    embedding = EmbeddingConfig(model="original", dim=3, api_key="test-key")
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_config", lambda: embedding)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag.engine.installed_version", lambda: "1.5.7rc2"
    )
    base_dir = knowledge_router_module.current_kb_base_dir()
    raw_dir = base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "fixture.txt").write_text("synthetic fixture", encoding="utf-8")
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "lightrag",
                        "status": "processing",
                        "needs_reindex": True,
                        "embedding_mismatch": {"reason": "test"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    class _SuccessfulRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **kwargs) -> bool:
            kwargs["progress_callback"](1, 1)
            version = base_dir / "kb" / "version-1"
            version.mkdir()
            (version / "kv_store_doc_status.json").write_text(
                json.dumps({"fixture": {"status": "processed"}}), encoding="utf-8"
            )
            storage.write_meta(version)
            kwargs["indexed_file_callback"]([str(raw_dir / "fixture.txt")])
            if embedding_changed:
                embedding.model = "later-default"
            return True

    rag_service_module = importlib.import_module("deeptutor.services.rag.service")
    manager = knowledge_router_module.current_kb_manager()
    base_dir = manager.base_dir
    raw_dir = base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rag_service_module, "RAGService", _SuccessfulRagService)
    asyncio.run(
        knowledge_router_module.run_reindex_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            task_id="reindex-success-test",
            signature_hash="lightrag",
        )
    )

    progress = json.loads((base_dir / "kb" / ".progress.json").read_text(encoding="utf-8"))
    assert progress == {
        "kb_name": "kb",
        "task_id": "reindex-success-test",
        "stage": "completed",
        "message": "Re-index complete",
        "current": 1,
        "total": 1,
        "file_name": "",
        "progress_percent": 100,
        "timestamp": progress["timestamp"],
        "indexed_count": 1,
        "index_changed": True,
        "index_action": "reindex",
    }
    monkeypatch.setattr(
        knowledge_router_module,
        "resolve_kb",
        lambda _name: SimpleNamespace(name="kb", base_dir=base_dir),
    )
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/kb/progress")
    assert response.status_code == 200
    assert response.json() == progress

    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    assert entry["status"] == "ready"
    assert "progress" not in entry
    assert entry["last_indexed_count"] == 1
    assert entry["last_indexed_action"] == "reindex"
    assert bool(entry.get("needs_reindex")) is embedding_changed
    assert bool(entry.get("embedding_mismatch")) is embedding_changed
    metadata = json.loads((base_dir / "kb" / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["file_hashes"] == {
        "fixture.txt": hashlib.sha256(b"synthetic fixture").hexdigest()
    }


def test_reindex_records_only_files_confirmed_in_cheap_first(monkeypatch, tmp_path: Path) -> None:
    """A reindexed file is a duplicate; one skipped by parsing remains retryable (#1481)."""
    from deeptutor.knowledge.add_documents import DocumentAdder

    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    indexed = raw_dir / "indexed.txt"
    skipped = raw_dir / "skipped.txt"
    indexed.write_text("indexed content", encoding="utf-8")
    skipped.write_text("parse failed", encoding="utf-8")
    (kb_dir / "metadata.json").write_text(
        json.dumps({"file_hashes": {"removed.txt": "stale"}}), encoding="utf-8"
    )
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {"path": "kb", "rag_provider": "cheap_first", "status": "processing"}
                }
            }
        ),
        encoding="utf-8",
    )

    class _SuccessfulRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **kwargs) -> bool:
            kwargs["indexed_file_callback"]([str(indexed)])
            _write_ready_cheap_first_version(kb_dir)
            return True

    rag_service_module = importlib.import_module("deeptutor.services.rag.service")
    monkeypatch.setattr(rag_service_module, "RAGService", _SuccessfulRagService)

    asyncio.run(
        knowledge_router_module.run_reindex_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            task_id="reindex-hashes-test",
            signature_hash="sig",
        )
    )

    metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["file_hashes"] == {
        "indexed.txt": hashlib.sha256(b"indexed content").hexdigest()
    }
    assert metadata["last_indexed_count"] == 1
    progress = json.loads((kb_dir / ".progress.json").read_text(encoding="utf-8"))
    assert progress["indexed_count"] == 1
    adder = DocumentAdder("kb", base_dir=str(base_dir), rag_provider="cheap_first")
    duplicate = tmp_path / "indexed.txt"
    duplicate.write_text("indexed content", encoding="utf-8")
    retry = tmp_path / "skipped.txt"
    retry.write_text("parse failed", encoding="utf-8")
    assert adder.add_documents([str(duplicate)]) == []
    assert adder.add_documents([str(retry)]) == [skipped]


def test_reindex_task_preserves_prepublication_failure(monkeypatch, tmp_path: Path) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    raw_dir = base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "fixture.txt").write_text("fixture", encoding="utf-8")
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "lightrag",
                        "status": "processing",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    class _FailingRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **_kwargs) -> bool:
            raise RuntimeError("original indexing failure")

    rag_service_module = importlib.import_module("deeptutor.services.rag.service")
    monkeypatch.setattr(rag_service_module, "RAGService", _FailingRagService)
    task_id = knowledge_router_module._build_unique_task_id("kb_reindex", "prepublish-fail")

    asyncio.run(
        knowledge_router_module.run_reindex_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            task_id=task_id,
            signature_hash="lightrag",
        )
    )

    task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(task_id)
    assert task is not None
    assert task["status"] == "error"
    assert task["error"] == "original indexing failure"


def test_reindex_task_surfaces_failed_error_progress_write(
    monkeypatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A failing error-progress write must not vanish silently.

    The rebuild's task-level failure stays authoritative; the router logs the
    degraded progress write instead of swallowing it with ``except: pass``.
    """
    base_dir = knowledge_router_module.current_kb_base_dir()
    raw_dir = base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "fixture.txt").write_text("fixture", encoding="utf-8")
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "lightrag",
                        "status": "processing",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    class _FailingRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **_kwargs) -> bool:
            raise RuntimeError("original indexing failure")

    rag_service_module = importlib.import_module("deeptutor.services.rag.service")
    monkeypatch.setattr(rag_service_module, "RAGService", _FailingRagService)

    class _ErrorWriteFailsTracker(knowledge_router_module.ProgressTracker):
        def update(self, stage, *args, **kwargs):
            if stage is knowledge_router_module.ProgressStage.ERROR:
                raise OSError("synthetic error progress write failure")
            return super().update(stage, *args, **kwargs)

    monkeypatch.setattr(knowledge_router_module, "ProgressTracker", _ErrorWriteFailsTracker)

    task_id = knowledge_router_module._build_unique_task_id("kb_reindex", "error-progress")
    with caplog.at_level(logging.WARNING, logger="deeptutor.api.routers.knowledge"):
        asyncio.run(
            knowledge_router_module.run_reindex_task(
                owner=get_current_user(),
                kb_name="kb",
                base_dir=str(base_dir),
                task_id=task_id,
                signature_hash="lightrag",
            )
        )

    task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(task_id)
    assert task is not None
    assert task["status"] == "error"
    assert task["error"] == "original indexing failure"
    warnings = [
        record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING
    ]
    assert any("error progress" in message and "kb" in message for message in warnings), warnings


@pytest.mark.parametrize("failed_sink", ["progress_file", "central_config"])
def test_reindex_task_does_not_report_a_published_version_as_failed_when_bookkeeping_fails(
    monkeypatch, tmp_path: Path, failed_sink: str
) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    raw_dir = base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "fixture.txt").write_text("synthetic fixture", encoding="utf-8")
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "lightrag",
                        "status": "processing",
                        "needs_reindex": True,
                        "embedding_mismatch": {"reason": "test"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    class _SuccessfulRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **kwargs) -> bool:
            kwargs["progress_callback"](1, 1)
            return True

    rag_service_module = importlib.import_module("deeptutor.services.rag.service")
    manager_module = importlib.import_module("deeptutor.knowledge.manager")
    progress_module = importlib.import_module("deeptutor.knowledge.progress_tracker")
    task_manager = knowledge_router_module.TaskIDManager.get_instance()
    task_id = knowledge_router_module._build_unique_task_id(
        "kb_reindex", f"terminal-persistence-{failed_sink}"
    )
    manager = manager_module.KnowledgeBaseManager(base_dir=str(base_dir))
    monkeypatch.setattr(rag_service_module, "RAGService", _SuccessfulRagService)

    if failed_sink == "progress_file":
        original_atomic_write_json = progress_module.atomic_write_json

        def _fail_completed_progress_file(path: Path, payload: dict) -> None:
            if path.name == ".progress.json" and payload.get("stage") == "completed":
                raise OSError("synthetic completed progress failure")
            original_atomic_write_json(path, payload)

        monkeypatch.setattr(progress_module, "atomic_write_json", _fail_completed_progress_file)
    else:
        original_update_kb_status = manager_module.KnowledgeBaseManager.update_kb_status

        def _fail_ready_status(self, name: str, status: str, progress=None) -> None:
            if name == "kb" and status == "ready":
                raise OSError("synthetic ready status failure")
            original_update_kb_status(self, name=name, status=status, progress=progress)

        monkeypatch.setattr(
            manager_module.KnowledgeBaseManager,
            "update_kb_status",
            _fail_ready_status,
        )

    asyncio.run(
        knowledge_router_module.run_reindex_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            task_id=task_id,
            signature_hash="lightrag",
        )
    )

    task = task_manager.get_task_metadata(task_id)
    assert task is not None
    assert task["status"] == "completed"
    progress = json.loads((base_dir / "kb" / ".progress.json").read_text(encoding="utf-8"))
    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    if failed_sink == "progress_file":
        assert progress["stage"] != "error"
        assert entry["status"] == "ready"
    else:
        assert progress["stage"] == "completed"
        assert entry["status"] == "processing"
    assert entry["needs_reindex"] is True
    assert entry["embedding_mismatch"] == {"reason": "test"}


def test_retry_error_status_queues_reindex(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "failed-kb",
        {
            "path": "failed-kb",
            "status": "error",
            "progress": {"stage": "error", "message": "previous indexing failed"},
        },
    )

    class _Signature:
        def hash(self) -> str:
            return "sig"

    embedding_signature = importlib.import_module("deeptutor.services.rag.embedding_signature")
    index_versioning = importlib.import_module("deeptutor.services.rag.index_versioning")
    monkeypatch.setattr(
        embedding_signature, "signature_from_embedding_config", lambda: _Signature()
    )
    monkeypatch.setattr(
        index_versioning,
        "find_matching_version",
        lambda *_args, **_kwargs: {"layout": "flat", "ready": True},
    )

    async def _noop_reindex_task(*_args, **_kwargs):
        return None

    monkeypatch.setattr(knowledge_router_module, "run_reindex_task", _noop_reindex_task)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/failed-kb/retry")

    assert response.status_code == 200
    body = response.json()
    assert body["noop"] is False
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    assert manager.config["knowledge_bases"]["failed-kb"]["status"] == "initializing"


def test_retry_rejects_non_error_kb(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "ready-kb",
        {
            "path": "ready-kb",
            "status": "ready",
        },
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/ready-kb/retry")

    assert response.status_code == 409
    assert "not in an error state" in response.json()["detail"]
