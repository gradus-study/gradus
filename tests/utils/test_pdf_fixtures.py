"""Synthetic fixtures preserve the PDF features consumed by the backend."""

from io import BytesIO

import pikepdf
from PIL import Image
import pytest

from deeptutor.utils import pdf_backend
from deeptutor.utils.pdf_backend import _worker
from tests._support.pdf_fixtures import PDFBuilder, overlay_text, rotate_pdf


def test_fixture_text_fonts_images_labels_crop_and_outline():
    builder = PDFBuilder()
    page = builder.add_page(width=300, height=200, crop_box=(10, 20, 290, 190))
    page.text((30, 40), "Synthetic Heading", fontname="Helvetica-Bold", fontsize=20)
    page.text((30, 90), "Synthetic body", fontsize=10)
    image = BytesIO()
    Image.new("RGB", (10, 10), "red").save(image, "PNG")
    page.image((30, 110, 80, 160), stream=image.getvalue())
    builder.add_page(width=300, height=200, rotation=90)
    builder.outline = [(1, "Synthetic chapter", 1), (2, "Synthetic section", 2)]
    builder.labels = [
        {"startpage": 0, "style": "r"},
        {"startpage": 1, "style": "D", "prefix": "S-", "firstpagenum": 3},
    ]
    source = builder.to_bytes()
    lines = _worker.execute(_worker.page_text_lines, source, 0)
    assert [line["text"] for line in lines] == ["Synthetic Heading", "Synthetic body"]
    assert [line["spans"][0]["size"] for line in lines] == [20, 10]
    assert _worker.execute(_worker.page_sizes, source) == [(280, 170), (200, 300)]
    assert _worker.execute(_worker.page_labels, source) == ["i", "S-3"]
    assert _worker.execute(_worker.outline, source) == builder.outline
    assert _worker.execute(_worker.page_image_coverage, source, 0) > 0
    assert lines[0]["bbox"][0] == pytest.approx(20, abs=1)
    with pikepdf.Pdf.open(BytesIO(source)) as pdf:
        assert list(pdf.pages[0].CropBox) == [10, 20, 290, 190]
        assert pdf.pages[1].Rotate == 90


def test_fixture_rotation_overlay_and_password(tmp_path):
    builder = PDFBuilder()
    builder.add_page(width=300, height=200).text((20, 40), "Synthetic original")
    path = tmp_path / "synthetic.pdf"
    builder.write(path)
    overlay_text(path, 0, (20, 90), "Synthetic addition")
    assert "Synthetic addition" in _worker.execute(_worker.page_text, path, 0)
    rotate_pdf(path, 0, 90)
    assert _worker.execute(_worker.page_sizes, path) == [(200, 300)]
    encrypted = builder.to_bytes(owner_password="owner", user_password="user")
    with pytest.raises(pdf_backend.EncryptedPDFError):
        _worker.execute(_worker.page_count, encrypted)


def test_text_lines_public_wrapper(monkeypatch):
    seen = []
    monkeypatch.setattr(
        pdf_backend,
        "call",
        lambda *args, **kwargs: seen.append((args, kwargs)) or [{"text": "Synthetic"}],
    )
    assert pdf_backend.page_text_lines(b"pdf", 2, timeout=3) == [{"text": "Synthetic"}]
    assert seen == [((_worker.page_text_lines, b"pdf", 2), {"timeout": 3})]


def test_text_lines_keep_inline_drop_cap_and_clip_hidden_text():
    builder = PDFBuilder()
    page = builder.add_page(width=500, height=300, crop_box=(0, 100, 500, 300))
    page.text((20, 60), "T", fontsize=44)
    page.text((55, 60), "HE synthetic title", fontsize=14)
    page.text((20, 260), "Hidden synthetic line")
    lines = _worker.execute(_worker.page_text_lines, builder.to_bytes(), 0)
    assert "".join(line["text"] for line in lines).replace(" ", "") == "THEsynthetictitle"
    spans = [span for line in lines for span in line["spans"] if span["text"].strip()]
    assert [span["size"] for span in spans] == [44, 14]


def test_text_lines_report_the_drawn_size_under_text_and_graphics_matrices():
    """A 1 pt font scaled by Tm and a 12 pt font under a 3x CTM report their drawn sizes."""
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.saveState()
    pdf.scale(3, 3)
    pdf.setFont("Helvetica", 12)
    pdf.drawString(20, 200, "Scaled synthetic title")
    pdf.restoreState()
    text = pdf.beginText()
    text.setFont("Helvetica", 1)
    text._code.append("20 0 0 20 50 300 Tm")
    text.textLine("Matrix synthetic body")
    pdf.drawText(text)
    pdf.setFont("Helvetica", 10)
    pdf.drawString(50, 100, "Plain synthetic line")
    pdf.save()

    lines = _worker.execute(_worker.page_text_lines, buffer.getvalue(), 0)
    sizes = {
        line["text"]: max(span["size"] for span in line["spans"] if span["text"].strip())
        for line in lines
    }
    assert sizes == {
        "Scaled synthetic title": 36.0,
        "Matrix synthetic body": 20.0,
        "Plain synthetic line": 10.0,
    }
