"""Archiving raw OCR vendor responses."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib
from typing import Any

import pytest


def _mod(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: module {name} ({exc})")


def test_v25_archive_path_and_regex_pinned() -> None:
    archive = _mod("scripts.rescan.vendors.archive").VendorArchive
    pages = _mod("deeptutor.services.rag.tm_blocks.page_elements")
    assert archive.rel_path(677, "mineru-vlm") == "raw/vendor/p0677.mineru-vlm.json"
    assert archive.rel_path(171, "paddleocr-vl-1.6") == "raw/vendor/p0171.paddleocr-vl-1.6.json"
    assert {"mineru-vlm", "paddleocr-vl-1.6"} <= set(pages.VENDOR_ENGINES)
    assert pages.VENDOR_RAW_RE.match("raw/vendor/p0677.mineru-vlm.json")
    assert not pages.VENDOR_RAW_RE.match("raw/vendor/p0677.mineru-vlm.json.sha256")
