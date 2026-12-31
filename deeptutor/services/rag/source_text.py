"""Read complete short-material text from the parse used by the published index."""

import base64
from io import BytesIO
from pathlib import Path

from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.parse_signatures import (
    read_parse_signatures,
)

from .source_pages import parse_artifacts_dir
from .tm_blocks.models import TmBlocksDocument
from .tm_blocks.ocr_adapters import OcrAdapterRegistry
from .tm_blocks.page_text import PageText, PageTextBuilder


class SourceMaterialNotFound(ValueError):
    """The published inventory does not contain the requested document."""


def read_source_text(
    resource: KnowledgeResource, document_key: str
) -> tuple[TmBlocksDocument, list[PageText]] | None:
    """Return indexed blocks and page text, or None when that exact parse is absent.

    The caller must resolve student read access before passing the resource.
    No parser, OCR job, or native PDF fallback is invoked here.
    """
    _root, _storage, cache = TreeCatalogBuilder._paths(resource, immutable=True)
    library_dir = TreeCatalogBuilder._kb_dir(resource)
    record = read_parse_signatures(parse_artifacts_dir(library_dir)).get(document_key)
    if not record:
        raise SourceMaterialNotFound
    if not record.get("parser_signature") or not record.get("source_digest"):
        return None
    path = OcrAdapterRegistry.find_cached(
        cache, record["source_digest"], record.get("engine"), record["parser_signature"]
    )
    if path is None:
        return None
    document = TmBlocksDocument.from_json(path.read_bytes())
    if (
        document.source.source_hash != record["source_digest"]
        or document.source.parser_signature != record["parser_signature"]
        or document.source.engine != record.get("engine")
    ):
        return None
    # A path-free builder cannot extract new text from the raw PDF.
    pages = PageTextBuilder(document_key=document_key).build(document)
    return document, pages


def source_text_image(
    resource: KnowledgeResource,
    document_key: str,
    digest: str,
    page_index: int,
    max_side: int,
    rotate: int = 0,
) -> dict:
    """Render an authorized PDF page without parsing or changing its text."""
    from PIL import Image

    from .attachment_images import CLOCKWISE
    from .source_visuals import page_image

    base = Path(resource.base_dir)
    kb_dir = base if base.name == resource.name else base / resource.name
    _, pixels = page_image(kb_dir, document_key, page_index + 1, expected_hash=digest)
    with Image.open(BytesIO(pixels)) as image:
        image.thumbnail((max_side, max_side))
        if rotate:
            image = image.transpose(CLOCKWISE[rotate])
        output = BytesIO()
        image.convert("RGB").save(output, format="PNG")
        return dict(
            media_type="image/png",
            data_base64=base64.b64encode(output.getvalue()).decode(),
            width=image.width,
            height=image.height,
        )
