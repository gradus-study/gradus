"""Save a conversation attachment as a durable knowledge-base material."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from deeptutor.access.account import current_principal
from deeptutor.access.knowledge import assert_writable, manager_for_resource
from deeptutor.knowledge.document_registry import ensure_library_label, register_library_document
from deeptutor.knowledge.kb_types import is_connected_kb
from deeptutor.knowledge.library_work import is_worked_on
from deeptutor.knowledge.metadata import read_library_metadata
from deeptutor.knowledge.staging import content_hash, non_colliding
from deeptutor.knowledge.textless import TEXTLESS_KEY
from deeptutor.knowledge.unfinished import UNFINISHED_KEY
from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.services.ocr_incremental.kb_hashes import stream_sha256
from deeptutor.services.rag.attachment_catalog import catalog, owned_document
from deeptutor.services.rag.library_search_client import from_env
from deeptutor.services.rag.upload_submission import UploadSubmission
from deeptutor.utils.filenames import safe_filename

if TYPE_CHECKING:
    from deeptutor.services.ocr_incremental.queue import QueuedFile

logger = logging.getLogger(__name__)

_ATTACHMENT_SAVES_KEY = "attachment_saves"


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


async def _attachment_filename(session_id: str, attachment_id: str) -> str | None:
    row = await asyncio.to_thread(owned_document, session_id, attachment_id)
    return row["filename"] if row else None


async def attachment_original(
    session_id: str,
    attachment_id: str,
    *,
    submission: UploadSubmission,
    resolve_original: Callable[[str, str, str], Path | None],
) -> tuple[str, Path]:
    """The name and stored file of an attachment that a library can take.

    Raises:
        PermissionError: The conversation belongs to another account.
        FileNotFoundError: There is no such attachment, or its file is gone.
        ValueError: Libraries do not take files of this format.
    """
    filename = await _attachment_filename(session_id, attachment_id)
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
) -> str:
    """Move an owned original and its indexed passages, retaining the document id.

    Service failure leaves backend storage untouched. A backend write failure restores
    the original and metadata before compensating the service move.
    """
    filename, original = await attachment_original(
        session_id, attachment_id, submission=submission, resolve_original=resolve_original
    )
    resource, manager = await asyncio.to_thread(_resolve_target, reference)
    kb_dir = manager.get_knowledge_base_path(resource.name)
    metadata_path = kb_dir / "metadata.json"
    raw_dir = kb_dir / "raw"

    def persist() -> tuple[str, bool]:
        with catalog() as db, shared_path_lock(metadata_path):
            row = owned_document(session_id, attachment_id)
            if row is None:
                raise FileNotFoundError("Attachment not found")
            target_label = ensure_library_label(metadata_path)
            if row["saved_reference"]:
                if row["library_id"] != target_label:
                    raise ValueError("Attachment is already saved in another library")
                existing = saved_material(kb_dir, attachment_id)
                return existing, bool(
                    existing and _needs_indexing(manager, resource.name, kb_dir, existing)
                )
            source_label = row["library_id"]
            metadata = _metadata(kb_dir)
            destination = non_colliding(
                raw_dir / _material_name(filename),
                {
                    raw_dir / name
                    for name, document_id in _metadata(kb_dir)
                    .get("library_search_documents", {})
                    .items()
                    if document_id != attachment_id
                },
            ).resolve()
            if not destination.is_relative_to(raw_dir.resolve()):
                raise ValueError("Attachment filename escapes the target library")
            material_id = destination.relative_to(raw_dir.resolve()).as_posix()
            client = from_env()

            async def remote_move(source: str, target: str) -> None:
                await client.move_document(
                    {
                        "schema_version": "lib.move_document.v1",
                        "document_key": attachment_id,
                        "source_library_id": source,
                        "target_library_id": target,
                    }
                )

            # A nonexistent label has no document to move. The service owns this inventory.
            indexed = asyncio.run(client.contains_document(source_label, attachment_id))
            from deeptutor.services.rag.attachment_catalog import begin_move, recover_moves

            begin_move(
                db,
                attachment_id,
                source_label,
                target_label,
                original,
                destination,
                metadata_path,
                metadata,
                indexed,
            )
            if indexed:
                try:
                    asyncio.run(remote_move(source_label, target_label))
                except BaseException:
                    recover_moves(db)
                    raise
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.rename(original, destination)
                register_library_document(metadata_path, material_id, document_id=attachment_id)
                updated = _metadata(kb_dir)
                updated.setdefault("adders", {})[material_id] = current_principal().user_id
                updated.setdefault(_ATTACHMENT_SAVES_KEY, {})[attachment_id] = material_id
                updated.setdefault("document_settings", {})[attachment_id] = {
                    "vector_enabled": False
                }
                if not indexed:
                    updated.setdefault(UNFINISHED_KEY, []).append(material_id)
                atomic_write_json(metadata_path, updated)
                db.execute(
                    "UPDATE documents SET library_id=?, original_path=?, saved_reference=? "
                    "WHERE document_id=?",
                    (target_label, str(destination), reference, attachment_id),
                )
                db.execute("DELETE FROM move_intents WHERE document_id=?", (attachment_id,))
                db.commit()
            except BaseException:
                db.rollback()
                recover_moves(db)
                raise
            return material_id, True

    material_id, moved = await asyncio.to_thread(persist)
    from deeptutor.knowledge.library_work import has_task

    if moved and not await asyncio.to_thread(has_task, kb_dir):
        await submission.submit_saved(manager, reference, resource.name, raw_dir / material_id)
    return material_id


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


def _needs_indexing(manager, name: str, kb_dir: Path, material_id: str) -> bool:
    """Re-submit a durable file until indexing or recognition has completed."""
    from deeptutor.services.ocr_incremental.intake import has_pdf_magic

    metadata = _metadata(kb_dir)
    if material_id in metadata.get("file_hashes", {}):
        return False
    path = kb_dir / "raw" / material_id
    if material_id in metadata.get(TEXTLESS_KEY, ()) and (
        not has_pdf_magic(path) or recognition_of(kb_dir, material_id)
    ):
        return False
    entry = manager.get_kb_entry(name) or {}
    return entry.get("ocr_mode") == "modal_batch" or not is_worked_on(kb_dir, entry)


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
