"""Public session interface for original chat attachments (never library files)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from deeptutor.utils.file_types import FileTypeRouter

logger = logging.getLogger(__name__)


def get_attachment_store():
    from deeptutor.services.rag.attachment_store import get_attachment_store as get_store

    return get_store()


def _notebook_owner_prefix() -> str:
    from deeptutor.services.rag.attachment_store import NOTEBOOK_OWNER_PREFIX

    return NOTEBOOK_OWNER_PREFIX


async def queue_attachment_parse(
    session_id: str, attachment_id: str, filename: str, mime_type: str, original: Path
) -> None:
    """Record the evidence work for a stored original; a failure is logged, never raised."""
    try:
        from deeptutor.services.rag import request_attachment_parse

        # SQLite work must not block other turns on the event loop.
        await asyncio.to_thread(request_attachment_parse, session_id, attachment_id)
        from deeptutor.services.rag import submit_attachment_parse
        from deeptutor.services.rag.library_copies import keep_in_library

        status = await submit_attachment_parse(
            session_id,
            attachment_id,
            filename=filename,
            media_type=mime_type or FileTypeRouter.mime_type_for(filename),
            content=original,
        )
        await keep_in_library(session_id, attachment_id, status)
    except Exception:
        logger.exception("Could not queue attachment parsing: %s/%s", session_id, attachment_id)


def attachment_is_image(filename: str, mime_type: str = "") -> bool:
    """Whether the tutor should receive this file through its picture channel."""
    return mime_type.startswith("image/") or FileTypeRouter.mime_type_for(filename).startswith(
        "image/"
    )


def attachments_open(owner_id: str) -> bool:
    """Whether files stored under this owner may be shown to the current account.

    A conversation must exist in the account's own store and not be deleted; its files can stay
    on disk until cleanup runs. Question notebook pictures belong to no conversation.
    """
    if owner_id.startswith(_notebook_owner_prefix()):
        return True
    from .ports import session_is_open

    return session_is_open(owner_id)


def resolve_attachment_original(
    session_id: str,
    attachment_id: str,
    filename: str,
) -> Path | None:
    """Read-only original lookup for evidence and preview consumers."""
    return get_attachment_store().resolve_path(
        session_id=session_id,
        attachment_id=attachment_id,
        filename=filename,
    )


def __getattr__(name: str):
    if name == "LocalDiskAttachmentStore":
        from deeptutor.services.rag.attachment_store import LocalDiskAttachmentStore

        return LocalDiskAttachmentStore
    raise AttributeError(name)


__all__ = [
    "queue_attachment_parse",
    "attachment_is_image",
    "attachments_open",
    "resolve_attachment_original",
    "get_attachment_store",
]
