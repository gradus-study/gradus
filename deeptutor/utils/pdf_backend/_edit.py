"""In-process pikepdf operations. All native handles stay inside the document scope."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from io import BytesIO
import logging
from pathlib import Path
from typing import Literal

from ._worker import Box, Source

logger = logging.getLogger(__name__)


def _open(src: Source):
    import pikepdf

    return pikepdf.Pdf.open(BytesIO(src) if isinstance(src, bytes) else src)


def inspection(src: Source) -> tuple[bool, list[dict]]:
    """Resolve inherited boxes and retain conservative normalization exclusions."""
    with _open(src) as document:
        pages = []
        for page in document.pages:
            pages.append(
                {
                    "mediabox": tuple(map(float, page.mediabox)),
                    "cropbox": tuple(map(float, page.cropbox)),
                    "user_unit": float(page.obj.get("/UserUnit", 1)),
                    "annotations": bool(page.obj.get("/Annots", [])),
                    "image_xrefs": {
                        image.objgen[0]
                        for image in page.get_images().values()
                        if image.objgen[0] is not None
                    },
                }
            )
        return document.is_encrypted, pages


def image_stream_hashes(src: Source) -> list[list[str]]:
    """Hash raw image and soft-mask streams once per image resource on each page."""
    with _open(src) as document:
        pages = []
        for page in document.pages:
            hashes = []
            seen = set()
            for image in page.get_images().values():
                if image.objgen in seen:
                    continue
                seen.add(image.objgen)
                for stream in (image, image.get("/SMask")):
                    if stream is not None:
                        hashes.append(hashlib.sha256(stream.read_raw_bytes()).hexdigest())
            pages.append(sorted(hashes))
        return pages


def split_pages(src: Source, ranges: list[tuple[int, int]], dest: str | Path) -> None:
    """Copy ordered zero-based, half-open ranges into one new PDF."""
    import pikepdf

    with _open(src) as original, pikepdf.Pdf.new() as output:
        for start, stop in ranges:
            if not 0 <= start < stop <= len(original.pages):
                raise ValueError(f"Invalid PDF page range: {start}:{stop}")
            output.pages.extend(original.pages[start:stop])
        if not output.pages:
            raise ValueError("At least one page range is required")
        # The same pages give the same bytes, so that a paid job can be found again by its file.
        output.save(dest, deterministic_id=True)


def walk_images(
    src: Source,
    select: Callable[[int, int, int, int], bool],
    consume: Callable[[int, int, str, bytes], None],
) -> None:
    """Select by page index, object number, width and height before decoding any raster."""
    import pikepdf

    with _open(src) as document:
        for index, page in enumerate(document.pages):
            seen = set()
            for image in page.get_images().values():
                number = image.objgen[0]
                if number in seen:
                    continue
                seen.add(number)
                if not select(index, number, int(image.Width), int(image.Height)):
                    continue
                buffer = BytesIO()
                try:
                    ext = pikepdf.PdfImage(image).extract_to(stream=buffer, apply_mask=False)
                except Exception:
                    logger.debug("Unable to decode PDF image %s", number, exc_info=True)
                    continue
                consume(index, number, ext, buffer.getvalue())


@dataclass(frozen=True)
class Mark:
    page: int
    kind: Literal["Text", "Highlight", "Underline"]
    rects: list[Box]
    color: tuple[float, float, float]
    contents: str


def _annotation(page, mark: Mark):
    from pikepdf import Dictionary, Name

    left, bottom, right, top = map(float, page.cropbox)
    width, height = right - left, top - bottom
    rotation = int(page.rotation) % 360

    def point(horizontal: float, vertical: float) -> tuple[float, float]:
        if rotation == 90:
            return left + vertical * width, bottom + horizontal * height
        if rotation == 180:
            return right - horizontal * width, bottom + vertical * height
        if rotation == 270:
            return right - vertical * width, top - horizontal * height
        return left + horizontal * width, top - vertical * height

    annotation = Dictionary(
        Type=Name.Annot, Subtype=Name("/" + mark.kind), Contents=mark.contents, F=4
    )
    if mark.kind == "Text":
        horizontal, vertical = point(*mark.rects[0][:2]) if mark.rects else (left + 24, top - 24)
        annotation.Rect = [horizontal, vertical - 18, horizontal + 18, vertical]
        annotation.Name = Name.Note
        return annotation

    corners = []
    for x0, y0, x1, y1 in mark.rects:
        corners.extend((point(x0, y0), point(x1, y0), point(x0, y1), point(x1, y1)))
    horizontal, vertical = zip(*corners, strict=True)
    annotation.Rect = [min(horizontal), min(vertical), max(horizontal), max(vertical)]
    annotation.QuadPoints = [value for corner in corners for value in corner]
    annotation.C = list(mark.color)
    return annotation


def write_annotations(src: Source, marks: list[Mark]) -> bytes:
    """Append native PDF marks specified in normalized, top-left visual coordinates."""
    import pikepdf

    with _open(src) as document:
        for mark in marks:
            if not 0 <= mark.page < len(document.pages):
                continue
            page = document.pages[mark.page]
            try:
                annotation = _annotation(page, mark)
                if "/Annots" not in page.obj:
                    page.obj.Annots = pikepdf.Array()
                page.obj.Annots.append(document.make_indirect(annotation))
            except Exception:
                logger.warning("Skipped PDF annotation on page %d", mark.page, exc_info=True)
        output = BytesIO()
        document.save(output)
        return output.getvalue()
