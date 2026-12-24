"""Regression tests for the vendor converters and the CLI (synthetic data only).

The OvisOCR3 converter and its test are in gradus-ocr (``tests/rescan/test_ovis_converter.py`` there), so the
occupied ``--out`` check here uses ``convert mineru``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.rescan.vendors import MinerUVlmConverter

DT_ROOT = Path(__file__).resolve().parents[3]


def _mineru_dir(root: Path, items, *, page_size=(400, 600), pages=1) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "t_content_list.json").write_text(json.dumps(items), encoding="utf-8")
    (root / "t_content_list_v2.json").write_text(json.dumps([{}] * pages), encoding="utf-8")
    (root / "t_model.json").write_text(json.dumps([{}] * pages), encoding="utf-8")
    info = [{"page_size": list(page_size), "para_blocks": [{"bbox": [40, 24, 360, 48]}]} for _ in range(pages)]
    (root / "layout.json").write_text(json.dumps({"pdf_info": info}), encoding="utf-8")
    return root


def _item(**extra):
    return {"type": "text", "text": "SYNTH", "bbox": [100, 40, 900, 80], "page_idx": 0, **extra}


def test_mineru_page_idx_outside_layout_is_error(tmp_path):
    root = _mineru_dir(tmp_path / "m", [_item(), _item(page_idx=1)])
    with pytest.raises(ValueError):
        MinerUVlmConverter().convert_dir(root, page_map=[0])
    root = _mineru_dir(tmp_path / "n", [_item(page_idx=-1)])
    with pytest.raises(ValueError):
        MinerUVlmConverter().convert_dir(root, page_map=[0])


@pytest.mark.parametrize("box", [[1, 2, 3, 4, 5, 6, 7, 8], [1, 2, 3], [1, 2, "x", 4], []])
def test_mineru_non_quad_bbox_is_error(tmp_path, box):
    root = _mineru_dir(tmp_path / "m", [_item(bbox=box)])
    with pytest.raises(ValueError):
        MinerUVlmConverter().convert_dir(root, page_map=[0])


def test_mineru_zero_page_size_is_value_error(tmp_path):
    root = _mineru_dir(tmp_path / "m", [_item()], page_size=(0, 600))
    with pytest.raises(ValueError):
        MinerUVlmConverter().convert_dir(root, page_map=[0])


def _cli(*args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(DT_ROOT))
    return subprocess.run(
        [sys.executable, "-m", "scripts.rescan.vendors", *args],
        cwd=DT_ROOT, env=env, capture_output=True, text=True, timeout=180,
    )


def test_cli_has_no_ovis_converter():
    done = _cli("convert", "ovis", "--help")
    assert done.returncode == 2


def test_cli_refuses_occupied_out_and_duplicate_page_map(tmp_path):
    root = _mineru_dir(tmp_path / "m", [_item()])
    out = tmp_path / "out"
    args = ("convert", "mineru", "--result-dir", str(root), "--out", str(out))
    first = _cli(*args)
    assert first.returncode == 0, first.stderr
    assert (out / "ocr_pages.json").is_file()
    again = _cli(*args)
    assert again.returncode == 2
    assert not list(out.rglob("*.tmp"))
    result = tmp_path / "job.jsonl"
    result.write_text("{}", encoding="utf-8")
    dup = _cli("convert", "paddle", "--result", str(result), "--page-map", "1,1")
    assert dup.returncode == 2


def test_cli_bad_vendor_input_exits_2(tmp_path):
    result = tmp_path / "job.jsonl"
    result.write_text(json.dumps({"result": {"layoutParsingResults": [], "dataInfo": {"pages": []}}, "logId": 1}), encoding="utf-8")
    assert _cli("convert", "paddle", "--result", str(result), "--page-map", "0").returncode == 2
    result.write_text("[1]", encoding="utf-8")  # a list where an object is expected: TypeError/AttributeError
    assert _cli("convert", "paddle", "--result", str(result)).returncode == 2
