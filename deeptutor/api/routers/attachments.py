# Modified by the Gradus project, 2026.
"""HTTP endpoint for chat attachment downloads / previews.

The chat turn runtime persists every uploaded attachment to the
:class:`~deeptutor.services.storage.AttachmentStore` and records the public
URL on the message. The frontend preview drawer loads files via this
router, which only serves paths the store hands back — every component is
sanitised to defend against directory traversal.

URL shape::

    GET /files/attachments/{session_id}/{attachment_id}/{filename}
    GET /files/attachments/{session_id}/{attachment_id}/pages/{page}?filename=

The conversation must exist in the signed-in account's own session store and
must not be deleted.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
import json
import logging
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.api.utils.http_headers import content_disposition, inline_file_headers
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.session.attachments import (
    LocalDiskAttachmentStore,
    attachments_open,
    get_attachment_store,
)
from deeptutor.utils.file_types import FileTypeRouter

logger = logging.getLogger(__name__)

router = APIRouter()


_content_disposition = content_disposition


class AttachmentParseRetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=128)
    retry_of: str = Field(min_length=1, max_length=128)
    turn_id: str = Field(min_length=1)


class AttachmentParseFailure(BaseModel):
    code: str
    message: str
    retryable: bool


class AttachmentParseStatus(BaseModel):
    request_id: str
    state: Literal["pending", "parsing", "parsed", "failed"]
    filename: str
    failure: AttachmentParseFailure | None
    page_count: int | None
    #: Zero-based pages without readable text; the text of the others is in use.
    unread_pages: list[int] = []
    #: The student has a copy of this file in their own library.
    saved_to_library: bool = False


class AttachmentSaveRequest(BaseModel):
    target_kb: str | None = None


class AttachmentSaveResponse(BaseModel):
    #: The id under which the book catalogue lists the library that has the file.
    kb_id: str
    material_id: str


async def _require_open(session_id: str) -> None:
    if not await asyncio.to_thread(attachments_open, session_id):
        raise HTTPException(404, "Attachment not found")


async def _parse_in_session(session_id: str, attachment_id: str) -> dict:
    from deeptutor.services.rag import attachment_parse_status

    await _require_open(session_id)
    status = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    if status is None:
        raise HTTPException(404, "Attachment not found")
    return status


@router.get("/{session_id}/{attachment_id}/parse", response_model=AttachmentParseStatus)
async def get_attachment_parse(session_id: str, attachment_id: str):
    from deeptutor.services.rag import (
        attachment_parse_attempt,
        is_saved,
        refresh_attachment_parse,
        status_with_library,
    )

    await _parse_in_session(session_id, attachment_id)
    status = await refresh_attachment_parse(session_id, attachment_id)
    if status is None:
        raise HTTPException(404, "Attachment not found")
    saved = await asyncio.to_thread(is_saved, session_id, attachment_id)
    status = await asyncio.to_thread(status_with_library, session_id, attachment_id, status)
    return attachment_parse_attempt(status) | {"saved_to_library": saved}


@router.post("/{session_id}/{attachment_id}/parse/retry")
async def retry_attachment_parse(
    session_id: str,
    attachment_id: str,
    body: AttachmentParseRetry,
):
    """Stream the existing browser progress event shape; no new turn event kind."""
    from deeptutor.services.ocr.interface import OcrError
    from deeptutor.services.rag import (
        attachment_parse_attempt,
        refresh_attachment_parse,
        submit_attachment_parse,
    )
    from deeptutor.services.session.attachments import resolve_attachment_original
    from deeptutor.services.session.ports import session_reader

    old = await _parse_in_session(session_id, attachment_id)
    turn = await session_reader().get_turn(body.turn_id)
    if not turn or turn["session_id"] != session_id:
        raise HTTPException(404, "Attachment not found")
    if body.request_id == body.retry_of:
        raise HTTPException(409, "A retry requires a new request_id")
    if old["request_id"] not in {body.retry_of, body.request_id}:
        raise HTTPException(409, "Attachment attempt changed")
    # A document of which some pages could not be read is "parsed" and still has a failure.
    if old["request_id"] == body.retry_of and not old["failure"]:
        raise HTTPException(409, "Only failed attempts can be retried")
    path = resolve_attachment_original(session_id, attachment_id, old["filename"])
    if path is None:
        raise HTTPException(404, "Attachment not found")
    try:
        status = await submit_attachment_parse(
            session_id,
            attachment_id,
            filename=old["filename"],
            media_type=old.get("mime_type") or FileTypeRouter.mime_type_for(old["filename"]),
            content=path,
            request_id=body.request_id,
            retry_of=body.retry_of,
        )
    except (OcrError, ValueError):
        raise HTTPException(409, "OCR attempt cannot be retried yet") from None

    async def events():
        current, last = status, None
        seq = 0
        while current:
            current = attachment_parse_attempt(current)
            if current["state"] != last:
                event = StreamEvent(
                    type=StreamEventType.PROGRESS,
                    source="attachment_parsing",
                    stage=current["state"],
                    session_id=session_id,
                    turn_id=body.turn_id,
                    seq=seq,
                    metadata={
                        "attachment_id": attachment_id,
                        "filename": current["filename"],
                        "phase": current["state"],
                        "request_id": current["request_id"],
                        "failure": current["failure"],
                        "unread_pages": current.get("unread_pages") or [],
                        "session_id": session_id,
                    },
                )
                from deeptutor.api.contracts.turn_protocol import PROTOCOL_VERSION

                yield (
                    json.dumps(
                        {**event.to_dict(), "protocol_version": PROTOCOL_VERSION},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                seq += 1
            last = current["state"]
            if last in {"parsed", "failed"}:
                return
            await asyncio.sleep(0.1)
            current = await refresh_attachment_parse(session_id, attachment_id)

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post(
    "/{session_id}/{attachment_id}/save",
    response_model=AttachmentSaveResponse,
)
async def save_attachment(
    session_id: str,
    attachment_id: str,
    body: AttachmentSaveRequest | None = None,
    background_tasks: BackgroundTasks = None,
):
    """Copy the file into a library: the one named, or else the student's own."""
    from deeptutor.access.casdoor_client import Denied, is_undecided
    from deeptutor.access.entry import Busy
    from deeptutor.api.routers.knowledge import _upload_submission, library_copy_ports
    from deeptutor.core.errors import AccessError
    from deeptutor.services.rag import save_for_student
    from deeptutor.services.session.attachments import resolve_attachment_original

    await _require_open(session_id)
    from deeptutor.services.session import get_session_store

    async def _verify_owner(sid: str) -> bool:
        return await get_session_store().get_session(sid) is not None

    async def _fallback_filename(sid: str, aid: str) -> str | None:
        for message in await get_session_store().get_messages(sid):
            for attachment in message.get("attachments") or ():
                if (
                    isinstance(attachment, dict)
                    and str(attachment.get("id") or attachment.get("attachment_id") or "") == aid
                ):
                    return str(attachment.get("filename") or "file")
        return None

    submission = _upload_submission(background_tasks or BackgroundTasks())
    try:
        saved = await save_for_student(
            session_id,
            attachment_id,
            body.target_kb if body else None,
            ports=replace(library_copy_ports(), submission=lambda: submission),
            resolve_original=resolve_attachment_original,
            verify_owner=_verify_owner,
            fallback_filename=_fallback_filename,
        )
    except (Busy, Denied) as exc:
        if isinstance(exc, Denied) and not is_undecided(exc):
            raise
        raise AccessError(503, "Access check is busy; retry shortly") from exc
    except OSError as exc:
        if exc.errno is not None:  # The system's own text names paths on the server.
            logger.warning("Attachment was not saved: %s", exc)
            if isinstance(exc, FileNotFoundError):
                raise HTTPException(status_code=404, detail="File not found") from exc
            raise HTTPException(status_code=500, detail="The file could not be saved") from exc
        if isinstance(exc, PermissionError):
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if isinstance(exc, FileNotFoundError):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return AttachmentSaveResponse(kb_id=saved.library_id, material_id=saved.material_id)


async def _stored_file(session_id: str, attachment_id: str, filename: str) -> Path:
    """The original, if the signed-in account may read it; every view of it asks here."""
    from deeptutor.services.rag import library_copy_state

    store = get_attachment_store()
    if not isinstance(store, LocalDiskAttachmentStore):
        # Future remote backends should issue a redirect to the signed URL
        # here. Local-disk is the only backend today, so this branch just
        # guards against an unexpected configuration.
        raise HTTPException(status_code=501, detail="Attachment backend not servable")

    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import current_attachment_library_store
    from deeptutor.services.workspace.context import current_workspace_id

    try:
        owner_id = current_principal().user_id
    except LookupError:
        owner_id = ""
    if owner_id:
        library_store = current_attachment_library_store()
        if await asyncio.to_thread(library_store.has_document, attachment_id):
            lib_path = await asyncio.to_thread(
                library_store.resolve_attachment_file,
                owner_id,
                session_id,
                attachment_id,
                workspace_id=current_workspace_id(),
            )
            if lib_path is None:
                raise HTTPException(status_code=404, detail="Attachment not found")
            return lib_path
    await _require_open(session_id)
    target = store.resolve_path(
        session_id=session_id,
        attachment_id=attachment_id,
        filename=filename,
    )
    if target is None or (
        # The student deleted this long PDF from their library; a citation then says so.
        await asyncio.to_thread(library_copy_state, session_id, attachment_id) == "deleted"
    ):
        raise HTTPException(status_code=404, detail="Attachment not found")
    return target


#: Sharp on a phone at three pixels per point, and about as large as a library page image.
_PAGE_IMAGE_MAX_SIDE = 1700


@router.get("/{session_id}/{attachment_id}/pages/{page}", response_class=Response)
async def get_attachment_page(
    session_id: str,
    attachment_id: str,
    page: Annotated[int, PathParam(ge=1)],
    filename: str,
):
    """One page of a PDF as a picture, shown while the browser still opens the file."""
    from deeptutor.services.rag import pdf_page_jpeg

    target = await _stored_file(session_id, attachment_id, filename)
    try:
        if target.suffix.casefold() != ".pdf":
            raise ValueError("Not a PDF")
        image = await pdf_page_jpeg(target, page - 1, _PAGE_IMAGE_MAX_SIDE)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Attachment page could not be rendered: %s", type(exc).__name__)
        raise HTTPException(status_code=422, detail="The page could not be read") from exc
    return Response(
        content=base64.b64decode(image["data_base64"]),
        media_type=image["media_type"],
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{session_id}/{attachment_id}/{filename:path}")
async def get_attachment(
    session_id: str,
    attachment_id: str,
    filename: str,
):
    """Serve a previously uploaded chat attachment.

    Responds with ``Content-Disposition: inline`` so browsers preview PDFs
    and images directly in an ``<iframe>`` / ``<img>``. For unknown types
    the browser still falls back to download, which is fine for the
    drawer's "Download" button path.
    """
    target = await _stored_file(session_id, attachment_id, filename)
    media_type = FileTypeRouter.mime_type_for(target.name)

    # ``inline`` lets the browser preview the file when possible while still
    # honouring the suggested filename for the drawer's download action.
    headers = {
        "Content-Disposition": _content_disposition(target.name),
        # User-uploaded data; do not let intermediaries cache it.
        "Cache-Control": "private, max-age=0, must-revalidate",
        **inline_file_headers(media_type),
    }
    return FileResponse(path=str(target), media_type=media_type, headers=headers)
