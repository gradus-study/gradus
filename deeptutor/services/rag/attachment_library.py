"""Save a conversation attachment as a durable knowledge-base material."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import os
from pathlib import Path
import shutil
from typing import TYPE_CHECKING

from deeptutor.access.account import current_principal
from deeptutor.access.knowledge import assert_writable, manager_for_resource
from deeptutor.knowledge.kb_types import is_connected_kb
from deeptutor.knowledge.library_work import is_worked_on
from deeptutor.knowledge.metadata import MetadataReadError, read_library_metadata
from deeptutor.knowledge.staging import DELETED_KEY, content_hash, non_colliding
from deeptutor.knowledge.textless import TEXTLESS_KEY
from deeptutor.knowledge.unfinished import UNFINISHED_KEY
from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.services.ocr_incremental.kb_hashes import stream_sha256
from deeptutor.services.rag.upload_submission import UploadSubmission
from deeptutor.utils.filenames import safe_filename

if TYPE_CHECKING:
    from deeptutor.services.ocr_incremental.queue import QueuedFile

logger = logging.getLogger(__name__)

_ATTACHMENT_SAVES_KEY = "attachment_saves"
#: A copy that is still being written, outside ``raw/`` so that nothing takes it for a material.
_UNFINISHED = ".unfinished-copy"


def _material_name(filename: str) -> str:
    basename = safe_filename(Path(filename or "file").name) or "file"
    return f"conversation/{basename}"


def _metadata(kb_dir: Path) -> dict:
    return read_library_metadata(kb_dir / "metadata.json")


def _resolve_target(reference: str):
    resource = assert_writable(reference)
    manager = manager_for_resource(resource)
    entry = manager.get_kb_entry(resource.name) or {}
    if is_connected_kb(entry):
        raise ValueError("The target knowledge base is connected and read-only")
    return resource, manager


async def _attachment_filename(
    session_id: str,
    attachment_id: str,
    *,
    fallback_filename: Callable[[str, str], Awaitable[str | None]] | None = None,
) -> str | None:
    from deeptutor.services.rag.attachments import attachment_filename

    filename = await asyncio.to_thread(attachment_filename, session_id, attachment_id)
    if filename:
        return filename
    if fallback_filename is not None:
        return await fallback_filename(session_id, attachment_id)
    return None


async def attachment_original(
    session_id: str,
    attachment_id: str,
    *,
    submission: UploadSubmission,
    resolve_original: Callable[[str, str, str], Path | None],
    verify_owner: Callable[[str], Awaitable[bool]] | None = None,
    fallback_filename: Callable[[str, str], Awaitable[str | None]] | None = None,
) -> tuple[str, Path]:
    """The name and stored file of an attachment that a library can take.

    Raises:
        PermissionError: The conversation belongs to another account.
        FileNotFoundError: There is no such attachment, or its file is gone.
        ValueError: Libraries do not take files of this format.
    """
    if verify_owner is not None and not await verify_owner(session_id):
        raise PermissionError("Only the conversation owner may save its attachments")
    filename = await _attachment_filename(
        session_id, attachment_id, fallback_filename=fallback_filename
    )
    if not filename:
        raise FileNotFoundError("Attachment not found")
    allowed = submission.allowed_extensions()
    if allowed and Path(filename).suffix.lower() not in allowed:
        raise ValueError(f"Unsupported file extension: {Path(filename).suffix}")
    original = resolve_original(session_id, attachment_id, filename)
    if original is None:
        raise FileNotFoundError("Attachment not found")
    return filename, original


async def save_attachment_to_library(
    session_id: str,
    attachment_id: str,
    reference: str,
    *,
    submission: UploadSubmission,
    resolve_original: Callable[[str, str, str], Path | None],
    verify_owner: Callable[[str], Awaitable[bool]] | None = None,
    fallback_filename: Callable[[str, str], Awaitable[str | None]] | None = None,
) -> str:
    """Copy an owned conversation attachment and asynchronously index it.

    ``resolve_original``, ``verify_owner``, and ``fallback_filename`` are
    passed in by the caller so evidence does not import session internals.
    """
    principal = current_principal()
    if verify_owner is not None and not await verify_owner(session_id):
        raise PermissionError("Only the conversation owner may save its attachments")
    resource, manager = await asyncio.to_thread(_resolve_target, reference)
    from deeptutor.services.rag.attachment_libraries import (
        conversation_library_id,
        current_attachment_library_store,
        my_materials_library_id,
    )
    from deeptutor.services.workspace.context import current_workspace_id

    workspace_id = current_workspace_id()
    conv_lib_id = conversation_library_id(principal.user_id, session_id, workspace_id)
    target_lib_id = my_materials_library_id(principal.user_id, reference)
    library_store = current_attachment_library_store()
    if await asyncio.to_thread(library_store.has_document, attachment_id):
        existing_in_target = await asyncio.to_thread(
            library_store.get_document,
            attachment_id,
            principal.user_id,
            expected_library_id=target_lib_id,
        )
        if existing_in_target is not None:
            if (
                existing_in_target.origin_session_id != session_id
                or existing_in_target.origin_workspace_id != workspace_id
            ):
                raise PermissionError("Attachment belongs to another conversation")
            allowed = submission.allowed_extensions()
            if allowed and Path(existing_in_target.filename).suffix.lower() not in allowed:
                raise ValueError(
                    f"Unsupported file extension: {Path(existing_in_target.filename).suffix}"
                )
            return existing_in_target.document_key
        doc = await asyncio.to_thread(
            library_store.get_document,
            attachment_id,
            principal.user_id,
            expected_library_id=conv_lib_id,
        )
        if doc is None:
            raise PermissionError("Attachment is not in this conversation library")
        allowed = submission.allowed_extensions()
        if allowed and Path(doc.filename).suffix.lower() not in allowed:
            raise ValueError(f"Unsupported file extension: {Path(doc.filename).suffix}")
        if os.environ.get("LIBRARY_SEARCH_SERVICE_URL", "").strip():
            moved = await library_store.move_document_async(
                attachment_id,
                doc.library_id,
                target_lib_id,
                target_kind="my_materials",
                owner_id=principal.user_id,
                session_id=session_id,
                workspace_id=workspace_id,
            )
        else:
            moved = await asyncio.to_thread(
                library_store.move_to_my_materials,
                owner_id=principal.user_id,
                document_key=attachment_id,
                session_id=session_id,
                workspace_id=workspace_id,
                target_library_id=target_lib_id,
            )
        return moved.document_key
    kb_dir = manager.get_knowledge_base_path(resource.name)
    metadata_path = kb_dir / "metadata.json"
    raw_dir = kb_dir / "raw"

    def find_saved() -> str | None:
        with shared_path_lock(metadata_path):
            return saved_material(kb_dir, attachment_id)

    if existing := await asyncio.to_thread(find_saved):
        allowed = submission.allowed_extensions()
        if allowed and Path(existing).suffix.lower() not in allowed:
            raise ValueError(f"Unsupported file extension: {Path(existing).suffix}")
        if await asyncio.to_thread(_needs_indexing, manager, resource.name, kb_dir, existing):
            await submission.submit_saved(manager, reference, resource.name, raw_dir / existing)
        return existing

    filename, original = await attachment_original(
        session_id,
        attachment_id,
        submission=submission,
        resolve_original=resolve_original,
        verify_owner=verify_owner,
        fallback_filename=fallback_filename,
    )
    digest = await asyncio.to_thread(content_hash, original)

    def persist() -> tuple[str, bool]:
        raw_dir.mkdir(parents=True, exist_ok=True)
        with shared_path_lock(metadata_path):
            metadata = _metadata(kb_dir)
            if existing := saved_material(kb_dir, attachment_id):
                return existing, False
            # A file whose indexing is still running or failed has no recorded hash yet.
            material_id = find_same_file(raw_dir, original, digest, skip_unreadable=True)
            created = material_id is None
            if material_id is None:
                # Old conversations cite a deleted file by its name; only the same file may take it.
                deleted = metadata.get(DELETED_KEY, {})
                refused = {raw_dir / name for name, it in deleted.items() if it["hash"] != digest}
                destination = non_colliding(raw_dir / _material_name(filename), refused).resolve()
                if not destination.is_relative_to(raw_dir.resolve()):
                    raise ValueError("Attachment filename escapes the target library")
                material_id = destination.relative_to(raw_dir.resolve()).as_posix()
                # Written under the lock, so one from a stopped process is simply replaced.
                unfinished = kb_dir / _UNFINISHED
                try:
                    shutil.copyfile(original, unfinished)
                except BaseException:
                    unfinished.unlink(missing_ok=True)
                    raise
            if created:
                metadata.setdefault("adders", {})[material_id] = current_principal().user_id
                metadata.setdefault(UNFINISHED_KEY, []).append(material_id)
                # An earlier file of this name is gone; its attachment must not find the new one.
                saves = metadata.get(_ATTACHMENT_SAVES_KEY, {})
                metadata[_ATTACHMENT_SAVES_KEY] = {
                    key: name for key, name in saves.items() if name != material_id
                }
            saves = metadata.setdefault(_ATTACHMENT_SAVES_KEY, {})
            saves[attachment_id] = material_id
            for entry in metadata.get(DELETED_KEY, {}).values():
                if entry["hash"] == digest:
                    saves.update(dict.fromkeys(entry["attachments"], material_id))
                    entry["attachments"] = []
            # The record comes first: a stop before the move leaves one that names no file and
            # counts for nothing, but a file without a record would never be indexed.
            atomic_write_json(metadata_path, metadata)
            if created:
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(unfinished, destination)
            return material_id, created

    material_id, created = await asyncio.to_thread(persist)
    if created:
        # Rejections before dispatch (binding drift, provider not ready, indexing
        # frozen) leave the library status alone, as the upload route does; the
        # dispatched task records its own failures, and a later save retries.
        try:
            await submission.submit_saved(manager, reference, resource.name, raw_dir / material_id)
        except Exception:
            from deeptutor.knowledge.add_documents import remove_raw_document

            # A file that nobody will index makes the library refuse its next upload.
            try:
                await asyncio.to_thread(remove_raw_document, kb_dir, raw_dir / material_id)
            except MetadataReadError:
                logger.exception(
                    "Could not clean up attachment %s after indexing submission failed",
                    material_id,
                )
            raise
    elif await asyncio.to_thread(_needs_indexing, manager, resource.name, kb_dir, material_id):
        await submission.submit_saved(manager, reference, resource.name, raw_dir / material_id)
    return material_id


def _needs_indexing(manager, name: str, kb_dir: Path, material_id: str) -> bool:
    """Whether indexing of a stored file failed, was cut short or never ran.

    Failed indexing never records a successful hash. A scan was read; it only needs its place in
    the recognition queue, where a failure stays until the student uploads the file again. With
    ``ocr_mode`` the queue is itself idempotent and requeues failures.
    """
    # The queue module imports this package.
    from deeptutor.services.ocr_incremental.intake import has_pdf_magic

    metadata = _metadata(kb_dir)
    if material_id in metadata.get("file_hashes", {}):
        return False
    if material_id in metadata.get(TEXTLESS_KEY, ()) and (
        not has_pdf_magic(kb_dir / "raw" / material_id) or recognition_of(kb_dir, material_id)
    ):
        return False
    entry = manager.get_kb_entry(name) or {}
    return entry.get("ocr_mode") == "modal_batch" or not is_worked_on(kb_dir, entry)


def recognition_of(kb_dir: Path, material_id: str) -> QueuedFile | None:
    """What the recognition queue knows of this file. Reads the whole file the first time."""
    # The catalog imports this package.
    from deeptutor.services.kb_catalog.books import OcrQueue, QueueKeys

    key = QueueKeys.for_library(
        source="admin",
        base_dir=kb_dir.parent,
        name=kb_dir.name,
        user_id=current_principal().user_id,
    )
    rows = OcrQueue.for_scope(key)
    digest = stream_sha256(kb_dir / "raw" / material_id) if rows else ""
    return next(
        (
            row
            for row in rows
            # A cancelled one belongs to an earlier copy that was deleted.
            if row.sha256 == digest and (row.sent_again or not row.cancelled)
        ),
        None,
    )


def saved_material(kb_dir: Path, attachment_id: str) -> str | None:
    """The file of this library that the attachment was saved as, if it still exists."""
    saved = _metadata(kb_dir).get(_ATTACHMENT_SAVES_KEY, {}).get(attachment_id)
    return saved if isinstance(saved, str) and (kb_dir / "raw" / saved).is_file() else None


def find_same_file(
    raw_dir: Path, original: Path, digest: str, *, skip_unreadable: bool = False
) -> str | None:
    """A file of the library with exactly this content, indexed or not.

    With ``skip_unreadable`` a file that cannot be read counts as a different one. Whoever takes
    the answer None for a deletion must not ask for that.
    """
    size = original.stat().st_size
    for path in sorted(raw_dir.rglob("*")):
        try:
            if path.is_file() and path.stat().st_size == size and content_hash(path) == digest:
                return path.relative_to(raw_dir).as_posix()
        except FileNotFoundError:  # Deleted meanwhile.
            continue
        except OSError as exc:
            if not skip_unreadable:
                raise
            logger.warning("Passed over a library file that cannot be read: %s", exc)
    return None


__all__ = ["attachment_original", "find_same_file", "save_attachment_to_library", "saved_material"]
