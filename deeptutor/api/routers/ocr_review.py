"""Review API for pages no OCR engine could read.

- ``GET  /knowledge-bases/{kb}/ocr-review`` lists files with open gap pages.
- ``POST /knowledge-bases/{kb}/ocr-review/{file_id}/pages/{page}`` with
  ``{"action": "accept_empty" | "retry" | "replace"}``: 200 and the page row; an unknown
  action 400; unknown file or page 404; a page not in ``needs_review`` 409.
- ``POST /knowledge-bases/{kb}/ocr-review/{file_id}/replacement`` (one PDF): the replacement
  goes through the OCR queue; when it is ingested the old document is removed from the KB
  and the file's review pages are resolved.

KB access uses the same check as the queue status API (unknown or inaccessible KB -> 404);
review records are keyed by that scope's qualified key.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
import tempfile
from typing import Any

from fastapi import APIRouter, Body, File, HTTPException, UploadFile

from deeptutor.api.routers.ocr_queue import resolve_queue_scope
from deeptutor.services.ocr_incremental.visibility import OcrRecordView

router = APIRouter()


def get_review_store():
    from deeptutor.services.ocr_incremental import service

    return service.get_review_store()


def _identity(scope) -> str | None:
    """The KB's creation stamp; entries recorded for an earlier KB of the same name are hidden."""
    from deeptutor.services.ocr_incremental.runner import kb_identity

    if not scope.base_dir:
        return None
    return kb_identity(Path(scope.base_dir), scope.name) or None


@router.get("/knowledge-bases/{kb_name}/ocr-review")
async def list_ocr_review(kb_name: str):
    scope = await asyncio.to_thread(resolve_queue_scope, kb_name)
    store = get_review_store()
    files = await asyncio.to_thread(store.files, scope.key, identity=_identity(scope))
    return {"files": OcrRecordView.for_scope(scope).review_files(files)}


@router.post("/knowledge-bases/{kb_name}/ocr-review/{file_id}/pages/{page}")
async def act_on_ocr_review_page(
    kb_name: str, file_id: str, page: int, payload: Any = Body(default=None)
):
    from deeptutor.services.ocr_incremental.review import ReviewStateError

    scope = await asyncio.to_thread(resolve_queue_scope, kb_name, write=True)
    action = payload.get("action") if isinstance(payload, dict) else None
    store = get_review_store()
    try:
        row = await asyncio.to_thread(
            lambda: store.act(scope.key, file_id, page, str(action), identity=_identity(scope))
        )
        return OcrRecordView.for_scope(scope).review_page(row)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except KeyError:
        raise HTTPException(status_code=404, detail="Review entry not found") from None
    except ReviewStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/knowledge-bases/{kb_name}/ocr-review/{file_id}/replacement")
async def upload_ocr_review_replacement(kb_name: str, file_id: str, file: UploadFile = File(...)):
    from deeptutor.access.account import get_current_user
    from deeptutor.api.routers import knowledge as kb_router
    from deeptutor.services.ocr_incremental import service
    from deeptutor.services.ocr_incremental.intake import has_pdf_magic
    from deeptutor.services.ocr_incremental.review import PENDING_STATES
    from deeptutor.utils.document_validator import DocumentValidator

    scope = await asyncio.to_thread(resolve_queue_scope, kb_name, write=True)
    manager, resolved, _base = await asyncio.to_thread(kb_router._writable_kb, kb_name)
    kb_entry = kb_router._load_kb_entry_or_404(manager, resolved)
    if kb_entry.get("ocr_mode") != "modal_batch":
        raise HTTPException(status_code=409, detail="This knowledge base does not use the OCR queue")
    store = get_review_store()
    entry = await asyncio.to_thread(lambda: store.entry(scope.key, file_id, identity=_identity(scope)))
    if entry is None:
        raise HTTPException(status_code=404, detail="Review entry not found")
    if not any(row.get("state") in PENDING_STATES for row in (entry.get("pages") or {}).values()):
        raise HTTPException(status_code=409, detail="This file has no open review pages")
    try:
        name = DocumentValidator.validate_upload_safety(
            file.filename or "replacement.pdf", None, allowed_extensions={".pdf"}
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    old_name = (entry.get("meta") or {}).get("raw_name") or entry.get("name")
    user = get_current_user()
    incoming = service.default_state_dir() / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="up-", dir=incoming))
    try:
        target = staging / name

        def save() -> None:
            file.file.seek(0)
            written = 0
            with open(target, "xb") as out:
                for chunk in iter(lambda: file.file.read(1 << 20), b""):
                    written += len(chunk)
                    if written > DocumentValidator.MAX_FILE_SIZE:
                        raise HTTPException(status_code=400, detail="Replacement exceeds the maximum file size")
                    out.write(chunk)

        await asyncio.to_thread(save)
        if not has_pdf_magic(target):
            raise HTTPException(status_code=400, detail="Replacement is not a PDF file (missing %PDF- header).")
        from deeptutor.services.ocr_incremental.queue import ReplacementConflict

        queue = service.get_queue()
        try:
            row = await asyncio.to_thread(
                queue.enqueue,
                scope.key,
                target,
                name=name,
                base_dir=scope.base_dir,
                owner=scope.owner,
                kb_ref=scope.name,
                owner_role=getattr(user, "role", None),
                owner_username=getattr(user, "username", None),
                replaces=file_id,
                replaces_name=old_name,
            )
        except ReplacementConflict:
            raise HTTPException(
                status_code=409,
                detail="This file's content is already in the knowledge base; upload a different file as the replacement.",
            ) from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    service.ensure_ticker()
    return OcrRecordView.for_scope(scope).queue_record(row)
