"""Deleting a failed incremental OCR queue item."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
import httpx
import pytest

pytestmark = pytest.mark.usefixtures("explicit_admin")

from deeptutor.api.routers import ocr_queue
from deeptutor.core.errors import AccessError
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.services.ocr_incremental import service as ocr_service
from deeptutor.services.rag.factory import get_pipeline
from tests._knowledge_router_import import import_knowledge_router

kb_router = import_knowledge_router()

RAW_BYTES = b"%PDF-1.4 failed book"
SHA_FAILED = hashlib.sha256(RAW_BYTES).hexdigest()


class UserInstaller:
    """Install the request user inside the event loop (a thread hop would lose it)."""

    def __init__(self) -> None:
        self.user = None

    async def __call__(self):
        assert self.user is not None
        token = set_current_user(self.user)
        try:
            yield self.user
        finally:
            reset_current_user(token)


def write_queue(state_dir: Path, rows: list[dict]) -> None:
    files = [
        {
            "file_id": row["file_id"],
            "kb_name": row.get("kb_name", "shared-x"),
            "sha256": row["sha256"],
            "name": row["name"],
            "state": row["state"],
            "batch_id": None,
            "enqueued_at": 1.0,
            "updated_at": 2.0,
            "error": row.get("error"),
            "upload_refs": [],
            "staged_path": row.get("staged_path", ""),
            "attempts": row.get("attempts", 0),
            "dispatched_at": row.get("dispatched_at"),
            "previous_errors": [],
            "has_gaps": False,
            "gap_pages": [],
            "base_dir": row.get("base_dir"),
            "kb_ref": row.get("kb_ref"),
        }
        for row in rows
    ]
    (state_dir / "queue.json").write_text(
        json.dumps(
            {
                "schema": "ocr_queue",
                "version": 2,
                "next_batch_seq": 0,
                "batches": [],
                "files": files,
            }
        ),
        encoding="utf-8",
    )


class FakePipeline:
    def __init__(self, error: Exception | None = None) -> None:
        self.removed: list[tuple[str, str]] = []
        self.error = error

    async def remove_document(self, kb_name: str, document_key: str) -> bool:
        if self.error is not None:
            raise self.error
        self.removed.append((kb_name, document_key))
        return True


@pytest.fixture
def env(mu_isolated_root, make_user, seed_user, monkeypatch, reset_ocr_service):
    from deeptutor.multi_user import paths as mu_paths
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    reset_ocr_service()
    state_dir = ocr_service.default_state_dir()

    accounts = {"admin": seed_user("admin", role="admin")}
    accounts["alice"] = seed_user("alice")
    alice = make_user(accounts["alice"]["id"], username="alice")
    admin = make_user(accounts["admin"]["id"], username="admin", role="admin")

    kb = Path(mu_paths.ADMIN_WORKSPACE_ROOT) / "knowledge_bases" / "shared-x"
    manager = admin_kb_manager()
    from tests._support.libraries import create_library

    create_library(manager, "shared-x")
    (kb / "raw" / "book.pdf").write_bytes(RAW_BYTES)
    manager.config["knowledge_bases"]["shared-x"]["rag_provider"] = "library_search"
    # Casdoor shares a library with students only once publication marks it
    # visible; the retired default-shared set did that implicitly.
    manager.config["knowledge_bases"]["shared-x"]["visible_to_students"] = True
    manager._save_config()

    staged = state_dir / "staged" / f"{SHA_FAILED}.pdf"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(RAW_BYTES)
    write_queue(
        state_dir,
        [
            {
                "file_id": "row-failed",
                "sha256": SHA_FAILED,
                "name": "book.pdf",
                "state": "failed_or_manual",
                "error": "engine failed",
                "staged_path": str(staged),
                "attempts": 2,
            },
            {
                "file_id": "row-running",
                "sha256": "b" * 64,
                "name": "running.pdf",
                "state": "ocr_running",
            },
        ],
    )

    pipeline = FakePipeline()
    monkeypatch.setattr(
        "deeptutor.services.rag.factory.get_pipeline",
        lambda provider, kb_base_dir=None: pipeline,
    )

    installer = UserInstaller()
    app = FastAPI()
    for module in (ocr_queue, kb_router):
        app.include_router(module.router, prefix="/api", dependencies=[Depends(installer)])

    @app.exception_handler(AccessError)
    async def access_error(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    async def run_sync(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(ocr_queue, "asyncio", SimpleNamespace(to_thread=run_sync))

    yield SimpleNamespace(
        app=app,
        installer=installer,
        alice=alice,
        admin=admin,
        state_dir=state_dir,
        kb=kb,
        staged=staged,
        pipeline=pipeline,
    )
    reset_ocr_service()


async def request(env, user, method: str, path: str, **kwargs):
    env.installer.user = user
    transport = httpx.ASGITransport(app=env.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.asyncio
async def test_admin_delete_failed_item_clears_row_staged_raw_and_index(env) -> None:
    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "ok",
        "file_id": "row-failed",
        "name": "book.pdf",
        "raw_removed": True,
        "index_removed": True,
    }
    assert not env.staged.exists()
    assert not (env.kb / "raw" / "book.pdf").exists()
    assert env.pipeline.removed == [("shared-x", "book.pdf")]
    assert [row.file_id for row in ocr_service.get_queue().list_files("shared-x")] == [
        "row-running"
    ]


@pytest.mark.asyncio
async def test_unreadable_metadata_stops_failed_item_deletion_before_index(env) -> None:
    from deeptutor.knowledge.metadata import MetadataReadError

    metadata = env.kb / "metadata.json"
    metadata.write_bytes(b"{")

    with pytest.raises(MetadataReadError):
        await request(
            env,
            env.admin,
            "DELETE",
            "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
        )
    assert env.pipeline.removed == []
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.staged.exists()
    assert metadata.read_bytes() == b"{"


@pytest.mark.asyncio
async def test_delete_failed_item_forgets_its_persisted_reader_catalog(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.rag.book_catalog_builds import BookCatalogForget

    forgotten: list[tuple[str, Path, str]] = []

    def forget(name: str, base_dir: Path, document_key: str) -> None:
        forgotten.append((name, Path(base_dir), document_key))

    monkeypatch.setattr(BookCatalogForget, "forget", staticmethod(forget))

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 200, response.text
    assert forgotten == [("shared-x", env.kb.parent, "book.pdf")]


@pytest.mark.asyncio
async def test_delete_refuses_a_running_row(env) -> None:
    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-running",
    )

    assert response.status_code == 409
    assert [row.file_id for row in ocr_service.get_queue().list_files("shared-x")] == [
        "row-failed",
        "row-running",
    ]


@pytest.mark.asyncio
async def test_reindex_refusal_keeps_the_failed_row_and_its_files(env) -> None:
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
        NeedsReindexError,
    )

    env.pipeline.error = NeedsReindexError("index needs a rebuild")

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "error_type": "fts_schema_mismatch",
        "needs_reindex": True,
        "message": "index needs a rebuild",
    }
    assert env.staged.exists()
    assert (env.kb / "raw" / "book.pdf").exists()
    assert "row-failed" in {row.file_id for row in ocr_service.get_queue().list_files("shared-x")}


@pytest.mark.asyncio
async def test_unreadable_metadata_keeps_queue_row_and_raw_for_retry(env) -> None:
    from deeptutor.knowledge.metadata import MetadataReadError

    path = env.kb / "metadata.json"
    damaged = b'{"adders":'
    path.write_bytes(damaged)
    with pytest.raises(MetadataReadError):
        await request(
            env,
            env.admin,
            "DELETE",
            "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
        )
    assert path.read_bytes() == damaged
    assert (env.kb / "raw" / "book.pdf").read_bytes() == RAW_BYTES
    assert env.staged.exists()
    assert ocr_service.get_queue().status("row-failed").state == "failed_or_manual"
    path.write_text("{}")
    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )
    assert response.status_code == 200
    assert not (env.kb / "raw" / "book.pdf").exists()
    with pytest.raises(KeyError):
        ocr_service.get_queue().status("row-failed")


@pytest.mark.asyncio
async def test_delete_keeps_a_raw_file_that_holds_other_content(env) -> None:
    # A different upload already owns this raw name; the failed row's staged
    # copy is still its own and goes, but the library file must survive.
    (env.kb / "raw" / "book.pdf").write_bytes(b"%PDF-1.4 another document")

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 200, response.text
    assert response.json()["raw_removed"] is False
    assert response.json()["index_removed"] is False
    assert (env.kb / "raw" / "book.pdf").read_bytes() == b"%PDF-1.4 another document"
    assert not env.staged.exists()
    assert "row-failed" not in {
        row.file_id for row in ocr_service.get_queue().list_files("shared-x")
    }


@pytest.mark.asyncio
async def test_delete_refuses_a_queued_row_without_cancel_semantics(env) -> None:
    source = env.state_dir.parent / "queued.pdf"
    source.write_bytes(b"%PDF-1.4 still waiting")
    row = ocr_service.get_queue().enqueue("shared-x", source)

    response = await request(
        env,
        env.admin,
        "DELETE",
        f"/api/knowledge-bases/shared-x/ocr-queue/{row.file_id}",
    )

    assert response.status_code == 409
    assert row.file_id in {
        queued.file_id for queued in ocr_service.get_queue().list_files("shared-x")
    }


@pytest.mark.asyncio
async def test_delete_refuses_a_non_owner_student(env) -> None:
    response = await request(
        env,
        env.alice,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Knowledge base access denied"
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.staged.exists()


@pytest.mark.asyncio
async def test_delete_unknown_file_id_is_404(env) -> None:
    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-missing",
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "OCR queue entry not found"
    assert env.staged.exists()
    assert env.pipeline.removed == []


@pytest.mark.asyncio
async def test_delete_unknown_file_id_on_reindex_kb_is_404(env) -> None:
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    manager = admin_kb_manager()
    manager.config["knowledge_bases"]["shared-x"]["needs_reindex"] = True
    manager._save_config()

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-missing",
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "OCR queue entry not found"
    assert env.staged.exists()
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.pipeline.removed == []


@pytest.mark.asyncio
async def test_delete_unknown_file_id_on_connected_kb_is_404(env) -> None:
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    manager = admin_kb_manager()
    manager.config["knowledge_bases"]["shared-x"]["type"] = "unknown_external"
    manager._save_config()

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-missing",
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "OCR queue entry not found"
    assert env.staged.exists()
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.pipeline.removed == []


@pytest.mark.asyncio
async def test_delete_file_id_belonging_to_another_kb_is_404(env) -> None:
    write_queue(
        env.state_dir,
        [
            {
                "file_id": "row-failed",
                "sha256": SHA_FAILED,
                "name": "book.pdf",
                "state": "failed_or_manual",
                "error": "engine failed",
                "staged_path": str(env.staged),
                "attempts": 2,
            },
            {
                "file_id": "row-other-kb",
                "kb_name": "other-kb",
                "sha256": "c" * 64,
                "name": "other.pdf",
                "state": "failed_or_manual",
                "error": "engine failed",
            },
        ],
    )

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-other-kb",
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "OCR queue entry not found"
    assert env.staged.exists()
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.pipeline.removed == []
    assert "row-other-kb" in {row.file_id for row in ocr_service.get_queue().list_files()}


@pytest.mark.asyncio
async def test_delete_refuses_a_kb_that_needs_reindex(env) -> None:
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    manager = admin_kb_manager()
    manager.config["knowledge_bases"]["shared-x"]["needs_reindex"] = True
    manager._save_config()

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 409
    assert "needs reindex" in response.json()["detail"]
    assert env.staged.exists()
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.pipeline.removed == []
    assert "row-failed" in {row.file_id for row in ocr_service.get_queue().list_files("shared-x")}


@pytest.mark.asyncio
async def test_delete_refuses_a_connected_kb(env) -> None:
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    manager = admin_kb_manager()
    manager.config["knowledge_bases"]["shared-x"]["type"] = "unknown_external"
    manager._save_config()

    response = await request(
        env,
        env.admin,
        "DELETE",
        "/api/knowledge-bases/shared-x/ocr-queue/row-failed",
    )

    assert response.status_code == 403
    assert "unavailable" in response.json()["detail"].lower()
    assert env.staged.exists()
    assert (env.kb / "raw" / "book.pdf").exists()
    assert env.pipeline.removed == []
    assert "row-failed" in {row.file_id for row in ocr_service.get_queue().list_files("shared-x")}


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_library", [False, True])
async def test_deleting_a_document_removes_its_ocr_records(
    env, whole_library, library_search, monkeypatch
) -> None:
    from tests._support.library_seed import seed_library

    await asyncio.to_thread(
        seed_library,
        env.kb,
        library_search.fresh_label(),
        {"book.pdf": {"text": "Synthetic book text.", "source_digest": SHA_FAILED}},
    )
    (env.kb / "raw" / "book.pdf").write_bytes(RAW_BYTES)
    monkeypatch.setattr("deeptutor.services.rag.factory.get_pipeline", get_pipeline)
    write_queue(
        env.state_dir,
        [
            {
                "file_id": "row-done",
                "sha256": SHA_FAILED,
                "name": "book.pdf",
                "state": "ingested",
                "base_dir": str(env.kb.parent),
                "kb_ref": "shared-x",
            }
        ],
    )
    book = env.state_dir / "work" / SHA_FAILED[:16]
    (book / "raw" / "vendor").mkdir(parents=True)
    (book / "meta.json").write_text(json.dumps({"sha256": SHA_FAILED}))
    path = "/api/knowledge-bases/shared-x"
    listing = await request(env, env.admin, "GET", f"{path}/files")
    assert listing.status_code == 200, listing.text
    [document] = listing.json()["files"]
    response = await request(
        env,
        env.admin,
        "DELETE",
        path if whole_library else f"{path}/documents/{document['document_id']}",
    )
    assert response.status_code == 200, response.text
    assert not (env.kb / "raw" / "book.pdf").exists()
    assert ocr_service.get_queue().list_files() == []
    assert not book.exists()
