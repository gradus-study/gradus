# Modified by the Gradus project, 2026.
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any

from PIL import Image

from deeptutor.services.config.runtime_settings import (
    DEFAULT_DOCUMENT_PARSING_SETTINGS,
    RuntimeSettingsService,
)
from deeptutor.services.parsing.types import ParsedDocument
from deeptutor.services.rag import visual_assets
from deeptutor.services.rag.source_visuals import figure_labels


def _fixture(tmp_path: Path) -> tuple[Path, Path, ParsedDocument, dict[str, Path]]:
    kb_dir = tmp_path / "kb"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    source = raw / "book.pdf"
    source.write_bytes(b"source bytes")
    assets = tmp_path / "assets"
    assets.mkdir()
    paths = {
        "figure": assets / "figure.png",
        "equation": assets / "equation.png",
        "chart": assets / "chart.png",
        "table": assets / "table.png",
        "orphan": assets / "orphan.png",
    }
    for index, path in enumerate(paths.values()):
        Image.new("RGB", (3, 2), color=(index * 50, 20, 200)).save(path)
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": "Before the figure.", "page_idx": 1},
        {
            "type": "image",
            "img_path": str(paths["figure"]),
            "image_caption": ["First figure caption"],
            "page_idx": 2,
            "bbox": [1, 2, 30, 40],
            "section": "Curves",
            "figure_id": "fig-1",
        },
        {"type": "text", "text": "After the figure.", "page_idx": 2},
        {
            "type": "equation",
            "img_path": str(paths["equation"]),
            "text": "\\int_0^1 x dx",
            "page_idx": 3,
        },
        {
            "type": "chart",
            "img_path": str(paths["chart"]),
            "chart_caption": ["Chart caption"],
            "page_idx": 4,
        },
        {
            "type": "table",
            "img_path": str(paths["table"]),
            "table_caption": ["Table caption"],
            "table_body": "<table><tr><td>1</td></tr></table>",
            "page_idx": 5,
        },
        {
            "type": "image",
            "img_path": str(paths["figure"]),
            "image_caption": ["Duplicate must not win"],
            "page_idx": 9,
        },
    ]
    parsed = ParsedDocument(
        markdown="![First figure](images/figure.png)",
        blocks=blocks,
        asset_dir=assets,
        source_hash="parsed-hash",
        parser_signature="mineru-signature",
        engine="mineru",
    )
    return kb_dir, source, parsed, paths


def _legacy_block_details(
    blocks: list[dict[str, Any]] | None, asset: Path
) -> tuple[str, str, int | None, int | None, list[float] | None, str]:
    if not blocks:
        return "", "", None, None, None, ""
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        raw = str(block.get("img_path") or block.get("path") or "")
        if not raw or Path(raw).resolve() != asset.resolve():
            continue
        caption = visual_assets._text(
            block.get("caption")
            or block.get("image_caption")
            or block.get("chart_caption")
            or block.get("table_caption")
            or block.get("captions")
        )
        context = visual_assets._text(block.get("text") or block.get("content"))
        if not context:
            neighbors = blocks[max(0, index - 1) : index] + blocks[index + 1 : index + 2]
            context = " ".join(
                visual_assets._text(item.get("text") or item.get("content"))
                for item in neighbors
                if isinstance(item, dict)
            ).strip()
        has_page_index = block.get("page_idx") is not None
        page_raw = block.get("page_idx") if has_page_index else block.get("page")
        try:
            page_value = int(page_raw) if page_raw is not None else None
        except (ValueError, TypeError):
            page_value = None
        page_index = page_value if has_page_index else None
        page_number = (
            (page_value + 1 if has_page_index else page_value) if page_value is not None else None
        )
        raw_bbox = block.get("bbox")
        try:
            bbox = (
                [float(value) for value in raw_bbox[:4]]
                if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) >= 4
                else None
            )
        except (ValueError, TypeError):
            bbox = None
        return caption[:500], context[:500], page_index, page_number, bbox, f"blocks.json#/{index}"
    return "", "", None, None, None, ""


def _legacy_record(
    parsed: ParsedDocument, source: Path, kb_dir: Path, asset: Path
) -> dict[str, Any]:
    source_key = visual_assets.source_key_for(kb_dir, source)
    source_hash = visual_assets._sha256_file(source)
    source_image, source_mime = visual_assets._image_bytes(asset)
    kind = "image"
    for block in parsed.blocks or []:
        raw = str(block.get("img_path") or block.get("path") or "")
        if raw and Path(raw).resolve() == asset.resolve():
            kind = str(block.get("type") or "image")
            break
    image, mime, lossless = visual_assets.StoredImage.normalize(source_image, source_mime, kind)
    input_hash = sha256(source_image).hexdigest()
    image_hash = sha256(image).hexdigest()
    caption, context, page_index, page_number, bbox, locator = _legacy_block_details(
        parsed.blocks, asset
    )
    md_caption, md_context, md_locator = visual_assets._markdown_details(parsed.markdown, asset)
    caption = caption or md_caption
    context = context or md_context
    locator = locator or md_locator or f"asset:{asset.name}"
    asset_id = sha256(
        f"{source_key}\0{source_hash}\0{parsed.parser_signature}\0{locator}\0{input_hash}".encode()
    ).hexdigest()
    record = {
        "asset_id": asset_id,
        "source_document_id": source_hash,
        "source_path": source_key,
        "managed_source": visual_assets._managed_source(kb_dir, source),
        "parser_engine": parsed.engine,
        "parser_signature": parsed.parser_signature,
        "source_hash": parsed.source_hash,
        "source_locator": locator,
        "page_index": page_index,
        "page_number": page_number,
        "bbox": bbox,
        # MinerU boxes keep their norm1000 unit when the source is not a PDF with that page
        "bbox_space": "norm1000" if bbox is not None else None,
        "caption": caption,
        "context": context,
        "input_sha256": input_hash,
        "image_sha256": image_hash,
        "mime_type": mime,
        "size": len(image),
        "figure_labels": figure_labels(caption),
    }
    record.update(visual_assets.StoredImage.manifest_fields(mime, lossless))
    matching = [
        block
        for block in (parsed.blocks or [])
        if isinstance(block, dict)
        and str(block.get("img_path") or block.get("path") or "")
        and Path(str(block.get("img_path") or block.get("path"))).resolve() == asset.resolve()
    ]
    if matching:
        block = matching[0]
        record.update(
            {
                "kind": str(block.get("type") or "image"),
                "section": visual_assets._text(block.get("section") or block.get("section_title")),
                "group_id": str(block.get("group_id") or block.get("figure_id") or ""),
                "table_html": visual_assets._text(
                    block.get("table_body") or block.get("table_html")
                ),
                "notes": visual_assets._text(block.get("notes") or block.get("table_footnote")),
            }
        )
    return record


def test_disabled_filter_matches_upstream_records_and_first_block(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir, source, parsed, paths = _fixture(tmp_path)
    monkeypatch.setattr(visual_assets, "_visual_assets_referenced_blocks_only", lambda: False)

    candidates = visual_assets.collect_visual_assets(parsed, source, kb_dir)

    assert len(candidates) == 5
    by_name = {candidate.path.name: candidate.record for candidate in candidates}
    assert by_name["figure.png"] == _legacy_record(parsed, source, kb_dir, paths["figure"])
    assert by_name["figure.png"]["caption"] == "First figure caption"
    assert by_name["figure.png"]["source_locator"] == "blocks.json#/1"
    assert by_name["equation.png"] == _legacy_record(parsed, source, kb_dir, paths["equation"])
    assert by_name["chart.png"] == _legacy_record(parsed, source, kb_dir, paths["chart"])
    assert by_name["table.png"] == _legacy_record(parsed, source, kb_dir, paths["table"])
    assert by_name["orphan.png"] == _legacy_record(parsed, source, kb_dir, paths["orphan"])


def test_default_setting_collects_only_assets_referenced_by_visual_blocks(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir, source, parsed, _ = _fixture(tmp_path)
    monkeypatch.setattr(visual_assets, "_visual_assets_referenced_blocks_only", lambda: True)

    candidates = visual_assets.collect_visual_assets(parsed, source, kb_dir)

    assert [candidate.path.name for candidate in candidates] == [
        "chart.png",
        "figure.png",
        "table.png",
    ]
    assert [candidate.record["kind"] for candidate in candidates] == [
        "chart",
        "image",
        "table",
    ]
    assert DEFAULT_DOCUMENT_PARSING_SETTINGS["visual_assets_referenced_blocks_only"] is True


def test_runtime_setting_defaults_true_and_persists_false(tmp_path: Path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings")

    saved_default = service.save_document_parsing({})
    assert saved_default["visual_assets_referenced_blocks_only"] is True

    saved_disabled = service.save_document_parsing({"visual_assets_referenced_blocks_only": False})
    assert saved_disabled["visual_assets_referenced_blocks_only"] is False
    assert (
        service.load_document_parsing(include_process_overrides=False)[
            "visual_assets_referenced_blocks_only"
        ]
        is False
    )


def test_legacy_visual_filter_setting_is_not_retained(tmp_path: Path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings")

    saved = service.save_document_parsing({"visual_assets_image_blocks_only": False})

    assert "visual_assets_image_blocks_only" not in saved
    assert saved["visual_assets_referenced_blocks_only"] is True


def test_block_paths_are_resolved_once_per_block_not_per_asset(tmp_path: Path, monkeypatch) -> None:
    kb_dir, source, parsed, _ = _fixture(tmp_path)
    assert parsed.blocks is not None
    for index in range(40):
        parsed.blocks.append({"type": "text", "text": f"neighbor {index}"})
    monkeypatch.setattr(visual_assets, "_visual_assets_referenced_blocks_only", lambda: False)
    original_resolve = Path.resolve
    calls = 0

    def counted_resolve(self: Path, *args, **kwargs):
        nonlocal calls
        calls += 1
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted_resolve)
    candidates = visual_assets.collect_visual_assets(parsed, source, kb_dir)

    assert len(candidates) == 5
    assert calls < 50
