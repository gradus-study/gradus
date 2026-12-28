"""Regression tests for the vendor gate, page element constants, engine config and visual units."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import pytest

from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate
from deeptutor.services.rag.tm_blocks.engine_config import OcrEngineSettings
from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry
from deeptutor.services.rag.tm_blocks.page_elements import VENDOR_RAW_RE, vendor_raw_relpath


def _codes(report, severity=None):
    return {i.code for i in report.issues if severity is None or i.severity == severity}


def _v1(engine, pages):
    return {"schema": "ocr_pages", "version": 1, "engine": engine, "engine_version": "t", "pages": pages}


@pytest.mark.parametrize("category", [["text"], {"a": 1}, 5, None])
def test_non_string_category_is_reported_not_raised(category):
    doc = _v1(
        "ovisocr",
        [{"page_index": 0, "bbox_space": "norm1000", "elements": [{"category": category, "content": ""}]}],
    )
    report = ConsistencyGate().check(doc)
    assert "category" in _codes(report, "error")
    assert "empty_content" in _codes(report, "error")


def test_v1_paddle_pixel_default_is_not_a_range_error():
    page = {
        "page_index": 0,
        "image_width": 1654,
        "image_height": 2339,
        "elements": [{"category": "text", "content": "SYNTH", "bbox": [100, 1500, 900, 1600]}],
    }
    report = ConsistencyGate().check(_v1("paddlevl", [page]), page_count=1)
    assert report.ok, [i.code for i in report.issues]
    assert "legacy_pixel" in _codes(report, "warning")
    # the same boxes in an Ovis (norm1000 default) document are out of range
    assert "bbox_range" in _codes(ConsistencyGate().check(_v1("ovisocr", [page]), page_count=1), "error")


def test_duplicate_page_index_is_an_error_without_page_count():
    page = {"page_index": 3, "bbox_space": "norm1000", "elements": []}
    report = ConsistencyGate().check(_v1("ovisocr", [page, dict(page)]))
    assert "page_index_duplicate" in _codes(report, "error")
    assert not report.ok


@pytest.mark.parametrize(
    "raw",
    [
        "raw/vendor/p0001.ovisocr3.json\n",
        "raw/vendor/p٠٠٠١.ovisocr3.json",
    ],
)
def test_vendor_raw_pattern_is_strict(raw):
    assert VENDOR_RAW_RE.match(raw) is None


def test_vendor_raw_relpath_validates_engine_and_page():
    assert vendor_raw_relpath(7, "ovisocr3") == "raw/vendor/p0007.ovisocr3.json"
    for engine in ("../x", "Ovis", "a/b", "", "x\n"):
        with pytest.raises(ValueError):
            vendor_raw_relpath(1, engine)
    with pytest.raises(ValueError):
        vendor_raw_relpath(-1, "ovisocr3")


def test_substitutes_are_copies(tmp_path: Path):
    settings = OcrEngineSettings.load(tmp_path / "absent.json")
    settings.substitutes["mineru-vlm"]["use"] = "changed"
    settings.substitutes.clear()
    assert OcrEngineSettings.load(tmp_path / "absent.json").substitutes["mineru-vlm"]["use"] == "paddleocr-vl-1.6"
    assert isinstance(settings.cache_preference, tuple)


def test_unknown_engine_is_dropped_and_warned_once_concurrently(tmp_path: Path, monkeypatch, caplog):
    cfg = tmp_path / "ocr_engines.json"
    cfg.write_text(
        json.dumps({"version": 1, "cache_preference": ["unknown-ocr", "mineru"]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(cfg))
    monkeypatch.setattr(OcrAdapterRegistry, "_warned_unknown", set())

    expected_order = ("mineru", "ovisocr", "paddlevl")
    assert OcrAdapterRegistry.engine_order() == expected_order

    worker_count = 4
    barrier = threading.Barrier(worker_count)

    def get_engine_order():
        barrier.wait()
        return OcrAdapterRegistry.engine_order()

    with ThreadPoolExecutor(max_workers=worker_count) as workers:
        orders = list(workers.map(lambda _: get_engine_order(), range(worker_count)))

    assert orders == [expected_order] * worker_count
    assert all("unknown-ocr" not in order for order in orders)
    assert all(set(order) == {"ovisocr", "paddlevl", "mineru"} for order in orders)
    warnings = [
        record.getMessage()
        for record in caplog.records
        if "Unknown engine 'unknown-ocr' in cache_preference ignored" == record.getMessage()
    ]
    assert warnings == ["Unknown engine 'unknown-ocr' in cache_preference ignored"]


def test_engine_config_file_override(tmp_path: Path):
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"version": 1, "cache_preference": ["mineru"]}), encoding="utf-8")
    assert OcrEngineSettings.load(cfg).cache_preference == ("mineru",)
