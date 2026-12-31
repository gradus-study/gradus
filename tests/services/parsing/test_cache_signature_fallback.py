# MIT-licensed project file (not derived from DeepTutor sources).
"""Newest same-engine entry fallback in the parse-cache lookup."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.parsing.service import ParseService
from deeptutor.services.parsing.types import ParserError
from deeptutor.services.rag.pipelines.library_search.document_parsing import (
    LibraryDocumentParser,
    ParseCacheMiss,
)
from scripts import import_ocr_cache as importer
from tests._support.pdf_fixtures import PDFBuilder


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))


def _pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    builder = PDFBuilder()
    builder.add_page(width=595, height=842)
    builder.write(path)
    return path


def _entry(
    root: Path, pdf: Path, signature: str, engine: str, created_at: str, text="SYNTH OLD"
) -> Path:
    target = cache.signature_dir(root, cache.source_hash_from_path(pdf), signature)
    target.mkdir(parents=True)
    (target / "doc.md").write_text(text, encoding="utf-8")
    (target / "manifest.json").write_text(
        json.dumps({"engine": engine, "signature": signature, "created_at": created_at}),
        encoding="utf-8",
    )
    return target


def test_a_old_entry_is_used_without_live_parse_and_warns(tmp_path, caplog):
    pdf = _pdf(tmp_path / "a.pdf")
    root = tmp_path / "cache"
    old = _entry(root, pdf, "oldsig0000000000", "text_only", "2026-01-01T00:00:00Z")
    with caplog.at_level(logging.WARNING):
        parsed = ParseService(cache_root=root).parse(pdf, engine="text_only")
    assert parsed.parser_signature == "oldsig0000000000"
    assert parsed.markdown == "SYNTH OLD"
    assert "oldsig0000000000" in caplog.text
    assert (old / "manifest.json").is_file()


def test_b_newest_of_two_old_entries(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    root = tmp_path / "cache"
    _entry(root, pdf, "aaaa000000000000", "mineru", "2026-01-01T00:00:00Z")
    new = _entry(root, pdf, "bbbb000000000000", "mineru", "2026-03-01T00:00:00Z")
    _entry(root, pdf, "cccc000000000000", "mineru", "2026-02-01T00:00:00Z")
    found = cache.lookup_with_fallback(
        root, cache.source_hash_from_path(pdf), "zzzz000000000000", "mineru"
    )
    assert found == new
    tie = _entry(root, pdf, "dddd000000000000", "mineru", "2026-03-01T00:00:00Z")
    assert (
        cache.lookup_with_fallback(
            root, cache.source_hash_from_path(pdf), "zzzz000000000000", "mineru"
        )
        == tie
    )


def test_c_other_engine_entry_is_not_used(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    root = tmp_path / "cache"
    _entry(root, pdf, "aaaa000000000000", "ovisocr", "2026-01-01T00:00:00Z")
    _entry(root, pdf, "bbbb000000000000", "mineru", "2026-01-01T00:00:00Z").joinpath(
        "manifest.json"
    ).unlink()
    h = cache.source_hash_from_path(pdf)
    assert cache.lookup_with_fallback(root, h, "zzzz000000000000", "mineru") is None


def test_d_non_default_ovisocr_import_found_with_default_config(tmp_path, caplog):
    kb = tmp_path / "kb"
    pdf = _pdf(kb / "raw" / "s.pdf")
    root = tmp_path / "cache"
    payload = {
        "schema": "ocr_pages",
        "version": 1,
        "engine": "ovisocr",
        "pages": [
            {
                "page_index": 0,
                "bbox_space": "norm1000",
                "elements": [
                    {"category": "text", "content": "SYNTH FOUND", "bbox": [1, 1, 500, 100]}
                ],
            }
        ],
    }
    src = tmp_path / "o.json"
    src.write_text(json.dumps(payload), encoding="utf-8")
    assert importer.import_ocr_cache(pdf, src, root, signature="custom-sig")["status"] == "imported"

    class Stub:
        def active_engine(self):
            return ""

    pipeline = LibraryDocumentParser(str(kb), cache_root=root, parse_service=Stub())
    with caplog.at_level(logging.WARNING):
        pages = pipeline._load_mineru_pages(pdf, kb, "ovisocr")
    assert any("SYNTH FOUND" in page.text for page in pages)
    assert pipeline._parse_records["s.pdf"]["parser_signature"] == "custom-sig"
    assert "custom-sig" in caplog.text
    with pytest.raises(ParseCacheMiss):
        pipeline._load_mineru_pages(pdf, kb, "paddlevl")


def test_e_exact_hit_beats_newer_non_exact(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    root = tmp_path / "cache"
    exact = _entry(root, pdf, "exact00000000000", "mineru", "2026-01-01T00:00:00Z")
    _entry(root, pdf, "newer00000000000", "mineru", "2026-09-01T00:00:00Z")
    h = cache.source_hash_from_path(pdf)
    assert cache.lookup_with_fallback(root, h, "exact00000000000", "mineru") == exact


def test_fallback_hit_is_never_unlinked_when_invalid(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    root = tmp_path / "cache"
    old = _entry(root, pdf, "oldsig0000000000", "mineru", "2026-01-01T00:00:00Z", text="")
    service = ParseService(cache_root=root)
    with pytest.raises(ParserError, match="engine is cache-only"):
        service.parse(
            pdf, engine="mineru"
        )  # empty entry -> falls through to live parse, which fails here
    assert (old / "manifest.json").is_file()
