"""Structured-OCR adapters, registry and cache lookup.

All fixtures are synthetic (vector rectangles, invented strings).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.book_catalog import (
    TreeCatalogBuilder,
)
from deeptutor.services.rag.pipelines.library_search.section_view import (
    catalog_ready,
)
from deeptutor.services.rag.source_pages import build_pdf_documents
from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    MinerUBlockAdapter,
    PageTextBuilder,
    TmBlocksCache,
    TmBlocksDocument,
)
from deeptutor.services.rag.tm_blocks.ocr_adapters import (
    AlgorithmClassifier,
    OcrAdapterRegistry,
    OvisOcrBlockAdapter,
    PaddleVlBlockAdapter,
)
from tests._support.pdf_fixtures import PDFBuilder


@pytest.fixture
def pdf_path(tmp_path: Path) -> Path:
    path = tmp_path / "kb" / "raw" / "s.pdf"
    path.parent.mkdir(parents=True)
    with PDFBuilder() as pdf:
        page = pdf.add_page(width=600, height=800)
        page.rectangle((50, 50, 550, 750), fill=(0.5, 0.5, 0.5))
        pdf.add_page(width=400, height=300)
        pdf.write(path)
    return path


def _el(category: str, content: str, bbox: list[float]) -> dict[str, Any]:
    return {"category": category, "content": content, "bbox": bbox}


def _page(i: int, elements, *, space="norm1000", w=1000, h=1000) -> dict[str, Any]:
    return {
        "page_index": i,
        "image_width": w,
        "image_height": h,
        "bbox_space": space,
        "elements": elements,
    }


def _payload(engine: str, pages) -> dict[str, Any]:
    return {
        "schema": "ocr_pages",
        "version": 1,
        "engine": engine,
        "engine_version": "t1",
        "pages": pages,
    }


def _convert(adapter, pdf: Path, payload, tmp_path: Path, **extra) -> TmBlocksDocument:
    parsed = SimpleNamespace(
        ocr_pages=payload,
        asset_dir=tmp_path / "assets",
        engine=payload["engine"],
        parser_signature="sig",
        **extra,
    )
    return adapter.convert(
        AdapterSource(
            path=pdf,
            kb_dir=pdf.parent.parent,
            document_key="s.pdf",
            source_digest="c" * 64,
            parsed=parsed,
        )
    )


def _blocks(doc: TmBlocksDocument, i: int = 0):
    return list(doc.pages[i].blocks)


def test_paddle_pixel_space_differs_from_render_size_and_clamps(pdf_path, tmp_path):
    payload = _payload(
        "paddlevl",
        [
            _page(
                0,
                [_el("text", "alpha", [-10, 0, 3000, 4000])],
                space="pixel",
                w=1500,
                h=2000,
            ),
            _page(
                1,
                [_el("text", "beta", [500, 250, 1000, 500])],
                space="pixel",
                w=1000,
                h=500,
            ),
        ],
    )
    doc = _convert(PaddleVlBlockAdapter(), pdf_path, payload, tmp_path)
    assert _blocks(doc)[0].bbox == pytest.approx((0, 0, 600, 800))
    assert _blocks(doc, 1)[0].bbox == pytest.approx((200, 150, 400, 300))


def test_every_category_maps(pdf_path, tmp_path):
    cats = [
        ("header", "furniture"),
        ("footer", "furniture"),
        ("number", "furniture"),
        ("header_image", "furniture"),
        ("footer_image", "furniture"),
        ("doc_title", "heading"),
        ("paragraph_title", "heading"),
        ("text", "text"),
        ("content", "text"),
        ("abstract", "text"),
        ("reference", "text"),
        ("aside_text", "aside_text"),
        ("display_formula", "equation"),
        ("inline_formula", "text"),
        ("footnote", "page_footnote"),
        ("vision_footnote", "page_footnote"),
        ("image", "image"),
        ("chart", "chart"),
        ("table", "table"),
        ("algorithm", "text"),
        ("mystery", "other"),
    ]
    elements = [
        _el(c, f"x{i}" if c not in {"image", "chart"} else "", [100, 10 + i * 40, 300, 40 + i * 40])
        for i, (c, _k) in enumerate(cats)
    ]
    doc = _convert(
        OvisOcrBlockAdapter(), pdf_path, _payload("ovisocr", [_page(0, elements)]), tmp_path
    )
    kinds = [b.kind for b in _blocks(doc)]
    assert kinds == [k for _c, k in cats]
    other = _blocks(doc)[-1]
    assert other.sub_type == "mystery"
    assert all(b.origin == "ovisocr" for b in _blocks(doc))
    assert all(
        b.provenance is not None and b.provenance.method == "ocr_structured"
        for b in _blocks(doc)
        if b.kind != "furniture"
    )
    inline = _blocks(doc)[13]
    assert inline.text == "$x13$"


def test_inline_and_table_plain_text(pdf_path, tmp_path):
    payload = _payload(
        "ovisocr",
        [
            _page(
                0,
                [
                    _el("table", "just words", [0, 0, 500, 100]),
                    _el("display_formula", r"\[ a=b \]", [0, 200, 500, 300]),
                ],
            )
        ],
    )
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    table, eq = _blocks(doc)
    assert table.table_html is None and table.text == "just words"
    assert eq.latex == "a=b"


def test_formula_number_before_and_after_and_fallback(pdf_path, tmp_path):
    payload = _payload(
        "paddlevl",
        [
            _page(
                0,
                [
                    _el("formula_number", "（7）", [10, 100, 90, 130]),
                    _el("display_formula", "$$ u = v $$", [120, 90, 900, 140]),
                    _el("display_formula", "$$ p = q $$", [120, 500, 900, 550]),
                    _el("formula_number", "(8)", [920, 505, 990, 545]),
                ],
                space="pixel",
            ),
            _page(1, [_el("formula_number", "(9)", [10, 10, 100, 40])], space="pixel"),
        ],
    )
    doc = _convert(PaddleVlBlockAdapter(), pdf_path, payload, tmp_path)
    eqs = [b for b in _blocks(doc) if b.kind == "equation"]
    assert eqs[0].latex.endswith(r"\tag{7}") and eqs[0].source_extra["formula_number"] == "（7）"
    assert eqs[1].latex.endswith(r"\tag{8}")
    only = _blocks(doc, 1)
    assert [b.kind for b in only] == ["text"] and only[0].text == "(9)"


def test_captions_before_after_and_unattached(pdf_path, tmp_path):
    payload = _payload(
        "ovisocr",
        [
            _page(
                0,
                [
                    _el("figure_title", "cap-before", [0, 0, 100, 20]),
                    _el("image", "", [0, 30, 500, 300]),
                    _el("chart", "", [0, 320, 500, 500]),
                    _el("figure_title", "cap-after", [0, 510, 500, 530]),
                    _el("table_title", "tab-title", [0, 550, 500, 570]),
                    _el("table", "<table><tr><td>z</td></tr></table>", [0, 580, 500, 700]),
                    _el("figure_title", "orphan", [0, 900, 500, 930]),
                ],
            )
        ],
    )
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    blocks = _blocks(doc)
    assert [b.kind for b in blocks] == ["image", "chart", "table", "text"]
    assert blocks[0].caption == ["cap-before"]
    assert blocks[1].caption == ["cap-after"]
    assert blocks[2].caption == ["tab-title"]
    assert blocks[3].text == "orphan"
    assert blocks[0].image_path and (tmp_path / "assets" / blocks[0].image_path).is_file()
    assert (tmp_path / "assets" / blocks[1].image_path).is_file()


def test_furniture_and_images_excluded_from_page_text(pdf_path, tmp_path):
    payload = _payload(
        "ovisocr",
        [
            _page(
                0,
                [
                    _el("header", "HDR-MARK", [0, 0, 500, 30]),
                    _el("header_image", "", [0, 0, 100, 30]),
                    _el("text", "body-mark", [0, 100, 500, 200]),
                ],
            )
        ],
    )
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    text = PageTextBuilder(pdf_path, document_key="s.pdf").build(doc)[0].text
    assert "body-mark" in text and "HDR-MARK" not in text
    assert not (tmp_path / "assets").exists()  # furniture images are not cropped


def test_equations_never_get_dollar_signs_with_default_rules(pdf_path, tmp_path):
    formulas = [
        r"\frac{a}{b} + 1",
        r"\int_0^1 f(x)\,\mathrm{d}x",
        r"\left( x + y \right)^{2}",
        r"\sum_{i=1}^{n} a_{i}",
    ]
    elements = [
        _el("display_formula", f"$$ {f} $$", [0, 100 * i, 500, 100 * i + 50])
        for i, f in enumerate(formulas)
    ] + [_el("inline_formula", r"\frac{a}{b}", [0, 600, 500, 650])]
    for adapter, engine in (
        (OvisOcrBlockAdapter(), "ovisocr"),
        (PaddleVlBlockAdapter(), "paddlevl"),
    ):
        space = "norm1000" if engine == "ovisocr" else "pixel"
        payload = _payload(engine, [_page(0, elements, space=space)])
        doc = _convert(adapter, pdf_path, payload, tmp_path)
        eqs = [b for b in _blocks(doc) if b.kind == "equation"]
        assert [b.text for b in eqs] == formulas
        assert all("$" not in b.text and "$" not in (b.latex or "") for b in eqs)
        inline = [b for b in _blocks(doc) if b.kind == "text"][0]
        assert inline.text == r"$\frac{a}{b}$"


def test_tables_are_cropped_like_images(pdf_path, tmp_path):
    payload = _payload(
        "ovisocr",
        [_page(0, [_el("table", "<table><tr><td>z</td></tr></table>", [100, 100, 600, 400])])],
    )
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    table = _blocks(doc)[0]
    assert table.table_html and table.text == ""
    assert table.image_path and (tmp_path / "assets" / table.image_path).is_file()
    assert not list((tmp_path / "assets").glob(".*"))  # no leftover temp files


def test_tag_sanitising_and_distance_limit(pdf_path, tmp_path):
    payload = _payload(
        "ovisocr",
        [
            _page(
                0,
                [
                    _el("display_formula", "$$a=b$$", [100, 100, 800, 150]),
                    _el("formula_number", "(1.2)", [850, 110, 950, 140]),
                    _el("formula_number", "(x}+y\\\\)", [850, 115, 950, 135]),
                    _el("display_formula", "$$c=d$$", [100, 300, 800, 350]),
                    _el("formula_number", "(9)", [850, 800, 950, 830]),  # stray, far
                ],
            )
        ],
    )
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    blocks = _blocks(doc)
    eqs = [b for b in blocks if b.kind == "equation"]
    assert eqs[0].text.endswith(r"\tag{1.2}")
    assert r"\tag" not in eqs[1].text
    texts = [b.text for b in blocks if b.kind == "text"]
    assert "(x}+y\\\\)" in texts and "(9)" in texts


def test_pixel_space_without_image_size_flags_boxes(pdf_path, tmp_path, caplog):
    payload = _payload(
        "paddlevl",
        [_page(0, [_el("text", "body", [0, 0, 10, 10])], space="pixel", w=0, h=0)],
    )
    with caplog.at_level("WARNING"):
        doc = _convert(PaddleVlBlockAdapter(), pdf_path, payload, tmp_path)
    block = _blocks(doc)[0]
    assert block.bbox is None
    assert "bbox_unavailable" in block.provenance.flags
    assert any("image size" in r.message for r in caplog.records)


def test_adapter_version_suffix_for_custom_rules():
    assert OvisOcrBlockAdapter().version == "3"  # WebP crops
    assert PaddleVlBlockAdapter(latex_rules=None).version == "3"
    custom = OvisOcrBlockAdapter(latex_rules={"spaced_words"}).version
    assert custom.startswith("3+r") and custom != OvisOcrBlockAdapter(latex_rules=set()).version


def test_versioned_cache_files_are_found(tmp_path):
    _seed(tmp_path, "ovisocr@3+n2.json", "Versioned")
    _seed(tmp_path, "mineru@2.json", "Plain")
    assert catalog_ready(tmp_path, "d" * 64)
    TreeCatalogBuilder._heading_cache.clear()
    assert (
        TreeCatalogBuilder._cached_headings(tmp_path, "b.pdf", "d" * 64)[0]["title"] == "Versioned"
    )


def test_algorithm_classification_both_ways():
    cls = AlgorithmClassifier()
    assert cls.is_code("a = 1;\nb = 2;\nc = 3;")
    assert cls.is_code("loop\n    x\n    y\nend")
    assert not cls.is_code("Theorem. $f$ is continuous.\nThen\nit holds;")
    assert not cls.is_code("one;\ntwo;")  # fewer than 3 lines
    assert not cls.is_code("a\nb\nc")  # no indentation, no markers
    assert not cls.is_code("\\alpha;\nb;\nc;")  # LaTeX


def test_normalization_flags_and_rules_switch(pdf_path, tmp_path):
    payload = _payload(
        "ovisocr",
        [
            _page(
                0,
                [
                    _el(
                        "display_formula",
                        r"$$\operatorname{n u l l} \binom{a}{b} \left(x$$",
                        [0, 0, 500, 50],
                    ),
                    _el(
                        "text",
                        r"Use \frac{a}{b} here, and $\mathrm{f o r ~ s o m e}$.",
                        [0, 100, 500, 150],
                    ),
                ],
            )
        ],
    )
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    eq, txt = _blocks(doc)
    assert r"\operatorname{null}" in eq.latex
    flags = eq.provenance.flags
    assert "norm:spaced_words=1" in flags and "matrix_suspect" in flags
    assert "latex_unbalanced" in flags
    assert txt.text == r"Use \frac{a}{b} here, and $\mathrm{for some}$."
    assert "bare_latex_suspect" in txt.provenance.flags

    off = _convert(OvisOcrBlockAdapter(latex_rules=set()), pdf_path, payload, tmp_path)
    eq_off, txt_off = _blocks(off)
    assert r"n u l l" in eq_off.latex and eq_off.provenance.flags == []
    assert txt_off.text == payload["pages"][0]["elements"][1]["content"]


def test_cache_round_trip_and_adapter_identity(pdf_path, tmp_path):
    payload = _payload("paddlevl", [_page(0, [_el("text", "hi", [0, 0, 100, 100])], space="pixel")])
    doc = _convert(PaddleVlBlockAdapter(), pdf_path, payload, tmp_path)
    cache = TmBlocksCache(tmp_path / "cache")
    path = cache.store(doc)
    assert path.name == "paddlevl@3.json"
    assert cache.lookup("c" * 64, "sig", "paddlevl", "3") is not None
    assert cache.lookup("c" * 64, "sig", "ovisocr", "3") is None
    assert doc.pages[0].blocks[0].provenance.engine == "paddlevl"
    assert doc.pages[0].blocks[0].provenance.engine_version == "t1"


def test_fffd_makes_block_low_confidence(pdf_path, tmp_path):
    payload = _payload("ovisocr", [_page(0, [_el("text", "bad \ufffd char", [0, 0, 100, 100])])])
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, payload, tmp_path)
    prov = _blocks(doc)[0].provenance
    assert prov.confidence == "low" and "fffd:1" in prov.flags


def test_input_validation(pdf_path, tmp_path):
    payload = _payload("ovisocr", [_page(0, [])])
    with pytest.raises(ValueError):
        _convert(PaddleVlBlockAdapter(), pdf_path, payload, tmp_path)
    with pytest.raises(ValueError):
        _convert(OvisOcrBlockAdapter(), pdf_path, _payload("ovisocr", [_page(5, [])]), tmp_path)
    parsed = SimpleNamespace(ocr_pages=payload, engine="paddlevl")
    with pytest.raises(ValueError):
        OvisOcrBlockAdapter().convert(
            AdapterSource(pdf_path, pdf_path.parent.parent, "s.pdf", "c" * 64, parsed)
        )
    needs_assets = _payload("ovisocr", [_page(0, [_el("image", "", [0, 0, 500, 500])])])
    parsed = SimpleNamespace(ocr_pages=needs_assets, engine="ovisocr")
    with pytest.raises(ValueError):
        OvisOcrBlockAdapter().convert(
            AdapterSource(pdf_path, pdf_path.parent.parent, "s.pdf", "c" * 64, parsed)
        )


def test_registry_selects_adapter_and_build_pdf_documents_dispatches(pdf_path, tmp_path):
    assert isinstance(OcrAdapterRegistry.for_engine("ovisocr"), OvisOcrBlockAdapter)
    assert isinstance(OcrAdapterRegistry.for_engine("paddlevl"), PaddleVlBlockAdapter)
    assert isinstance(OcrAdapterRegistry.for_engine("mineru"), MinerUBlockAdapter)
    assert isinstance(OcrAdapterRegistry.for_engine("other"), MinerUBlockAdapter)
    assert isinstance(OcrAdapterRegistry.for_engine(None), MinerUBlockAdapter)
    payload = _payload("ovisocr", [_page(0, [_el("text", "dispatch-mark", [0, 0, 500, 100])])])
    parsed = SimpleNamespace(
        ocr_pages=payload, asset_dir=tmp_path / "a", engine="ovisocr", parser_signature="s"
    )
    docs = build_pdf_documents(pdf_path, parsed, pdf_path.parent.parent)
    assert any("dispatch-mark" in d.text for d in docs)


def _seed(cache_root: Path, adapter_file: str, title: str) -> None:
    target = cache_root / "tm_blocks" / ("d" * 64) / "sig" / adapter_file
    target.parent.mkdir(parents=True, exist_ok=True)
    pages = [{"page_index": 0, "blocks": [{"kind": "heading", "text": title, "heading_level": 1}]}]
    target.write_text(json.dumps({"source": {"file_name": "b.pdf"}, "pages": pages}), "utf-8")


@pytest.mark.parametrize("filename", ["mineru@2.json", "ovisocr@3.json", "paddlevl@3.json"])
def test_web_fallback_and_catalog_ready_find_any_known_adapter(tmp_path, filename):
    assert not catalog_ready(tmp_path, "d" * 64)
    _seed(tmp_path, filename, "Chapter One")
    assert catalog_ready(tmp_path, "d" * 64)
    headings = TreeCatalogBuilder._cached_headings(tmp_path, "b.pdf", "d" * 64)
    assert [h["title"] for h in headings] == ["Chapter One"]


def test_default_order_is_ovis_paddle_mineru_and_engine_goes_first(tmp_path):
    assert OcrAdapterRegistry.engine_order() == ("ovisocr", "paddlevl", "mineru")
    assert OcrAdapterRegistry.engine_order("mineru") == ("mineru", "ovisocr", "paddlevl")
    assert OcrAdapterRegistry.engine_order("bogus") == ("ovisocr", "paddlevl", "mineru")


def test_current_engine_adapter_preferred(tmp_path):
    TreeCatalogBuilder._heading_cache.clear()
    _seed(tmp_path, "mineru@2.json", "From Mineru")
    _seed(tmp_path, "paddlevl@3.json", "From Paddle")
    pick = TreeCatalogBuilder._cached_headings
    assert pick(tmp_path, "b.pdf", "d" * 64)[0]["title"] == "From Paddle"
    assert pick(tmp_path, "b.pdf", "d" * 64, "mineru")[0]["title"] == "From Mineru"
    assert pick(tmp_path, "b.pdf", "d" * 64, "paddlevl")[0]["title"] == "From Paddle"
    _seed(tmp_path, "ovisocr@3.json", "From Ovis")
    TreeCatalogBuilder._heading_cache.clear()
    assert pick(tmp_path, "b.pdf", "d" * 64)[0]["title"] == "From Ovis"
    assert not catalog_ready(tmp_path, "e" * 64)


def test_load_pdf_pages_tries_engines_in_order(tmp_path, monkeypatch):
    from deeptutor.services.rag.pipelines.library_search import document_parsing as mod
    from deeptutor.services.rag.pipelines.library_search.document_parsing import (
        LibraryDocumentParser,
        ParseCacheMiss,
    )

    pipe = LibraryDocumentParser(str(tmp_path), cache_root=tmp_path / "c")
    tried: list[str] = []

    def fake(self, path, kb_dir, engine="mineru"):
        tried.append(engine)
        if engine != "mineru":
            raise ParseCacheMiss(engine)
        return ["mineru-pages"]

    monkeypatch.setattr(mod.LibraryDocumentParser, "_load_mineru_pages", fake)
    assert pipe._load_pdf_pages(Path("x.pdf"), tmp_path) == ["mineru-pages"]
    assert tried == ["ovisocr", "paddlevl", "mineru"]

    tried.clear()

    def first(self, path, kb_dir, engine="mineru"):
        tried.append(engine)
        return ["ovis-pages"]

    monkeypatch.setattr(mod.LibraryDocumentParser, "_load_mineru_pages", first)
    assert pipe._load_pdf_pages(Path("x.pdf"), tmp_path) == ["ovis-pages"]
    assert tried == ["ovisocr"]


# ------------------------------------------------------------ pipeline end to end


def _entry(tmp_path: Path, pdf: Path, monkeypatch, engine: str, *, ocr_at_root=True):
    from deeptutor.services.parsing import cache as parse_cache
    from deeptutor.services.rag.pipelines.library_search import document_parsing as mod

    signature = f"fake-{engine}"

    class FakeSig:
        def hash(self) -> str:
            return signature

    class FakeParser:
        def resolve_config(self):
            return {}

        def signature(self, _config):
            return FakeSig()

    monkeypatch.setattr(
        mod,
        "get_parser",
        lambda name: FakeParser() if name == engine else (_ for _ in ()).throw(KeyError(name)),
    )
    cache_root = tmp_path / "parse_cache"
    workdir = parse_cache.signature_dir(
        cache_root, parse_cache.source_hash_from_path(pdf), signature
    )
    workdir.mkdir(parents=True)
    parse_cache.write_manifest(workdir, {"engine": engine, "signature": signature})
    space = "norm1000" if engine == "ovisocr" else "pixel"
    payload = _payload(
        engine,
        [
            _page(
                0,
                [
                    _el("text", "pipeline body", [0, 0, 500, 100]),
                    _el("image", "", [100, 200, 600, 500]),
                    _el("table", "<table><tr><td>q</td></tr></table>", [100, 550, 600, 700]),
                ],
                space=space,
            )
        ],
    )
    target = workdir if ocr_at_root else workdir / "auto"
    target.mkdir(exist_ok=True)
    (target / "ocr_pages.json").write_text(json.dumps(payload), encoding="utf-8")
    return mod, cache_root, workdir


@pytest.mark.parametrize("engine", ["ovisocr", "paddlevl"])
@pytest.mark.parametrize("ocr_at_root", [True, False])
def test_load_pages_for_ocr_engine_crops_and_visuals(tmp_path, monkeypatch, engine, ocr_at_root):
    pdf = tmp_path / "kb" / "raw" / "s.pdf"
    pdf.parent.mkdir(parents=True)
    with PDFBuilder() as doc:
        page = doc.add_page(width=600, height=800)
        page.rectangle((50, 50, 550, 750), fill=(0.5, 0.5, 0.5))
        doc.write(pdf)
    mod, cache_root, workdir = _entry(tmp_path, pdf, monkeypatch, engine, ocr_at_root=ocr_at_root)
    pipe = mod.LibraryDocumentParser(str(tmp_path / "kb"), cache_root=cache_root)
    pages = pipe._load_mineru_pages(pdf, tmp_path / "kb", engine)
    assert "pipeline body" in pages[0].text
    version = OcrAdapterRegistry.for_engine(engine).version
    crops = workdir / "tm_crops" / f"{engine}@{version}"
    files = sorted(p.name for p in crops.glob("*.webp"))
    assert len(files) == 2  # image + table
    assert not list(crops.glob(".*"))
    visuals = pages[0].visual_blocks
    assert visuals and all(v.image_path is not None and v.image_path.is_file() for v in visuals)

    # tm_blocks cache hit with a missing crop file: re-crop
    (crops / files[0]).unlink()
    pages = pipe._load_mineru_pages(pdf, tmp_path / "kb", engine)
    assert (crops / files[0]).is_file()
    assert all(v.image_path.is_file() for v in pages[0].visual_blocks)


@pytest.mark.parametrize(
    ("content", "word"),
    [
        ("{not json", "corrupt"),
        (
            json.dumps({"schema": "ocr_pages", "version": 1, "engine": "paddlevl", "pages": []}),
            "invalid",
        ),
        (json.dumps({"schema": "other"}), "invalid"),
        (None, "missing"),
    ],
)
def test_bad_ocr_pages_logs_warning_and_misses(tmp_path, monkeypatch, caplog, content, word):
    pdf = tmp_path / "kb" / "raw" / "s.pdf"
    pdf.parent.mkdir(parents=True)
    with PDFBuilder() as doc:
        doc.add_page(width=600, height=800)
        doc.write(pdf)
    mod, cache_root, workdir = _entry(tmp_path, pdf, monkeypatch, "ovisocr")
    target = workdir / "ocr_pages.json"
    if content is None:
        target.unlink()
    else:
        target.write_text(content, encoding="utf-8")
    pipe = mod.LibraryDocumentParser(str(tmp_path / "kb"), cache_root=cache_root)
    with caplog.at_level("WARNING"), pytest.raises(mod.ParseCacheMiss):
        pipe._load_mineru_pages(pdf, tmp_path / "kb", "ovisocr")
    assert any("ocr_pages.json" in r.message and word in r.message for r in caplog.records)


def test_configured_ocr_engine_is_tried_first(tmp_path, monkeypatch):
    from deeptutor.services.rag.pipelines.library_search import document_parsing as mod

    tried: list[str] = []

    def fake(self, path, kb_dir, engine="mineru"):
        tried.append(engine)
        return ["pages"]

    monkeypatch.setattr(mod.LibraryDocumentParser, "_load_mineru_pages", fake)
    pipe = mod.LibraryDocumentParser(str(tmp_path), cache_root=tmp_path / "c")
    monkeypatch.setattr(pipe, "_parser", lambda: SimpleNamespace(active_engine=lambda: "paddlevl"))
    pipe._load_pdf_pages(Path("x.pdf"), tmp_path)
    assert tried == ["paddlevl"]


def test_code_category_is_a_code_block_without_algorithm_classification(pdf_path, tmp_path):
    # one line, `\n` escapes and `$`: AlgorithmClassifier would call this prose; `code` is code by construction
    elements = [
        _el("code", '```c\nprintf("a\\n"); /* $x */\n```', [100, 10, 300, 40]),
        _el("code", "   ", [100, 60, 300, 90]),  # empty code is dropped
        _el("algorithm", 'printf("a\\n");', [100, 110, 300, 140]),
    ]
    doc = _convert(
        OvisOcrBlockAdapter(), pdf_path, _payload("ovisocr", [_page(0, elements)]), tmp_path
    )
    blocks = [b for b in _blocks(doc) if b.kind != "furniture"]
    assert [b.kind for b in blocks] == ["code", "text"]
    assert blocks[0].text == 'printf("a\\n"); /* $x */'


# Structure-check crops of formulas and tables


def _crop_payload(with_crop: bool):
    eq = _el("display_formula", "$$a=b$$", [100, 100, 800, 150])
    tab = _el("table", "<table><tr><td>z</td></tr></table>", [100, 300, 600, 400])
    if with_crop:
        eq["crop"] = {"bbox": [90, 95, 810, 155], "dpi": 200, "reason": "structure_check"}
        tab["crop"] = {"bbox": [80, 280, 620, 420], "dpi": 200, "reason": "structure_check"}
    img = _el("image", "", [100, 500, 400, 700])
    return _payload("ovisocr", [_page(0, [eq, tab, img])])


def test_structure_check_crop_attaches_an_image_to_the_equation(pdf_path, tmp_path):
    doc = _convert(OvisOcrBlockAdapter(), pdf_path, _crop_payload(True), tmp_path)
    eq, tab, img = _blocks(doc)
    assert eq.kind == "equation" and eq.image_path == "p000_f01.webp"
    assert (tmp_path / "assets" / eq.image_path).is_file()
    assert eq.bbox == pytest.approx((60.0, 80.0, 480.0, 120.0))  # the block keeps the element box
    # formula crops have their own namespace: table and image keep 01 / 02 as without crops
    assert tab.image_path == "p000_01.webp" and img.image_path == "p000_02.webp"
    from PIL import Image

    with Image.open(tmp_path / "assets" / tab.image_path) as pix:
        assert pix.format == "WEBP"
        w, h = pix.size
    # the padded crop box (540 x 140 norm1000 units), not the bbox, in pixels at scale 2
    assert (w, h) == pytest.approx((540 * 0.6 * 2, 140 * 0.8 * 2), abs=2)


def test_without_crop_the_output_is_unchanged(pdf_path, tmp_path):
    plain = _convert(OvisOcrBlockAdapter(), pdf_path, _crop_payload(False), tmp_path / "a")
    eq, tab, img = _blocks(plain)
    assert (
        eq.image_path is None
        and tab.image_path == "p000_01.webp"
        and img.image_path == "p000_02.webp"
    )
    dump = lambda d: [b.model_dump(exclude={"image_path"}) for b in _blocks(d)]  # noqa: E731
    cropped = _convert(OvisOcrBlockAdapter(), pdf_path, _crop_payload(True), tmp_path / "b")
    assert dump(plain) == dump(cropped)  # only the image paths differ
