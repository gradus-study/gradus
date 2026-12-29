"""Published indexes stay successful when completion records need another write."""

import importlib
import json
import logging

from fastapi.testclient import TestClient
import pytest

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.services.rag.library_search_readers import read_document_passages
from tests.account_fixtures import auth_headers
from tests.api.knowledge_router.support import _build_app, knowledge_router_module


def _indexed_text(base_dir, kb_name):
    kb_dir = base_dir / kb_name
    documents = document_registry(kb_dir / "metadata.json")
    return "\n".join(
        passage["content"]
        for document_id in documents
        for passage in read_document_passages(kb_dir, document_id)
    )


def _fail_completion_write(monkeypatch, sink, action, *, persistent=False):
    modules = {
        "progress_file": "deeptutor.knowledge.progress_tracker",
        "central_config": "deeptutor.knowledge.manager",
        "metadata": (
            "deeptutor.api.routers.knowledge"
            if action == "reindex"
            else "deeptutor.knowledge.add_documents"
        ),
    }
    module = importlib.import_module(modules[sink])
    original = module.atomic_write_json
    failures = []

    def write(path, payload, **kwargs):
        terminal = (
            path.name == ".progress.json" and payload.get("stage") == "completed"
            if sink == "progress_file"
            else (
                path.name == "kb_config.json"
                and payload.get("knowledge_bases", {}).get("notes", {}).get("status") == "ready"
                if sink == "central_config"
                else path.name == "metadata.json" and payload.get("last_indexed_action") == action
            )
        )
        if terminal and (persistent or not failures):
            failures.append(path)
            raise OSError("synthetic completion disk failure")
        return original(path, payload, **kwargs)

    monkeypatch.setattr(module, "atomic_write_json", write)
    return failures


@pytest.mark.parametrize("action", ["reindex", "upload"])
@pytest.mark.parametrize("sink", ["progress_file", "central_config", "metadata"])
def test_published_index_retries_completion_records(
    monkeypatch, action, sink, caplog, library_search
):
    manager = knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases", data={"name": "notes"})
        assert response.status_code == 200, response.text
        if action == "reindex":
            raw = manager.base_dir / "notes" / "raw"
            (raw / "note.txt").write_text("Copper conducts heat.", encoding="utf-8")
        failures = _fail_completion_write(monkeypatch, sink, action)
        response = client.post(
            f"/api/knowledge-bases/notes/{action}",
            **(
                {"files": [("files", ("note.txt", b"Copper conducts heat.", "text/plain"))]}
                if action == "upload"
                else {}
            ),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]
        task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(task_id)
        assert failures, "The completion write was not exercised"
        assert task["status"] == "completed", task
        progress = client.get("/api/knowledge-bases/notes/progress")
        assert progress.json()["stage"] == "completed", progress.text
        details = client.get("/api/knowledge-bases/notes")
        assert details.json()["status"] == "ready", details.text
    assert "Copper conducts heat" in _indexed_text(manager.base_dir, "notes")
    metadata = json.loads((manager.base_dir / "notes" / "metadata.json").read_text())
    assert metadata["last_indexed_count"] == 1
    assert metadata["last_indexed_action"] == action
    assert "completion bookkeeping failed" in caplog.text
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    if action == "upload":
        assert len(metadata["update_history"]) == 1


@pytest.mark.parametrize("sink", ["progress_file", "central_config", "metadata"])
@pytest.mark.parametrize("action", ["upload", "reindex"])
def test_published_index_stays_completed_during_persistent_record_failure(
    monkeypatch, sink, action, caplog, library_search
):
    manager = knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        assert client.post("/api/knowledge-bases", data={"name": "notes"}).status_code == 200
        if action == "reindex":
            (manager.base_dir / "notes" / "raw" / "note.txt").write_text("Copper conducts heat.")
            manager.config["knowledge_bases"]["notes"]["needs_reindex"] = True
            manager._save_config()
        failures = _fail_completion_write(monkeypatch, sink, action, persistent=True)
        response = client.post(
            f"/api/knowledge-bases/notes/{action}",
            **(
                {"files": [("files", ("note.txt", b"Copper conducts heat.", "text/plain"))]}
                if action == "upload"
                else {}
            ),
        )
        assert response.status_code == 200, response.text
        task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(
            response.json()["task_id"]
        )
        assert len(failures) == 2
        assert task["status"] == "completed", task
        assert client.get("/api/knowledge-bases/notes/progress").json()["stage"] == "completed"
        assert client.get("/api/knowledge-bases/notes").json()["status"] == "ready"
        if action == "reindex" and sink == "progress_file":
            manager.config = manager._load_config()
            assert manager.get_kb_entry("notes")["needs_reindex"] is False
    assert "Copper conducts heat" in _indexed_text(manager.base_dir, "notes")
    assert "keeping the completed task" in caplog.text
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize("action", ["reindex", "upload"])
def test_unpublished_index_failure_remains_an_error(
    monkeypatch, action, library_search, caplog
):
    manager = knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        assert client.post("/api/knowledge-bases", data={"name": "notes"}).status_code == 200
        if action == "reindex":
            (manager.base_dir / "notes" / "raw" / "broken.docx").write_bytes(b"invalid zip")
        failures = _fail_completion_write(monkeypatch, "progress_file", action, persistent=True)
        response = client.post(
            f"/api/knowledge-bases/notes/{action}",
            **(
                {"files": [("files", ("broken.docx", b"invalid zip", "application/octet-stream"))]}
                if action == "upload"
                else {}
            ),
        )
        assert response.status_code == 200, response.text
        task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(
            response.json()["task_id"]
        )
        assert task["status"] == "error", task
        assert "valid Office file" in task["error"]
        assert "valid Office file" in caplog.text
        assert client.get("/api/knowledge-bases/notes/progress").json()["stage"] == "error"
        assert client.get("/api/knowledge-bases/notes").json()["status"] == "error"
        assert failures == []
    assert not list((manager.base_dir / "notes").glob("version-*"))


def test_completion_write_failure_without_indexed_documents_is_an_error(
    monkeypatch, library_search
):
    with TestClient(_build_app(), headers=auth_headers()) as client:
        assert client.post("/api/knowledge-bases", data={"name": "notes"}).status_code == 200
        failures = _fail_completion_write(monkeypatch, "progress_file", "upload", persistent=True)
        response = client.post(
            "/api/knowledge-bases/notes/upload",
            files=[("files", ("blank.txt", b"\n", "text/plain"))],
        )
        assert response.status_code == 200, response.text
        task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(
            response.json()["task_id"]
        )
        assert failures
        assert task["status"] == "error", task
        assert client.get("/api/knowledge-bases/notes/progress").json()["stage"] == "error"
        details = client.get("/api/knowledge-bases/notes").json()
        assert details["status"] == "error"


def test_failed_rebuild_does_not_treat_the_previous_published_version_as_success(
    library_search, caplog
):
    manager = knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        assert client.post("/api/knowledge-bases", data={"name": "notes"}).status_code == 200
        uploaded = client.post(
            "/api/knowledge-bases/notes/upload",
            files=[("files", ("note.txt", b"Copper conducts heat.", "text/plain"))],
        )
        assert uploaded.status_code == 200, uploaded.text
        source = manager.base_dir / "notes" / "raw" / "note.txt"
        source = source.rename(source.with_suffix(".docx"))
        source.write_bytes(b"invalid zip")
        rebuilt = client.post("/api/knowledge-bases/notes/reindex")
        assert rebuilt.status_code == 200, rebuilt.text
        task = knowledge_router_module.TaskIDManager.get_instance().get_task_metadata(
            rebuilt.json()["task_id"]
        )
        assert task["status"] == "error", task
        assert "valid Office file" in task["error"]
        assert "valid Office file" in caplog.text
        assert client.get("/api/knowledge-bases/notes/progress").json()["stage"] == "error"
        assert client.get("/api/knowledge-bases/notes").json()["status"] == "error"
    assert "Copper conducts heat" in _indexed_text(manager.base_dir, "notes")
