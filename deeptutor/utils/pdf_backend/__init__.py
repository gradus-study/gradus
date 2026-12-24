"""Plain-data PDF operations. Page indices are zero-based; TOC levels and pages start at one."""

from __future__ import annotations

import asyncio
from pathlib import Path

from . import _worker
from ._edit import Mark, image_stream_hashes, walk_images, write_annotations
from ._pool import DEFAULT_TIMEOUT, acall, call, shutdown
from ._worker import Box, EncryptedPDFError, Source

__all__ = [
    "engine_identity",
    "EncryptedPDFError",
    "Mark",
    "async_drawing_count",
    "async_metadata",
    "async_outline",
    "async_page_count",
    "async_page_info",
    "async_page_labels",
    "async_page_sizes",
    "async_page_text",
    "async_page_text_context",
    "async_page_texts",
    "async_render_page",
    "async_split_pages",
    "drawing_count",
    "metadata",
    "outline",
    "page_count",
    "page_image_coverage",
    "page_geometry",
    "normalization_facts",
    "image_stream_hashes",
    "page_info",
    "page_labels",
    "page_layout_facts",
    "page_sizes",
    "page_text",
    "page_text_blocks",
    "page_text_lines",
    "page_text_context",
    "page_texts",
    "pdf_facts",
    "tolerant_page_texts",
    "render_page",
    "render_regions",
    "shutdown",
    "split_pages",
    "walk_images",
    "write_annotations",
]


def engine_identity() -> str:
    """Version the engine and paragraph algorithm for derived alignment caches."""
    from importlib.metadata import version

    return f"pdf-backend-{_worker.TEXT_BLOCKS_ALGORITHM}-pypdfium2-{version('pypdfium2')}"


def split_pages(
    src: Source,
    ranges: list[tuple[int, int]],
    dest: str | Path,
    *,
    timeout: float = 5 * DEFAULT_TIMEOUT,
) -> None:
    """Copy ordered zero-based, half-open ranges into one new PDF, in a PDF process."""
    call(_worker.copy_pages, src, ranges, dest, timeout=timeout)


def page_count(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> int:
    return call(_worker.page_count, src, timeout=timeout)


def page_image_coverage(src: Source, page: int, *, timeout: float = DEFAULT_TIMEOUT) -> float:
    """Largest fraction of the visible page covered by one displayed image."""
    return call(_worker.page_image_coverage, src, page, timeout=timeout)


def page_geometry(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, object]]:
    return call(_worker.page_geometry, src, timeout=timeout)


def page_layout_facts(
    src: Source,
    *,
    text_mode: str | None = None,
    pages: list[int] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
):
    """Batch labels, sizes and visuals, optionally with PDFium-ordered text or blocks."""
    return call(_worker.page_layout_facts, src, text_mode, pages, timeout=timeout)


async def async_page_layout_facts(src: Source, *, timeout: float = DEFAULT_TIMEOUT):
    return await acall(_worker.page_layout_facts, src, None, None, timeout=timeout)


def normalization_facts(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    return call(_worker.normalization_facts, src, timeout=timeout)


def page_text_blocks(
    src: Source,
    pages: list[int] | None = None,
    *,
    tolerant: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[list[tuple[float, float, float, float, str]]]:
    return call(_worker.page_text_blocks, src, pages, tolerant, timeout=timeout)


def page_text_lines(
    src: Source, page: int, *, timeout: float = DEFAULT_TIMEOUT
) -> list[dict[str, object]]:
    """Read visible text lines with font sizes and top-left boxes for title selection."""
    return call(_worker.page_text_lines, src, page, timeout=timeout)


async def async_page_count(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> int:
    return await acall(_worker.page_count, src, timeout=timeout)


def page_info(
    src: Source, page: int, *, timeout: float = DEFAULT_TIMEOUT
) -> tuple[int, tuple[float, float] | None]:
    """Read count and one visual page size; size is None for an out-of-range index."""
    return call(_worker.page_info, src, page, timeout=timeout)


async def async_page_info(
    src: Source, page: int, *, timeout: float = DEFAULT_TIMEOUT
) -> tuple[int, tuple[float, float] | None]:
    return await acall(_worker.page_info, src, page, timeout=timeout)


def metadata(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, str]:
    return call(_worker.metadata, src, timeout=timeout)


async def async_metadata(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, str]:
    return await acall(_worker.metadata, src, timeout=timeout)


def page_labels(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> list[str]:
    return call(_worker.page_labels, src, timeout=timeout)


async def async_page_labels(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> list[str]:
    return await acall(_worker.page_labels, src, timeout=timeout)


def outline(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> list[tuple[int, str, int]]:
    return call(_worker.outline, src, timeout=timeout)


async def async_outline(
    src: Source, *, timeout: float = DEFAULT_TIMEOUT
) -> list[tuple[int, str, int]]:
    return await acall(_worker.outline, src, timeout=timeout)


def page_sizes(src: Source, *, timeout: float = DEFAULT_TIMEOUT) -> list[tuple[float, float]]:
    return call(_worker.page_sizes, src, timeout=timeout)


async def async_page_sizes(
    src: Source, *, timeout: float = DEFAULT_TIMEOUT
) -> list[tuple[float, float]]:
    return await acall(_worker.page_sizes, src, timeout=timeout)


def page_text(
    src: Source, page: int, *, clip: Box | None = None, timeout: float = DEFAULT_TIMEOUT
) -> str:
    """Extract text, optionally within a top-left visible-page rectangle in points."""
    return call(_worker.page_text, src, page, clip, timeout=timeout)


async def async_page_text(
    src: Source, page: int, *, clip: Box | None = None, timeout: float = DEFAULT_TIMEOUT
) -> str:
    return await acall(_worker.page_text, src, page, clip, timeout=timeout)


def page_text_context(
    src: Source, page: int, *, clip: Box | None = None, timeout: float = DEFAULT_TIMEOUT
) -> tuple[str, str]:
    """Read full-page and clip text in one document open, in that order."""
    return call(_worker.page_text_context, src, page, clip, timeout=timeout)


async def async_page_text_context(
    src: Source, page: int, *, clip: Box | None = None, timeout: float = DEFAULT_TIMEOUT
) -> tuple[str, str]:
    return await acall(_worker.page_text_context, src, page, clip, timeout=timeout)


def page_texts(
    src: Source, pages: list[int] | None = None, *, timeout: float = DEFAULT_TIMEOUT
) -> list[str]:
    """Read multiple pages in one open, preserving selection order and empty pages."""
    return call(_worker.page_texts, src, pages, timeout=timeout)


def tolerant_page_texts(
    src: Source, pages: list[int], *, timeout: float = DEFAULT_TIMEOUT
) -> list[str]:
    """Read selected pages in one open, returning empty text for failed pages."""
    return call(_worker.tolerant_page_texts, src, pages, timeout=timeout)


def pdf_facts(
    src: Source, sample_pages: list[int], *, timeout: float = DEFAULT_TIMEOUT
) -> tuple[int, list[tuple[str | None, float | None]]]:
    """Read count, sampled text and image coverage in one open."""
    return call(_worker.pdf_facts, src, sample_pages, timeout=timeout)


async def async_page_texts(
    src: Source, pages: list[int] | None = None, *, timeout: float = DEFAULT_TIMEOUT
) -> list[str]:
    return await acall(_worker.page_texts, src, pages, timeout=timeout)


def drawing_count(src: Source, page: int, *, timeout: float = DEFAULT_TIMEOUT) -> int:
    return call(_worker.drawing_count, src, page, timeout=timeout)


async def async_drawing_count(src: Source, page: int, *, timeout: float = DEFAULT_TIMEOUT) -> int:
    return await acall(_worker.drawing_count, src, page, timeout=timeout)


def render_page(
    src: Source,
    page: int,
    *,
    dpi: float | None = None,
    scale: float | None = None,
    clip: Box | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> bytes:
    """Render to PNG. Clip is (left, top, right, bottom) in visual page points."""
    return call(_worker.render_page, src, page, dpi, scale, clip, timeout=timeout)


def render_regions(
    src: Source, regions: list[tuple[int, Box, float]], *, timeout: float = DEFAULT_TIMEOUT
) -> list[bytes]:
    return call(_worker.render_regions, src, regions, timeout=timeout)


async def async_render_page(
    src: Source,
    page: int,
    *,
    dpi: float | None = None,
    scale: float | None = None,
    clip: Box | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> bytes:
    return await acall(_worker.render_page, src, page, dpi, scale, clip, timeout=timeout)


async def async_split_pages(src: Source, ranges: list[tuple[int, int]], dest: str | Path) -> None:
    await asyncio.to_thread(split_pages, src, ranges, dest)
