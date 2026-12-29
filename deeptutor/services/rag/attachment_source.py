"""Read a parsed chat attachment page by page; originals stay with the session."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Literal

from deeptutor.services.path_service import get_path_service
from deeptutor.services.storage import get_attachment_store
from deeptutor.utils import pdf_backend

from .attachment_images import on_picture_thread, photo_jpeg
from .attachments import (
    _product_prefix,
    attachment_parse_status,
    refresh_attachment_parse,
    submit_attachment_parse,
)
from .library_copies import (
    keep_in_library,
    library_copy_state,
    recognition_failed,
    status_with_library,
)

logger = logging.getLogger(__name__)

#: A digital file is usually ready within this time; OCR takes minutes and is never waited for.
SUBMIT_WAIT_S = 5.0
# Keyed by the student's parse store as well: session IDs are unique only within one.
_submissions: dict[tuple[Path, str, str], asyncio.Task] = {}


@dataclass(frozen=True, slots=True)
class AttachmentParse:
    """``state`` is None when the attachment, or its copy in the library, was deleted."""

    state: Literal["pending", "parsing", "parsed", "failed"] | None
    page_count: int = 0
    request_id: str = ""
    #: Zero-based pages OCR could not read; their text is missing or only a few characters.
    unread_pages: tuple[int, ...] = ()
    #: Refused for its number of pages, which ``page_count`` gives; nothing is wrong with the file.
    over_limit: bool = False


async def attachment_parse(
    session_id: str, attachment_id: str, *, filename: str, media_type: str, original: Path
) -> AttachmentParse:
    """Current state; starts parsing when it never ran or its products were cleaned.

    The caller must have authorized the attachment. A failed parse is not retried here: retrying
    is the student's action and may cost money.
    """
    key = (get_path_service().get_parse_cache_root(), session_id, attachment_id)
    status = None
    if key not in _submissions:
        status = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    if status is None or status.get("needs_reparse"):
        task = _submissions.get(key)
        if task is None:
            # Outlives this request, so a slow conversion is ready on a later turn.
            task = asyncio.create_task(
                _submit(session_id, attachment_id, filename, media_type, original)
            )
            _submissions[key] = task
            task.add_done_callback(lambda _done: _submissions.pop(key, None))
        await asyncio.wait({task}, timeout=SUBMIT_WAIT_S)
        if not task.done():
            return AttachmentParse("parsing")
        status = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
        if not task.result() and (status is None or status.get("needs_reparse")):
            raise RuntimeError("Attachment parse could not start")
        if status is None:
            return AttachmentParse(None)
    if status["state"] in {"pending", "parsing"} or status.get("retry"):
        status = await refresh_attachment_parse(session_id, attachment_id)
        if status is None:
            return AttachmentParse(None)
    # An earlier try may have failed.
    await keep_in_library(session_id, attachment_id, status, wait=0)
    if await asyncio.to_thread(library_copy_state, session_id, attachment_id) == "deleted":
        return AttachmentParse(None)
    if status["state"] == "failed" and status["failure"]["code"] == "limit_exceeded":
        shown = await asyncio.to_thread(status_with_library, session_id, attachment_id, status)
        if shown["state"] == "parsing":
            return AttachmentParse("parsing", request_id=str(status["request_id"]))
        if shown["state"] == "failed" and await asyncio.to_thread(
            recognition_failed, session_id, attachment_id, status["filename"]
        ):
            # Its length is not the reason any more, and no search finds anything in it.
            return AttachmentParse("failed", request_id=str(status["request_id"]))
        if count := await _count_pages(original):
            return AttachmentParse("failed", count, str(status["request_id"]), over_limit=True)
    return AttachmentParse(
        status["state"],
        int(status.get("page_count") or 0),
        str(status["request_id"]),
        tuple(status.get("unread_pages") or ()),
    )


async def _count_pages(original: Path) -> int:
    """Pages of the PDF, or of old slides as one; 0 if they cannot be counted.

    The record of a refused file has no count.
    """
    document: Path | bytes = original
    try:
        if original.suffix.casefold() == ".ppt":
            from deeptutor.services.office_preview import render_office_pdf

            # Converted before, so this only reads the stored result.
            content = await asyncio.to_thread(original.read_bytes)
            cache = get_path_service().get_parse_cache_root() / "office_preview"
            document = await render_office_pdf(content, original.name, cache)
        elif original.suffix.casefold() != ".pdf":
            return 0
        return await pdf_backend.async_page_count(document)
    except Exception as exc:  # noqa: BLE001 - the file then counts as failed
        logger.warning("Attachment pages could not be counted: %s", type(exc).__name__)
        return 0


async def _submit(
    session_id: str, attachment_id: str, filename: str, media_type: str, original: Path
) -> bool:
    try:
        await submit_attachment_parse(
            session_id, attachment_id, filename=filename, media_type=media_type, content=original
        )
    except Exception as exc:  # noqa: BLE001 - log the type only; the text may quote content
        logger.warning("Attachment parse could not start: %s", type(exc).__name__)
        return False
    return True


def attachment_page_texts(
    session_id: str, attachment_id: str, parse: AttachmentParse
) -> list[str | None]:
    """Text of every page in order; None for a page whose product file is missing."""
    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import current_attachment_library_store
    from deeptutor.services.workspace.context import current_workspace_id

    library_store = current_attachment_library_store()
    library_texts: dict[int, str] | None = None
    if library_store.has_document(attachment_id):
        try:
            account_id = current_principal().user_id
        except LookupError:
            return [None] * parse.page_count
        library_texts = library_store.get_extracted_text(
            attachment_id,
            account_id,
            for_tutor=True,
            session_id=session_id,
            workspace_id=current_workspace_id(),
        )
        if library_texts is None:
            return [None] * parse.page_count
    store = get_attachment_store()
    texts: list[str | None] = []
    for index in range(parse.page_count):
        if library_texts is not None and index in library_texts:
            texts.append(library_texts[index])
            continue
        path = store.resolve_path(
            session_id=session_id,
            attachment_id=attachment_id,
            filename=f"{_product_prefix(parse.request_id)}-p{index}.md",
        )
        texts.append(path.read_text(encoding="utf-8") if path is not None else None)
    return texts


async def pdf_page_visuals(original: Path) -> list[bool]:
    """Whether each page holds a picture or a drawing, in page order."""
    facts = await pdf_backend.async_page_layout_facts(original)
    return [visual for _label, _size, visual in facts]


async def pdf_page_jpeg(original: Path, page_index: int, max_side: int, rotate: int = 0) -> dict:
    """Render one page of the original PDF for the picture channel."""
    _count, size = await pdf_backend.async_page_info(original, page_index)
    if size is None or min(size) <= 0:
        raise ValueError("PDF page has no visible area")
    png = await pdf_backend.async_render_page(
        original, page_index, scale=min(4.0, max_side / max(size))
    )
    return await on_picture_thread(photo_jpeg, png, max_side, rotate)
