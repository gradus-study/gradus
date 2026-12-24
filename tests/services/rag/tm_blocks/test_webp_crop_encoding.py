# MIT-licensed project file (not derived from DeepTutor sources).
"""WebP crop encoding rule (synthetic images only)."""

from __future__ import annotations

import random

from PIL import Image, ImageFilter

from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrImageCropper
from deeptutor.services.rag.webp_images import WebpEncoder
from tests._support.pdf_fixtures import PDFBuilder


def _chunk(data: bytes) -> bytes:
    return data[12:16]


def _photo() -> Image.Image:
    rng = random.Random(1)
    image = Image.new("RGB", (300, 200))
    image.putdata(
        [
            (
                min(255, x // 2 + rng.randrange(40)),
                min(255, y + rng.randrange(40)),
                rng.randrange(256),
            )
            for y in range(200)
            for x in range(300)
        ]
    )
    return image.filter(ImageFilter.GaussianBlur(1))


def _clean_table() -> Image.Image:
    image = Image.new("RGB", (300, 200), "white")
    for x in range(10, 290):
        image.putpixel((x, 100), (0, 0, 0))
    for y in range(10, 190):
        image.putpixel((150, y), (0, 0, 0))
    return image


def _scan_table() -> Image.Image:
    noise = Image.frombytes("RGB", (300, 200), random.Random(2).randbytes(300 * 200 * 3))
    return Image.blend(_clean_table(), noise, 0.3)


def test_formula_is_always_lossless():
    for image in (_clean_table(), _scan_table(), _photo()):
        data, lossless = WebpEncoder.encode(image, "formula")
        assert lossless and _chunk(data) == b"VP8L"


def test_clean_table_lossless_scan_table_and_photo_lossy():
    data, lossless = WebpEncoder.encode(_clean_table(), "table")
    assert lossless and _chunk(data) == b"VP8L"
    for image in (_scan_table(), _photo()):
        for kind in ("table", "image"):
            data, lossless = WebpEncoder.encode(image, kind)
            assert not lossless and _chunk(data) == b"VP8 "
    data, lossless = WebpEncoder.encode(_clean_table(), "image")
    assert lossless


def test_cropper_uses_kind(tmp_path):
    pdf_path = tmp_path / "s.pdf"
    with PDFBuilder() as doc:
        page = doc.add_page(width=300, height=300)
        page.rectangle((20, 20, 280, 280), color=(0, 0, 0))
        doc.write(pdf_path)
    out = tmp_path / "crops"
    cropper = OcrImageCropper(pdf_path, out)
    table = cropper.crop(0, 1, (10.0, 10.0, 290.0, 290.0), kind="table")
    formula = cropper.crop(0, 1, (10.0, 10.0, 290.0, 290.0), prefix="f", kind="formula")
    assert _chunk((out / table).read_bytes()) == b"VP8L"
    assert _chunk((out / formula).read_bytes()) == b"VP8L"


def test_huge_page_scale_is_clamped_below_the_webp_limit(tmp_path):
    pdf_path = tmp_path / "wide.pdf"
    with PDFBuilder() as doc:
        doc.add_page(width=12000, height=100)
        doc.write(pdf_path)
    out = tmp_path / "crops"
    name = OcrImageCropper(pdf_path, out).crop(0, 1, (0.0, 0.0, 12000.0, 100.0))
    with Image.open(out / name) as image:
        assert max(image.size) <= 16383
