"""Parse-cache import with WebP pre-crop (MIT project test; synthetic data only).

Assumptions about APIs:
- ``OcrImageCropper.crop`` keeps its signature; it writes ``.webp`` and returns the file name.
- ``OvisOcrBlockAdapter.version`` and ``PaddleVlBlockAdapter.version`` are the strings "3".
- ``import_ocr_cache.import_ocr_cache(...)`` result and manifest.json gain the keys
  ``tm_blocks_count`` (number of tm_blocks blocks) and ``tm_crop_count`` (number of crop files).
- The tm_blocks cache file is ``<root>/tm_blocks/<digest>/<signature>/ovisocr@3*.json``.
- Crops for an imported entry live in ``<entry>/tm_crops/<adapter>@<version>/``.
- The rescan manifest schema is ``{"schema": "rescan_manifest", "version": 1, "entries": [...]}``
  with ``entries[i].sha256`` and ``entries[i].source_path`` (relative to the source root, as in
  ``parser_bench/rescan/full/rescan_manifest.json``). Work books are named
  ``<work>/<sha256[:16]>/`` (``scripts/rescan/runner.py`` ``sha16``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.tm_blocks.adapters import AdapterSource
from deeptutor.services.rag.tm_blocks.ocr_adapters import (
    OcrImageCropper,
    OvisOcrBlockAdapter,
    PaddleVlBlockAdapter,
)
from scripts import import_ocr_cache as importer
from tests._support.pdf_fixtures import PDFBuilder

WEBP_MAGIC = (b"RIFF", b"WEBP")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))


def _pdf(path: Path, pages: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    builder = PDFBuilder()
    for _ in range(pages):
        builder.add_page(width=595, height=842)
    builder.write(path)
    return path


def _visual_payload() -> dict:
    """One figure (image), one table, one display formula with and without crop bbox."""
    return {
        "schema": "ocr_pages",
        "version": 1,
        "engine": "ovisocr",
        "engine_version": "t",
        "pages": [
            {
                "page_index": 0,
                "image_width": 1000,
                "image_height": 1000,
                "bbox_space": "norm1000",
                "elements": [
                    {"category": "text", "content": "SYNTH A", "bbox": [1, 1, 500, 60]},
                    {"category": "image", "content": "", "bbox": [100, 100, 500, 300]},
                    {
                        "category": "figure_title",
                        "content": "Figure 1 synth",
                        "bbox": [100, 310, 500, 340],
                    },
                    {
                        "category": "table",
                        "content": "<table><tr><td>1</td></tr></table>",
                        "bbox": [100, 400, 500, 600],
                    },
                    {"category": "display_formula", "content": "x^2", "bbox": [100, 650, 500, 700]},
                ],
            }
        ],
    }


def _write_json(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _is_webp(path: Path) -> bool:
    data = path.read_bytes()
    return len(data) >= 12 and data[:4] == WEBP_MAGIC[0] and data[8:12] == WEBP_MAGIC[1]


# ---------------------------------------------------------------- cropper


def test_cropper_writes_webp_with_expected_names(tmp_path):
    pdf_path = _pdf(tmp_path / "s.pdf")
    asset_dir = tmp_path / "crops"
    cropper = OcrImageCropper(pdf_path, asset_dir)
    figure = cropper.crop(0, 1, (50.0, 50.0, 300.0, 200.0))
    formula = cropper.crop(0, 1, (50.0, 220.0, 300.0, 260.0), prefix="f")
    assert figure == "p000_01.webp"
    assert formula == "p000_f01.webp"
    assert _is_webp(asset_dir / "p000_01.webp")
    assert _is_webp(asset_dir / "p000_f01.webp")


def test_cropper_leaves_no_png_and_no_temp_files(tmp_path):
    pdf_path = _pdf(tmp_path / "s.pdf")
    asset_dir = tmp_path / "crops"
    OcrImageCropper(pdf_path, asset_dir).crop(0, 1, (50.0, 50.0, 300.0, 200.0))
    names = sorted(p.name for p in asset_dir.iterdir())
    assert names == ["p000_01.webp"], names
    assert not any(name.endswith(".png") or name.startswith(".") for name in names)


def test_cropper_skips_sub_point_bbox(tmp_path):
    pdf_path = _pdf(tmp_path / "s.pdf")
    asset_dir = tmp_path / "crops"
    assert OcrImageCropper(pdf_path, asset_dir).crop(0, 1, (10.0, 10.0, 10.5, 90.0)) is None
    assert not asset_dir.exists() or not any(asset_dir.iterdir())


# ---------------------------------------------------------------- adapter versions


def test_ovis_and_paddle_adapter_versions_are_3():
    assert OvisOcrBlockAdapter.version == "3"
    assert PaddleVlBlockAdapter.version == "3"


# ---------------------------------------------------------------- import with tm_blocks


def test_force_import_builds_tm_blocks_and_webp_crops(tmp_path, capsys):
    pdf = _pdf(tmp_path / "a.pdf")
    pages = _write_json(tmp_path / "ocr.json", _visual_payload())
    root = tmp_path / "cache"
    manifest_in = _write_json(
        tmp_path / "batch.json",
        [{"name": "synth", "source_pdf": str(pdf), "ocr_pages": str(pages)}],
    )
    code = importer.main(["--manifest", str(manifest_in), "--cache-root", str(root), "--force"])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    book = report["books"][0]
    assert book["status"] == "imported"
    assert book["tm_blocks_count"] > 0
    assert book["tm_crop_count"] >= 2

    entry = Path(book["cache_dir"])
    assert (entry / "ocr_pages.json").is_file()
    manifest = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["tm_blocks_count"] == book["tm_blocks_count"]
    assert manifest["tm_crop_count"] == book["tm_crop_count"]

    tm_blocks = list((root / "tm_blocks").rglob("ovisocr@3*.json"))
    assert len(tm_blocks) == 1, tm_blocks

    crops_dir = entry / "tm_crops" / "ovisocr@3"
    webp = sorted(p.name for p in crops_dir.glob("*.webp"))
    assert "p000_01.webp" in webp  # figure
    assert "p000_02.webp" in webp  # table
    assert all(_is_webp(crops_dir / name) for name in webp)
    assert not list(crops_dir.glob("*.png"))


# ---------------------------------------------------------------- formula crop policy


def _convert_visual(tmp_path: Path, elements: list[dict]):
    pdf_path = _pdf(tmp_path / "s.pdf")
    payload = _visual_payload()
    payload["pages"][0]["elements"] = elements
    asset_dir = tmp_path / "crops"
    parsed = SimpleNamespace(
        ocr_pages=payload,
        asset_dir=asset_dir,
        parser_signature="sig",
        engine="ovisocr",
    )
    source = AdapterSource(
        path=pdf_path,
        kb_dir=tmp_path,
        document_key="s.pdf",
        source_digest="0" * 64,
        parsed=parsed,
    )
    OvisOcrBlockAdapter().convert(source)
    return sorted(p.name for p in asset_dir.iterdir()) if asset_dir.exists() else []


def test_formula_without_crop_bbox_gets_no_crop(tmp_path):
    names = _convert_visual(
        tmp_path,
        [{"category": "display_formula", "content": "x^2", "bbox": [100, 100, 500, 200]}],
    )
    assert not [n for n in names if "_f" in n]


def test_formula_with_crop_bbox_gets_formula_crop(tmp_path):
    names = _convert_visual(
        tmp_path,
        [
            {
                "category": "display_formula",
                "content": "x^2",
                "bbox": [100, 100, 500, 200],
                "crop": {"bbox": [100, 100, 500, 200]},
            }
        ],
    )
    assert "p000_f01.webp" in names
