# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest

from deeptutor.services.parsing.types import ParsedDocument
from deeptutor.services.rag.source_pages import source_digest
from deeptutor.services.rag.source_visuals import page_image, retrieve_visual, source_state
from deeptutor.services.rag.tm_blocks.visuals import (
    TmVisualAssetCandidateFactory,
    TmVisualAssetPublisher,
)
from deeptutor.services.rag.visual_assets import VisualAssetStore
from deeptutor.services.rag.visual_coverage import coverage_overview, record_coverage
from tests._support.pdf_fixtures import PDFBuilder
from tests._support.visuals import visual_block


@pytest.fixture
def textbook(tmp_path):
    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "textbook.pdf"
    pdf = PDFBuilder()
    images = tmp_path / "parse" / "images"
    images.mkdir(parents=True)
    blocks = []
    for i in range(100):
        path = images / f"figure-{i:03d}.png"
        picture = Image.new("RGB", (512, 320), "white")
        draw = ImageDraw.Draw(picture)
        for n in range(20):
            draw.text(
                (20 + (n % 4) * 120, 20 + (n // 4) * 55), f"{i}:{n} / 12 mm", fill=(i, 30, 70)
            )
        picture.save(path)
        page = pdf.add_page()
        page.text((50, 50), f"Figure 1.{i}: Distinct explanation for source {i}")
        page.image((50, 80, 562, 400), filename=str(path))
        blocks.append(
            {
                "type": "image",
                "img_path": str(path),
                "page_idx": i,
                "image_caption": [f"Figure 1.{i}"],
                "section": f"Chapter {i // 25}",
                "text": f"Distinct explanation for source {i}",
                "group_id": f"panel-{i}",
            }
        )
    page = pdf.add_page()
    page.text((50, 50), "Figure 2.5: vector relationship A -> B, distance 12 mm")
    page.line((60, 90), (240, 90))
    page.text((60, 80), "A")
    page.text((240, 80), "B")
    page = pdf.add_page()
    page.text((50, 50), "Table 3.2: measured values")
    page.text((50, 80), "Header: mass (kg) | speed (m/s)")
    page.text((50, 100), "Row A: 2 | 12; note: measured at 20 C")
    table = images / "table.png"
    Image.new("RGB", (14, 11), (80, 120, 60)).save(table)
    page.image((50, 120, 64, 131), filename=str(table))
    blocks.append(
        {
            "type": "table",
            "img_path": str(table),
            "page_idx": 101,
            "table_caption": ["Table 3.2"],
            "table_body": "<table><tr><th>mass (kg)</th><th>speed (m/s)</th></tr><tr><td>2</td><td>12</td></tr></table>",
            "table_footnote": ["Measured at 20 C"],
        }
    )
    page = pdf.add_page()
    page.text((50, 50), "Figure 4.1: (a) first panel; (b) second panel")
    page.rectangle((50, 80, 200, 200))
    page.circle((300, 140), 60)
    pdf.write(source)

    parsed = ParsedDocument(
        markdown="Textbook",
        blocks=blocks,
        asset_dir=images,
        parser_signature="synthetic-v1",
        engine="synthetic",
    )
    visual_blocks = [
        visual_block(
            source,
            images / f"figure-{i:03d}.png",
            block_id=f"figure-{i}",
            block_order=i,
            page_index=i,
            caption=f"Figure 1.{i}",
            page_context=f"Distinct explanation for source {i}",
            source_hash=source_digest(source),
            parser_signature="synthetic-v1",
        )
        for i in range(100)
    ]
    visual_blocks.append(
        visual_block(
            source,
            table,
            block_id="table-1",
            block_order=0,
            kind="table",
            page_index=101,
            caption="Table 3.2",
            page_context="Measured at 20 C",
            table_html="<table><tr><th>mass (kg)</th><th>speed (m/s)</th></tr><tr><td>2</td><td>12</td></tr></table>",
            source_hash=source_digest(source),
            parser_signature="synthetic-v1",
        )
    )
    factory = TmVisualAssetCandidateFactory()
    candidates = [
        candidate
        for block in visual_blocks
        if (candidate := factory.candidate(block, kb_dir=kb)) is not None
    ]
    VisualAssetStore(kb).publish(candidates)
    record_coverage(parsed, source, kb, candidates)
    return kb, source, parsed, candidates


def test_complete_retention_exact_early_middle_late_and_cross_language(textbook):
    kb, source, parsed, candidates = textbook
    assert len(candidates) == 101
    for number in (0, 50, 99):
        evidence = retrieve_visual(kb, "kb", source_path=source.name, query=f"请解释图1.{number}")
        assert not evidence.error
        record, pixels = evidence.images[0]
        assert record["asset_id"] == candidates[number].record["asset_id"]
        assert pixels == candidates[number].data
        assert f"source {number}" in evidence.content
        assert "source_document_id" in evidence.sources[0]
        assert "/files/textbook.pdf" in evidence.sources[0]["url"]
        assert evidence.sources[0]["url"].endswith(f"#page={number + 1}")
    overview = coverage_overview(kb, source_path=source.name, offset=100, limit=20)
    assert overview["total_assets"] == 101
    assert len(overview["assets"]) == 1
    assert overview["documents"][0]["retained_count"] == 101
    assert not overview["documents"][0]["whole_document_verified"]


def test_table_headers_units_notes_and_reference_type_are_preserved(textbook):
    kb, source, _, _ = textbook
    evidence = retrieve_visual(kb, "kb", source_path=source.name, figure="表3.2")
    assert not evidence.error
    assert "<th>mass (kg)</th>" in evidence.content
    assert "<td>12</td>" in evidence.content
    assert "Measured at 20 C" in evidence.content
    assert evidence.images[0][0]["page_number"] == 102
    wrong_kind = retrieve_visual(kb, "kb", source_path=source.name, figure="Figure 3.2")
    assert wrong_kind.error == "not_found"
    assert not wrong_kind.images


def test_multi_panel_block_selects_the_complete_original_page(textbook):
    kb, source, parsed, _ = textbook
    combined_figure = visual_block(
        source,
        parsed.asset_dir / "figure-000.png",
        block_id="combined-panel-figure",
        block_order=0,
        page_index=102,
        caption="Figure 4.1",
        source_hash=source_digest(source),
        parser_signature="panels",
    )
    [record] = TmVisualAssetPublisher(kb).publish([combined_figure])
    evidence = retrieve_visual(kb, "kb", source_path=source.name, page=record["page_number"])
    assert not evidence.error
    assert evidence.sources[0]["page"] == 103
    assert evidence.images[0][0]["kind"] == "source_page"


def test_vector_and_sparse_caption_resolve_original_page_without_cloud(textbook):
    kb, source, _, _ = textbook
    evidence = retrieve_visual(kb, "kb", source_path=source.name, figure="图2.5")
    assert not evidence.error
    assert evidence.images[0][0]["kind"] == "source_page"
    assert evidence.sources[0]["page"] == 101
    assert "distance 12 mm" in evidence.content
    assert evidence.model_message()["content"][1]["type"] == "image_url"
    crop = retrieve_visual(kb, "kb", source_path=source.name, page=101, region=[0, 0, 0.6, 0.3])
    assert not crop.error
    assert crop.images[0][0]["render_scale"] == 4
    assert "A -> B" in crop.content
    assert "region=" in crop.sources[0]["visual_asset_url"]
    assert crop.images[0][1] != evidence.images[0][1]


def test_same_label_in_two_sources_never_silently_substitutes(textbook):
    kb, source, parsed, candidates = textbook
    other = source.with_name("other.pdf")
    other.write_bytes(source.read_bytes())
    second_blocks = [
        visual_block(
            other,
            candidate.path,
            block_id=candidate.record["block_id"],
            block_order=candidate.record["block_order"],
            kind=candidate.record["kind"],
            page_index=candidate.record["page_index"],
            caption=candidate.record["caption"],
            page_context=candidate.record["context"],
            table_html=candidate.record["table_html"],
            source_hash=source_digest(other),
            parser_signature="synthetic-v1",
            parser_engine=candidate.record["parser_engine"],
        )
        for candidate in candidates[:100]
    ]
    factory = TmVisualAssetCandidateFactory()
    second = [
        candidate
        for block in second_blocks
        if (candidate := factory.candidate(block, kb_dir=kb)) is not None
    ]
    VisualAssetStore(kb).publish(second)
    ambiguous = retrieve_visual(kb, "kb", query="Explain Figure 1.99")
    assert ambiguous.error == "ambiguous_reference"
    assert not ambiguous.images
    assert "other.pdf" in ambiguous.content and "textbook.pdf" in ambiguous.content
    selected = retrieve_visual(kb, "kb", asset_id=candidates[99].record["asset_id"])
    assert not selected.error
    assert selected.images[0][0]["source_path"] == source.name


def test_explicit_page_hash_and_region_are_not_silently_ignored(textbook):
    kb, source, _, candidates = textbook
    wrong_page = retrieve_visual(kb, "kb", source_path=source.name, figure="Figure 1.99", page=1)
    assert wrong_page.error == "not_found"
    wrong_hash = retrieve_visual(
        kb, "kb", asset_id=candidates[99].record["asset_id"], source_hash="other-source"
    )
    assert wrong_hash.error == "source_identity_mismatch"
    region = retrieve_visual(
        kb, "kb", asset_id=candidates[99].record["asset_id"], region=[0, 0, 0.6, 0.3]
    )
    assert not region.error
    assert region.images[0][0]["kind"] == "source_page"
    assert region.images[0][0]["page_number"] == 100


def test_followup_restart_reindex_and_changed_or_missing_source_identity(textbook):
    kb, source, parsed, candidates = textbook
    old = candidates[99].record["asset_id"]
    newer = [
        visual_block(
            source,
            block.path,
            block_id=block.record["block_id"],
            block_order=block.record["block_order"],
            kind=block.record["kind"],
            page_index=block.record["page_index"],
            caption=block.record["caption"],
            page_context=block.record["context"],
            table_html=block.record["table_html"],
            source_hash=block.record["source_hash"],
            parser_signature="synthetic-v2",
            parser_engine=block.record["parser_engine"],
        )
        for block in candidates[:100]
    ]
    factory = TmVisualAssetCandidateFactory()
    newer_candidates = [
        candidate
        for block in newer
        if (candidate := factory.candidate(block, kb_dir=kb)) is not None
    ]
    VisualAssetStore(kb).publish(newer_candidates)
    evidence = retrieve_visual(kb, "kb", asset_id=old)
    assert evidence.images[0][0]["asset_id"] == old
    before = source.read_bytes()
    source.write_bytes(before + b"changed")
    assert source_state(kb, candidates[99].record) == "changed"
    failed = retrieve_visual(kb, "kb", asset_id=old)
    assert failed.error == "source_changed" and not failed.images
    with pytest.raises(ValueError, match="changed"):
        page_image(kb, source.name, 1, expected_hash=candidates[0].record["source_document_id"])
    source.unlink()
    assert retrieve_visual(kb, "kb", asset_id=old).error == "source_missing"


def test_coverage_exclusions_unverified_zero_images_and_pure_read(textbook):
    kb, source, parsed, candidates = textbook
    (parsed.asset_dir / "oversize.png").write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    (parsed.asset_dir / "broken.png").write_bytes(b"not pixels")
    record_coverage(parsed, source, kb, candidates)
    report = coverage_overview(kb, source_path=source.name)["documents"][0]
    assert {issue["reason"] for issue in report["issues"]} >= {
        "exceeds_5_mib",
        "unsupported_or_invalid_pixels",
        "table_structure_requires_source_verification",
    }
    report_files = {p: p.read_bytes() for p in (kb / "visual_assets").rglob("*") if p.is_file()}
    coverage_overview(kb, source_path=source.name)
    assert all(p.read_bytes() == data for p, data in report_files.items())
    blank = ParsedDocument(markdown="plain text", engine="text_only")
    record_coverage(blank, source, kb, [])
    report = coverage_overview(kb, source_path=source.name)["documents"][0]
    assert report["validated_count"] == 0
    assert not report["whole_document_verified"]
    assert report["page_fallback"]


def _count_source_hashes(monkeypatch):
    """Patch the whole-file hash behind ``SourceDigestCache`` and count reads."""
    from deeptutor.services.rag import source_visuals

    reads = []
    real = source_visuals._sha256_file

    def counted(path):
        reads.append(path)
        return real(path)

    monkeypatch.setattr(source_visuals, "_sha256_file", counted)
    monkeypatch.setattr(source_visuals, "_SOURCE_DIGESTS", source_visuals.SourceDigestCache())
    return reads


def test_repeated_page_requests_hash_the_document_once(textbook, monkeypatch):
    kb, source, _, candidates = textbook
    reads = _count_source_hashes(monkeypatch)

    page_image(kb, source.name, 1)
    page_image(kb, source.name, 1)
    assert source_state(kb, candidates[0].record) == "current"
    assert reads == [source]


def test_rewritten_source_is_rehashed_and_reports_changed(textbook, monkeypatch):
    kb, source, _, candidates = textbook
    record = candidates[0].record
    reads = _count_source_hashes(monkeypatch)

    assert source_state(kb, record) == "current"
    assert len(reads) == 1
    source.write_bytes(source.read_bytes() + b"\n% revised")
    assert source_state(kb, record) == "changed"
    assert len(reads) == 2
    with pytest.raises(ValueError, match="changed since this reference"):
        page_image(kb, source.name, 1, expected_hash=record["source_document_id"])
    # The rewritten file's digest is cached under its new identity; the
    # expected_hash guard compares against it without another whole-file read.
    assert len(reads) == 2


def test_page_image_guard_still_detects_change_during_inspection(textbook, monkeypatch):
    from deeptutor.utils import pdf_backend

    kb, source, _, _ = textbook
    real_info = pdf_backend.page_info

    def info_then_rewrite(*args, **kwargs):
        info = real_info(*args, **kwargs)
        source.write_bytes(source.read_bytes() + b"\n% changed during inspection")
        return info

    monkeypatch.setattr(pdf_backend, "page_info", info_then_rewrite)
    with pytest.raises(ValueError, match="changed during page inspection"):
        page_image(kb, source.name, 1)


def test_digest_cache_evicts_the_least_recently_used_entry(tmp_path, monkeypatch):
    from deeptutor.services.rag import source_visuals

    reads = _count_source_hashes(monkeypatch)
    cache = source_visuals.SourceDigestCache(max_entries=2)
    paths = []
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        paths.append(path)
    cache.digest(paths[0])
    cache.digest(paths[1])
    cache.digest(paths[0])
    cache.digest(paths[2])
    assert len(reads) == 3
    cache.digest(paths[1])
    assert len(reads) == 4


@pytest.mark.parametrize("region", [[0, 0, 2, 1], [1, 0, 0, 1], [0, 0, float("nan"), 1], [0, 1]])
def test_invalid_regions_are_visible_failures(textbook, region):
    kb, source, _, _ = textbook
    evidence = retrieve_visual(kb, "kb", source_path=source.name, page=1, region=region)
    assert evidence.error == "page_unavailable" and not evidence.images


def test_source_access_is_bounded_to_managed_kb(textbook, tmp_path):
    kb, source, _, _ = textbook
    outside = tmp_path / "private.pdf"
    outside.write_bytes(source.read_bytes())
    (source.parent / "link.pdf").symlink_to(outside)
    for path in ("../private.pdf", str(outside), "link.pdf"):
        with pytest.raises(ValueError):
            page_image(kb, path, 1)


def test_real_rag_tool_exact_grounding_pixels_and_text_only_fallback(textbook, monkeypatch):
    from deeptutor.tools.builtin import RAGTool

    kb, source, _, candidates = textbook
    monkeypatch.setattr(
        "deeptutor.access.knowledge.resolve_for_rag",
        lambda _: SimpleNamespace(base_dir=kb.parent, name=kb.name),
    )
    result = asyncio.run(
        RAGTool().execute(
            kb_name=kb.name, query="解释图1.99", source_path=source.name, _vision_supported=True
        )
    )
    assert result.success and result.model_message
    assert result.sources[0]["visual_asset_id"] == candidates[99].record["asset_id"]
    assert "data:image/webp;base64," in result.model_message["content"][1]["image_url"]["url"]
    assert "base64" not in json.dumps(result.metadata)
    text_only = asyncio.run(
        RAGTool().execute(kb_name=kb.name, query="Explain Figure 1.99", source_path=source.name)
    )
    assert text_only.success and text_only.model_message is None
    assert "cannot inspect pixels" in text_only.content
    monkeypatch.setattr("deeptutor.access.knowledge.resolve_for_rag", lambda _: None)
    denied = asyncio.run(RAGTool().execute(kb_name=kb.name, query="Explain Figure 1.99"))
    assert not denied.success and not denied.sources


def test_coverage_and_page_http_routes_retain_source_guard_and_hash(textbook, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import knowledge
    from deeptutor.knowledge.document_registry import ensure_document_ids

    kb, source, _, candidates = textbook
    doc_id = ensure_document_ids(source.parent.parent / "metadata.json", [source.name])[source.name]
    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", lambda _: source.parent)
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api")
    client = TestClient(app)
    overview = client.get("/api/knowledge-bases/kb/visual-coverage", params={"document_id": doc_id})
    assert overview.status_code == 200
    assert overview.json()["total_assets"] == 101
    page = client.get(
        "/api/knowledge-bases/kb/source-page",
        params={
            "document_id": doc_id,
            "page": 101,
            "source_hash": candidates[0].record["source_document_id"],
        },
    )
    assert page.status_code == 200
    assert page.headers["content-type"] == "image/webp"
    assert page.headers["x-source-document-id"] == candidates[0].record["source_document_id"]
    invalid = client.get(
        "/api/knowledge-bases/kb/source-page", params={"document_id": "missing-id", "page": 1}
    )
    assert invalid.status_code == 404

    def deny(_):
        raise HTTPException(status_code=403, detail="Access denied")

    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", deny)
    assert client.get("/api/knowledge-bases/kb/visual-coverage").status_code == 403
    assert (
        client.get(
            "/api/knowledge-bases/kb/source-page", params={"document_id": doc_id, "page": 1}
        ).status_code
        == 403
    )


def test_coverage_report_is_read_as_utf8_regardless_of_locale(tmp_path, monkeypatch):
    from hashlib import sha256

    from deeptutor.services.rag.visual_assets import _sha256_file

    real = Path.read_text

    def read_text(self, encoding=None, errors=None, *args, **kwargs):
        return real(self, encoding=encoding or "cp1252", errors=errors, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "\u00c1LGEBRA \u6570\u5b66.pdf"
    source.write_bytes(b"%PDF-1.4")
    report = {
        "source_path": source.name,
        "source_document_id": _sha256_file(source),
        "validated_count": 3,
        "issues": [],
        "whole_document_verified": True,
        "page_fallback": True,
    }
    report_file = (
        kb / "visual_assets" / "coverage" / (sha256(source.name.encode()).hexdigest() + ".json")
    )
    report_file.parent.mkdir(parents=True)
    report_file.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    documents = coverage_overview(kb, source_path=source.name)["documents"]
    assert documents[0]["whole_document_verified"] is True


def test_coverage_report_without_source_path_falls_back_to_the_raw_key(tmp_path):
    from hashlib import sha256

    from deeptutor.services.rag.visual_assets import _sha256_file

    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "book.pdf"
    source.write_bytes(b"%PDF-1.4")
    report = {
        "source_document_id": _sha256_file(source),
        "validated_count": 2,
        "issues": [],
    }
    report_file = kb / "visual_assets" / "coverage" / (sha256(b"book.pdf").hexdigest() + ".json")
    report_file.parent.mkdir(parents=True)
    report_file.write_text(json.dumps(report), encoding="utf-8")

    # A report that predates ``source_path`` must not turn the overview into a
    # 500; the raw file key is the right fallback.
    documents = coverage_overview(kb, source_path="book.pdf")["documents"]
    assert documents[0]["source_path"] == "book.pdf"
    assert documents[0]["validated_count"] == 2
