# MIT-licensed project file (not derived from DeepTutor sources).
"""Regression coverage for OCR PDFs with filesystem-limit source names."""

from io import BytesIO
from pathlib import Path

import pytest

pikepdf = pytest.importorskip("pikepdf")


def _synthetic_pdf() -> bytes:
    output = BytesIO()
    with pikepdf.Pdf.new() as document:
        document.add_blank_page(page_size=(200, 120))
        document.add_blank_page(page_size=(90, 110))
        document.save(output)
    return output.getvalue()


def test_split_pdf_accepts_250_byte_multibyte_source_name(tmp_path: Path) -> None:
    from deeptutor.services.ocr_incremental.split import split_pdf

    long_name = ("档" * 80) + "AnnaAB.pdf"
    assert len(long_name.encode("utf-8")) == 250

    long_source = tmp_path / long_name
    short_source = tmp_path / "short.pdf"
    pdf_bytes = _synthetic_pdf()
    long_source.write_bytes(pdf_bytes)
    short_source.write_bytes(pdf_bytes)

    long_parts = split_pdf(long_source, tmp_path / "long-parts", max_pages=1)
    short_parts = split_pdf(short_source, tmp_path / "short-parts", max_pages=1)

    assert [part.page_map for part in long_parts] == [(0,), (1,)]
    assert all(len(part.path.name.encode("utf-8")) < 255 for part in long_parts)
    # Compare page geometry, not raw bytes: pikepdf writes a time-based document ID.
    assert [_page_boxes(part.path) for part in long_parts] == [
        _page_boxes(part.path) for part in short_parts
    ]
    assert [_page_boxes(part.path) for part in long_parts] == [
        [(0, 0, 200, 120)],
        [(0, 0, 90, 110)],
    ]


def _page_boxes(path: Path) -> list[tuple[float, ...]]:
    with pikepdf.Pdf.open(path) as document:
        return [tuple(float(v) for v in page.mediabox) for page in document.pages]
