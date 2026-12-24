"""PDF adapter contracts, using small in-memory documents and real spawned workers."""

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from io import BytesIO
import math
from pathlib import Path
import sys
from time import monotonic, sleep
from unittest.mock import MagicMock

from PIL import Image
import pytest

from deeptutor.utils import pdf_backend as pdf
from deeptutor.utils.pdf_backend import _edit, _pool, _worker

pikepdf = pytest.importorskip(
    "pikepdf", reason="PDF backend tests require the optional pikepdf module"
)
Array, Dictionary, Name, Pdf = pikepdf.Array, pikepdf.Dictionary, pikepdf.Name, pikepdf.Pdf


def _slow_page_count(document, started: str, delay: float) -> int:
    Path(started).touch()
    sleep(delay)
    return len(document)


@pytest.fixture
def sample() -> bytes:
    output = BytesIO()
    with Pdf.new() as document:
        page = document.add_blank_page(page_size=(200, 120))
        font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        page.Resources = Dictionary(Font=Dictionary(F1=font))
        page.Contents = document.make_stream(
            b"BT /F1 12 Tf 20 90 Td (First) Tj 0 -20 Td (Second) Tj ET\n1 0 0 rg 10 10 40 20 re f"
        )
        document.add_blank_page(page_size=(90, 110))
        document.docinfo["/Title"] = "Two pages"
        document.Root.PageLabels = Dictionary(Nums=Array([0, Dictionary(S=Name.r)]))
        with document.open_outline() as outline:
            chapter = pikepdf.OutlineItem("Start", 0)
            chapter.children.append(pikepdf.OutlineItem("End", 1))
            outline.root.append(chapter)
        document.save(output)
    return output.getvalue()


def test_document_info_and_text(sample, tmp_path):
    source = tmp_path / "sample.pdf"
    source.write_bytes(sample)
    assert pdf.page_count(source) == 2
    assert pdf.metadata(str(source))["title"] == "Two pages"
    assert pdf.page_labels(sample) == ["i", "ii"]
    assert pdf.outline(sample) == [(1, "Start", 1), (2, "End", 2)]
    assert pdf.page_sizes(sample) == [(200, 120), (90, 110)]
    assert pdf.page_info(sample, 1) == (2, (90, 110))
    assert pdf.page_info(sample, -1) == (2, None)
    assert pdf.page_info(sample, 2) == (2, None)
    text = pdf.page_text(source, 0)
    assert text == "First\nSecond"
    assert pdf.page_text_context(sample, 0, clip=(0, 0, 200, 40)) == (text, "First")
    assert pdf.page_texts(sample, [1, 0]) == ["", text]
    for index in (-1, 2):
        with pytest.raises(IndexError):
            pdf.page_text(sample, index)


def test_geometry_layout_and_text_blocks(sample):
    geometry = _worker.execute(_worker.page_geometry, sample)
    assert geometry[0]["rect"] == (0.0, 0.0, 200, 120)
    facts = _worker.execute(_worker.page_layout_facts, sample)
    assert facts == [("i", (200, 120), True), ("ii", (90, 110), False)]
    blocks = _worker.execute(_worker.page_text_blocks, sample, [0])
    assert [row[4] for row in blocks[0]] == ["First\nSecond"]


def _text_pdf(contents: bytes, *, rotation: int = 0, cjk: bool = False) -> bytes:
    output = BytesIO()
    with Pdf.new() as document:
        page = document.add_blank_page(page_size=(400, 300))
        page.Rotate = rotation
        if cjk:
            descendant = Dictionary(
                Type=Name.Font,
                Subtype=Name.CIDFontType0,
                BaseFont=Name("/STSong-Light"),
                CIDSystemInfo=Dictionary(Registry="Adobe", Ordering="GB1", Supplement=4),
            )
            font = Dictionary(
                Type=Name.Font,
                Subtype=Name.Type0,
                BaseFont=Name("/STSong-Light"),
                Encoding=Name("/UniGB-UCS2-H"),
                DescendantFonts=Array([descendant]),
            )
        else:
            font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        page.Resources = Dictionary(Font=Dictionary(F1=font))
        page.Contents = document.make_stream(contents)
        document.save(output)
    return output.getvalue()


def test_text_blocks_preserve_punctuation():
    source = _text_pdf(b"BT /F1 12 Tf 30 250 Td (Title of the page, with comma.) Tj ET")
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])[0]
    assert [block[4] for block in blocks] == ["Title of the page, with comma."]


def test_text_blocks_keep_a_line_end_hyphen():
    source = _text_pdf(
        b"BT /F1 12 Tf 30 250 Td (A long word is hyphen-) Tj ET "
        b"BT /F1 12 Tf 30 236 Td (ated across two lines.) Tj ET"
    )
    text = "".join(block[4] for block in _worker.execute(_worker.page_text_blocks, source, [0])[0])
    assert "\ufffe" not in text and "hyphen-" in text


def test_text_blocks_drop_text_outside_the_crop_box():
    output = BytesIO()
    with Pdf.open(
        BytesIO(
            _text_pdf(
                b"BT /F1 12 Tf 30 250 Td (Visible line.) Tj ET "
                b"BT /F1 12 Tf 30 20 Td (Trimmed away text.) Tj ET"
            )
        )
    ) as document:
        document.pages[0].CropBox = Array([0, 100, 400, 300])
        document.save(output)
    blocks = _worker.execute(_worker.page_text_blocks, output.getvalue(), [0])[0]
    assert [block[4] for block in blocks] == ["Visible line."]
    assert all(0 <= block[1] and block[3] <= 200 for block in blocks)


def test_text_blocks_preserve_inline_scripts():
    source = _text_pdf(
        b"BT /F1 12 Tf 1 0 0 1 30 220 Tm (E = mc) Tj ET "
        b"BT /F1 7 Tf 1 0 0 1 74 226 Tm (2) Tj ET "
        b"BT /F1 12 Tf 1 0 0 1 80 220 Tm ( and x) Tj ET "
        b"BT /F1 7 Tf 1 0 0 1 114 217 Tm (i) Tj ET "
        b"BT /F1 12 Tf 1 0 0 1 118 220 Tm (, y.) Tj ET"
    )
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])[0]
    assert "".join("".join(block[4] for block in blocks).split()) == "E=mc2andxi,y."


def test_text_blocks_preserve_wide_cjk_font_latin():
    text = "Compact theorem that states every"
    source = _text_pdf(
        b"BT /F1 12 Tf 30 180 Td <" + text.encode("utf-16-be").hex().encode() + b"> Tj ET",
        cjk=True,
    )
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])[0]
    assert [block[4] for block in blocks] == [text]


def test_text_blocks_preserve_column_order():
    source = _text_pdf(
        b"BT /F1 11 Tf 30 260 Td (Left 0) Tj 0 -14 Td (Left 1) Tj "
        b"0 -14 Td (Left 2) Tj ET "
        b"BT /F1 11 Tf 220 260 Td (Right 0) Tj 0 -14 Td (Right 1) Tj "
        b"0 -14 Td (Right 2) Tj ET"
    )
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])[0]
    assert [block[4] for block in blocks] == [
        "Left 0\nLeft 1\nLeft 2",
        "Right 0\nRight 1\nRight 2",
    ]


def _non_bmp_fixture_font(tmp_path: Path) -> Path:
    """A tiny TrueType font with box glyphs for A, B, C, U+1D465 and U+20000 (fontTools)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    names = [".notdef", "A", "B", "C", "mathx", "cjkextb"]
    cmap = {ord("A"): "A", ord("B"): "B", ord("C"): "C", 0x1D465: "mathx", 0x20000: "cjkextb"}

    def box() -> object:
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0))
        pen.lineTo((50, 700))
        pen.lineTo((550, 700))
        pen.lineTo((550, 0))
        pen.closePath()
        return pen.glyph()

    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(names)
    builder.setupCharacterMap(cmap)
    builder.setupGlyf({name: box() for name in names})
    builder.setupHorizontalMetrics({name: (600, 50) for name in names})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": "NonBmpFixture", "styleName": "Regular"})
    builder.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    builder.setupPost()
    path = tmp_path / "non_bmp_fixture.ttf"
    builder.save(str(path))
    return path


def _utf16_tounicode(source: bytes) -> bytes:
    """Rewrite reportlab's ToUnicode entries for non-BMP code points as UTF-16 surrogate pairs.

    reportlab writes ``<1D465>``; the PDF spec (and PDFium, PyMuPDF) read ToUnicode
    destinations as UTF-16BE, so the fixture would otherwise decode to the wrong text.
    """
    import pikepdf

    def utf16(code_point: int) -> bytes:
        return "".join(f"{unit:04X}" for unit in _utf16_units(code_point)).encode()

    replacements = {
        b"<1D465>": b"<" + utf16(0x1D465) + b">",
        b"<20000>": b"<" + utf16(0x20000) + b">",
    }
    with pikepdf.open(BytesIO(source)) as pdf:
        for font in pdf.pages[0].Resources.Font.values():
            if "/ToUnicode" not in font:
                continue
            data = font.ToUnicode.read_bytes()
            for old, new in replacements.items():
                data = data.replace(old, new)
            font.ToUnicode.write(data)
        output = BytesIO()
        pdf.save(output)
    return output.getvalue()


def _utf16_units(code_point: int) -> list[int]:
    value = chr(code_point).encode("utf-16-be")
    return [int.from_bytes(value[index : index + 2], "big") for index in range(0, len(value), 2)]


def test_text_blocks_and_lines_handle_non_bmp_utf16_indices(tmp_path):
    """Non-BMP text advances PDFium's text index by two UTF-16 code units."""
    pytest.importorskip(
        "fontTools", reason="non-BMP PDF fixture requires fonttools to build a font"
    )
    pytest.importorskip("reportlab", reason="non-BMP PDF fixture requires reportlab to write text")
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    font_path = _non_bmp_fixture_font(tmp_path)
    pdfmetrics.registerFont(TTFont("NonBmpFixture", font_path))
    text = "A𝑥B𠀀C"
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(400, 200), invariant=1)
    page.setFont("NonBmpFixture", 18)
    page.drawString(40, 100, text)
    page.save()

    source = _utf16_tounicode(output.getvalue())
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])
    lines = _worker.execute(_worker.page_text_lines, source, 0)
    assert [block[4] for block in blocks[0]] == [text]
    assert "".join(span["text"] for span in lines[0]["spans"]) == text
    expected_right = 40 + pdfmetrics.stringWidth(text, "NonBmpFixture", 18)
    # Both unions must reach the final C glyph. Advancing by Python code points
    # instead of UTF-16 units shifts these boxes left after the surrogate pairs.
    assert lines[0]["bbox"][2] == pytest.approx(expected_right, abs=1.5)
    assert blocks[0][0][2] == pytest.approx(expected_right, abs=1.5)


def test_text_blocks_preserve_content_rotation_on_rotated_page():
    source = _text_pdf(
        b"BT /F1 11 Tf 0 1 -1 0 100 40 Tm (Rotated body text line one) Tj ET "
        b"BT /F1 11 Tf 0 1 -1 0 120 40 Tm (Rotated line two) Tj ET",
        rotation=270,
    )
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])[0]
    assert "\n".join(block[4] for block in blocks) == (
        "Rotated body text line one\nRotated line two"
    )
    # Rotation reverses the visual line positions, but must not reverse the text.
    assert blocks[0][1] > blocks[-1][1]


def test_text_blocks_join_paragraph_and_keep_separate_paragraphs():
    source = _text_pdf(
        b"BT /F1 12 Tf 30 250 Td (First line.) Tj 0 -14 Td (Second line.) Tj "
        b"0 -14 Td (Third line.) Tj 0 -60 Td (Separate paragraph.) Tj ET"
    )
    blocks = _worker.execute(_worker.page_text_blocks, source, [0])[0]
    assert [block[4] for block in blocks] == [
        "First line.\nSecond line.\nThird line.",
        "Separate paragraph.",
    ]
    assert blocks[0][1] < 50 and blocks[0][3] > 78


def test_engine_identity_versions_text_blocks(monkeypatch):
    assert "pdfium-lines-v2" in pdf.engine_identity()
    monkeypatch.setattr(_worker, "TEXT_BLOCKS_ALGORITHM", "future-algorithm")
    assert "future-algorithm" in pdf.engine_identity()


def test_worker_visual_sizes_and_outline(sample):
    source = BytesIO()
    with Pdf.open(BytesIO(sample)) as document:
        document.pages[0].Rotate = 90
        document.pages[1].CropBox = [10, 20, 80, 100]
        document.save(source)
    assert _worker.execute(_worker.page_sizes, source.getvalue()) == [(120, 200), (70, 80)]
    assert _worker.execute(_worker.outline, source.getvalue()) == [(1, "Start", 1), (2, "End", 2)]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("nested", [False, True])
def test_worker_image_coverage(rotation, nested):
    source = BytesIO()
    with Pdf.new() as document:
        page = document.add_blank_page(page_size=(200, 120))
        page.Rotate = rotation
        page.CropBox = [20, 10, 180, 100]
        image = document.make_stream(b"\xff\x00\x00")
        image.Type = Name.XObject
        image.Subtype = Name.Image
        image.Width = image.Height = 1
        image.ColorSpace = Name.DeviceRGB
        image.BitsPerComponent = 8
        if nested:
            form = document.make_stream(b"q 1 0 0 1 0 0 cm /Im Do Q")
            form.Type = Name.XObject
            form.Subtype = Name.Form
            form.BBox = [0, 0, 1, 1]
            form.Resources = Dictionary(XObject=Dictionary(Im=image))
            page.Resources = Dictionary(XObject=Dictionary(Form=form))
            page.Contents = document.make_stream(b"q 160 0 0 90 20 10 cm /Form Do Q")
        else:
            page.Resources = Dictionary(XObject=Dictionary(Im=image))
            page.Contents = document.make_stream(b"q 160 0 0 90 20 10 cm /Im Do Q")
        document.add_blank_page(page_size=(200, 120))
        document.save(source)
    assert _worker.execute(_worker.page_image_coverage, source.getvalue(), 0) == 1
    assert _worker.execute(_worker.page_image_coverage, source.getvalue(), 1) == 0


def test_extract_pages_order_and_atomic_failure(sample, tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import split

    source = tmp_path / "source.pdf"
    source.write_bytes(sample)
    target = tmp_path / "selected.pdf"
    result = split.extract_pages(source, [1, 0, 1], target)
    assert result.page_map == (1, 0, 1)
    with Pdf.open(target) as document:
        assert [tuple(page.MediaBox) for page in document.pages] == [
            (0, 0, 90, 110),
            (0, 0, 200, 120),
            (0, 0, 90, 110),
        ]
    before = target.read_bytes()
    for pages, message in [
        ([], "extract_pages needs at least one page"),
        ([2], "page 2 is outside 0..1 of source.pdf"),
    ]:
        with pytest.raises(ValueError, match=message):
            split.extract_pages(source, pages, target)

    def failed_save(src, ranges, dest):
        Path(dest).write_bytes(b"partial")
        raise OSError("save failed")

    monkeypatch.setattr(pdf, "split_pages", failed_save)
    with pytest.raises(OSError, match="save failed"):
        split.extract_pages(source, [0], target)
    assert target.read_bytes() == before
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.parametrize("encrypted", [False, True])
def test_unreadable_facts_and_visual_sizes(sample, tmp_path, encrypted):
    from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount, PdfFacts
    from deeptutor.services.rag.visual_assets import _PageRects

    source = tmp_path / "unreadable.pdf"
    if encrypted:
        with Pdf.open(BytesIO(sample)) as document:
            document.save(source, encryption=pikepdf.Encryption(owner="owner", user="reader"))
    else:
        source.write_bytes(b"not a PDF")
    with pytest.raises(ValueError):
        _worker.execute(_worker.page_count, source)

    assert DocMetaPageCount.pdf_facts(source) == PdfFacts()
    assert _PageRects(source).size(0) is None


def test_bib_backend_metadata_and_partial_text(sample, tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental.bib import _read_pdf

    source = tmp_path / "source.pdf"
    source.write_bytes(sample)
    monkeypatch.setattr(pdf, "page_count", lambda *_args: 2)
    monkeypatch.setattr(pdf, "metadata", lambda *_args: {"title": "Synthetic title"})

    def partial_text(src, index):
        assert src == source
        if index == 1:
            raise ValueError("unreadable page")
        return "Synthetic text"

    monkeypatch.setattr(
        pdf,
        "tolerant_page_texts",
        lambda src, indices: [partial_text(src, index) if index == 0 else "" for index in indices],
    )
    assert _read_pdf(source) == (["Synthetic text", ""], {"title": "Synthetic title"})


def test_tolerant_page_texts_isolates_page_errors(sample, monkeypatch):
    original = _worker.page_text

    def partial(document, index):
        if index == 1:
            raise ValueError("unreadable page")
        return original(document, index)

    monkeypatch.setattr(_worker, "page_text", partial)
    assert _worker.execute(_worker.tolerant_page_texts, sample, [0, 1]) == ["First\nSecond", ""]


def test_image_coverage_public_wrapper(monkeypatch):
    call = MagicMock(return_value=0.75)
    monkeypatch.setattr(pdf, "call", call)
    assert pdf.page_image_coverage(b"source", 2, timeout=3) == 0.75
    call.assert_called_once_with(_worker.page_image_coverage, b"source", 2, timeout=3)


def test_render_dpi_scale_and_top_left_clip(sample):
    assert pdf.drawing_count(sample, 0) == 1
    assert pdf.drawing_count(sample, 1) == 0
    with Image.open(BytesIO(pdf.render_page(sample, 0, dpi=144))) as image:
        assert image.format == "PNG"
        assert image.size == (400, 240)
    clip = pdf.render_page(sample, 0, scale=1.5, clip=(10, 90, 50, 110))
    with Image.open(BytesIO(clip)) as image:
        assert image.size == (60, 30)
        assert image.getpixel((30, 15)) == (255, 0, 0)
    with pytest.raises(ValueError, match="clip"):
        pdf.render_page(sample, 0, clip=(200, 0, 300, 10))
    with pytest.raises(ValueError, match="dpi or scale"):
        pdf.render_page(sample, 0, dpi=144, scale=2)


def test_split_pages_validates_and_preserves_order(sample, tmp_path):
    dest = tmp_path / "selection.pdf"
    for ranges in ([], [(-1, 1)], [(1, 3)], [(0, 0)]):
        with pytest.raises(ValueError):
            pdf.split_pages(sample, ranges, dest)
        assert not dest.exists()
    pdf.split_pages(sample, [(1, 2), (0, 2)], dest)
    assert pdf.page_sizes(dest) == [(90, 110), (200, 120), (90, 110)]


def test_walk_images_selects_before_decoding_and_closes_document(sample, monkeypatch):
    source = BytesIO()
    with Pdf.open(BytesIO(sample)) as document:
        image = document.make_stream(b"\xff\x00\x00")
        image.Type = Name.XObject
        image.Subtype = Name.Image
        image.Width = image.Height = 1
        image.ColorSpace = Name.DeviceRGB
        image.BitsPerComponent = 8
        for page in document.pages:
            page.Resources.XObject = Dictionary(Image=image)
        document.save(source)

    closed = []
    close = Pdf.close

    def track_close(document):
        close(document)
        closed.append(True)

    monkeypatch.setattr(Pdf, "close", track_close)
    seen = []
    decoded = []

    def select(page, number, width, height):
        seen.append((number, width, height))
        return page == 1

    pdf.walk_images(source.getvalue(), select, lambda *values: decoded.append(values))
    assert closed == [True]
    assert len(seen) == 2 and seen[0] == seen[1]
    assert len(decoded) == 1
    assert decoded[0][:3] == (1, seen[1][0], ".png")
    with Image.open(BytesIO(decoded[0][3])) as raster:
        assert raster.getpixel((0, 0)) == (255, 0, 0)


def test_annotations_respect_crop_and_rotation(sample):
    source = BytesIO()
    with Pdf.open(BytesIO(sample)) as document:
        page = document.pages[0]
        page.CropBox = [10, 10, 190, 110]
        page.Rotate = 90
        document.save(source)
    marks = [
        pdf.Mark(0, "Underline", [(0.1, 0.2, 0.8, 0.3)], (1, 0, 0), "marked"),
        pdf.Mark(1, "Text", [], (1, 0, 0), "note"),
        pdf.Mark(1, "Highlight", [(0, 0, 1, 1)], (1, 0, 0), "highlight"),
    ]
    result = pdf.write_annotations(source.getvalue(), marks)
    with Pdf.open(BytesIO(result)) as document:
        underline = document.pages[0].Annots[0]
        assert underline.Subtype == Name.Underline
        assert list(underline.Rect) == [46, 20, 64, 90]
        assert list(underline.QuadPoints) == [46, 20, 46, 90, 64, 20, 64, 90]
        note, highlight = document.pages[1].Annots
        assert note.Subtype == Name.Text and str(note.Contents) == "note"
        assert highlight.Subtype == Name.Highlight and list(highlight.C) == [1, 0, 0]


def test_annotation_respects_inherited_rotation():
    with Pdf.new() as document:
        page = document.add_blank_page(page_size=(200, 120))
        page.CropBox = [10, 10, 190, 110]
        document.Root.Pages.Rotate = 90
        assert "/Rotate" not in page.obj
        mark = pdf.Mark(0, "Underline", [(0.1, 0.2, 0.8, 0.3)], (1, 0, 0), "inherited")
        annotation = _edit._annotation(page, mark)
        assert list(annotation.Rect) == [46, 20, 64, 90]
        assert list(annotation.QuadPoints) == [46, 20, 46, 90, 64, 20, 64, 90]


def test_page_text_normalizes_all_newlines():
    document = MagicMock()
    document.__len__.return_value = 2
    text = document.get_page.return_value.get_textpage.return_value
    text.get_text_bounded.return_value = "First\r\nSecond\rThird\nFourth"
    expected = "First\nSecond\nThird\nFourth"
    assert _worker.page_text(document, 0) == expected
    assert _worker.page_texts(document, None) == [expected, expected]


def test_page_info_loads_only_the_requested_page():
    document = MagicMock()
    document.__len__.return_value = 2000
    page = document.get_page.return_value
    page.get_size.return_value = (120.25, 200.75)
    assert _worker.page_info(document, 999) == (2000, (120.25, 200.75))
    document.get_page.assert_called_once_with(999)
    page.get_bbox.assert_not_called()
    page.close.assert_called_once()
    assert _worker.page_info(document, 2000) == (2000, None)
    document.get_page.assert_called_once()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_fractional_crop_uses_render_dimensions_and_tolerates_roundoff(rotation):
    output = BytesIO()
    with Pdf.new() as document:
        sheet = document.add_blank_page(page_size=(612.123, 792.456))
        sheet.CropBox = [10.17, 20.33, 500.77, 600.91]
        sheet.Rotate = rotation
        font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        sheet.Resources = Dictionary(Font=Dictionary(F1=font))
        sheet.Contents = document.make_stream(b"BT /F1 12 Tf 240 300 Td (Center) Tj ET")
        document.save(output)
    data = output.getvalue()
    width, height = _worker.execute(_worker.page_sizes, data)[0]
    assert (width, height) == _worker.execute(_worker.page_info, data, 0)[1]
    expected = (580.58, 490.60) if rotation in (90, 270) else (490.60, 580.58)
    assert (width, height) == pytest.approx(expected, abs=1e-3)
    for clip in (
        None,
        (0, 0, width, height),
        (width * 0.3, height * 0.3, width, height),
        (-0.0005, -0.0005, width + 0.0005, height + 0.0005),
    ):
        png = _worker.execute(_worker.render_page, data, 0, None, 2, clip)
        with Image.open(BytesIO(png)) as image:
            assert image.width > 0 and image.height > 0
            if clip is None or clip[0] <= 0:
                assert image.size == (math.ceil(width * 2), math.ceil(height * 2))
        assert _worker.execute(_worker.page_text, data, 0, clip) == "Center"
    with pytest.raises(ValueError, match="outside the visible page"):
        _worker.execute(_worker.render_page, data, 0, None, 2, (0, 0, width + 0.01, height))
    with pytest.raises(ValueError, match="outside the visible page"):
        _worker.execute(_worker.page_text, data, 0, (0, 0, width + 0.01, height))


@pytest.mark.parametrize(
    ("clip", "size"),
    [
        ((45, 80, 315, 360), (1000, 1036)),
        ((90, 45, 370, 315), (1036, 1000)),
    ],
)
def test_rotated_region_at_fractional_scale_preserves_edge_pixels(clip, size):
    output = BytesIO()
    with Pdf.new() as document:
        sheet = document.add_blank_page(page_size=(612, 792))
        sheet.CropBox = [100, 150, 500, 600]
        sheet.Rotate = 90
        document.save(output)
    # The second clip rotates the first into the visual frame by (x, y) -> (450-y, x).
    png = _worker.execute(_worker.render_page, output.getvalue(), 0, None, 3.7, clip)
    with Image.open(BytesIO(png)) as image:
        assert image.size == size


def test_encrypted_input_is_distinct_from_invalid_input(sample):
    protected = BytesIO()
    with Pdf.open(BytesIO(sample)) as document:
        document.save(protected, encryption=pikepdf.Encryption(owner="owner", user="reader"))
    with pytest.raises(pdf.EncryptedPDFError):
        pdf.page_count(protected.getvalue())
    with pytest.raises(ValueError):
        pdf.page_count(b"damaged")


def test_worker_releases_owned_handles_on_failure(monkeypatch):
    library = MagicMock(PdfiumError=ValueError)
    monkeypatch.setitem(sys.modules, "pypdfium2", library)
    document = library.PdfDocument.return_value
    document.__len__.return_value = 1
    page = document.get_page.return_value
    page.get_size.return_value = (612.0, 792.0)
    page.get_bbox.return_value = (0.0, 0.0, 612.0, 792.0)
    page.get_rotation.return_value = 0
    text = page.get_textpage.return_value
    text.get_text_bounded.side_effect = RuntimeError("text failure")
    with pytest.raises(RuntimeError, match="text failure"):
        _worker.execute(_worker.page_text, b"input", 0)
    text.close.assert_called_once()
    bitmap = page.render.return_value
    image = bitmap.to_pil.return_value
    image.save.side_effect = RuntimeError("image failure")
    with pytest.raises(RuntimeError, match="image failure"):
        _worker.execute(_worker.render_page, b"input", 0, 72, None, None)
    image.close.assert_called_once()
    bitmap.close.assert_called_once()
    assert page.close.call_count == document.close.call_count == 2


def test_timeout_resets_pool_and_shutdown_joins_workers(sample, monkeypatch):
    pdf.shutdown()
    monkeypatch.setenv("PDF_BACKEND_WORKERS", "1")
    with pytest.raises(TimeoutError, match="page_count timed out"):
        pdf.page_count(sample, timeout=0)
    assert pdf.page_count(sample) == 2
    pool = _pool._pool
    assert pool._mp_context.get_start_method() == "spawn"
    assert pool._max_workers == 1
    assert pool._max_tasks_per_child == 500
    workers = list(pool._processes.values())
    pdf.shutdown()
    pdf.shutdown()
    assert workers and not any(worker.is_alive() for worker in workers)
    assert _pool._pool is None


def test_broken_pool_is_not_reused(sample, monkeypatch):
    assert pdf.page_count(sample) == 2
    previous = _pool._pool
    monkeypatch.setattr(previous, "_broken", "broken for test")
    with pytest.raises(RuntimeError, match="pool reset"):
        pdf.page_count(sample)
    assert pdf.page_count(sample) == 2
    assert _pool._pool is not previous


def test_concurrent_render_calls_and_shutdown(sample):
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: pdf.render_page(sample, 0), range(160)))
    assert len(results) == 160
    assert all(result.startswith(b"\x89PNG") for result in results)
    workers = list(_pool._pool._processes.values())
    pdf.shutdown()
    assert workers and not any(worker.is_alive() for worker in workers)


def test_other_callers_timeout_retries_healthy_sync_call(sample, tmp_path, monkeypatch):
    pdf.shutdown()
    monkeypatch.setenv("PDF_BACKEND_WORKERS", "2")
    started = tmp_path / "healthy-started"
    with ThreadPoolExecutor(max_workers=1) as executor:
        healthy = executor.submit(
            _pool.call, _slow_page_count, sample, str(started), 0.7, timeout=15
        )
        deadline = monotonic() + 10
        while not started.exists() and not healthy.done() and monotonic() < deadline:
            sleep(0.01)
        assert started.exists()
        with pytest.raises(TimeoutError, match="_slow_page_count timed out"):
            _pool.call(_slow_page_count, sample, str(tmp_path / "timed-out"), 30, timeout=0.1)
        assert healthy.result(timeout=15) == 2
    pdf.shutdown()


@pytest.mark.asyncio
async def test_other_callers_timeout_retries_healthy_async_call(sample, tmp_path, monkeypatch):
    pdf.shutdown()
    monkeypatch.setenv("PDF_BACKEND_WORKERS", "2")
    started = tmp_path / "healthy-started"
    healthy = asyncio.create_task(
        _pool.acall(_slow_page_count, sample, str(started), 0.7, timeout=15)
    )
    try:
        deadline = monotonic() + 10
        while not started.exists() and not healthy.done() and monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert started.exists()
        with pytest.raises(TimeoutError, match="_slow_page_count timed out"):
            await _pool.acall(
                _slow_page_count, sample, str(tmp_path / "timed-out"), 30, timeout=0.1
            )
        assert await asyncio.wait_for(healthy, timeout=20) == 2
    finally:
        if not healthy.done():
            healthy.cancel()
        if healthy.done() and not healthy.cancelled():
            healthy.exception()
        pdf.shutdown()


def test_shutdown_kills_stuck_worker_and_covers_fresh_pool(sample, tmp_path, monkeypatch):
    pdf.shutdown()
    monkeypatch.setenv("PDF_BACKEND_WORKERS", "1")
    monkeypatch.setattr(_pool, "_SHUTDOWN_TIMEOUT", 0.1)
    started = tmp_path / "stuck-started"
    pool, future = _pool._submit(_slow_page_count, sample, str(started), 60)
    try:
        deadline = monotonic() + 10
        while not started.exists() and not future.done() and monotonic() < deadline:
            sleep(0.01)
        assert started.exists()
        workers = list(pool._processes.values())
        before = monotonic()
        pdf.shutdown()
        assert monotonic() - before < 3
        assert not any(worker.is_alive() for worker in workers)
        with pytest.raises(BrokenProcessPool):
            future.result(timeout=3)
        assert pdf.page_count(sample) == 2
        assert _pool._pool is not pool
        workers = list(_pool._pool._processes.values())
        pdf.shutdown()
        assert not any(worker.is_alive() for worker in workers)
    finally:
        pdf.shutdown()


def test_reset_handles_missing_worker_mapping(monkeypatch):
    pool = MagicMock(_processes=None)
    monkeypatch.setattr(_pool, "_pool", pool)
    _pool._reset(pool)
    assert _pool._pool is None
    pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_retry_preserves_deadline(monkeypatch, asynchronous):
    previous, current = MagicMock(), MagicMock()
    broken = Future()
    broken.set_exception(BrokenProcessPool())
    retried = Future()
    submitted = MagicMock(side_effect=[(previous, broken), (current, retried)])
    monkeypatch.setattr(_pool, "_pool", current)
    monkeypatch.setattr(_pool, "_submit", submitted)
    monkeypatch.setattr(_pool, "_reset", MagicMock())
    monkeypatch.setattr(_pool, "monotonic", MagicMock(side_effect=[100, 101, 102, 104]))

    if asynchronous:

        def wrap(future):
            wrapped = asyncio.get_running_loop().create_future()
            if future is broken:
                wrapped.set_exception(BrokenProcessPool())
            return wrapped

        monkeypatch.setattr(_pool.asyncio, "wrap_future", wrap)

        async def wait(futures, *, timeout):
            assert timeout == (9 if submitted.call_count == 1 else 6)
            return (futures, set()) if submitted.call_count == 1 else (set(), futures)

        monkeypatch.setattr(_pool.asyncio, "wait", wait)

        # Keep this deterministic check independent of executor thread scheduling.
        async def reset(operation, *args):
            return operation(*args)

        monkeypatch.setattr(_pool.asyncio, "to_thread", reset)
        with pytest.raises(TimeoutError):
            asyncio.run(_pool.acall(_worker.page_count, b"input", timeout=10))
    else:

        def result(*, timeout):
            assert timeout == 6
            raise TimeoutError

        monkeypatch.setattr(retried, "result", result)
        with pytest.raises(TimeoutError):
            _pool.call(_worker.page_count, b"input", timeout=10)
    assert submitted.call_count == 2


@pytest.mark.parametrize("fails", [False, True])
def test_isolated_extraction_always_shuts_down_pdf_workers(monkeypatch, fails):
    from deeptutor.runtime.worker_tasks import extract_document_text
    from deeptutor.utils import document_extractor

    extract = MagicMock(return_value="extracted")
    if fails:
        extract.side_effect = ValueError("extraction failed")
    stop = MagicMock()
    monkeypatch.setattr(document_extractor, "extract_text_from_path", extract)
    monkeypatch.setattr(pdf, "shutdown", stop)
    if fails:
        with pytest.raises(ValueError, match="extraction failed"):
            extract_document_text("source.pdf", max_bytes=None, max_chars=None)
    else:
        assert extract_document_text("source.pdf", max_bytes=None, max_chars=None) == "extracted"
    stop.assert_called_once_with()


@pytest.mark.asyncio
async def test_async_call_uses_worker_pool(sample):
    pdf.shutdown()
    assert await pdf.async_page_count(sample) == 2


def test_text_lines_keep_word_breaks_between_positioned_glyph_runs():
    """TeX-style PDFs move between words with TJ offsets and draw no space glyph."""
    source = _text_pdf(b"BT /F1 20 Tf 40 200 Td [(Linear) -400 (Algebra) -400 (Done)] TJ ET")
    lines = _worker.execute(_worker.page_text_lines, source, 0)
    assert [line["text"] for line in lines] == ["Linear Algebra Done"]
    assert {span["size"] for span in lines[0]["spans"]} == {20.0}
