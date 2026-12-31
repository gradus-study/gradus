# Modified by the Gradus project, 2026.
"""Authenticated, same-origin Office document preview as a paginated PDF."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urlsplit

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response

from deeptutor.api.utils.http_headers import content_disposition
from deeptutor.multi_user.paths import get_current_path_service
from deeptutor.services.office_preview import (
    MAX_OFFICE_BYTES,
    OFFICE_SUFFIXES,
    OfficePreviewConversionFailed,
    OfficePreviewInvalid,
    OfficePreviewTimeout,
    OfficePreviewTooLarge,
    OfficePreviewUnavailable,
    render_office_pdf,
)
from deeptutor.services.session.ports import WorkspaceError, get_content_workspace_service

router = APIRouter()


def _source_path(source: str, request: Request) -> tuple[Path, str, Path]:
    """Resolve only local URLs using their existing authorization boundaries."""
    if len(source) > 8192:
        raise HTTPException(status_code=400, detail="Invalid preview source")
    parsed = urlsplit(source)
    if parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/"):
        raise HTTPException(status_code=400, detail="Preview source must be a local file URL")
    query = parse_qs(parsed.query, keep_blank_values=True)
    if any(
        name not in {"resource_library"} or len(values) != 1
        for name, values in query.items()
    ):
        raise HTTPException(status_code=400, detail="Invalid preview source query")
    if (
        request.headers.get("x-deeptutor-workspace") is not None
        or request.query_params.get("dt_workspace") is not None
        or request.query_params.get("workspace") is not None
    ):
        raise HTTPException(status_code=400, detail="Workspace selection is no longer supported")
    library = query.get("resource_library", ["false"])[0]
    if library not in {"true", "false"}:
        raise HTTPException(status_code=400, detail="Invalid preview source query")
    if library == "true" and not parsed.path.startswith("/api/knowledge-bases/"):
        raise HTTPException(status_code=400, detail="Invalid preview source query")

    canonical_path = unquote(parsed.path)
    try:
        target, filename = _resolve_authorized_file(canonical_path, query)
        return target, filename, _cache_dir()
    except WorkspaceError as exc:
        raise HTTPException(status_code=404, detail="Preview source not found") from exc


def _resolve_authorized_file(path: str, query: dict[str, list[str]]) -> tuple[Path, str]:
    if match := re.fullmatch(r"/files/attachments/([^/]+)/([^/]+)/([^/]+)", path):
        from deeptutor.services.rag import resolve_attachment_original
        from deeptutor.services.session.ports import session_is_open

        if not session_is_open(match[1]):
            raise HTTPException(status_code=404, detail="Preview source not found")

        target = resolve_attachment_original(*match.groups())
        if target is None:
            raise HTTPException(status_code=404, detail="Preview source not found")
        return target, match.group(3)

    if match := re.fullmatch(r"/files/uploads/([^/]+)/content", path):
        from deeptutor.services.rag.unsent_uploads import UnsentUploads

        found = UnsentUploads.of_account().get(match.group(1))
        if found is None:
            raise HTTPException(status_code=404, detail="Preview source not found")
        upload, target = found
        return target, upload.filename

    if path.startswith("/files/outputs/"):
        from deeptutor.api.routers.outputs import (
            _request_path_service,
            _resolve_output,
        )

        relative = path.removeprefix("/files/outputs/")
        target = _resolve_output(_request_path_service(), relative)
        return target, target.name

    if match := re.fullmatch(r"/files/workspace-items/([^/]+)/([^/]+)", path):
        try:
            target, item = get_content_workspace_service().resolve_published_item(*match.groups())
        except WorkspaceError as exc:
            raise HTTPException(status_code=404, detail="Preview source not found") from exc
        return target, item.filename

    if match := re.fullmatch(
        r"/api/knowledge-bases/([^/]+)/documents/([^/]+)/file", path
    ):
        from deeptutor.access.knowledge_resources import library_request
        from deeptutor.api.routers.knowledge import _resolve_kb_dir_and_document_file_or_404

        library = query.get("resource_library", ["false"])[0]
        token = library_request.set(library == "true")
        try:
            _kb_dir, target, _document_key = _resolve_kb_dir_and_document_file_or_404(
                match.group(1), match.group(2)
            )
        finally:
            library_request.reset(token)
        return target, target.name

    raise HTTPException(status_code=400, detail="Unsupported preview source URL")


def _cache_dir() -> Path:
    return get_current_path_service().get_user_root() / "cache" / "office_previews"


def _read_bounded(path: Path) -> bytes:
    try:
        with path.open("rb") as source:
            return source.read(MAX_OFFICE_BYTES + 1)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Preview source not found") from exc


async def _pdf_response(data: bytes, filename: str, cache_dir: Path) -> Response:
    if Path(filename).suffix.lower() not in OFFICE_SUFFIXES:
        raise HTTPException(status_code=415, detail="Unsupported Office file type")
    try:
        pdf = await render_office_pdf(data, filename, cache_dir)
    except OfficePreviewTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except OfficePreviewInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OfficePreviewUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except OfficePreviewTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except OfficePreviewConversionFailed as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    pdf_name = "".join(char if char.isprintable() else "_" for char in Path(filename).stem) + ".pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(pdf_name),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/pdf")
async def preview_office_source(source: str, request: Request) -> Response:
    """Render a file URL that this same authenticated user could open."""
    path, filename, cache_dir = await asyncio.to_thread(_source_path, source, request)
    data = await asyncio.to_thread(_read_bounded, path)
    return await _pdf_response(data, filename, cache_dir)


@router.post("/pdf")
async def preview_office_upload(file: UploadFile = File(...)) -> Response:
    """Render a bounded pending Blob/data attachment that has no file URL."""
    filename = file.filename or ""
    if Path(filename).suffix.lower() not in OFFICE_SUFFIXES:
        raise HTTPException(status_code=415, detail="Unsupported Office file type")
    try:
        data = await file.read(MAX_OFFICE_BYTES + 1)
    finally:
        await file.close()
    return await _pdf_response(data, filename, _cache_dir())
