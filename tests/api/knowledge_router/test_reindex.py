# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
from pathlib import Path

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
)


def _seed_library_search_kb(
    name: str,
    text: str,
    *,
    service,
    status: str = "ready",
    needs_reindex: bool = False,
):
    from tests._support.library_seed import seed_library

    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        name,
        {
            "path": name,
            "rag_provider": "library_search",
            "status": status,
            "needs_reindex": needs_reindex,
        },
    )
    source = manager.base_dir / name / "raw" / "notes.txt"
    seed_library(manager.base_dir / name, service.fresh_label(), {"notes.txt": text})
    return manager, source


def _run_real_reindex(name: str):
    with TestClient(_build_app(), headers=auth_headers()) as client:
        return client.post(f"/api/knowledge-bases/{name}/reindex")


def _search_index(base_dir: Path, name: str, query: str) -> str:
    del base_dir
    from deeptutor.tools.rag_tool import rag_search

    result = asyncio.run(rag_search(query=query, kb_name=name))
    return str(result.get("answer") or result.get("content") or "")


def _write_reindex_source(
    base_dir: Path, service, provider: str = "library_search", *, needs_reindex: bool = False
) -> Path:
    from tests._support.library_seed import seed_library

    kb_dir = base_dir / "kb"
    source = kb_dir / "raw" / "fixture.txt"
    seed_library(
        kb_dir,
        service.fresh_label(),
        {"fixture.txt": "Synthetic source text for a rebuild."},
    )
    manager_module = importlib.import_module("deeptutor.knowledge.manager")
    manager = manager_module.KnowledgeBaseManager(base_dir=str(base_dir))
    _store_entry(
        manager,
        "kb",
        {
            "path": "kb",
            "rag_provider": provider,
            "status": "processing",
            "needs_reindex": needs_reindex,
            **({"embedding_mismatch": {"reason": "synthetic"}} if needs_reindex else {}),
        },
    )
    return source


def _run_reindex_task(base_dir: Path, task_id: str, signature_hash: str = "library_search") -> None:
    asyncio.run(
        knowledge_router_module.run_reindex_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            task_id=task_id,
            signature_hash=signature_hash,
        )
    )


def _assert_completed_reindex(base_dir: Path) -> None:
    progress = json.loads((base_dir / "kb" / ".progress.json").read_text(encoding="utf-8"))
    assert progress["stage"] == "completed"
    assert progress["progress_percent"] == 100
    assert progress["indexed_count"] == 1
    assert progress["index_action"] == "reindex"

    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    assert entry["status"] == "ready"
    assert "progress" not in entry
    assert entry["last_indexed_count"] == 1
    assert entry["last_indexed_action"] == "reindex"
    assert entry["needs_reindex"] is False
    assert "embedding_mismatch" not in entry


def test_reindex_accepts_default_alias(tmp_path: Path, library_search) -> None:
    manager, _ = _seed_library_search_kb(
        "actual-kb",
        "Redwood needles stay green through winter.",
        service=library_search,
        needs_reindex=True,
    )
    manager.set_default("actual-kb")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/default/reindex")

    assert response.status_code == 200
    body = response.json()
    assert body["noop"] is False
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    persisted = json.loads((manager.base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["actual-kb"]
    assert entry["status"] == "ready"
    assert entry["needs_reindex"] is False
    progress = json.loads(
        (manager.base_dir / "actual-kb" / ".progress.json").read_text(encoding="utf-8")
    )
    assert progress["stage"] == "completed"
    assert progress["progress_percent"] == 100
    assert progress["indexed_count"] == 1
    assert progress["index_action"] == "reindex"
    assert "Redwood needles stay green" in _search_index(
        manager.base_dir, "actual-kb", "Redwood needles"
    )


def test_reindex_error_status_rebuilds_even_with_ready_index(
    tmp_path: Path, library_search
) -> None:
    manager, source = _seed_library_search_kb(
        "failed-kb", "Copper conducts heat through the sample.", service=library_search
    )
    first = _run_real_reindex("failed-kb")
    assert first.status_code == 200
    source.write_text("Copper conducts heat; silver conducts it even better.", encoding="utf-8")
    manager.update_kb_status(
        "failed-kb",
        "error",
        {"stage": "error", "message": "previous indexing failed", "error": "synthetic"},
    )
    response = _run_real_reindex("failed-kb")

    assert response.status_code == 200
    body = response.json()
    assert body["noop"] is False
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    assert "silver conducts it even better" in _search_index(
        manager.base_dir, "failed-kb", "silver conducts"
    )


def test_reindex_task_persists_completed_progress(tmp_path: Path, library_search) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    source = _write_reindex_source(base_dir, library_search, needs_reindex=True)
    _run_reindex_task(base_dir, "reindex-success-test")

    _assert_completed_reindex(base_dir)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/kb/progress")
    progress = json.loads((base_dir / "kb" / ".progress.json").read_text(encoding="utf-8"))
    assert response.status_code == 200
    assert response.json() == progress

    metadata = json.loads((base_dir / "kb" / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["file_hashes"] == {
        "fixture.txt": hashlib.sha256(source.read_bytes()).hexdigest()
    }
    assert "Synthetic source text" in _search_index(base_dir, "kb", "Synthetic rebuild")


def test_reindex_records_only_files_confirmed_in_library_search(
    tmp_path: Path, library_search
) -> None:
    """Only readable source files receive hashes; a corrupt file remains retryable."""
    from deeptutor.knowledge.add_documents import DocumentAdder

    manager, _indexed = _seed_library_search_kb(
        "kb", "Orchids store water in thick roots.", service=library_search
    )
    base_dir = manager.base_dir
    kb_dir = base_dir / "kb"
    skipped = kb_dir / "raw" / "skipped.docx"
    skipped.write_bytes(b"not-a-zip-file")
    metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    metadata["file_hashes"] = {"removed.txt": "stale"}
    (kb_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")

    _run_reindex_task(base_dir, "reindex-hashes-test")

    metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["file_hashes"] == {
        "notes.txt": hashlib.sha256(b"Orchids store water in thick roots.").hexdigest()
    }
    assert metadata["last_indexed_count"] == 1
    progress = json.loads((kb_dir / ".progress.json").read_text(encoding="utf-8"))
    assert progress["indexed_count"] == 1
    assert "Orchids store water" in _search_index(base_dir, "kb", "Orchids water")
    adder = DocumentAdder("kb", base_dir=str(base_dir), rag_provider="library_search")
    duplicate = tmp_path / "notes.txt"
    duplicate.write_text("Orchids store water in thick roots.", encoding="utf-8")
    assert adder.add_documents([str(duplicate)]) == []


def test_unreadable_reindex_source_can_be_retried(tmp_path: Path, library_search) -> None:
    from deeptutor.knowledge.add_documents import DocumentAdder

    manager, _ = _seed_library_search_kb("kb", "Moss retains water.", service=library_search)
    skipped = manager.base_dir / "kb" / "raw" / "skipped.docx"
    skipped.write_bytes(b"not-a-zip-file")
    retry = tmp_path / "skipped.docx"
    retry.write_bytes(b"not-a-zip-file")

    adder = DocumentAdder("kb", base_dir=str(manager.base_dir), rag_provider="library_search")
    assert adder.add_documents([str(retry)]) == [skipped]


def test_reindex_task_preserves_prepublication_failure(tmp_path: Path, library_search) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    source = _write_reindex_source(base_dir, library_search)
    source.rename(source.with_suffix(".docx"))
    source = source.with_suffix(".docx")
    task_id = knowledge_router_module._build_unique_task_id("kb_reindex", "prepublish-fail")
    _run_reindex_task(base_dir, task_id)

    task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(task_id)
    assert task is not None
    assert task["status"] == "error"
    assert "does not look like a valid Office file" in task["error"]
    assert _search_index(base_dir, "kb", "Synthetic source text")


def test_reindex_task_surfaces_failed_error_progress_write(
    monkeypatch, tmp_path: Path, library_search
) -> None:
    """The indexing error remains authoritative when the error-progress write fails."""
    base_dir = knowledge_router_module.current_kb_base_dir()
    source = _write_reindex_source(base_dir, library_search)
    source.rename(source.with_suffix(".docx"))
    source = source.with_suffix(".docx")
    progress_module = importlib.import_module("deeptutor.knowledge.progress_tracker")
    original_write = progress_module.atomic_write_json
    failed_writes: list[Path] = []

    def fail_error_progress(path: Path, payload: dict) -> None:
        if path.name == ".progress.json" and payload.get("stage") == "error":
            failed_writes.append(path)
            raise OSError("synthetic error progress write failure")
        original_write(path, payload)

    monkeypatch.setattr(progress_module, "atomic_write_json", fail_error_progress)

    task_id = knowledge_router_module._build_unique_task_id("kb_reindex", "error-progress")
    _run_reindex_task(base_dir, task_id)

    task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(task_id)
    assert task is not None
    assert task["status"] == "error"
    assert "does not look like a valid Office file" in task["error"]
    assert failed_writes == [base_dir / "kb" / ".progress.json"]
    progress = json.loads((base_dir / "kb" / ".progress.json").read_text(encoding="utf-8"))
    assert progress["stage"] != "error"


@pytest.mark.parametrize("failed_sink", ["progress_file", "central_config"])
def test_reindex_task_does_not_report_a_published_version_as_failed_when_bookkeeping_fails(
    monkeypatch, tmp_path: Path, failed_sink: str, library_search
) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    _write_reindex_source(base_dir, library_search, needs_reindex=True)
    progress_module = importlib.import_module("deeptutor.knowledge.progress_tracker")
    task_manager = knowledge_router_module.TaskIDManager.get_instance()
    task_id = knowledge_router_module._build_unique_task_id(
        "kb_reindex", f"terminal-persistence-{failed_sink}"
    )
    failed_writes: list[Path] = []
    if failed_sink == "progress_file":
        original_atomic_write_json = progress_module.atomic_write_json

        def _fail_completed_progress_file(path: Path, payload: dict) -> None:
            if path.name == ".progress.json" and payload.get("stage") == "completed":
                failed_writes.append(path)
                raise OSError("synthetic completed progress failure")
            original_atomic_write_json(path, payload)

        monkeypatch.setattr(progress_module, "atomic_write_json", _fail_completed_progress_file)
    else:
        manager_module = importlib.import_module("deeptutor.knowledge.manager")
        original_write = manager_module.atomic_write_json

        def _fail_ready_status_file(path: Path, payload: dict, *, durable: bool = False) -> None:
            if (
                path.name == "kb_config.json"
                and payload.get("knowledge_bases", {}).get("kb", {}).get("status") == "ready"
            ):
                failed_writes.append(path)
                raise OSError("synthetic ready status persistence failure")
            original_write(path, payload, durable=durable)

        monkeypatch.setattr(manager_module, "atomic_write_json", _fail_ready_status_file)

    _run_reindex_task(base_dir, task_id)

    # Preconditions are checked without ``assert``, so that only the report can fail as expected.
    if not failed_writes:
        raise RuntimeError("the write that should fail was never tried")
    if "Synthetic source text" not in _search_index(base_dir, "kb", "synthetic source"):
        raise RuntimeError("the rebuilt index cannot be searched")
    task = task_manager.get_task_metadata(task_id)
    if task is None:
        raise RuntimeError("the task is not on record")
    assert task["status"] == "completed"


def test_reindex_shows_the_library_as_queued_before_the_rebuild_starts(library_search) -> None:
    manager, _source = _seed_library_search_kb(
        "queued-kb", "Granite cools slowly.", service=library_search
    )
    seen: list[dict] = []
    app = _build_app()

    async def watched(scope, receive, send):
        async def answer(message):
            # The answer leaves before the background task starts.
            if message["type"] == "http.response.start":
                config = json.loads((manager.base_dir / "kb_config.json").read_text("utf-8"))
                seen.append(config["knowledge_bases"]["queued-kb"])
            await send(message)

        await app(scope, receive, answer)

    with TestClient(watched, headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/queued-kb/reindex")

    assert response.status_code == 200, response.text
    [entry] = seen
    assert entry["status"] == "initializing"
    assert entry["progress"]["task_id"] == response.json()["task_id"]
    after = json.loads((manager.base_dir / "kb_config.json").read_text("utf-8"))
    assert after["knowledge_bases"]["queued-kb"]["status"] == "ready"


def test_retry_error_status_rebuilds_real_library_search_index(
    tmp_path: Path, library_search
) -> None:
    manager, source = _seed_library_search_kb(
        "failed-kb",
        "Basalt forms when lava cools quickly.",
        service=library_search,
        status="error",
    )
    source.write_text("Basalt forms when lava cools quickly near the surface.", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/failed-kb/retry")

    assert response.status_code == 200
    body = response.json()
    assert body["noop"] is False
    assert isinstance(body.get("task_id"), str) and body["task_id"]
    persisted = json.loads((manager.base_dir / "kb_config.json").read_text(encoding="utf-8"))
    assert persisted["knowledge_bases"]["failed-kb"]["status"] == "ready"
    assert "near the surface" in _search_index(manager.base_dir, "failed-kb", "Basalt surface")


def test_move_is_rejected_while_library_search_reindex_owns_library(
    tmp_path: Path, library_search
) -> None:
    from deeptutor.knowledge.library_work import working_on

    manager, source = _seed_library_search_kb(
        "kb", "Tides follow the Moon's gravity.", service=library_search
    )
    target = manager.base_dir / "kb" / "raw" / "Archive"
    target.mkdir()
    manager.update_kb_status("kb", "processing")

    with working_on(manager.base_dir / "kb"):
        with TestClient(_build_app(), headers=auth_headers()) as client:
            listing = client.get("/api/knowledge-bases/kb/files")
            assert listing.status_code == 200, listing.text
            [document] = [f for f in listing.json()["files"] if f["type"] == "file"]
            response = client.post(
                "/api/knowledge-bases/kb/files/move",
                json={"document_id": document["document_id"], "dest_folder": target.name},
            )

    assert response.status_code == 409
    assert "indexing is running" in response.json()["detail"]
    assert source.is_file()
    assert not (target / source.name).exists()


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
