# MIT-licensed project file (not derived from DeepTutor sources).
"""The text of a presentation, slide by slide, as attachments of a conversation are read."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from deeptutor.utils.document_images import has_words

SLIDE_SUFFIXES = frozenset({".pptx", ".ppt"})
#: Reading one presentation, and waiting for a free document process as well.
_READ_TIMEOUT_S = 90.0
_WAIT_S = 300.0


async def _slide_texts(path: Path, cache_root: Path) -> list[str]:
    from deeptutor.services import office_preview
    from deeptutor.utils.document_extractor import EmptyDocumentError, extract_native_pages_isolated
    from deeptutor.utils.document_validator import DocumentValidator

    name: str = path.name
    source: bytes | Path = path
    if path.suffix.lower() == ".ppt":
        with path.open("rb") as stream:
            # One byte over the limit is enough to be refused.
            data = stream.read(office_preview.MAX_OFFICE_BYTES + 1)
        source = await office_preview.render_office_pdf(
            data, name, cache_root / "office_preview", wait=_WAIT_S
        )
        name = "converted.pdf"
    try:
        pages = await extract_native_pages_isolated(
            name,
            source,
            max_bytes=DocumentValidator.MAX_FILE_SIZE,
            timeout=_READ_TIMEOUT_S,
            wait=_WAIT_S,
        )
    except EmptyDocumentError:
        return []
    if pages is None:
        raise ValueError(f"The slides of {path.name} could not be read.")
    return pages


def slide_documents(path: Path, *, source_digest: str, cache_root: Path) -> list[Any]:
    """One page per slide, so that a page number is the slide's own; empty if none has text.

    Blocks, and must not be called on an event loop.
    """
    texts = asyncio.run(_slide_texts(path, cache_root))
    if not any(map(has_words, texts)):
        return []
    return [
        SimpleNamespace(
            text=text if has_words(text) else "",
            metadata={
                "page_index": index,
                "page_count": len(texts),
                "page_status": "searchable" if has_words(text) else "needs_ocr",
                "source_digest": source_digest,
                "parse_engine": "text_only",
            },
        )
        for index, text in enumerate(texts)
    ]


__all__ = ["SLIDE_SUFFIXES", "slide_documents"]
