# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path

from PIL import Image

from deeptutor.services.config.runtime_settings import (
    DEFAULT_DOCUMENT_PARSING_SETTINGS,
    RuntimeSettingsService,
)
from deeptutor.services.rag.tm_blocks.visuals import TmVisualAssetCandidateFactory
from tests._support.visuals import visual_block


def _fixture(tmp_path: Path) -> tuple[Path, Path, list, dict[str, Path]]:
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
    blocks = [
        visual_block(
            source,
            paths["figure"],
            block_id="figure-1",
            block_order=1,
            page_index=2,
            caption="First figure caption",
            page_context="Before the figure. After the figure.",
            bbox=(1, 2, 30, 40),
            source_hash="parsed-hash",
            parser_signature="mineru-signature",
            parser_engine="mineru",
        ),
        visual_block(
            source,
            paths["chart"],
            block_id="chart-1",
            block_order=4,
            kind="chart",
            page_index=4,
            caption="Chart caption",
            source_hash="parsed-hash",
            parser_signature="mineru-signature",
            parser_engine="mineru",
        ),
        visual_block(
            source,
            paths["table"],
            block_id="table-1",
            block_order=5,
            kind="table",
            page_index=5,
            caption="Table caption",
            table_html="<table><tr><td>1</td></tr></table>",
            source_hash="parsed-hash",
            parser_signature="mineru-signature",
            parser_engine="mineru",
        ),
    ]
    return kb_dir, source, blocks, paths


def test_visual_records_preserve_tm_block_metadata(tmp_path: Path) -> None:
    kb_dir, _source, blocks, _ = _fixture(tmp_path)
    factory = TmVisualAssetCandidateFactory()
    candidates = [
        candidate
        for block in blocks
        if (candidate := factory.candidate(block, kb_dir=kb_dir)) is not None
    ]

    assert [candidate.record["kind"] for candidate in candidates] == [
        "image",
        "chart",
        "table",
    ]
    figure = candidates[0].record
    assert figure["caption"] == "First figure caption"
    assert figure["context"] == "Before the figure. After the figure."
    assert figure["page_index"] == 2
    assert figure["page_number"] == 3
    assert figure["bbox"] == [1, 2, 30, 40]
    assert figure["source_locator"] == "tm_blocks:figure-1"
    assert candidates[2].record["table_html"] == "<table><tr><td>1</td></tr></table>"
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
