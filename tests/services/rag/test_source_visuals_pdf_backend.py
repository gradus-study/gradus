"""Source-page contracts exercised through real spawned PDF workers."""

from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace

import pikepdf
from pikepdf import Array, Dictionary, Name, Pdf
from PIL import Image
import pytest

from deeptutor.services.rag import source_visuals
from deeptutor.utils import pdf_backend


@pytest.fixture
def source_pdf(tmp_path):
    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "book.pdf"
    with Pdf.new() as document:
        font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        for rotation in (0, 90, 180, 270):
            sheet = document.add_blank_page(page_size=(240, 160))
            sheet.CropBox = [20, 20, 220, 140]
            sheet.Rotate = rotation
            sheet.Resources = Dictionary(Font=Dictionary(F1=font))
            # Red and blue halves make the visual clip frame observable without
            # depending on antialiasing or engine-specific text rasterization.
            sheet.Contents = document.make_stream(
                b"1 0 0 rg 20 20 100 120 re f\n"
                b"0 0 1 rg 120 20 100 120 re f\n"
                b"0 0 0 rg BT /F1 10 Tf 30 110 Td (Figure 2.5) Tj\n"
                b"0 -20 Td (Left text) Tj ET\n"
                b"BT /F1 10 Tf 150 50 Td (Right text) Tj ET"
            )
        document.Root.PageLabels = Dictionary(Nums=Array([0, Dictionary(S=Name.r)]))
        document.save(source)
    return kb, source


@pytest.mark.parametrize("page", [1, 2, 3, 4])
def test_full_page_and_visual_crop_preserve_dimensions_text_and_pixels(source_pdf, page):
    kb, source = source_pdf
    rotated = page in (2, 4)
    width, height = (120, 200) if rotated else (200, 120)
    record, data = source_visuals.page_image(kb, source.name, page)
    assert record["page_number"] == page
    assert record["source_locator"] == f"page:{page}"
    assert record["source_document_id"] == sha256(source.read_bytes()).hexdigest()
    assert record["render_scale"] == 2
    assert record["mime_type"] == "image/webp"
    assert "Figure 2.5" in record["text"] and "Left text" in record["text"]
    assert "Right text" in record["page_context"]
    with Image.open(BytesIO(data)) as image:
        assert image.format == "WEBP"
        assert image.size == (width * 2, height * 2)

    # Choose the red half after rotation; its text must remain crop-local.
    regions = {
        1: [0, 0, 0.5, 1],
        2: [0, 0, 1, 0.5],
        3: [0.5, 0, 1, 1],
        4: [0, 0.5, 1, 1],
    }
    region = regions[page]
    cropped, pixels = source_visuals.page_image(kb, source.name, page, region=region)
    assert cropped["region"] == region
    assert cropped["render_scale"] == 4
    assert "Figure 2.5" in cropped["text"] and "Left text" in cropped["text"]
    assert "Right text" not in cropped["text"]
    assert "Right text" in cropped["page_context"]
    with Image.open(BytesIO(pixels)) as image:
        assert image.size == (
            int(width * (region[2] - region[0]) * 4),
            int(height * (region[3] - region[1]) * 4),
        )
        assert image.getpixel((image.width // 2, image.height // 2)) == (255, 0, 0)


def test_legacy_format_and_dpi(source_pdf):
    kb, source = source_pdf
    record, data = source_visuals.page_image(kb, source.name, 1, legacy_png=True)
    assert record["mime_type"] == "image/png"
    with Image.open(BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.size == (400, 240)
        assert image.info["dpi"] == pytest.approx((144, 144), abs=0.01)


@pytest.mark.parametrize("page", [1, 2, 3, 4])
@pytest.mark.parametrize("region", [None, [0, 0, 1, 1], [0.3, 0.3, 1, 1]])
def test_fractional_media_and_crop_boxes_render_in_visual_frame(source_pdf, page, region):
    kb, source = source_pdf
    fractional = source.with_name("fractional.pdf")
    with Pdf.open(source) as document:
        for sheet in document.pages:
            sheet.MediaBox = [0, 0, 612.123, 792.456]
            sheet.CropBox = [10.17, 20.33, 500.77, 600.91]
            sheet.Contents = document.make_stream(b"BT /F1 12 Tf 240 300 Td (Center) Tj ET")
        document.save(fractional)
    record, png = source_visuals.page_image(kb, fractional.name, page, region=region)
    assert record["text"] == record["page_context"] == "Center"
    with Image.open(BytesIO(png)) as image:
        assert image.width > 0 and image.height > 0


def test_page_inspection_uses_three_worker_calls(source_pdf, monkeypatch):
    kb, source = source_pdf
    calls = []
    real_call = pdf_backend.call

    def call(operation, *args, **kwargs):
        calls.append(operation.__name__)
        return real_call(operation, *args, **kwargs)

    monkeypatch.setattr(pdf_backend, "call", call)
    record, _ = source_visuals.page_image(kb, source.name, 2, region=[0, 0, 1, 0.5])
    assert "Left text" in record["text"] and "Right text" not in record["text"]
    assert "Right text" in record["page_context"]
    assert calls == ["page_info", "render_page", "page_text_context"]


@pytest.mark.parametrize("page", [0, 5])
def test_out_of_range_retains_message(source_pdf, page):
    kb, source = source_pdf
    with pytest.raises(ValueError, match=r"^Page must be between 1 and 4\.$"):
        source_visuals.page_image(kb, source.name, page)


def test_encrypted_page_and_discovery_retain_errors(source_pdf):
    kb, source = source_pdf
    encrypted = source.with_name("encrypted.pdf")
    with Pdf.open(source) as document:
        document.save(encrypted, encryption=pikepdf.Encryption(owner="owner", user="reader"))
    with pytest.raises(ValueError, match="^PDF is encrypted; provide an unlocked source\\.$"):
        source_visuals.page_image(kb, encrypted.name, 1)
    evidence = source_visuals.retrieve_visual(
        kb, "kb", source_path=encrypted.name, figure="Figure 2.5"
    )
    assert evidence.error == "page_discovery_limit"
    assert evidence.content == (
        "Exact page discovery is limited to unlocked PDFs of at most 2000 pages. "
        "Select a known page directly."
    )


def test_exact_lf_label_search_hit_miss_kind_and_ambiguity(source_pdf):
    kb, source = source_pdf
    assert pdf_backend.page_labels(source) == ["i", "ii", "iii", "iv"]
    assert "\r" not in pdf_backend.page_texts(source, [0])[0]
    hit = source_visuals.retrieve_visual(
        kb, "kb", source_path=source.name, page=2, figure="Figure 2.5"
    )
    assert not hit.error
    assert hit.sources[0]["page"] == 2
    assert hit.sources[0]["url"].endswith("#page=2")
    for figure in ("Figure 2.6", "Table 2.5"):
        miss = source_visuals.retrieve_visual(kb, "kb", source_path=source.name, figure=figure)
        assert miss.error == "not_found"
        assert not miss.images
    ambiguous = source_visuals.retrieve_visual(
        kb, "kb", source_path=source.name, figure="Figure 2.5"
    )
    assert ambiguous.error == "ambiguous_page"
    assert "pages [1, 2, 3, 4]" in ambiguous.content


def test_unique_label_discovers_one_based_physical_page(source_pdf):
    kb, source = source_pdf
    single = source.with_name("single.pdf")
    with Pdf.open(source) as document:
        del document.pages[2:]
        document.pages[0].Contents = document.make_stream(b"")
        document.save(single)
    evidence = source_visuals.retrieve_visual(
        kb, "kb", source_path=single.name, figure="Figure 2.5"
    )
    assert not evidence.error
    assert evidence.sources[0]["page"] == 2
    assert evidence.images[0][0]["kind"] == "source_page"


def test_page_discovery_guard_does_not_extract_over_2000_pages(source_pdf, monkeypatch):
    kb, source = source_pdf
    monkeypatch.setattr(pdf_backend, "page_count", lambda _: 2001)

    def unexpected(*args, **kwargs):
        pytest.fail("Page-limit guard must run before text extraction or rendering")

    monkeypatch.setattr(pdf_backend, "page_texts", unexpected)
    monkeypatch.setattr(pdf_backend, "render_page", unexpected)
    result = source_visuals.retrieve_visual(kb, "kb", source_path=source.name, figure="Figure 2.5")
    assert result.error == "page_discovery_limit"


def test_exactly_2000_pages_are_searchable(source_pdf, monkeypatch):
    kb, source = source_pdf
    monkeypatch.setattr(pdf_backend, "page_count", lambda _: 2000)
    selections = []

    def texts(_source, pages, *, timeout):
        assert timeout == 180
        selections.append(pages)
        return ["No printed figure here"] * len(pages)

    monkeypatch.setattr(pdf_backend, "page_texts", texts)
    result = source_visuals.retrieve_visual(kb, "kb", source_path=source.name, figure="Figure 2.5")
    assert result.error == "not_found"
    assert selections == [list(range(2000))]


@pytest.mark.parametrize("operation", ["page_count", "page_texts"])
def test_page_discovery_timeout_is_distinct_from_no_match(source_pdf, monkeypatch, operation):
    kb, source = source_pdf

    def timed_out(*args, **kwargs):
        if operation == "page_texts":
            assert kwargs["timeout"] == 180
        raise TimeoutError("PDF discovery timed out; pool reset")

    monkeypatch.setattr(pdf_backend, operation, timed_out)
    result = source_visuals.retrieve_visual(kb, "kb", source_path=source.name, figure="Figure 2.5")
    assert result.error == "page_discovery_timeout"
    assert result.content == (
        "Exact page discovery timed out. Select a known page directly or retry."
    )
    assert not result.images


def test_oversize_rejected_before_opening_or_hashing(source_pdf, monkeypatch):
    kb, source = source_pdf
    original_stat = type(source).stat

    def stat(path, *args, **kwargs):
        if path == source:
            return SimpleNamespace(st_size=512 * 1024 * 1024 + 1, st_mode=0o100644)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(type(source), "stat", stat)

    def unexpected(*args, **kwargs):
        pytest.fail("Oversize source must not be opened or hashed")

    monkeypatch.setattr(pdf_backend, "page_info", unexpected)
    monkeypatch.setattr(source_visuals._SOURCE_DIGESTS, "digest", unexpected)
    with pytest.raises(
        ValueError,
        match="^PDF exceeds the 512 MiB page-inspection limit. Open the original document\\.$",
    ):
        source_visuals.page_image(kb, source.name, 1)
