"""The ``ocr_pages.json`` vendor schema, its converters and conformance checks.

Public contract only: no private names. All data is synthetic:
PDFs are drawn in-test with the shared PDF fixture builder and carry the text "SYNTH" only. No
network, no LLM, no book text.

Modules or names that do not exist yet fail with pytest.fail (status FAIL, not ERROR): see _mod() and _vendor().
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

from PIL import Image
import pytest

from deeptutor.services.rag import visual_assets
from deeptutor.services.rag.tm_blocks import AdapterSource, TmBlocksDocument
from deeptutor.services.rag.tm_blocks.ocr_adapters import (
    OcrAdapterRegistry,
    OvisOcrBlockAdapter,
    PaddleVlBlockAdapter,
    ocr_pages_digest,
    validate_ocr_pages,
)
from tests._support.pdf_fixtures import PDFBuilder

DT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = "DEEPTUTOR_OCR_ENGINES_FILE"
TOL = 0.1
SYNTH_PDF_PT = (400.0, 600.0)  # page 0 of the synthetic PDF (V16, V31)
V1_DIGEST = "6a87f4a942a7ac3407a54d3438ffbf6a9475355d29e1e4c94408100fa9b5eb60"  # HEAD 42361a1a, V15


# ---------------------------------------------------------------- helpers


def _mod(name: str) -> Any:
    """Import a module that the implementation must add; a missing module is a FAIL."""
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: module {name} ({exc})")


def _vendor(name: str) -> Any:
    """A name from scripts.rescan.vendors; a missing name is a FAIL."""
    package = _mod("scripts.rescan.vendors")
    if not hasattr(package, name):
        pytest.fail(f"not implemented yet: scripts.rescan.vendors.{name}")
    return getattr(package, name)


def _gate(strict: bool = True) -> Any:
    consistency = _mod("deeptutor.services.rag.tm_blocks.consistency")
    return consistency.ConsistencyGate(strict=strict)


def _codes(report: Any, severity: str | None = None) -> set[str]:
    return {i.code for i in report.issues if severity is None or i.severity == severity}


def el(category: str, content: str, bbox: list[float] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"category": category, "content": content}
    if bbox is not None:
        out["bbox"] = list(bbox)
    return out


def vr(index: int, engine: str) -> str:
    return f"raw/vendor/p{index:04d}.{engine}.json"


def v2_page(
    index: int,
    elements: list[dict[str, Any]],
    *,
    engine: str | None = "ovisocr3",
    vendor: bool = True,
    source: str = "ocr",
    **extra: Any,
) -> dict[str, Any]:
    page: dict[str, Any] = {"page_index": index, "source": source, "elements": elements}
    if engine is not None:
        page["engine"] = engine
    if vendor and engine is not None:
        page["vendor_raw"] = vr(index, engine)
    page.update(extra)
    return page


def v2_doc(pages: list[dict[str, Any]], engine: str = "ovisocr") -> dict[str, Any]:
    return {"schema": "ocr_pages", "version": 2, "engine": engine, "engine_version": "gate-fixture", "pages": pages}


def v1_page(
    index: int,
    elements: list[dict[str, Any]],
    *,
    space: str = "norm1000",
    width: int = 1000,
    height: int = 1000,
) -> dict[str, Any]:
    return {
        "page_index": index,
        "image_width": width,
        "image_height": height,
        "bbox_space": space,
        "source": "ocr",
        "elements": elements,
    }


def v1_doc(pages: list[dict[str, Any]], engine: str = "ovisocr") -> dict[str, Any]:
    return {"schema": "ocr_pages", "version": 1, "engine": engine, "engine_version": "gate-fixture", "pages": pages}


def _source(pdf: Path, payload: dict[str, Any], asset_dir: Path, tag: str) -> AdapterSource:
    return AdapterSource(
        path=pdf,
        kb_dir=pdf.parent.parent,
        document_key=pdf.name,
        source_digest="b" * 64,
        parsed=SimpleNamespace(
            ocr_pages=payload,
            asset_dir=asset_dir,
            engine=payload["engine"],
            parser_signature=f"gate-{tag}",
        ),
    )


def _convert(adapter: Any, pdf: Path, payload: dict[str, Any], asset_dir: Path, tag: str = "x") -> TmBlocksDocument:
    return adapter.convert(_source(pdf, payload, asset_dir, tag))


def _find(document: TmBlocksDocument, needle: str) -> list[Any]:
    found: list[Any] = []
    for page in document.pages:
        for block in page.blocks:
            fields = [block.text, block.latex or "", block.table_html or "", *block.caption]
            if any(needle in field for field in fields):
                found.append(block)
    return found


def _only(document: TmBlocksDocument, needle: str) -> Any:
    matches = _find(document, needle)
    assert len(matches) == 1, f"expected one block containing {needle!r}, got {len(matches)}"
    return matches[0]


def _close(actual: Any, expected: tuple[float, float, float, float], tol: float = 0.5) -> None:
    assert actual is not None, "block must carry a PDF-point bbox"
    assert list(actual) == pytest.approx(list(expected), abs=tol)


def _pages_json(document: TmBlocksDocument) -> Any:
    return json.loads(document.to_json())["pages"]


def _touch_later(path: Path) -> None:
    stamp = time.time() + 5
    os.utime(path, (stamp, stamp))


def _png() -> bytes:
    from io import BytesIO

    output = BytesIO()
    Image.new("RGB", (8, 8), (120, 120, 120)).save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def pdf_path(tmp_path: Path) -> Path:
    """Two synthetic pages: 400x600 pt and A4. Text is the single word SYNTH plus a page label."""
    path = tmp_path / "raw" / "synthetic.pdf"
    path.parent.mkdir(parents=True)
    pdf = PDFBuilder()
    pdf.add_page(width=400, height=600).text((40, 540), "SYNTH page one")
    pdf.add_page(width=595, height=842).text((40, 782), "SYNTH page two")
    pdf.write(path)
    return path


@pytest.fixture
def asset_dir(tmp_path: Path) -> Path:
    path = tmp_path / "images"
    path.mkdir()
    return path


# ---------------------------------------------------------------- V1-V2: schema


def test_v01_v2_minimal_document_validates_and_v1_pixel_still_accepted():
    doc = v2_doc([v2_page(0, [el("text", "SYNTH v2", [10, 10, 900, 40])])])
    validate_ocr_pages(doc, engine="ovisocr", page_count=1)
    legacy = v1_doc([v1_page(0, [el("text", "SYNTH pixel", [100, 100, 400, 200])], space="pixel", width=800, height=1200)])
    validate_ocr_pages(legacy, engine="ovisocr", page_count=1)


def test_v02_v2_pixel_is_rejected_and_omitted_space_means_norm1000():
    bad = v2_doc([v2_page(0, [el("text", "SYNTH bad", [1, 1, 2, 2])], bbox_space="pixel")])
    with pytest.raises(ValueError):
        validate_ocr_pages(bad, engine="ovisocr", page_count=1)
    ok = v2_doc([v2_page(0, [el("text", "SYNTH ok", [1, 1, 2, 2])])])
    validate_ocr_pages(ok, engine="ovisocr", page_count=1)
    assert "bbox_space" not in _codes(_gate().check(ok, page_count=1))


# ---------------------------------------------------------------- V3-V5: engine and vendor_raw


def test_v03_ocr_page_needs_vendor_engine_text_layer_page_does_not():
    no_engine = v2_doc([v2_page(0, [el("text", "SYNTH e", [10, 10, 900, 40])], engine=None, vendor=False)])
    report = _gate().check(no_engine, page_count=1)
    assert "page_engine" in _codes(report, "error")
    assert not report.ok
    text_layer = v2_doc(
        [v2_page(0, [el("text", "SYNTH t", [10, 10, 900, 40])], engine=None, vendor=False, source="text_layer")]
    )
    report = _gate().check(text_layer, page_count=1)
    assert "page_engine" not in _codes(report)
    assert report.ok


def test_v04_vendor_raw_rules():
    text = [el("text", "SYNTH r", [10, 10, 900, 40])]
    ok = _gate().check(v2_doc([v2_page(0, text)]), page_count=1)
    assert not _codes(ok) & {"vendor_raw_missing", "vendor_raw_path"}
    missing = _gate().check(v2_doc([v2_page(0, text, vendor=False)]), page_count=1)
    assert "vendor_raw_missing" in _codes(missing, "error")
    wrong_page = _gate().check(v2_doc([v2_page(4, text, vendor=False, vendor_raw=vr(5, "ovisocr3"))]), page_count=None)
    assert "vendor_raw_path" in _codes(wrong_page, "error")
    wrong_engine = _gate().check(
        v2_doc([v2_page(0, text, vendor=False, vendor_raw="raw/vendor/p0000.paddleocr-vl-1.6.json")]), page_count=1
    )
    assert "vendor_raw_path" in _codes(wrong_engine, "error")
    five_digit = _gate().check(v2_doc([v2_page(12345, text, vendor=False, vendor_raw=vr(12345, "ovisocr3"))]))
    assert not _codes(five_digit) & {"vendor_raw_path", "vendor_raw_missing"}
    manual = _gate().check(
        v2_doc([v2_page(0, [], engine="manual", vendor=False)]), page_count=1
    )
    assert not _codes(manual) & {"vendor_raw_missing", "page_engine"}


def test_v05_entry_dir_checks_vendor_file(tmp_path: Path):
    doc = v2_doc([v2_page(0, [el("text", "SYNTH f", [10, 10, 900, 40])])])
    report = _gate().check(doc, page_count=1, entry_dir=tmp_path)
    assert "vendor_raw_absent" in _codes(report, "error")
    target = tmp_path / vr(0, "ovisocr3")
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"engine": "paddleocr-vl-1.6", "response": []}), encoding="utf-8")
    report = _gate().check(doc, page_count=1, entry_dir=tmp_path)
    assert "vendor_raw_engine" in _codes(report, "error")
    assert "vendor_raw_absent" not in _codes(report)
    target.write_text(json.dumps({"engine": "ovisocr3", "response": {}}), encoding="utf-8")
    report = _gate().check(doc, page_count=1, entry_dir=tmp_path)
    assert not _codes(report) & {"vendor_raw_absent", "vendor_raw_engine"}


# ---------------------------------------------------------------- V6-V11: element rules


@pytest.mark.parametrize(
    "bbox, code",
    [
        ([0, 0, 1001, 100], "bbox_range"),
        ([500, 10, 400, 20], "bbox_range"),
        ([float("nan"), 0, 10, 10], "bbox_shape"),
        ([True, 0, 10, 10], "bbox_shape"),
        ([1, 2, 3], "bbox_shape"),
    ],
)
def test_v06_bbox_problems_get_their_codes(bbox, code):
    doc = v2_doc([v2_page(0, [el("text", "SYNTH b", bbox)])])
    assert code in _codes(_gate().check(doc, page_count=1), "error")


def test_v06_zero_area_bbox_is_warning():
    doc = v2_doc([v2_page(0, [el("text", "SYNTH z", [10, 10, 10, 50])])])
    report = _gate().check(doc, page_count=1)
    assert "bbox_empty" in _codes(report, "warning")
    assert report.ok


def test_v07_category_strict_error_lenient_warning_and_code_seal_in_table():
    doc = v2_doc([v2_page(0, [el("mystery", "SYNTH m", [10, 10, 900, 40])])])
    assert "category" in _codes(_gate(strict=True).check(doc, page_count=1), "error")
    lenient = _gate(strict=False).check(doc, page_count=1)
    assert "category" in _codes(lenient, "warning")
    assert lenient.ok
    categories = set(_mod("deeptutor.services.rag.tm_blocks.page_elements").CATEGORIES)
    assert {"code", "seal"} <= categories
    known = v2_doc(
        [v2_page(0, [el("code", "SYNTH c", [10, 10, 900, 40]), el("seal", "", [10, 50, 100, 90])])]
    )
    report = _gate().check(known, page_count=1)
    assert report.ok
    assert "category" not in _codes(report)


def test_v08_empty_content_only_allowed_for_visual_categories():
    bad = v2_doc([v2_page(0, [el("text", "", [10, 10, 900, 40])])])
    assert "empty_content" in _codes(_gate().check(bad, page_count=1), "error")
    good = v2_doc(
        [
            v2_page(
                0,
                [
                    el("image", "", [10, 10, 900, 400]),
                    el("chart", "", [10, 410, 900, 800]),
                    el("header_image", "", [10, 810, 900, 840]),
                    el("footer_image", "", [10, 850, 900, 880]),
                    el("seal", "", [10, 890, 100, 930]),
                ],
            )
        ]
    )
    assert "empty_content" not in _codes(_gate().check(good, page_count=1))


def test_v09_vendor_keys_in_elements_are_leaks():
    doc = v2_doc([v2_page(0, [{"category": "text", "content": "SYNTH l", "bbox": [10, 10, 900, 40], "block_label": "text"}])])
    assert "vendor_leak" in _codes(_gate().check(doc, page_count=1))


def test_v10_orphan_formula_number_is_warning_only():
    doc = v2_doc(
        [v2_page(0, [el("text", "SYNTH before", [10, 10, 900, 40]), el("formula_number", "(3)", [820, 50, 900, 80])])]
    )
    report = _gate().check(doc, page_count=1)
    assert "orphan_formula_number" in _codes(report, "warning")
    assert report.ok


def test_v11_unbalanced_left_is_warning():
    doc = v2_doc([v2_page(0, [el("display_formula", "$$ \\left( x = 1 $$", [100, 100, 900, 200])])])
    report = _gate().check(doc, page_count=1)
    assert "latex_unbalanced" in _codes(report, "warning")
    assert report.ok


# ---------------------------------------------------------------- V12: no mutation


def test_v12_gate_does_not_modify_input():
    doc = v2_doc(
        [
            v2_page(0, [el("mystery", "SYNTH m", [0, 0, 1001, 10]), el("display_formula", "$$ \\left( $$", [1, 1, 9, 9])], vendor=False),
            v2_page(1, [el("formula_number", "(2)", [1, 1, 9, 9])], engine=None, vendor=False),
        ]
    )
    before = copy.deepcopy(doc)
    _gate().check(doc, page_count=2)
    assert doc == before


# ---------------------------------------------------------------- V13-V15: adapters and digest


def test_v13_v1_and_equivalent_v2_give_same_blocks(pdf_path: Path, asset_dir: Path):
    elements = [
        el("doc_title", "SYNTH title", [100, 40, 900, 80]),
        el("text", "SYNTH body $x$", [100, 150, 900, 200]),
        el("display_formula", "$$ x = 1 $$", [200, 220, 800, 260]),
        el("formula_number", "(1)", [820, 225, 900, 255]),
    ]
    v1 = v1_doc([v1_page(0, elements)])
    v2 = v2_doc([v2_page(0, elements, engine="ovisocr3")])
    a = _convert(OvisOcrBlockAdapter(), pdf_path, v1, asset_dir, "v1")
    b = _convert(OvisOcrBlockAdapter(), pdf_path, v2, asset_dir, "v2")
    assert _pages_json(a) == _pages_json(b)


def test_v14_v2_is_norm1000_even_for_paddle_adapter(pdf_path: Path, asset_dir: Path):
    doc = v2_doc(
        [v2_page(0, [el("text", "SYNTH norm", [100, 100, 500, 300])], engine="paddleocr-vl-1.6", image_width=800, image_height=1200)],
        engine="paddlevl",
    )
    document = _convert(PaddleVlBlockAdapter(), pdf_path, doc, asset_dir, "paddle")
    _close(_only(document, "SYNTH norm").bbox, (40.0, 60.0, 200.0, 180.0))


def test_v15_digest_is_unchanged_and_ignores_vendor_raw():
    fixture = {
        "schema": "ocr_pages",
        "version": 1,
        "engine": "ovisocr",
        "engine_version": "gate-fixture",
        "pages": [
            {
                "page_index": 0,
                "image_width": 1000,
                "image_height": 1000,
                "bbox_space": "norm1000",
                "source": "ocr",
                "elements": [{"category": "text", "content": "SYNTH digest", "bbox": [100.0, 100.0, 500.0, 200.0]}],
            }
        ],
    }
    assert ocr_pages_digest(fixture) == V1_DIGEST
    with_raw = copy.deepcopy(fixture)
    with_raw["pages"][0]["vendor_raw"] = vr(0, "ovisocr3")
    assert ocr_pages_digest(with_raw) == V1_DIGEST


# ---------------------------------------------------------------- V16-V19: Paddle converter


def _paddle_block(label: str, content: str, bbox_px: list[float]) -> dict[str, Any]:
    return {"block_label": label, "block_content": content, "block_bbox": list(bbox_px)}


def _paddle_line(pages: list[list[dict[str, Any]]], *, width: int = 800, height: int = 1200, log_id: str = "L1") -> dict:
    results = [{"prunedResult": {"width": width, "height": height, "parsing_res_list": blocks}} for blocks in pages]
    return {
        "logId": log_id,
        "result": {
            "layoutParsingResults": results,
            "dataInfo": {"pages": [{"width": width, "height": height} for _ in pages]},
        },
    }


def test_v16_paddle_pixel_bbox_is_twice_pdf_points_maps_to_norm1000():
    conv = _vendor("PaddleVlConverter")()
    line = _paddle_line([[_paddle_block("text", "SYNTH px", [200, 300, 600, 900])]])
    (page,) = conv.convert_job([line], page_map=[0], pdf_sizes_pt={0: SYNTH_PDF_PT})
    assert page.record["elements"][0]["bbox"] == pytest.approx([250.0, 250.0, 750.0, 750.0], abs=TOL)


def test_v17_paddle_drops_empty_text_keeps_empty_visual_blocks():
    conv = _vendor("PaddleVlConverter")()
    blocks = [
        _paddle_block("text", "   ", [10, 10, 100, 20]),
        _paddle_block("image", "", [10, 30, 300, 200]),
        _paddle_block("seal", "", [10, 210, 80, 260]),
        _paddle_block("text", "SYNTH kept", [10, 300, 300, 320]),
    ]
    (page,) = conv.convert_job([_paddle_line([blocks])], page_map=[0], pdf_sizes_pt={0: SYNTH_PDF_PT})
    assert [(e["category"], e["content"]) for e in page.record["elements"]] == [
        ("image", ""),
        ("seal", ""),
        ("text", "SYNTH kept"),
    ]


def test_v18_multi_line_jsonl_keeps_page_order_and_log_id_list():
    conv = _vendor("PaddleVlConverter")()
    first = _paddle_line([[_paddle_block("text", "SYNTH A", [10, 10, 100, 20])]], log_id="L1")
    second = _paddle_line([[_paddle_block("text", "SYNTH B", [10, 10, 100, 20])]], log_id="L2")
    pages = conv.convert_job([first, second], page_map=[0, 1], pdf_sizes_pt={0: SYNTH_PDF_PT, 1: SYNTH_PDF_PT})
    assert [p.record["elements"][0]["content"] for p in pages] == ["SYNTH A", "SYNTH B"]
    assert pages[0].payload["meta"]["logId"] == ["L1", "L2"]
    single = conv.convert_job([first], page_map=[0], pdf_sizes_pt={0: SYNTH_PDF_PT})
    assert single[0].payload["meta"]["logId"] == "L1"


def test_v19_non_uniform_scale_is_rejected():
    conv = _vendor("PaddleVlConverter")()
    line = _paddle_line([[_paddle_block("text", "SYNTH s", [10, 10, 100, 20])]], width=800, height=1200)
    with pytest.raises(ValueError):
        conv.convert_job([line], page_map=[0], pdf_sizes_pt={0: (400.0, 300.0)})


# ---------------------------------------------------------------- V20-V24: MinerU converter


def _mineru_dir(root: Path, items: list[dict[str, Any]], *, pages: int = 1) -> Path:
    """Synthetic MinerU result directory: content_list, content_list_v2, model, layout (norm1000 items)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "gate_content_list.json").write_text(json.dumps(items), encoding="utf-8")
    (root / "gate_content_list_v2.json").write_text(json.dumps([{} for _ in range(pages)]), encoding="utf-8")
    (root / "gate_model.json").write_text(json.dumps([{} for _ in range(pages)]), encoding="utf-8")
    layout = {
        "_backend": "vlm",
        "pdf_info": [
            {"page_size": [400, 600], "para_blocks": [{"bbox": [40, 24, 360, 48]}]} for _ in range(pages)
        ],
    }
    (root / "layout.json").write_text(json.dumps(layout), encoding="utf-8")
    return root


def _mineru_conv(root: Path, page_map: list[int]) -> Any:
    conv = _vendor("MinerUVlmConverter")()
    return conv.convert_dir(root, page_map=page_map)


def test_v20_mineru_text_level_ref_and_list(tmp_path: Path):
    items = [
        {"type": "text", "text": "SYNTH heading", "text_level": 1, "bbox": [100, 40, 900, 80], "page_idx": 0},
        {"type": "ref_text", "text": "SYNTH ref", "bbox": [100, 120, 900, 140], "page_idx": 0},
        {"type": "list", "list_items": ["SYNTH a", "SYNTH b"], "bbox": [100, 150, 900, 200], "page_idx": 0},
    ]
    (page,) = _mineru_conv(_mineru_dir(tmp_path / "m", items), [0])
    assert [(e["category"], e["content"]) for e in page.record["elements"]] == [
        ("paragraph_title", "SYNTH heading"),
        ("reference_content", "SYNTH ref"),
        ("text", "SYNTH a\nSYNTH b"),
    ]


def test_v21_mineru_equation_wrapped_once(tmp_path: Path):
    items = [
        {"type": "equation", "text": "x = 1", "bbox": [100, 40, 900, 80], "page_idx": 0},
        {"type": "interline_equation", "text": "$$ y = 2 $$", "bbox": [100, 120, 900, 160], "page_idx": 0},
    ]
    (page,) = _mineru_conv(_mineru_dir(tmp_path / "m", items), [0])
    assert [(e["category"], e["content"]) for e in page.record["elements"]] == [
        ("display_formula", "$$ x = 1 $$"),
        ("display_formula", "$$ y = 2 $$"),
    ]


def test_v22_mineru_table_caption_before_footnote_after_image_caption_after(tmp_path: Path):
    items = [
        {
            "type": "table",
            "table_caption": ["SYNTH table cap"],
            "table_body": "<table><tr><td>SYNTH</td></tr></table>",
            "table_footnote": ["SYNTH table fn"],
            "bbox": [100, 40, 900, 80],
            "page_idx": 0,
        },
        {"type": "image", "image_caption": ["SYNTH image cap"], "bbox": [100, 120, 900, 300], "page_idx": 0},
    ]
    (page,) = _mineru_conv(_mineru_dir(tmp_path / "m", items), [0])
    assert [e["category"] for e in page.record["elements"]] == [
        "figure_title",
        "table",
        "footnote",
        "image",
        "figure_title",
    ]
    assert page.record["elements"][3]["content"] == ""


def test_v23_mineru_bbox_over_1000_is_error(tmp_path: Path):
    items = [{"type": "text", "text": "SYNTH big", "bbox": [100, 40, 1001, 80], "page_idx": 0}]
    with pytest.raises(ValueError):
        _mineru_conv(_mineru_dir(tmp_path / "m", items), [0])


def test_v23_mineru_grid_mismatch_over_3_units_is_error(tmp_path: Path):
    items = [{"type": "text", "text": "SYNTH grid", "bbox": [200, 200, 900, 240], "page_idx": 0}]
    with pytest.raises(ValueError):
        _mineru_conv(_mineru_dir(tmp_path / "m", items), [0])


def test_v24_mineru_page_count_must_match_layout(tmp_path: Path):
    items = [{"type": "text", "text": "SYNTH one", "bbox": [100, 40, 900, 80], "page_idx": 0}]
    with pytest.raises(ValueError):
        _mineru_conv(_mineru_dir(tmp_path / "m", items, pages=1), [0, 1])


# The Ovis converter is checked against the runner record in the OCR repository,
# because the runner they compare with is ocr_serving.rescan.


# ---------------------------------------------------------------- V27: vendor archive


def test_v27_vendor_archive_writes_atomically_outside_raw_glob(tmp_path: Path):
    archive = _vendor("VendorArchive")
    payload = {"engine": "ovisocr3", "response": []}
    rel = archive.write(tmp_path, 7, "ovisocr3", payload)
    assert rel == "raw/vendor/p0007.ovisocr3.json"
    assert json.loads((tmp_path / rel).read_text(encoding="utf-8")) == payload
    assert list(tmp_path.rglob("*.tmp")) == []
    assert list((tmp_path / "raw").glob("p*.json")) == []


# ---------------------------------------------------------------- V28: conformance suite

#: Synthetic conformance page (norm1000 bbox in the page frame). Expected difference listed in the test.
CONFORMANCE: list[tuple[str, str, list[float]]] = [
    ("doc_title", "SYNTH conformance title", [100, 40, 900, 80]),
    ("paragraph_title", "SYNTH section one", [100, 100, 600, 130]),
    ("text", "SYNTH inline $x$ in text.", [100, 150, 900, 200]),
    ("display_formula", "$$ x = 1 $$", [200, 220, 800, 260]),
    ("formula_number", "(1)", [820, 225, 900, 255]),
    ("figure_title", "SYNTH table caption", [100, 280, 900, 295]),
    ("table", "<table><tr><td>SYNTH</td></tr></table>", [100, 300, 900, 400]),
    ("image", "", [100, 420, 500, 600]),
    ("figure_title", "SYNTH figure caption", [100, 610, 500, 630]),
    ("header", "SYNTH header", [100, 10, 900, 30]),
    ("footer", "SYNTH footer", [100, 950, 900, 980]),
    ("number", "7", [880, 990, 920, 1000]),
    ("footnote", "SYNTH footnote", [100, 880, 900, 900]),
    ("algorithm", "total = 0\nfor i in range(3):\n    total += i\n    print(total)", [100, 650, 900, 720]),
]
MINERU_EXPECTED_DIFFERENCE = "SYNTH conformance title"  # MinerU has no doc_title: text_level 1 -> paragraph_title


def _paddle_for_conformance() -> dict[str, Any]:
    blocks = []
    for label, content, box in CONFORMANCE:
        px = [box[0] * 0.8, box[1] * 1.2, box[2] * 0.8, box[3] * 1.2]  # 800x1200 px for the 400x600 pt page
        blocks.append(_paddle_block(label, content, px))
    return _paddle_line([blocks])


def _mineru_for_conformance(root: Path) -> Path:
    items = [
        {"type": "text", "text": "SYNTH conformance title", "text_level": 1, "bbox": [100, 40, 900, 80], "page_idx": 0},
        {"type": "text", "text": "SYNTH section one", "text_level": 2, "bbox": [100, 100, 600, 130], "page_idx": 0},
        {"type": "text", "text": "SYNTH inline $x$ in text.", "bbox": [100, 150, 900, 200], "page_idx": 0},
        {"type": "equation", "text": "x = 1 \\tag{1}", "bbox": [200, 220, 800, 260], "page_idx": 0},
        {
            "type": "table",
            "table_caption": ["SYNTH table caption"],
            "table_body": "<table><tr><td>SYNTH</td></tr></table>",
            "bbox": [100, 300, 900, 400],
            "page_idx": 0,
        },
        {"type": "image", "image_caption": ["SYNTH figure caption"], "bbox": [100, 420, 500, 600], "page_idx": 0},
        {"type": "header", "text": "SYNTH header", "bbox": [100, 10, 900, 30], "page_idx": 0},
        {"type": "footer", "text": "SYNTH footer", "bbox": [100, 950, 900, 980], "page_idx": 0},
        {"type": "page_number", "text": "7", "bbox": [880, 990, 920, 1000], "page_idx": 0},
        {"type": "page_footnote", "text": "SYNTH footnote", "bbox": [100, 880, 900, 900], "page_idx": 0},
        {
            "type": "algorithm",
            "code_body": "total = 0\nfor i in range(3):\n    total += i\n    print(total)",
            "bbox": [100, 650, 900, 720],
            "page_idx": 0,
        },
    ]
    return _mineru_dir(root, items)


def _block_seq(document: TmBlocksDocument) -> list[dict[str, Any]]:
    rows = []
    for page in document.pages:
        for block in page.blocks:
            rows.append(
                {
                    "kind": block.kind,
                    "heading_level": block.heading_level,
                    "text": re.sub(r"\s+", "", block.text),
                    "latex": re.sub(r"\s+", "", block.latex or ""),
                    "caption": list(block.caption),
                    "footnote": list(block.footnote),
                    "has_table": bool(block.table_html),
                    "bbox": block.bbox,
                }
            )
    return rows


def test_v28_conformance_page_same_blocks_from_mineru_and_paddle(tmp_path: Path, pdf_path: Path, asset_dir: Path):
    """MinerU/Paddle-only conformance. The OvisOCR3 reference is checked in
    ocr_serving/tests/acceptance/mig13b1_ovis (test_v28_*). MinerU is the reference here; Paddle must match it."""
    entry_dir = tmp_path / "book"
    entry_dir.mkdir()
    archive = _vendor("VendorArchive")
    paddle_conv = _vendor("PaddleVlConverter")()
    mineru_conv = _vendor("MinerUVlmConverter")()

    p_page = paddle_conv.convert_job([_paddle_for_conformance()], page_map=[0], pdf_sizes_pt={0: SYNTH_PDF_PT})[0]
    m_page = mineru_conv.convert_dir(_mineru_for_conformance(tmp_path / "mineru"), page_map=[0])[0]
    sequences = {}
    for name, page in (("paddle", p_page), ("mineru", m_page)):
        record = dict(page.record)
        record["vendor_raw"] = archive.write(entry_dir, 0, record["engine"], page.payload)
        doc = v2_doc([record], engine="ovisocr")
        report = _gate(strict=True).check(doc, page_count=1, entry_dir=entry_dir)
        assert report.ok, f"{name}: {[i.code for i in report.issues]}"
        document = _convert(OvisOcrBlockAdapter(), pdf_path, doc, asset_dir, name)
        sequences[name] = _block_seq(document)
    reference = sequences["mineru"]
    assert {row["kind"] for row in reference} >= {"heading", "text", "equation", "table", "image", "furniture", "code"}
    for name in ("paddle",):
        seq = sequences[name]
        assert len(seq) == len(reference), name
        for mine, ref in zip(seq, reference):
            assert mine["kind"] == ref["kind"], name
            if ref["text"] != MINERU_EXPECTED_DIFFERENCE.replace(" ", ""):
                assert mine["heading_level"] == ref["heading_level"], name
            assert mine["text"] == ref["text"], name
            assert mine["latex"] == ref["latex"], name
            assert mine["caption"] == ref["caption"], name
            assert mine["footnote"] == ref["footnote"], name
            assert mine["has_table"] == ref["has_table"], name
            if ref["bbox"] is not None:
                assert mine["bbox"] == pytest.approx(ref["bbox"], abs=0.7), name


# ---------------------------------------------------------------- V29-V30: engine configuration


def test_v29_engine_order_from_file_with_fallbacks(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(ENV_FILE, str(tmp_path / "absent.json"))
    assert OcrAdapterRegistry.engine_order() == ("ovisocr", "paddlevl", "mineru")
    cfg = tmp_path / "ocr_engines.json"
    monkeypatch.setenv(ENV_FILE, str(cfg))
    cfg.write_text(json.dumps({"version": 1, "cache_preference": ["mineru", "ovisocr"]}), encoding="utf-8")
    assert OcrAdapterRegistry.engine_order() == ("mineru", "ovisocr", "paddlevl")
    cfg.write_text(json.dumps({"version": 1, "cache_preference": ["mineru", "bogus", "ovisocr"]}), encoding="utf-8")
    _touch_later(cfg)
    assert OcrAdapterRegistry.engine_order() == ("mineru", "ovisocr", "paddlevl")
    cfg.write_text("{not json", encoding="utf-8")
    _touch_later(cfg)
    assert OcrAdapterRegistry.engine_order() == ("ovisocr", "paddlevl", "mineru")


def test_v30_ocr_chain_defaults_and_validation(tmp_path: Path, monkeypatch):
    engine_config = _mod("deeptutor.services.rag.tm_blocks.engine_config")
    monkeypatch.setenv(ENV_FILE, str(tmp_path / "absent.json"))
    settings = engine_config.OcrEngineSettings.load()
    assert list(settings.ocr_chain) == ["ovisocr3", "mineru-vlm", "manual"]
    assert list(settings.cache_preference) == ["ovisocr", "paddlevl", "mineru"]
    assert settings.substitutes["mineru-vlm"]["use"] == "paddleocr-vl-1.6"
    assert set(settings.substitutes["mineru-vlm"]["on"]) == {"auth_failed", "unavailable"}
    engine_config.OcrEngineSettings.validate_chain(list(settings.ocr_chain))
    for bad in (["manual", "ovisocr3"], ["ovisocr3", "ovisocr3"], ["ovisocr3", "nonsense"]):
        with pytest.raises(ValueError):
            engine_config.OcrEngineSettings.validate_chain(bad)


# ---------------------------------------------------------------- V31: visual asset units


def _visual_parsed(asset_dir: Path, engine: str, png: Path) -> SimpleNamespace:
    block = {"type": "image", "img_path": str(png), "bbox": [100, 100, 500, 500], "page_idx": 0, "caption": "SYNTH cap"}
    return SimpleNamespace(
        blocks=[block],
        asset_dir=asset_dir,
        engine=engine,
        markdown="",
        parser_signature="gate-visual",
        source_hash="c" * 64,
    )


def test_v31_visual_bbox_units(pdf_path: Path, asset_dir: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(visual_assets, "_visual_assets_referenced_blocks_only", lambda: True)
    png = asset_dir / "fig.png"
    png.write_bytes(_png())
    (cand,) = visual_assets.collect_visual_assets(_visual_parsed(asset_dir, "mineru", png), pdf_path, pdf_path.parent.parent)
    assert cand.record["bbox"] == pytest.approx([40.0, 60.0, 200.0, 300.0], abs=TOL)
    assert cand.record["bbox_space"] == "pdf_pt"

    md = tmp_path / "book.md"
    md.write_text("SYNTH markdown source\n", encoding="utf-8")
    (cand,) = visual_assets.collect_visual_assets(_visual_parsed(asset_dir, "mineru", png), md, tmp_path)
    assert cand.record["bbox"] == pytest.approx([100.0, 100.0, 500.0, 500.0], abs=TOL)
    assert cand.record["bbox_space"] == "norm1000"

    (cand,) = visual_assets.collect_visual_assets(_visual_parsed(asset_dir, "ovisocr", png), pdf_path, pdf_path.parent.parent)
    assert cand.record["bbox"] is None
    assert cand.record["bbox_space"] is None


# ---------------------------------------------------------------- V32: CLI


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "HTTP_PROXY": "http://127.0.0.1:9",
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "NO_PROXY": "127.0.0.1,localhost",
            "PYTHONPATH": str(DT_ROOT),
        }
    )
    return subprocess.run(
        [sys.executable, "-m", "scripts.rescan.vendors", *args],
        cwd=DT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_v32_cli_gate_exit_codes_and_json(tmp_path: Path):
    good = tmp_path / "good.json"
    good.write_text(
        json.dumps(v1_doc([v1_page(0, [el("text", "SYNTH clean", [100, 100, 900, 200])])])), encoding="utf-8"
    )
    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(v2_doc([v2_page(0, [el("text", "SYNTH bad", [0, 0, 1001, 10])])])), encoding="utf-8"
    )
    result = _run_cli("gate", str(good), "--page-count", "1")
    assert result.returncode == 0, result.stderr
    result = _run_cli("gate", str(bad))
    assert result.returncode == 1, result.stderr
    result = _run_cli("gate", str(bad), "--json")
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["ok"] is False
    result = _run_cli("gate", str(tmp_path / "missing.json"))
    assert result.returncode == 2
