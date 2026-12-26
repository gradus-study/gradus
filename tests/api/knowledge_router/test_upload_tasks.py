# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from deeptutor.access.account import (
    get_current_user,
)
from tests._knowledge_router_import import import_knowledge_router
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
    _write_ready_cheap_first_version,
    _write_upload_task_kb,
)


def test_upload_task_marks_provider_failures_as_error(monkeypatch, tmp_path: Path) -> None:
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    _write_ready_cheap_first_version(kb_dir)
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "cheap_first",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source = tmp_path / "bad.txt"
    source.write_text("bad", encoding="utf-8")

    class _FailingRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            raise RuntimeError("parse failed loudly")

    monkeypatch.setattr(
        "deeptutor.knowledge.add_documents.RAGService",
        _FailingRagService,
    )

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(source)],
            task_id="upload-failure-test",
            rag_provider="cheap_first",
        )
    )

    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    assert entry["status"] == "error"
    assert "parse failed loudly" in entry["last_error"]
    assert entry["progress"]["stage"] == "error"
    assert entry["progress"]["indexed_count"] == 0


def test_upload_task_bootstraps_empty_cheap_first_kb(monkeypatch, tmp_path: Path) -> None:
    """An empty CheapFirst KB (no version-N) must accept its first upload (#1481)."""
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    (kb_dir / "metadata.json").write_text(
        json.dumps({"rag_provider": "cheap_first", "needs_reindex": False}),
        encoding="utf-8",
    )
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "cheap_first",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source = tmp_path / "README.md"
    source.write_text("hello", encoding="utf-8")

    class _SuccessfulRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            return True

    monkeypatch.setattr(
        "deeptutor.knowledge.add_documents.RAGService",
        _SuccessfulRagService,
    )

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(source)],
            task_id="upload-empty-kb-bootstrap",
            rag_provider="cheap_first",
        )
    )

    persisted = json.loads((base_dir / "kb_config.json").read_text(encoding="utf-8"))
    entry = persisted["knowledge_bases"]["kb"]
    assert entry["status"] == "ready"
    assert "last_error" not in entry
    assert entry.get("last_indexed_count") == 1
    assert entry.get("last_indexed_action") == "upload"
    metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata.get("file_hashes")


def test_upload_task_with_folder_root_preserves_subfolder_structure(
    monkeypatch, tmp_path: Path
) -> None:
    """A linked-folder sync (folder_root set) stages a nested file under the
    same relative subpath in raw/, instead of flattening it to its basename
    and colliding with a same-named file from another subfolder (#866)."""
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    _write_ready_cheap_first_version(kb_dir)
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "cheap_first",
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

    class _SucceedingRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            return True

    monkeypatch.setattr(
        "deeptutor.knowledge.add_documents.RAGService",
        _SucceedingRagService,
    )

    asyncio.run(
        knowledge_router_module.run_upload_processing_task(
            owner=get_current_user(),
            kb_name="kb",
            base_dir=str(base_dir),
            uploaded_file_paths=[str(doc)],
            task_id="folder-sync-test",
            rag_provider="cheap_first",
            folder_root=str(linked_folder),
        )
    )

    assert (raw_dir / "sub" / "note.md").read_text(encoding="utf-8") == "hello"
    assert not (raw_dir / "note.md").exists()


def test_upload_progress_counts_completed_files_and_reports_reliable_stages(
    monkeypatch, tmp_path: Path
) -> None:
    base_dir = _write_upload_task_kb(tmp_path)
    source = tmp_path / "ok.txt"
    source.write_text("ok", encoding="utf-8")

    class _SuccessfulRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            return True

    monkeypatch.setattr(
        "deeptutor.knowledge.add_documents.RAGService",
        _SuccessfulRagService,
    )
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
            rag_provider="cheap_first",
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


@pytest.mark.parametrize("first_upload_fails", [False, True])
def test_create_empty_cheap_first_kb_then_upload_and_retry(
    monkeypatch, tmp_path, first_upload_fails
):
    """The Web's empty-KB workflow can index, retry, and add another file (#1458)."""
    from fastapi import BackgroundTasks

    from deeptutor.knowledge.progress_tracker import ProgressTracker

    manager = knowledge_router_module.current_kb_manager()
    base = manager.base_dir
    base.mkdir(exist_ok=True)
    monkeypatch.setattr(knowledge_router_module, "_assert_provider_ready", lambda *_a, **_k: None)
    calls = []

    class Rag:
        def __init__(self, *_a, **_k):
            pass

        async def add_documents(self, kb_name, files, **_kwargs):
            calls.append(list(files))
            if first_upload_fails and len(calls) == 1:
                raise RuntimeError("temporary indexing failure")
            version = base / kb_name / "version-1"
            version.mkdir(exist_ok=True)
            for name in ("docstore.json", "index_store.json"):
                (version / name).write_text("{}")
            (version / "meta.json").write_text(
                json.dumps({"provider": "cheap_first", "version": "version-1"})
            )
            seed_ready_fts(version)
            return True

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", Rag)

    async def workflow():
        await knowledge_router_module.create_knowledge_base(
            BackgroundTasks(),
            name="Medicine",
            files=[],
            rag_provider="cheap_first",
            search_mode="",
            rel_paths=None,
            indexing_llm="",
        )
        kb_dir = base / "Medicine"
        assert not (kb_dir / "version-1").exists()
        source = kb_dir / "raw" / "first.txt"
        source.write_text("First document", encoding="utf-8")

        async def upload(file, task):
            await knowledge_router_module.run_upload_processing_task(
                "Medicine",
                str(base),
                [str(file)],
                task,
                rag_provider="cheap_first",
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
        assert len(calls) == (3 if first_upload_fails else 2)

    asyncio.run(workflow())
