"""Status and cleanup API for the incremental OCR queue."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import NamedTuple

from fastapi import APIRouter, HTTPException

from deeptutor.services.ocr_incremental.queue import IncrementalQueue, QueuedFile
from deeptutor.services.ocr_incremental.visibility import OcrRecordView

logger = logging.getLogger(__name__)

router = APIRouter()


class QueueScope(NamedTuple):
    name: str  # resolved KB name
    key: str  # qualified queue key: bare for admin/global KBs, ``u/<user_id>/<name>`` for user KBs
    base_dir: str | None
    owner: str | None
    #: a shared (admin) library resolved for this user: non-admins get trimmed records
    shared: bool = False


def get_incremental_queue() -> IncrementalQueue:
    from deeptutor.services.ocr_incremental import service

    return service.get_queue()


def resolve_queue_scope(kb_name: str, *, write: bool = False) -> QueueScope:
    """Existing KB access check (same seam as the upload route) plus the queue key.

    Unknown or unassigned KBs answer 404/403 (``HTTPException`` / ``AccessError``).
    """
    from deeptutor.access.account import get_current_user
    from deeptutor.access.knowledge import (
        assert_writable,
        resolve_kb,
    )
    from deeptutor.access.library import storage_owner_id
    from deeptutor.api.routers import knowledge as kb_router

    manager = kb_router._overridden_kb_manager()
    if manager is not None:
        name = kb_router._resolve_registered_kb_name(manager, kb_name)
        return QueueScope(name, name, str(manager.base_dir), None)
    resource = assert_writable(kb_name) if write else resolve_kb(kb_name)
    user = get_current_user()
    base_dir = Path(resource.base_dir)
    # Only administrators and the account that stores a library read its diagnostics.
    # Write access clears ``assigned``, so the owner is compared as well.
    shared = (
        resource.source == "admin"
        or resource.assigned
        or storage_owner_id(resource.id) not in {None, user.id}
    )
    key = _queue_key(resource.name, base_dir, user.id)
    return QueueScope(resource.name, key, str(base_dir), str(user.id), shared=shared)


def stored_library_scope(name: str, base_dir: Path) -> QueueScope:
    """The scope of a library whose upload the current account was already allowed to make."""
    from deeptutor.access.account import get_current_user

    user_id = get_current_user().id
    return QueueScope(name, _queue_key(name, base_dir, user_id), str(base_dir), str(user_id))


def _queue_key(name: str, base_dir: Path, user_id: str) -> str:
    from deeptutor.multi_user.knowledge_access import admin_kb_base_dir

    if _same_dir(base_dir, admin_kb_base_dir()):
        return name  # admin account-level KBs keep the bare name
    # User and workspace KBs: the resolved base_dir distinguishes the account root
    # from each workspace, so equal KB names never collide.
    digest = hashlib.sha256(str(base_dir).encode("utf-8")).hexdigest()[:8]
    return f"u/{user_id}/{digest}/{name}"


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == Path(b).resolve()
    except OSError:
        return a == Path(b)


class FailedQueueItemRemoval:
    """Remove what a failed OCR queue row left behind in its library.

    The queue row and its staged copy are the queue's own state; a failure
    can also leave a placed raw file and index entries behind.  A raw file
    holding other content is never touched: the row's name may collide with
    a document another upload owns.
    """

    def __init__(self, scope: QueueScope) -> None:
        self.scope = scope

    @property
    def kb_dir(self) -> Path:
        return Path(self.scope.base_dir or "") / self.scope.name

    def provider(self) -> str:
        from deeptutor.api.routers import knowledge as kb_router
        from deeptutor.services.rag.doc_weights import kb_config_entry

        entry = kb_config_entry(Path(self.scope.base_dir or ""), self.scope.name)
        return kb_router._validate_registered_provider(
            entry.get("rag_provider") or kb_router.DEFAULT_PROVIDER
        )

    async def run(self, row: QueuedFile) -> tuple[bool, bool]:
        """Delete the row's raw file (when it holds this row's content) and index entries."""
        from deeptutor.api.routers import knowledge as kb_router
        from deeptutor.knowledge.metadata import read_library_metadata
        from deeptutor.knowledge.staging import content_hash
        from deeptutor.services.file_io import shared_path_lock
        from deeptutor.services.ocr_incremental.ingest import safe_raw_name

        try:
            raw_rel = safe_raw_name(row.name)
        except ValueError:
            logger.warning(
                "OCR queue item %s names no safe raw path: %r",
                row.file_id,
                row.name,
            )
            return False, False
        raw_root = (self.kb_dir / "raw").resolve()
        raw_path = self.kb_dir / "raw" / raw_rel
        try:
            raw = raw_path.resolve()
            raw.relative_to(raw_root)
        except (OSError, ValueError):
            logger.warning(
                "OCR queue item %s resolves outside raw/: %r",
                row.file_id,
                raw_rel,
            )
            return False, False
        owned = (
            raw.is_file()
            and not raw_path.is_symlink()
            and await asyncio.to_thread(content_hash, raw) == row.sha256
        )
        if raw_path.exists() and not owned:
            logger.info(
                "OCR queue item %s left %s alone: the raw file holds other content",
                row.file_id,
                raw_rel,
            )
            return False, False

        metadata_path = self.kb_dir / "metadata.json"

        def validate_metadata() -> None:
            with shared_path_lock(metadata_path):
                read_library_metadata(metadata_path)

        await asyncio.to_thread(validate_metadata)
        provider = self.provider()
        index_removed = False
        if provider in {
            "tm_fts",
            "cheap_first",
        }:
            from deeptutor.services.rag.factory import get_pipeline

            document_key = (
                raw_rel
                if provider in {"tm_fts", "cheap_first"}
                else Path(raw_rel).name
            )
            try:
                index_removed = bool(
                    await get_pipeline(
                        provider, kb_base_dir=str(self.kb_dir.parent)
                    ).remove_document(self.scope.name, document_key)
                )
            except kb_router.NeedsReindexError as error:
                raise HTTPException(
                    status_code=409,
                    detail=error.to_detail(),
                ) from error
            # The persisted reader TOC is per document; this row's
            # raw file and index entries are going, so its catalog must go too.
            from deeptutor.services.rag.book_catalog_builds import BookCatalogForget

            await asyncio.to_thread(
                BookCatalogForget.forget,
                self.scope.name,
                self.kb_dir.parent,
                document_key,
            )

        raw_removed = await asyncio.to_thread(self._remove_local_files, raw, raw_rel, owned)
        return raw_removed, index_removed

    def _remove_local_files(self, raw: Path, raw_rel: str, owned: bool) -> bool:
        """Drop the source's visual assets, then the raw file this row owns."""
        from deeptutor.knowledge.add_documents import remove_raw_document
        from deeptutor.services.rag.visual_assets import VisualAssetStore

        VisualAssetStore(self.kb_dir).remove_source(raw_rel)
        if not owned:
            return False
        remove_raw_document(self.kb_dir, raw)
        return True


class FailedQueueFileDeletion:
    """``DELETE /knowledge-bases/{kb_name}/ocr-queue/{file_id}``."""

    async def delete_file(self, kb_name: str, file_id: str):
        """Clear a failed OCR upload: its queue row, staged copy, raw file and index entries.

        The permission is the book-delete permission (library owner or admin;
        shared libraries stay read-only).  A running row is refused with 409, and
        so is every other state: re-upload is the way back from ``failed_or_manual``,
        and an ``ingested`` / ``excluded`` row is a document, deleted through the
        book route.
        """
        scope = await asyncio.to_thread(resolve_queue_scope, kb_name, write=True)
        from deeptutor.api.routers import knowledge as kb_router
        from deeptutor.services.rag.doc_weights import kb_config_entry

        queue = get_incremental_queue()
        try:
            row = await asyncio.to_thread(queue.status, file_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="OCR queue entry not found") from None
        view = OcrRecordView.for_scope(scope)
        if row.kb_name != scope.key or not view.shows(row):
            raise HTTPException(status_code=404, detail="OCR queue entry not found")
        # Existence comes before writability: an unknown file id is a 404 even
        # when the library itself refuses incremental writes (a connected
        # library or one that needs reindex). The same guard the single-document
        # delete uses still covers every row that really exists.
        kb_router._assert_kb_writable_or_409(
            scope.name,
            kb_config_entry(Path(scope.base_dir or ""), scope.name),
        )
        # Delete ordering: the raw file and index entries go before the queue
        # row is discarded. A refused cleanup (409) therefore leaves the
        # failed row in place as the handle for a retry. If the same file is
        # re-enqueued during the cleanup, `discard` sees a non-failed row and
        # answers 409; a second delete answers 404. Either way the caller can
        # retry, and the rebuild starts again from the upload.
        if row.state != "failed_or_manual":
            raise HTTPException(
                status_code=409,
                detail=f"only failed_or_manual files can be deleted (state: {row.state})",
            )

        raw_removed, index_removed = await FailedQueueItemRemoval(scope).run(row)
        try:
            removed = await asyncio.to_thread(queue.discard, file_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="OCR queue entry not found") from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

        return {
            "status": "ok",
            "file_id": removed.file_id,
            "name": removed.name,
            "raw_removed": raw_removed,
            "index_removed": index_removed,
        }


@router.get("/knowledge-bases/{kb_name}/ocr-queue")
async def list_ocr_queue(kb_name: str):
    scope = await asyncio.to_thread(resolve_queue_scope, kb_name)
    queue = get_incremental_queue()
    rows = await asyncio.to_thread(queue.list_files, scope.key)
    return {"files": OcrRecordView.for_scope(scope).queue_records(rows)}


@router.get("/knowledge-bases/{kb_name}/ocr-queue/{file_id}")
async def get_ocr_queue_file(kb_name: str, file_id: str):
    scope = await asyncio.to_thread(resolve_queue_scope, kb_name)
    queue = get_incremental_queue()
    try:
        row = await asyncio.to_thread(queue.status, file_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="OCR queue entry not found") from None
    view = OcrRecordView.for_scope(scope)
    if row.kb_name != scope.key or not view.shows(row):
        raise HTTPException(status_code=404, detail="OCR queue entry not found")
    return view.queue_record(row)


router.add_api_route(
    "/knowledge-bases/{kb_name}/ocr-queue/{file_id}",
    FailedQueueFileDeletion().delete_file,
    methods=["DELETE"],
    name="delete_ocr_queue_file",
    summary="Delete Ocr Queue File",
)
