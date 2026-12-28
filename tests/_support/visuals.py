"""Small fixture builders for the current tm_blocks visual path."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from deeptutor.services.rag.source_visuals import FigureLabelParser
from deeptutor.services.rag.tm_blocks.visuals import TmVisualBlock


def visual_block(
    source: Path,
    image_path: Path,
    *,
    block_id: str = "figure-0",
    block_order: int = 0,
    kind: str = "image",
    page_index: int = 0,
    caption: str = "",
    page_context: str = "",
    bbox: tuple[float, float, float, float] | None = None,
    table_html: str = "",
    source_hash: str | None = None,
    parser_signature: str = "synthetic-parser",
    parser_engine: str = "synthetic",
) -> TmVisualBlock:
    source = Path(source)
    source_hash = source_hash or sha256(source.read_bytes()).hexdigest()
    return TmVisualBlock(
        source_path=source,
        document_key=source.name,
        source_hash=source_hash,
        parser_signature=parser_signature,
        parser_engine=parser_engine,
        file_name=source.name,
        block_id=block_id,
        block_order=block_order,
        kind=kind,
        page_index=page_index,
        caption=caption,
        page_context=page_context,
        bbox=bbox,
        image_path=Path(image_path),
        table_html=table_html,
        references=tuple(FigureLabelParser.references(caption)),
    )
