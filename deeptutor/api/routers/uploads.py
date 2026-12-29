# MIT-licensed project file (not derived from DeepTutor sources).
"""Upload a file before it is sent in a message."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from deeptutor.api.contracts.attachments import UploadedFile
from deeptutor.api.utils.http_headers import content_disposition, inline_file_headers
from deeptutor.services.session.unsent_uploads import UnsentUpload, UnsentUploads, UploadRefused

router = APIRouter()

#: Shown by the browser as what they are, like pictures; anything else is a download.
_SHOWN_TYPES = {"application/pdf", "text/plain"}
_STATUS = {
    "upload_invalid": 400,
    "upload_too_large": 413,
    "upload_quota_exceeded": 413,
    "upload_storage_full": 507,
}


class _UploadContent(FileResponse):
    """A file that may be deleted or sent between the lookup and the answer."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            self.stat_result = await asyncio.to_thread(os.stat, self.path)
        except FileNotFoundError:
            gone = JSONResponse({"detail": "Upload not found"}, status_code=404)
            await gone(scope, receive, send)
            return
        self.set_stat_headers(self.stat_result)
        await super().__call__(scope, receive, send)


def _answer(upload: UnsentUpload) -> UploadedFile:
    return UploadedFile(
        upload_id=upload.upload_id,
        filename=upload.filename,
        mime_type=upload.mime_type,
        size_bytes=upload.size_bytes,
        expires_at=upload.expires_at,
    )


def _refusal(refused: UploadRefused) -> HTTPException:
    detail: dict[str, str | int] = {"error_code": refused.code, "message": refused.message}
    if refused.limit_bytes is not None:
        detail["limit_bytes"] = refused.limit_bytes
    return HTTPException(_STATUS[refused.code], detail)


def _announced_bytes(request: Request) -> int | None:
    value = request.headers.get("content-length", "")
    return int(value) if value.isascii() and value.isdigit() else None


async def _find(upload_id: str) -> tuple[UnsentUpload, Path]:
    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import (
        current_attachment_library_store,
        unsent_library_id,
    )

    found = await asyncio.to_thread(lambda: UnsentUploads.of_account().get(upload_id))
    try:
        owner_id = current_principal().user_id
    except LookupError:
        if found is None:
            raise HTTPException(404, "Upload not found") from None
        return found
    library_store = current_attachment_library_store()
    if await asyncio.to_thread(library_store.has_document, upload_id):
        expected_lib = unsent_library_id(owner_id)
        doc = await asyncio.to_thread(
            library_store.get_document, upload_id, owner_id, expected_library_id=expected_lib
        )
        lib_path = await asyncio.to_thread(
            library_store.resolve_document_file,
            upload_id,
            owner_id,
            expected_library_id=expected_lib,
        )
        if doc is None or lib_path is None:
            raise HTTPException(404, "Upload not found")
        if found is not None:
            return found[0], lib_path
        return (
            UnsentUpload(
                upload_id=doc.document_key,
                filename=doc.filename,
                mime_type=doc.mime_type,
                size_bytes=doc.size_bytes,
                sha256=doc.sha256,
                expires_at=doc.expires_at or 0.0,
            ),
            lib_path,
        )
    if found is None:
        raise HTTPException(404, "Upload not found")
    return found


@router.post(
    "",
    status_code=201,
    response_model=UploadedFile,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_file(request: Request, filename: str) -> UploadedFile:
    """Store the request body as one unsent file. The body is the file itself."""
    uploads = await asyncio.to_thread(UnsentUploads.of_account)
    # An upload touches no workspace. While it lasts, a conversation can still be moved.
    if (activity := getattr(request.state, "workspace_activity", None)) is not None:
        activity.close()
        request.state.workspace_activity = None
    try:
        upload = await uploads.receive(
            request.stream(),
            filename=filename,
            mime_type=request.headers.get("content-type", ""),
            announced_bytes=_announced_bytes(request),
        )
    except UploadRefused as refused:
        raise _refusal(refused) from None
    except ClientDisconnect:
        raise _refusal(UploadRefused("upload_invalid")) from None  # Nobody is left to read it.
    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import (
        UnsentQuotaExceeded,
        current_attachment_library_store,
    )

    try:
        owner_id = current_principal().user_id
    except LookupError:
        return _answer(upload)
    found = await asyncio.to_thread(uploads.get, upload.upload_id)
    if found is not None:
        _, stored_path = found
        try:
            await asyncio.to_thread(
                current_attachment_library_store().put_unsent,
                owner_id=owner_id,
                document_key=upload.upload_id,
                filename=upload.filename,
                mime_type=upload.mime_type,
                source_path=stored_path,
            )
        except UnsentQuotaExceeded:
            await asyncio.to_thread(uploads.remove, upload.upload_id)
            raise _refusal(UploadRefused("upload_quota_exceeded")) from None
        except BaseException:
            await asyncio.to_thread(uploads.remove, upload.upload_id)
            raise
    return _answer(upload)


@router.get("/{upload_id}", response_model=UploadedFile)
async def get_upload(upload_id: str) -> UploadedFile:
    return _answer((await _find(upload_id))[0])


@router.get("/{upload_id}/content", response_class=FileResponse)
async def get_upload_content(upload_id: str) -> FileResponse:
    upload, path = await _find(upload_id)
    shown = upload.mime_type.startswith("image/") or upload.mime_type in _SHOWN_TYPES
    media_type = upload.mime_type if shown else "application/octet-stream"
    return _UploadContent(
        path,
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition(
                upload.filename, disposition="inline" if shown else "attachment"
            ),
            "Cache-Control": "private, no-store",
            **inline_file_headers(media_type),
        },
    )


@router.delete("/{upload_id}", status_code=204)
async def delete_upload(upload_id: str) -> Response:
    await asyncio.to_thread(lambda: UnsentUploads.of_account().remove(upload_id))
    from deeptutor.access.account import current_principal
    from deeptutor.services.rag.attachment_libraries import current_attachment_library_store

    try:
        owner_id = current_principal().user_id
    except LookupError:
        return Response(status_code=204)
    await asyncio.to_thread(current_attachment_library_store().delete_unsent, owner_id, upload_id)
    return Response(status_code=204)
