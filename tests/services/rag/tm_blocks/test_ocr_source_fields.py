# MIT-licensed project file (not derived from DeepTutor sources).
"""``source`` fields in ocr_pages and signature-aware cache lookup.

Synthetic data only.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.pipelines.library_search import parse_signatures
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.section_view import (
    SectionViewAnnotator,
)
from deeptutor.services.rag.tm_blocks import AdapterSource
from deeptutor.services.rag.tm_blocks.ocr_adapters import (
    OcrAdapterRegistry,
    OvisOcrBlockAdapter,
    validate_ocr_pages,
)
from tests._support.pdf_fixtures import PDFBuilder


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "kb" / "raw" / "s.pdf"
    path.parent.mkdir(parents=True)
    with PDFBuilder() as doc:
        doc.add_page(width=600, height=800)
        doc.add_page(width=600, height=800)
        doc.write(path)
    return path


def _convert(pdf: Path, pages: list[dict]):
    payload = {"schema": "ocr_pages", "version": 1, "engine": "ovisocr", "pages": pages}
    source = AdapterSource(
        path=pdf,
        kb_dir=pdf.parent.parent,
        document_key="s.pdf",
        source_digest="d" * 64,
        parsed=SimpleNamespace(
            ocr_pages=payload, asset_dir=None, engine="ovisocr", parser_signature="sig"
        ),
    )
    return OvisOcrBlockAdapter().convert(source)


def _el(content, **extra):
    return {"category": "text", "content": content, "bbox": [10, 10, 500, 100], **extra}


def _methods(document):
    return {
        block.text: (block.provenance.method, list(block.provenance.flags))
        for page in document.pages
        for block in page.blocks
        if block.provenance is not None
    }


def test_missing_source_equals_explicit_ocr(pdf):
    plain = _convert(pdf, [{"page_index": 0, "elements": [_el("SYNTH P")]}])
    explicit = _convert(
        pdf, [{"page_index": 0, "source": "ocr", "elements": [_el("SYNTH P", source="ocr")]}]
    )
    assert _methods(plain) == _methods(explicit) == {"SYNTH P": ("ocr_structured", [])}


def test_page_source_is_inherited_and_element_source_overrides(pdf):
    document = _convert(
        pdf,
        [
            {
                "page_index": 0,
                "source": "text_layer",
                "elements": [_el("SYNTH L"), _el("SYNTH O", source="ocr")],
            }
        ],
    )
    methods = _methods(document)
    assert methods["SYNTH L"] == ("text_layer", ["source:text_layer"])
    assert methods["SYNTH O"] == ("ocr_structured", [])


def test_text_layer_content_still_goes_through_latex_norm(pdf):
    document = _convert(
        pdf,
        [
            {
                "page_index": 0,
                "source": "text_layer",
                "elements": [
                    {"category": "inline_formula", "content": "x ^ { 2 }", "bbox": [1, 1, 50, 50]}
                ],
            }
        ],
    )
    blocks = [b for p in document.pages for b in p.blocks]
    assert blocks[0].provenance.method == "text_layer"
    assert blocks[0].text.startswith("$") and blocks[0].text.endswith("$")


def test_validate_rejects_invalid_source_values():
    base = {"schema": "ocr_pages", "version": 1, "engine": "ovisocr"}
    with pytest.raises(ValueError, match="page source"):
        validate_ocr_pages({**base, "pages": [{"page_index": 0, "source": "x"}]})
    with pytest.raises(ValueError, match="element source"):
        validate_ocr_pages({**base, "pages": [{"page_index": 0, "elements": [{"source": 1}]}]})
    validate_ocr_pages({**base, "pages": [{"page_index": 0, "source": "text_layer"}]}, page_count=1)


def _store_blocks(root: Path, digest: str, signature: str, name: str, heading: str) -> Path:
    target = root / "tm_blocks" / digest / signature / f"{name}@3.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "source": {"file_name": "s.pdf"},
                "pages": [
                    {
                        "page_index": 0,
                        "blocks": [{"kind": "heading", "text": heading, "heading_level": 1}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return target


def test_find_cached_prefers_given_signature_and_keeps_default_order(tmp_path):
    root = tmp_path / "cache"
    ovis_new = _store_blocks(root, "dg", "sigNEW", "ovisocr", "T")
    paddle_old = _store_blocks(root, "dg", "sigOLD", "paddlevl", "T")
    assert OcrAdapterRegistry.find_cached(root, "dg") == ovis_new
    assert OcrAdapterRegistry.find_cached(root, "dg", None, None) == ovis_new
    assert OcrAdapterRegistry.find_cached(root, "dg", None, "sigOLD") == paddle_old
    assert OcrAdapterRegistry.find_cached(root, "dg", "ovisocr", "sigOLD") == paddle_old
    assert OcrAdapterRegistry.find_cached(root, "dg", None, "sigUNKNOWN") == ovis_new
    assert OcrAdapterRegistry.find_cached(root, "dg", None, "../x") == ovis_new


def test_tree_headings_and_catalog_ready_use_recorded_signature(tmp_path):
    root = tmp_path / "cache"
    _store_blocks(root, "dg", "sigNEW", "ovisocr", "NEW HEADING")
    _store_blocks(root, "dg", "sigOLD", "paddlevl", "OLD HEADING")
    default = TreeCatalogBuilder._cached_headings(root, "s.pdf", "dg")
    pinned = TreeCatalogBuilder._cached_headings(root, "s.pdf", "dg", "paddlevl", "sigOLD")
    assert default[0]["title"] == "NEW HEADING"
    assert pinned[0]["title"] == "OLD HEADING"

    chunk = {
        "document_key": "s.pdf",
        "source_digest": "dg",
        "page_index": 0,
        "file_name": "s.pdf",
        "locator_kind": "page",
        "content": "x",
    }
    records = {"s.pdf": {"source_digest": "dg", "engine": "paddlevl", "parser_signature": "sigOLD"}}
    sections = SectionViewAnnotator(root, records).sections([chunk])
    assert sections and sections[0]["title"] == "OLD HEADING"
    assert SectionViewAnnotator(root).sections([chunk])[0]["title"] == "NEW HEADING"
    stale = {"s.pdf": {**records["s.pdf"], "source_digest": "other"}}
    assert SectionViewAnnotator(root, stale).sections([chunk])[0]["title"] == "NEW HEADING"


def test_parse_signature_records_roundtrip_and_merge(tmp_path):
    assert parse_signatures.read_parse_signatures(tmp_path) == {}
    a = {"source_digest": "d1", "engine": "ovisocr", "parser_signature": "s1"}
    b = {"source_digest": "d2", "engine": "mineru", "parser_signature": "s2"}
    parse_signatures.write_parse_signatures(tmp_path, {"a.pdf": a, "b.pdf": b})
    parse_signatures.write_parse_signatures(tmp_path, {}, replaced=["a.pdf"], merge=True)
    assert parse_signatures.read_parse_signatures(tmp_path) == {"b.pdf": b}
    parse_signatures.write_parse_signatures(tmp_path, {"a.pdf": a}, replaced=["a.pdf"], merge=True)
    assert set(parse_signatures.read_parse_signatures(tmp_path)) == {"a.pdf", "b.pdf"}
