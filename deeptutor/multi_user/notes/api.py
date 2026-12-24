# Modified by the Gradus project, 2026.
"""User-owned notebook document API.

The co-writer editor was removed; this module now serves only the
notebook.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
import urllib.parse

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

# ``docx_converter`` imports python-docx lazily, so this stays import-cheap.
from deeptutor.multi_user.notes.docx_converter import (
    DocxConversionError,
    docx_to_markdown_isolated,
    markdown_to_docx,
)
from deeptutor.multi_user.notes.storage import (
    CoWriterDocument,
    CoWriterDocumentSummary,
    get_co_writer_storage,
)
from deeptutor.services.public_errors import new_reference, public_message

router = APIRouter()

logger = logging.getLogger(__name__)

_MAX_DOC_CHARS = 600_000
_MAX_DOCX_UPLOAD_BYTES = 20 * 1024 * 1024
_DOCX_UPLOAD_CHUNK = 1024 * 1024


# ─────────────────────────────────────────────────────────────────────────────
# Notebook document routes
# ─────────────────────────────────────────────────────────────────────────────

# Storage builds paths as `documents/doc_{doc_id}`; an unvalidated id like
# "a/../../x" would escape the documents root (and DELETE runs rmtree).
_DOC_ID_RE = re.compile(r"^[0-9a-f]{8,32}$")


def _unexpected(exc: Exception) -> HTTPException:
    reference = new_reference()
    logger.error("Notebook request failed (reference %s): %s", reference, exc, exc_info=exc)
    return HTTPException(status_code=500, detail=public_message(reference))


def _validate_doc_id(doc_id: str) -> str:
    if not _DOC_ID_RE.fullmatch(doc_id):
        raise HTTPException(status_code=404, detail="Document not found")
    return doc_id


class CreateDocumentRequest(BaseModel):
    blocks: list[dict] | None = None
    parent_id: str | None = None
    title: str | None = None
    content: str = ""


class UpdateDocumentRequest(BaseModel):
    blocks: list[dict] | None = None
    expected_revision: int | None = Field(default=None, ge=0)
    parent_id: str | None = None
    icon: str = Field(default="", max_length=100)
    cover: str = Field(default="", max_length=2000)
    pinned: bool = False
    title: str | None = None
    content: str | None = None


class DocumentResponse(CoWriterDocument):
    @classmethod
    def from_model(cls, doc: CoWriterDocument) -> "DocumentResponse":
        return cls(**doc.model_dump())


class DocumentSummaryResponse(CoWriterDocumentSummary):
    @classmethod
    def from_summary(cls, summary: CoWriterDocumentSummary) -> "DocumentSummaryResponse":
        return cls(**summary.model_dump())


@router.get("/documents")
async def list_documents() -> dict[str, list[DocumentSummaryResponse]]:
    """List notebook documents (summary view, sorted by recency)."""
    try:
        storage = get_co_writer_storage()
        summaries = storage.list_documents()
        return {"documents": [DocumentSummaryResponse.from_summary(s) for s in summaries]}
    except Exception as e:
        raise _unexpected(e) from e


@router.post("/documents", response_model=DocumentResponse)
async def create_document(request: CreateDocumentRequest) -> DocumentResponse:
    """Create a notebook document."""
    try:
        storage = get_co_writer_storage()
        document = storage.create_document(**request.model_dump())
        return DocumentResponse.from_model(document)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        raise _unexpected(e) from e


class ExportDocxRequest(BaseModel):
    title: str = ""
    content: str = Field(default="", max_length=_MAX_DOC_CHARS)


def _docx_download_filename(title: str) -> str:
    raw = (title or "co-writer").strip() or "co-writer"
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "-", raw).strip(" .")[:80]
    safe = safe or "co-writer"
    if not safe.lower().endswith(".docx"):
        safe = f"{safe}.docx"
    return safe


def _content_disposition(filename: str) -> str:
    """Build a header that survives non-ASCII titles (RFC 6266 / RFC 5987).

    Header values are latin-1 encoded on the wire, so a CJK or accented title
    must go in the ``filename*`` parameter with an ASCII ``filename`` fallback.
    """
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").strip(" .")
    if not ascii_name.lower().endswith(".docx"):
        ascii_name = f"{ascii_name}.docx" if ascii_name else "co-writer.docx"
    quoted = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"


@router.post("/documents/import/docx", response_model=DocumentResponse)
async def import_docx(file: UploadFile = File(...)) -> DocumentResponse:
    filename = (file.filename or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="The upload has no filename.")
    ext = Path(filename).suffix.lower()
    if ext == ".doc":
        raise HTTPException(
            status_code=400,
            detail=(
                "Legacy .doc files are not supported yet. "
                "Please save the document as .docx and try again."
            ),
        )
    if ext != ".docx":
        raise HTTPException(status_code=400, detail="Only .docx files can be imported.")

    chunks: list[bytes] = []
    written = 0
    while chunk := await file.read(_DOCX_UPLOAD_CHUNK):
        written += len(chunk)
        if written > _MAX_DOCX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{filename} exceeds the {_MAX_DOCX_UPLOAD_BYTES // (1024 * 1024)} MB limit."
                ),
            )
        chunks.append(chunk)
    if written == 0:
        raise HTTPException(status_code=400, detail=f"{filename} is empty.")

    data = b"".join(chunks)
    try:
        markdown = await docx_to_markdown_isolated(data, filename)
    except DocxConversionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _unexpected(exc) from exc

    title = Path(filename).stem.strip()[:120] or None
    try:
        storage = get_co_writer_storage()
        document = storage.create_document(title=title, content=markdown)
        return DocumentResponse.from_model(document)
    except Exception as exc:
        raise _unexpected(exc) from exc


@router.post("/documents/export/docx")
async def export_docx(request: ExportDocxRequest) -> Response:
    try:
        data = await asyncio.to_thread(markdown_to_docx, request.content, request.title)
    except DocxConversionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _unexpected(exc) from exc
    filename = _docx_download_filename(request.title)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": _content_disposition(filename)},
    )


@router.get("/documents/{doc_id}", response_model=DocumentResponse)
async def get_document(doc_id: str) -> DocumentResponse:
    """Get a single notebook document by id."""
    try:
        storage = get_co_writer_storage()
        document = storage.load_document(_validate_doc_id(doc_id))
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        return DocumentResponse.from_model(document)
    except HTTPException:
        raise
    except Exception as e:
        raise _unexpected(e) from e


@router.put("/documents/{doc_id}", response_model=DocumentResponse)
async def update_document(doc_id: str, request: UpdateDocumentRequest) -> DocumentResponse:
    """Update a notebook document (title and/or content)."""
    try:
        storage = get_co_writer_storage()
        document = storage.update_document(
            _validate_doc_id(doc_id), **request.model_dump(exclude_unset=True)
        )
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        return DocumentResponse.from_model(document)
    except HTTPException:
        raise
    except ValueError as exc:
        from deeptutor.multi_user.notes.storage import RevisionConflict

        raise HTTPException(
            status_code=409 if isinstance(exc, RevisionConflict) else 400, detail=str(exc)
        ) from exc


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str) -> dict[str, bool]:
    """Delete a notebook document."""
    try:
        storage = get_co_writer_storage()
        _validate_doc_id(doc_id)
        if not storage.doc_exists(doc_id):
            raise HTTPException(status_code=404, detail="Document not found")
        success = storage.delete_document(doc_id)
        return {"deleted": success}
    except HTTPException:
        raise
    except Exception as e:
        raise _unexpected(e) from e


@router.get("/documents/{doc_id}/backlinks")
async def note_backlinks(doc_id: str):
    _validate_doc_id(doc_id)
    storage = get_co_writer_storage()
    return {
        "pages": [
            s.model_dump()
            for s in storage.list_documents()
            if s.id != doc_id and f"/co-writer/{doc_id}" in storage.load_document(s.id).content
        ]
    }


@router.post("/documents/{doc_id}/assets")
async def upload_note_asset(doc_id: str, file: UploadFile = File(...)):
    import uuid

    storage = get_co_writer_storage()
    if not storage.doc_exists(_validate_doc_id(doc_id)):
        raise HTTPException(status_code=404, detail="Page not found")
    allowed = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "audio/mpeg": ".mp3",
        "audio/wav": ".wav",
        "video/mp4": ".mp4",
        "application/pdf": ".pdf",
    }
    suffix = allowed.get(file.content_type or "")
    if not suffix:
        raise HTTPException(status_code=400, detail="Unsupported attachment type")
    data = await file.read(25 * 1024 * 1024 + 1)
    if not data or len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Attachments must be between 1 byte and 25 MB")
    folder = storage.doc_root(doc_id) / "assets"
    folder.mkdir(exist_ok=True)
    name = uuid.uuid4().hex + suffix
    (folder / name).write_bytes(data)
    from deeptutor.services.workspace.context import current_workspace_id

    return {
        "url": f"/api/documents/{doc_id}/assets/{name}?dt_workspace={urllib.parse.quote(current_workspace_id() or '')}"
    }


@router.get("/documents/{doc_id}/assets/{name}")
async def read_note_asset(doc_id: str, name: str):
    from fastapi.responses import FileResponse

    storage = get_co_writer_storage()
    _validate_doc_id(doc_id)
    if not re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|webp|gif|mp3|wav|mp4|pdf)", name):
        raise HTTPException(status_code=404, detail="Attachment not found")
    path = storage.doc_root(doc_id) / "assets" / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Attachment not found")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})


class ClipRequest(BaseModel):
    title: str = Field(default="", max_length=200)
    markdown: str = Field(max_length=200000)
    source_url: str = Field(default="", max_length=2000)
    source_id: str = Field(default="", max_length=200)
    favorite_type: str = Field(default="", max_length=60)
    summary: str = Field(default="", max_length=200000)
    favorite_metadata: dict = Field(default_factory=dict)


@router.post("/documents/{doc_id}/clips", response_model=DocumentResponse)
async def append_note_clip(doc_id: str, request: ClipRequest):
    import uuid

    from deeptutor.multi_user.notes.blocks import blocks_to_markdown, safe_link, validate_blocks

    if not safe_link(request.source_url):
        raise HTTPException(status_code=400, detail="Unsupported source URL")
    storage = get_co_writer_storage()
    with storage.locked():
        doc = storage.load_document(_validate_doc_id(doc_id))
        if doc is None:
            raise HTTPException(status_code=404, detail="Page not found")
        if doc.blocks is None and doc.content.strip():
            # Preserve legacy Markdown opaquely until the browser migrates it.
            doc.content += f"\n\n## {request.title}\n\n{request.markdown}" + (
                f"\n\n[Source]({request.source_url})"
                if request.source_url and safe_link(request.source_url)
                else ""
            )
        else:
            if doc.blocks is None:
                doc.blocks = []
            doc.blocks.append(
                {
                    "id": uuid.uuid4().hex,
                    "type": "clip",
                    "props": {
                        "title": request.title,
                        "markdown": request.markdown,
                        "sourceUrl": request.source_url,
                        "sourceId": request.source_id,
                        "favoriteType": request.favorite_type,
                        "summary": request.summary,
                        "metadata": json.dumps(request.favorite_metadata, ensure_ascii=False),
                        "expanded": False,
                    },
                    "children": [],
                }
            )
            try:
                validate_blocks(doc.blocks)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            doc.content = blocks_to_markdown(doc.blocks)
        doc.revision += 1
        import time

        doc.updated_at = time.time()
        storage._write(doc)
        return doc
