# MIT-licensed project file (not derived from DeepTutor sources).
"""Books of a real library whose pages an OCR engine recognized, and their catalogs.

A book is a PDF without a text layer plus the ``ocr_pages`` result, which the production
importer puts into the parse cache. Every title and every sentence is synthetic.
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
import httpx

from deeptutor.core.errors import AccessError
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from scripts.import_ocr_cache import import_ocr_cache
from tests._support.libraries import Library
from tests._support.pdf_fixtures import PDFBuilder

#: What the engine calls each kind of block.
_CATEGORIES = {"heading": "paragraph_title", "furniture": "header", "text": "text"}


@lru_cache
def blank_pdf(
    pages: int, *, title: str = "", outline: tuple[tuple[int, str, int], ...] = ()
) -> bytes:
    """A PDF whose pages have no text; another ``title`` makes it another file.

    Made once: the PDF library stamps each file with the time, so that a second one would
    have another digest.
    """
    pdf = PDFBuilder()
    for _ in range(pages):
        pdf.add_page(width=200, height=200)
    pdf.metadata = {"title": title}
    pdf.outline = list(outline)
    return pdf.to_bytes()


def printed_pdf(*pages: str) -> bytes:
    """A PDF that has its own text, so no engine needs to read it."""
    pdf = PDFBuilder()
    for text in pages:
        pdf.add_page(width=200, height=200).text((20, 160), text)
    return pdf.to_bytes()


def recognize(
    library: Library,
    key: str,
    pages: list[dict[str, Any]],
    *,
    signature: str | None = None,
    pdf: Path | None = None,
) -> Path:
    """Import what the engine read in a book, and return the parsed file.

    ``pdf`` is the file of a book that is not in the library yet.
    """
    payload = {
        "schema": "ocr_pages",
        "version": 1,
        "engine": "ovisocr",
        "pages": [
            {
                "page_index": page["page_index"],
                "image_width": 1000,
                "image_height": 1000,
                "bbox_space": "norm1000",
                "elements": [
                    {
                        "category": _CATEGORIES[block["kind"]],
                        "content": block["text"],
                        "bbox": [50, 20 + 40 * row, 900, 50 + 40 * row],
                    }
                    for row, block in enumerate(page["blocks"])
                ],
            }
            for page in pages
        ],
    }
    cache_root = library.base.parent / "parse_cache"
    with TemporaryDirectory() as folder:
        source = Path(folder) / "ocr_pages.json"
        source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        result = import_ocr_cache(
            pdf or library.raw / key, source, cache_root, signature=signature, force=True
        )
    assert result["status"] in {"imported", "already_exists"}, result
    entry = cache_root / "tm_blocks" / result["source_sha256"] / result["signature"]
    [parsed] = entry.glob("*.json")
    return parsed


def add_book(
    library: Library,
    key: str,
    pages: list[dict[str, Any]],
    *,
    page_count: int | None = None,
    outline: tuple[tuple[int, str, int], ...] = (),
    edition: str = "",
) -> Path:
    """Put a recognized book into a library, replacing the one of the same key."""
    count = page_count or max(page["page_index"] for page in pages) + 1
    library.add({key: blank_pdf(count, title=f"{key} {edition}", outline=outline)})
    return recognize(library, key, pages)


def index_again(library: Library, *keys: str) -> None:
    """Index some documents anew inside the index that is there, as an upload does."""
    paths = [str(library.raw / key) for key in keys]
    assert asyncio.run(FulltextIndex(str(library.base)).add_documents(library.name, paths))


def resource(library: Library) -> SimpleNamespace:
    """How background work names a library."""
    return SimpleNamespace(name=library.name, base_dir=library.base)


def index_folder(library: Library) -> Path:
    """The folder of the only index of a library."""
    [folder] = library.folder.glob("version-*")
    return folder


def kept_catalogs(library: Library) -> dict[str, Path]:
    """The table of contents files of a library, by document key."""
    files = library.folder.glob("version-*/p1b11d_document_catalog_*.json")
    return {json.loads(path.read_text(encoding="utf-8"))["document_key"]: path for path in files}


def rename_kept_section(path: Path, title: str) -> None:
    """Give the first section of a kept catalog a title that only this file has."""
    kept = json.loads(path.read_text(encoding="utf-8"))
    kept["sections"][0]["title"] = title
    path.write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")


class CatalogRoute:
    """The book catalog route behind the real sign-in."""

    def __init__(self) -> None:
        from deeptutor.api.routers import knowledge
        from deeptutor.api.routers.auth import require_auth

        self.app = FastAPI()
        # Only this route of the real router: to prepare all of them takes longer than a test.
        router = APIRouter(
            routes=[
                route for route in knowledge.router.routes if route.path.endswith("/book-catalog")
            ]
        )
        self.app.include_router(router, prefix="/api", dependencies=[Depends(require_auth)])

        @self.app.exception_handler(AccessError)
        async def denied(_request: Request, exc: AccessError) -> JSONResponse:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    def client(self, user: Any) -> httpx.AsyncClient:
        from tests._support.auth import signed_session_token

        token = signed_session_token(user.id)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        )

    @staticmethod
    async def ask(client: httpx.AsyncClient, kb: str, document_id: str) -> httpx.Response:
        return await client.get(
            f"/api/knowledge-bases/{kb}/book-catalog", params={"document_id": document_id}
        )

    def get(self, user: Any, kb: str, document_id: str) -> httpx.Response:
        async def run() -> httpx.Response:
            async with self.client(user) as client:
                return await self.ask(client, kb, document_id)

        return asyncio.run(run())
