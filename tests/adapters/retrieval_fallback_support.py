"""Synthetic on-disk inputs for fallback catalog contracts."""

import json
from pathlib import Path

from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry


def write_headings(cache_root: Path, headings: list[tuple[int, str]]) -> None:
    """Write parsed headings in the format the catalog actually reads."""
    folder = cache_root / "tm_blocks" / "digest" / "synthetic"
    folder.mkdir(parents=True, exist_ok=True)
    first = OcrAdapterRegistry.engine_order()[0]
    adapter = OcrAdapterRegistry.classes()[first]
    (folder / f"{adapter.name}@{adapter.version}.json").write_text(
        json.dumps(
            {
                "source": {"file_name": "book.pdf"},
                "pages": [
                    {"page_index": page, "blocks": [{"kind": "heading", "text": title}]}
                    for page, title in headings
                ],
            }
        ),
        encoding="utf-8",
    )
