# MIT-licensed project file (not derived from DeepTutor sources).
"""Turn an uploaded document into the PDF pages sent to OCR. Runs only in an isolated process."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .interface import ErrorCode


@dataclass(frozen=True)
class Refusal:
    """An expected rejection; a returned value keeps its code across the process boundary."""

    code: ErrorCode
    message: str


def prepare_document(
    path: str,
    media_type: str,
    selection: tuple[int, ...] | None,
    max_pages: int,
    max_bytes: int,
    target: str,
) -> tuple[int, tuple[int, ...], bool] | Refusal:
    """Page count of the document, the selected page indexes, and whether ``target`` was written.

    ``target`` receives a PDF of just the selected pages, unless ``path`` already is that PDF.
    Files are exchanged by path, so the service never holds a second copy of a large scan.
    """
    from deeptutor.utils import pdf_backend

    source, output, written = Path(path), Path(target), False
    if source.stat().st_size > max_bytes:
        return Refusal("limit_exceeded", f"OCR document exceeds {max_bytes // (1024 * 1024)} MiB.")
    if media_type in {"image/png", "image/jpeg", "image/webp"}:
        from PIL import Image

        with Image.open(source) as image:
            if getattr(image, "n_frames", 1) != 1:
                return Refusal("unsupported_format", "Multi-frame images are unsupported.")
            image.convert("RGB").save(output, format="PDF")
        source, written = output, True
    elif media_type != "application/pdf":
        return Refusal("unsupported_format", "OCR supports PDF, PNG, JPEG and WebP.")
    count = pdf_backend.page_count(source)
    if count < 1:
        return Refusal("invalid_document", "The document has no pages.")
    indices = tuple(range(count)) if selection is None else tuple(selection)
    if len(indices) > max_pages:
        return Refusal("limit_exceeded", f"More than {max_pages} pages would need recognition.")
    if (
        not indices
        or any(type(i) is not int or i < 0 or i >= count for i in indices)
        or tuple(sorted(set(indices))) != indices
    ):
        return Refusal("invalid_document", "Invalid physical page selection.")
    if indices != tuple(range(count)):
        # Only a PDF has pages to choose from, so ``source`` is still the original here.
        pdf_backend.split_pages(source, [(i, i + 1) for i in indices], output)
        written = True
    return count, indices, written
