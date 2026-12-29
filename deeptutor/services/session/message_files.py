# MIT-licensed project file (not derived from DeepTutor sources).
"""From the attachments a message names to the files of its conversation.

``MessageFiles.resolve`` checks every name before a turn exists, so a refusal leaves nothing
behind. ``take`` moves the new files into the conversation just before the turn is admitted, and
``give_back`` returns them when it is refused after all. A file that a saved message names
stays in the conversation: the message is sent again from there.
"""

from __future__ import annotations

from collections.abc import Container, Iterable
import logging
from pathlib import Path
from typing import Any
import uuid

from deeptutor.services.i18n import t
import deeptutor.services.storage as storage
from deeptutor.services.storage.attachment_store import attachment_url_ids
from deeptutor.utils.document_validator import DocumentValidator
from deeptutor.utils.file_types import FileTypeRouter

from .attachments import attachment_is_image
from .quote_attachments import QUOTE_ATTACHMENT_TYPE, is_quote
from .unsent_uploads import UnsentUpload, UnsentUploads, run_in_thread

logger = logging.getLogger(__name__)

#: The new files of one message together.
MAX_MESSAGE_BYTES = DocumentValidator.MAX_FILE_SIZE


class AttachmentRefused(RuntimeError):
    """A message that names files it cannot have. Its turn does not start."""

    error_code: str

    def __init__(self, message: str, items: Iterable[dict[str, Any]] = ()) -> None:
        super().__init__(message)
        self.items = list(items)


class AttachmentUnavailable(AttachmentRefused):
    error_code = "attachment_unavailable"

    def __init__(self, items: Iterable[dict[str, Any]]) -> None:
        super().__init__(t("api.attachment_unavailable"), items)


class AttachmentsTooLarge(AttachmentRefused):
    error_code = "attachment_size_exceeded"

    def __init__(self) -> None:
        super().__init__(
            t("api.attachment_size_exceeded", limit=MAX_MESSAGE_BYTES // (1024 * 1024))
        )


def saved_records(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The attachments of a saved message, as a turn that repeats it takes them.

    Rows of older versions can lack any field.
    """
    records = []
    for item in message.get("attachments") or []:
        if not isinstance(item, dict):
            continue
        url, filename, mime_type = (
            str(item.get(k) or "") for k in ("url", "filename", "mime_type")
        )
        named = attachment_url_ids(url)
        record = {
            "type": item.get("type")
            or ("image" if attachment_is_image(filename, mime_type) else "file"),
            "id": str(item.get("id") or item.get("attachment_id") or (named[1] if named else "")),
            "url": url,
            "filename": filename,
            "mime_type": mime_type,
        }
        if is_quote(item):
            record["extracted_text"] = item.get("extracted_text") or ""
        records.append(record)
    return records


class MessageFiles:
    """The attachments of one message. ``records`` get their URLs when the files are taken."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.records = records
        self._uploads: UnsentUploads | None = None
        self._new: list[tuple[UnsentUpload, dict[str, Any]]] = []
        self._taken: list[tuple[UnsentUpload, Path]] = []
        self._library_moved: list[tuple[str, str, str, float | None]] = []

    @property
    def new_ids(self) -> list[str]:
        """Files this conversation did not have before."""
        return [upload.upload_id for upload, _record in self._new]

    @classmethod
    async def resolve(
        cls,
        store: Any,
        session_id: str,
        references: list[dict[str, Any]],
        *,
        edited_message_id: int | None = None,
    ) -> MessageFiles:
        """Find every named file.

        Raises:
            AttachmentUnavailable: Some cannot be used; it names all of them.
            AttachmentsTooLarge: The new files are too large together.
        """
        sent = (
            await store.sent_attachments(session_id)
            if any(item["type"] != QUOTE_ATTACHMENT_TYPE for item in references)
            else {}
        )
        return await run_in_thread(
            lambda: cls._resolve(session_id, references, sent, edited_message_id)
        )

    @classmethod
    def _resolve(
        cls,
        session_id: str,
        references: list[dict[str, Any]],
        sent: dict[str, tuple[dict[str, Any], set[int]]],
        edited_message_id: int | None,
    ) -> MessageFiles:
        uploads = UnsentUploads.of_account()
        files = cls([])
        files._uploads = uploads
        refused = []
        named = set()
        for item in references:
            if item["type"] == QUOTE_ATTACHMENT_TYPE:
                files.records.append(_quote_record(item["text"]))
                continue
            file_id = item["id"] if item["type"] == "sent" else item["upload_id"]
            if file_id in named:
                continue
            named.add(file_id)
            record, messages = sent.get(file_id, (None, set()))
            if item["type"] == "upload" and edited_message_id not in messages:
                # A page that lost its connection cannot know that the message it now
                # edits was saved. In any other message the file is used up.
                record = None
            if record is None and item["type"] == "upload" and not messages:
                if found := uploads.get(file_id):
                    record = _file_record(file_id, found[0].filename, found[0].mime_type)
                    files._new.append((found[0], record))
                elif (lib_found := _library_unsent(file_id)) is not None:
                    record = _file_record(file_id, lib_found.filename, lib_found.mime_type)
                    files._new.append((lib_found, record))
                else:
                    record = _left_by_a_failed_turn(session_id, file_id)
            if record is None:
                refused.append(item)
            else:
                files.records.append(record)
        if refused:
            raise AttachmentUnavailable(refused)
        if sum(upload.size_bytes for upload, _record in files._new) > MAX_MESSAGE_BYTES:
            raise AttachmentsTooLarge
        return files

    async def take(self, session_id: str) -> None:
        """Move the new files into the conversation, all or none.

        Raises:
            AttachmentUnavailable: Another message took one of them first.
        """
        if self._new:
            await run_in_thread(lambda: self._take(session_id))

    async def give_back(self, store: Any, session_id: str) -> None:
        """Return the files unless a saved message has them; a failure is logged, never raised.

        A file that stays can still be sent again in this conversation.
        """
        if not self._taken:
            return
        try:
            saved = await store.sent_attachments(session_id)
            await run_in_thread(lambda: self._give_back(saved))
        except Exception:
            logger.exception("the files of a refused message could not be given back")

    def _take(self, session_id: str) -> None:
        assert self._uploads is not None
        store = storage.get_attachment_store()
        placed = []
        for upload, record in self._new:
            path, record["url"] = store.place(
                session_id=session_id,
                attachment_id=upload.upload_id,
                filename=upload.filename,
            )
            placed.append((upload, path))
        try:
            gone = self._uploads.claim({upload.upload_id: path for upload, path in placed})
        except OSError as exc:
            logger.exception("the files of a message could not be moved")
            raise RuntimeError(t("api.upload_storage_full")) from exc
        if gone:
            import os
            import shutil

            still_gone: list[str] = []
            placed_by_id = {upload.upload_id: target for upload, target in placed}
            for uid in gone:
                lib_path = _library_unsent_path(uid)
                target = placed_by_id.get(uid)
                if lib_path is None or target is None:
                    still_gone.append(uid)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(lib_path, target)
                except OSError:
                    shutil.copyfile(lib_path, target)
            gone = still_gone
        if gone:
            raise AttachmentUnavailable(
                {"type": "upload", "upload_id": upload_id} for upload_id in gone
            )
        from deeptutor.access.account import current_principal
        from deeptutor.services.rag.attachment_libraries import (
            current_attachment_library_store,
            unsent_library_id,
        )
        from deeptutor.services.workspace.context import current_workspace_id

        try:
            owner_id = current_principal().user_id
        except LookupError:
            owner_id = ""
        moved_records: list[tuple[str, str, str, float | None]] = []
        if owner_id:
            workspace_id = current_workspace_id()
            library_store = current_attachment_library_store()
            unsent_lib = unsent_library_id(owner_id)
            try:
                for upload, _path in placed:
                    if not library_store.has_document(upload.upload_id):
                        continue
                    existing = library_store.get_document(
                        upload.upload_id, owner_id, expected_library_id=unsent_lib
                    )
                    if existing is None:
                        raise AttachmentUnavailable(
                            [{"type": "upload", "upload_id": upload.upload_id}]
                        )
                    moved = library_store.send_unsent_to_conversation(
                        owner_id=owner_id,
                        document_key=upload.upload_id,
                        session_id=session_id,
                        workspace_id=workspace_id,
                    )
                    moved_records.append(
                        (owner_id, upload.upload_id, moved.library_id, existing.expires_at)
                    )
            except BaseException:
                failed_keys: set[str] = set()
                for m_owner, m_key, m_conv, m_expires in reversed(moved_records):
                    try:
                        library_store.restore_to_unsent(
                            owner_id=m_owner,
                            document_key=m_key,
                            source_library_id=m_conv,
                            expires_at=m_expires,
                        )
                    except Exception:
                        logger.exception("could not roll back moved library upload %s", m_key)
                        library_store.schedule_pending_restore(
                            owner_id=m_owner,
                            document_key=m_key,
                            source_library_id=m_conv,
                            expires_at=m_expires,
                        )
                        failed_keys.add(m_key)
                self._uploads.give_back(
                    (upload, path) for upload, path in placed if upload.upload_id not in failed_keys
                )
                raise
        self._library_moved = moved_records
        self._taken = placed

    def _give_back(self, saved: Container[str]) -> None:
        assert self._uploads is not None
        taken, self._taken = self._taken, []
        library_moved, self._library_moved = self._library_moved, []
        failed_library_keys: set[str] = set()
        if library_moved:
            from deeptutor.services.rag.attachment_libraries import (
                current_attachment_library_store,
            )

            library_store = current_attachment_library_store()
            for owner_id, doc_key, conv_lib, expires_at in reversed(library_moved):
                if doc_key not in saved:
                    try:
                        library_store.restore_to_unsent(
                            owner_id=owner_id,
                            document_key=doc_key,
                            source_library_id=conv_lib,
                            expires_at=expires_at,
                        )
                    except Exception:
                        logger.exception("could not return moved library upload %s", doc_key)
                        library_store.schedule_pending_restore(
                            owner_id=owner_id,
                            document_key=doc_key,
                            source_library_id=conv_lib,
                            expires_at=expires_at,
                        )
                        failed_library_keys.add(doc_key)
        self._uploads.give_back(
            (upload, path)
            for upload, path in taken
            if upload.upload_id not in saved and upload.upload_id not in failed_library_keys
        )


def _file_record(file_id: str, filename: str, mime_type: str) -> dict[str, Any]:
    # The page shows and the parser reads an SVG as a document.
    svg = FileTypeRouter.mime_type_for(filename) == "image/svg+xml" or "svg" in mime_type
    return {
        "type": "image" if attachment_is_image(filename, mime_type) and not svg else "file",
        "id": file_id,
        "url": "",
        "filename": filename,
        "mime_type": mime_type,
    }


def _quote_record(text: str) -> dict[str, Any]:
    return {
        "type": QUOTE_ATTACHMENT_TYPE,
        "id": uuid.uuid4().hex[:12],
        "url": "",
        "filename": "quote.md",
        "mime_type": "text/markdown",
        "extracted_text": text,
    }


def _library_unsent_path(upload_id: str) -> Path | None:
    """Return the original file path of an unsent upload stored only in the library."""
    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import (
        current_attachment_library_store,
        unsent_library_id,
    )

    try:
        owner_id = current_principal().user_id
    except LookupError:
        return None
    return current_attachment_library_store().resolve_document_file(
        upload_id, owner_id, expected_library_id=unsent_library_id(owner_id)
    )


def _library_unsent(upload_id: str) -> UnsentUpload | None:
    """Return an unsent upload record stored only in the attachment library."""
    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import (
        current_attachment_library_store,
        unsent_library_id,
    )

    try:
        owner_id = current_principal().user_id
    except LookupError:
        return None
    doc = current_attachment_library_store().get_document(
        upload_id, owner_id, expected_library_id=unsent_library_id(owner_id)
    )
    if doc is None or not doc.storage_path.is_file():
        return None
    return UnsentUpload(
        upload_id=doc.document_key,
        filename=doc.filename,
        mime_type=doc.mime_type,
        size_bytes=doc.size_bytes,
        sha256=doc.sha256,
        expires_at=doc.expires_at or 0.0,
    )


def _left_by_a_failed_turn(session_id: str, upload_id: str) -> dict[str, Any] | None:
    """A file that was taken by a turn which stopped before it saved its message."""
    found = storage.get_attachment_store().find(session_id=session_id, attachment_id=upload_id)
    if found is None:
        return None
    filename, url = found
    return {**_file_record(upload_id, filename, FileTypeRouter.mime_type_for(filename)), "url": url}


__all__ = [
    "AttachmentRefused",
    "AttachmentUnavailable",
    "AttachmentsTooLarge",
    "MessageFiles",
    "saved_records",
]
