# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from deeptutor.access.account import (
    get_current_user,
)
from tests._knowledge_router_import import import_knowledge_router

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


from tests._support.library_seed import seed_library
from tests.api.knowledge_router.support import (
    _store_entry,
)


def test_upload_task_marks_provider_failures_as_error(
    monkeypatch, tmp_path: Path, library_search
) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    seed_library(kb_dir, library_search.fresh_label(), {"existing.txt": "Synthetic existing text."})
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "library_search",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source = tmp_path / "bad.pdf"
    source.write_bytes(b"%PDF-1.4\nsynthetic truncated document")

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(source)],
            task_id="upload-failure-test",
            rag_provider="library_search",
        )
    )

    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    assert entry["status"] == "error"
    assert "bad.pdf" in entry["last_error"]
    assert entry["progress"]["stage"] == "error"
    assert entry["progress"]["indexed_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("task", "kwargs"),
    [
        ("run_initialization_task", {"initializer": object(), "task_id": "retired-init"}),
        (
            "run_upload_processing_task",
            {"kb_name": "kb", "base_dir": "/tmp", "uploaded_file_paths": [], "task_id": "retired-upload"},
        ),
        (
            "run_reindex_task",
            {
                "kb_name": "kb",
                "base_dir": "/tmp",
                "task_id": "retired-reindex",
                "signature_hash": "hash",
            },
        ),
    ],
)
async def test_background_kb_tasks_reject_retired_storage_scopes(task, kwargs) -> None:
    with pytest.raises(ValueError, match="Explicit content workspaces are no longer supported"):
        await getattr(knowledge_router_module, task)(
            **kwargs, storage_workspace_id="retired-workspace"
        )


def test_upload_task_bootstraps_empty_library_search_kb(tmp_path: Path, library_search) -> None:
    """An empty LibrarySearch KB must accept its first upload."""
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    (kb_dir / "metadata.json").write_text(
        json.dumps(
            {
                "rag_provider": "library_search",
                "needs_reindex": False,
                "library_search_label": library_search.fresh_label(),
            }
        ),
        encoding="utf-8",
    )
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "library_search",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source = tmp_path / "README.md"
    source.write_text("hello", encoding="utf-8")

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(source)],
            task_id="upload-empty-kb-bootstrap",
            rag_provider="library_search",
        )
    )

    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    assert entry["status"] == "ready"
    assert "last_error" not in entry
    assert entry.get("last_indexed_count") == 1
    assert entry.get("last_indexed_action") == "upload"
    metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["file_hashes"] == {"README.md": hashlib.sha256(b"hello").hexdigest()}
    from deeptutor.services.rag.library_search_readers import read_library_statuses

    status = read_library_statuses([kb_dir])[kb_dir]
    assert status["usable"] is True
    assert status["document_count"] == 1


def test_upload_task_with_folder_root_preserves_subfolder_structure(
    tmp_path: Path, library_search
) -> None:
    """A linked-folder sync (folder_root set) stages a nested file under the
    same relative subpath in raw/, instead of flattening it to its basename
    and colliding with a same-named file from another subfolder (#866)."""
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    seed_library(kb_dir, library_search.fresh_label(), {"existing.txt": "Synthetic text."})
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "library_search",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    linked_folder = tmp_path / "linked"
    (linked_folder / "sub").mkdir(parents=True)
    doc = linked_folder / "sub" / "note.md"
    doc.write_text("hello", encoding="utf-8")

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(doc)],
            task_id="folder-sync-test",
            rag_provider="library_search",
            folder_root=str(linked_folder),
        )
    )

    assert (raw_dir / "sub" / "note.md").read_text(encoding="utf-8") == "hello"
    assert not (raw_dir / "note.md").exists()


def test_upload_progress_counts_completed_files_and_reports_reliable_stages(
    monkeypatch, tmp_path: Path, library_search
) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    seed_library(kb_dir, library_search.fresh_label(), {"existing.txt": "Synthetic existing text."})
    _store_entry(
        knowledge_router_module.current_kb_manager(),
        "kb",
        {"path": "kb", "rag_provider": "library_search", "status": "ready"},
    )
    source = tmp_path / "ok.txt"
    source.write_text("ok", encoding="utf-8")

    updates: list[tuple[str, int, int]] = []
    original_update = knowledge_router_module.ProgressTracker.update

    def _record_update(self, stage, message="", current=0, total=0, **kwargs):
        # Producers name a template plus its values so the web log box can
        # translate; record the line a consumer actually sees, which is what
        # this test is about.
        from deeptutor.knowledge.progress_tracker import render_message_template

        key = kwargs.get("message_key")
        rendered = message or (
            render_message_template(key, kwargs.get("message_params") or {}) if key else ""
        )
        updates.append((rendered, current, total))
        return original_update(
            self,
            stage,
            message,
            current=current,
            total=total,
            **kwargs,
        )

    monkeypatch.setattr(knowledge_router_module.ProgressTracker, "update", _record_update)

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(source)],
            task_id="upload-progress-test",
            rag_provider="library_search",
        )
    )

    assert updates == [
        ("Validating 1 file(s)...", 0, 1),
        ("Staged 1 new file(s)", 0, 1),
        ("Indexing ok.txt", 0, 1),
        ("Indexed ok.txt", 1, 1),
        ("Saving metadata...", 1, 1),
        ("Successfully processed 1 files!", 1, 1),
    ]


def _exercise_empty_library_search_kb_upload_workflow(
    monkeypatch, tmp_path, first_upload_fails, library_search
):
    """The Web's empty-KB workflow can index, retry, and add another file (#1458)."""
    from fastapi import BackgroundTasks

    from deeptutor.knowledge.progress_tracker import ProgressTracker

    manager = knowledge_router_module.current_kb_manager()
    base = manager.base_dir
    base.mkdir(exist_ok=True)
    calls = []
    if first_upload_fails:
        # Inject failure at the parser boundary: library_search's real indexing,
        # publication, metadata, and retry paths remain under test.
        import deeptutor.knowledge.add_documents as add_documents_module

        original_process = add_documents_module.DocumentAdder.process_new_documents

        async def fail_first(self, paths):
            calls.append(list(paths))
            if len(calls) == 1:
                raise RuntimeError("temporary indexing failure")
            return await original_process(self, paths)

        monkeypatch.setattr(add_documents_module.DocumentAdder, "process_new_documents", fail_first)

    async def workflow():
        await knowledge_router_module.create_knowledge_base(
            BackgroundTasks(),
            name="Medicine",
            files=[],
            rag_provider="library_search",
            rel_paths=None,
        )
        kb_dir = base / "Medicine"
        from deeptutor.services.rag.library_search_readers import has_library_identity

        assert has_library_identity(kb_dir) is True
        source = kb_dir / "raw" / "first.txt"
        source.write_text("First document", encoding="utf-8")

        async def upload(file, task):
            await knowledge_router_module.run_upload_processing_task(
                "Medicine",
                str(base),
                [str(file)],
                task,
                rag_provider="library_search",
                owner=get_current_user(),
            )

        await upload(source, "empty-kb-first")
        if first_upload_fails:
            assert ProgressTracker("Medicine", base).get_progress()["stage"] == "error"
            metadata = json.loads((kb_dir / "metadata.json").read_text())
            assert not metadata.get("file_hashes", {}).get("first.txt")
            await upload(source, "empty-kb-retry")
        assert ProgressTracker("Medicine", base).get_progress()["stage"] == "completed"
        second = kb_dir / "raw" / "second.txt"
        second.write_text("Second document", encoding="utf-8")
        await upload(second, "empty-kb-second")
        assert ProgressTracker("Medicine", base).get_progress()["stage"] == "completed"
        metadata = json.loads((kb_dir / "metadata.json").read_text())
        assert set(metadata["file_hashes"]) == {"first.txt", "second.txt"}
        assert len(calls) == (3 if first_upload_fails else 0)

    asyncio.run(workflow())


@pytest.mark.parametrize("first_upload_fails", [False, True])
def test_create_empty_library_search_kb_then_upload_and_retry(
    monkeypatch, tmp_path, first_upload_fails, library_search
):
    _exercise_empty_library_search_kb_upload_workflow(
        monkeypatch, tmp_path, first_upload_fails, library_search
    )
