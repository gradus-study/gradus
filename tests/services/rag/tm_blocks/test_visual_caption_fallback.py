"""An image block with no caption takes the adjacent vision_footnote text."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image

from deeptutor.services.rag.tm_blocks.models import (
    AdapterIdentity,
    DerivationRule,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
)
from deeptutor.services.rag.tm_blocks.visuals import TmVisualBlockAssembler


def _build(tmp_path: Path, blocks: list[TmBlock]):
    images = tmp_path / "images"
    images.mkdir()
    buffer = BytesIO()
    Image.new("RGB", (4, 3), color=(1, 2, 3)).save(buffer, format="PNG")
    (images / "f.png").write_bytes(buffer.getvalue())
    source = tmp_path / "book.pdf"
    source.write_bytes(b"s")
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="ovisocr", version="3"),
        source=SourceIdentity(source_hash="c" * 64, parser_signature="sig", engine="ovisocr", file_name="book.pdf"),
        locator_kind="page",
        page_count=1,
        pages=[TmPage(page_index=0, page_label="1", visual_status="present", blocks=blocks)],
        derivations={"search_view": DerivationRule(name="search_view", version="1")},
    )
    return TmVisualBlockAssembler(images).build(
        document, document.pages[0], source_path=source, document_key=source.name
    )


def _image(caption: list[str] | None = None) -> TmBlock:
    return TmBlock(block_id="b0", kind="image", caption=caption or [], image_path="f.png", origin="ovisocr")


def _foot(block_id: str, text: str, source_kind: str = "vision_footnote") -> TmBlock:
    return TmBlock(block_id=block_id, kind="page_footnote", text=text, source_kind=source_kind, origin="ovisocr")


def _text(block_id: str, text: str) -> TmBlock:
    return TmBlock(block_id=block_id, kind="text", text=text, source_kind="text", origin="ovisocr")


def test_adjacent_vision_footnote_becomes_caption(tmp_path: Path) -> None:
    visual = _build(tmp_path, [_image(), _foot("b1", "Elements of a set")])[0]
    assert visual.caption == "Elements of a set"


def test_non_adjacent_footnote_is_not_used(tmp_path: Path) -> None:
    visual = _build(tmp_path, [_image(), _text("b1", "x"), _foot("b2", "Far note")])[0]
    assert visual.caption == ""


def test_other_following_kinds_and_source_kinds_do_not_match(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert _build(tmp_path / "a", [_image(), _text("b1", "图1")])[0].caption == ""
    assert _build(tmp_path / "b", [_image(), _foot("b1", "note", source_kind="footnote")])[0].caption == ""


def test_existing_caption_is_never_overwritten(tmp_path: Path) -> None:
    visual = _build(tmp_path, [_image(["图1-1 原有"]), _foot("b1", "Elements of a set")])[0]
    assert visual.caption == "图1-1 原有"


def test_footnote_longer_than_300_characters_is_not_a_caption(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert _build(tmp_path / "a", [_image(), _foot("b1", "x" * 301)])[0].caption == ""
    assert _build(tmp_path / "b", [_image(), _foot("b1", "x" * 300)])[0].caption == "x" * 300
