"""PDF splitting for the incremental OCR engines.

``ocr_serving`` refuses a single PDF above its per-call page cap and the cloud engines
have their own part limits, so DT cuts books itself.  ``page_map`` entries are book
page numbers (0-based page indexes of the source PDF).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from typing import Sequence
import uuid

from deeptutor.utils import pdf_backend


@dataclass(frozen=True)
class PdfPart:
    path: Path
    page_map: tuple[int, ...]


def page_count(path: Path) -> int:
    return pdf_backend.page_count(path)


def _save_atomic(src: Path, pages: list[int], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".split-{uuid.uuid4().hex[:12]}.tmp")
    try:
        pdf_backend.split_pages(src, [(page, page + 1) for page in pages], tmp)
        os.replace(tmp, out_path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def extract_pages(src: Path, pages: Sequence[int], out_path: Path) -> PdfPart:
    """Write the given source pages (in this order) to ``out_path``."""
    wanted = [int(p) for p in pages]
    if not wanted:
        raise ValueError("extract_pages needs at least one page")
    count = page_count(src)
    for page in wanted:
        if not 0 <= page < count:
            raise ValueError(f"page {page} is outside 0..{count - 1} of {Path(src).name}")
    _save_atomic(src, wanted, Path(out_path))
    return PdfPart(path=Path(out_path), page_map=tuple(wanted))


def split_pdf(src: Path, out_dir: Path, max_pages: int) -> list[PdfPart]:
    """Cut ``src`` into consecutive parts of at most ``max_pages`` pages."""
    if not isinstance(max_pages, int) or isinstance(max_pages, bool) or max_pages <= 0:
        raise ValueError(f"max_pages must be a positive int: {max_pages!r}")
    src = Path(src)
    total = page_count(src)
    if total < 1:
        raise ValueError(f"{src.name} has no pages")
    digest = hashlib.sha256()
    with src.open("rb") as source_file:
        for block in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(block)
    source_key = digest.hexdigest()[:16]
    out_dir = Path(out_dir)
    parts: list[PdfPart] = []
    for number, start in enumerate(range(0, total, max_pages)):
        pages = list(range(start, min(start + max_pages, total)))
        target = out_dir / f"{source_key}.part{number:03d}.pdf"
        parts.append(extract_pages(src, pages, target))
    return parts


def positional_pdf(pdf_path: Path, page_map: Sequence[int], work_dir: Path, tag: str) -> Path:
    """A PDF whose page ``k`` is book page ``page_map[k]``.

    A PDF with exactly ``len(page_map)`` pages is taken as already positional; otherwise
    ``page_map`` indexes the PDF's pages and they are extracted.
    """
    pdf_path = Path(pdf_path)
    if page_count(pdf_path) == len(page_map):
        return pdf_path
    target = Path(work_dir) / f"{tag}.{uuid.uuid4().hex[:8]}.pdf"
    return extract_pages(pdf_path, list(page_map), target).path
