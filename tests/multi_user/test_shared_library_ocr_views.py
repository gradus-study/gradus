"""Shared libraries read by default: trimmed OCR views, admin-only writes.

A regular account with an *empty* grant can read a shared (admin) library's OCR
queue and review records, but only the allowlisted fields — no failure text,
retry counts, upload references or excluded rows. Uploading, retrying and
deleting in that library stay admin-only (403).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
import httpx
import pytest

pytestmark = pytest.mark.usefixtures("explicit_admin")

from deeptutor.api.routers import knowledge as kb_router
from deeptutor.api.routers import ocr_queue, ocr_review
from deeptutor.core.errors import AccessError
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.multi_user.models import CurrentUser
from deeptutor.services.ocr_incremental import service as ocr_service
from deeptutor.services.ocr_incremental.visibility import OcrRecordView
from tests._support.library_seed import seed_library
from tests.casdoor_fake import load_grant

SHA_FAILED = "a" * 64
SHA_EXCLUDED = "b" * 64
SHA_DONE = "c" * 64


class UserInstaller:
    """Install the request user in the event loop (a thread-pool dependency would lose it)."""

    def __init__(self) -> None:
        self.user: CurrentUser | None = None

    async def __call__(self):
        assert self.user is not None
        token = set_current_user(self.user)
        try:
            yield self.user
        finally:
            reset_current_user(token)


def write_queue(state_dir: Path, rows: list[dict]) -> None:
    files = []
    for row in rows:
        files.append(
            {
                "file_id": row["file_id"],
                "kb_name": "shared-x",
                "sha256": row["sha256"],
                "name": row["name"],
                "state": row["state"],
                "batch_id": None,
                "enqueued_at": 1.0,
                "updated_at": 2.0,
                "error": row.get("error"),
                "upload_refs": row.get("upload_refs", []),
                "attempts": row.get("attempts", 0),
                "dispatched_at": row.get("dispatched_at"),
                "previous_errors": row.get("previous_errors", []),
                "has_gaps": row.get("has_gaps", False),
                "gap_pages": row.get("gap_pages", []),
            }
        )
    (state_dir / "queue.json").write_text(
        json.dumps(
            {
                "schema": "ocr_queue",
                "version": 2,
                "next_batch_seq": 0,
                "batches": [],
                "files": files,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


@pytest.fixture
def env(mu_isolated_root, make_user, seed_user, monkeypatch, reset_ocr_service, library_search):
    from deeptutor.multi_user import paths as mu_paths
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    reset_ocr_service()
    state_dir = ocr_service.default_state_dir()

    accounts = {"admin": seed_user("admin", role="admin")}
    accounts["alice"] = seed_user("alice")
    alice = make_user(accounts["alice"]["id"], username="alice")
    admin = make_user(accounts["admin"]["id"], username="admin", role="admin")

    admin_root = Path(mu_paths.ADMIN_WORKSPACE_ROOT) / "knowledge_bases"
    kb = admin_root / "shared-x"
    manager = admin_kb_manager()
    from tests._support.libraries import create_library

    create_library(manager, "shared-x")
    seed_library(kb, library_search.fresh_label(), {"book.pdf": "%PDF-1.4 book"})
    manager.config["knowledge_bases"]["shared-x"]["visible_to_students"] = True
    manager._save_config()

    write_queue(
        state_dir,
        [
            {
                "file_id": "row-failed",
                "sha256": SHA_FAILED,
                "name": "book.pdf",
                "state": "failed_or_manual",
                "error": "engine failed at /srv/secret/path",
                "attempts": 2,
                "upload_refs": [
                    {"kb": "shared-x", "file_id": "leak-file", "filename": "someone-else.pdf"}
                ],
                "previous_errors": [
                    {"error": "earlier failure at /srv/secret", "attempts": 1, "at": 1.0}
                ],
            },
            {
                "file_id": "row-excluded",
                "sha256": SHA_EXCLUDED,
                "name": "book.compare.pdf",
                "state": "excluded",
            },
            {"file_id": "row-done", "sha256": SHA_DONE, "name": "done.pdf", "state": "ingested"},
        ],
    )

    store = ocr_service.get_review_store()
    store.add_gaps("shared-x", "rev-1", SHA_FAILED, "book.pdf", str(kb / "raw" / "book.pdf"), [3])
    store.act("shared-x", "rev-1", 3, "retry")
    store.resolve("shared-x", "rev-1", 3, ok=False, error="retry failed at /srv/secret")
    store.note_replacement_excluded("shared-x", "rev-1", "replacement excluded at /srv/secret")

    installer = UserInstaller()
    app = FastAPI()
    for module in (ocr_queue, ocr_review, kb_router):
        app.include_router(module.router, prefix="/api", dependencies=[Depends(installer)])

    @app.exception_handler(AccessError)
    async def access_error(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    # This sandbox cannot wake an event loop from another thread, so the read
    # routers' ``asyncio.to_thread`` hop runs synchronously here. Production keeps
    # the real off-loop read; only where the synchronous work runs changes.
    async def run_sync(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(ocr_queue, "asyncio", SimpleNamespace(to_thread=run_sync))
    monkeypatch.setattr(ocr_review, "asyncio", SimpleNamespace(to_thread=run_sync))

    yield SimpleNamespace(
        app=app, installer=installer, alice=alice, admin=admin, state_dir=state_dir, kb=kb
    )
    reset_ocr_service()


async def request(env, user, method: str, path: str, **kwargs):
    env.installer.user = user
    transport = httpx.ASGITransport(app=env.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.asyncio
async def test_empty_grant_regular_user_gets_trimmed_queue(env) -> None:
    assert not (load_grant(env.alice.id).get("knowledge_bases") or [])

    response = await request(env, env.alice, "GET", "/api/knowledge-bases/shared-x/ocr-queue")
    assert response.status_code == 200
    files = response.json()["files"]
    ids = {row["file_id"] for row in files}
    assert ids == {"row-failed", "row-done"}  # excluded row hidden
    for row in files:
        assert set(row) <= set(OcrRecordView.SHARED_QUEUE_FIELDS)
        for hidden in ("error", "attempts", "upload_refs", "previous_errors"):
            assert hidden not in row
    assert "leak-file" not in response.text
    assert "someone-else.pdf" not in response.text
    assert "/srv/secret" not in response.text


@pytest.mark.asyncio
async def test_queue_file_detail_trimmed_and_excluded_is_404(env) -> None:
    detail = await request(
        env, env.alice, "GET", "/api/knowledge-bases/shared-x/ocr-queue/row-failed"
    )
    assert detail.status_code == 200
    row = detail.json()
    assert set(row) <= set(OcrRecordView.SHARED_QUEUE_FIELDS)
    assert "error" not in row and "upload_refs" not in row

    excluded = await request(
        env, env.alice, "GET", "/api/knowledge-bases/shared-x/ocr-queue/row-excluded"
    )
    assert excluded.status_code == 404


@pytest.mark.asyncio
async def test_admin_sees_the_full_queue(env) -> None:
    response = await request(env, env.admin, "GET", "/api/knowledge-bases/shared-x/ocr-queue")
    assert response.status_code == 200
    files = {row["file_id"]: row for row in response.json()["files"]}
    assert set(files) == {"row-failed", "row-excluded", "row-done"}
    failed = files["row-failed"]
    assert failed["error"] == "engine failed at /srv/secret/path"
    assert failed["attempts"] == 2
    assert failed["upload_refs"][0]["file_id"] == "leak-file"
    assert failed["previous_errors"]


@pytest.mark.asyncio
async def test_review_records_are_trimmed_for_regular_users(env) -> None:
    response = await request(env, env.alice, "GET", "/api/knowledge-bases/shared-x/ocr-review")
    assert response.status_code == 200
    files = response.json()["files"]
    assert files and files[0]["file_id"] == "rev-1"
    for entry in files:
        assert set(entry) == set(OcrRecordView.SHARED_REVIEW_FIELDS)
        assert "replacement_error" not in entry
        for page in entry["pages"]:
            assert set(page) == set(OcrRecordView.SHARED_PAGE_FIELDS)
    assert "/srv/secret" not in response.text

    admin_view = await request(env, env.admin, "GET", "/api/knowledge-bases/shared-x/ocr-review")
    admin_entry = admin_view.json()["files"][0]
    assert admin_entry["replacement_error"]
    assert any("error" in page for page in admin_entry["pages"])


@pytest.mark.asyncio
async def test_write_routes_stay_admin_only(env) -> None:
    upload = await request(
        env,
        env.alice,
        "POST",
        "/api/knowledge-bases/shared-x/upload",
        files=[("files", ("new.pdf", b"%PDF-1.4 new", "application/pdf"))],
    )
    retry = await request(env, env.alice, "POST", "/api/knowledge-bases/shared-x/retry")
    delete = await request(
        env, env.alice, "DELETE", "/api/knowledge-bases/shared-x/documents/doc-book-1"
    )
    review_act = await request(
        env,
        env.alice,
        "POST",
        "/api/knowledge-bases/shared-x/ocr-review/rev-1/pages/3",
        json={"action": "retry"},
    )
    for response in (upload, retry, delete, review_act):
        assert response.status_code == 403
        assert response.json()["detail"] == "Knowledge base access denied"
