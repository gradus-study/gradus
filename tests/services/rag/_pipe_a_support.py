"""Synthetic fixtures for pipe and concept-seat tests."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from tests._support.library_seed import seed_library


def make_pipeline(
    root: Path,
    documents: dict[str, list[SimpleNamespace]],
    *,
    config: Any,
    expander: Any,
    judge: Any,
    concept_client: Any = None,
    lane_writers: dict[str, Any] | None = None,
) -> tuple[LibrarySearchPipeline, dict[str, str]]:
    base = root / "knowledge_bases"
    kb_dir = base / "books"
    passages = {
        name: [
            {
                **page.metadata,
                "text": page.text,
                "page_index": page.metadata["page_index"],
                "page": page.metadata["page"],
                "page_source": "synthetic",
            }
            for page in pages
        ]
        for name, pages in documents.items()
    }
    label = f"pipe-a-{hashlib.sha256(str(root).encode()).hexdigest()[:16]}"
    ids = seed_library(kb_dir, label, passages)
    raw = kb_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for name, pages in documents.items():
        (raw / name).write_text("\n".join(page.text for page in pages), encoding="utf-8")
    pipeline = LibrarySearchPipeline(
        str(base),
        config=config,
        expander=expander,
        judge=judge,
        concept_client=concept_client,
        lane_writers=lane_writers,
    )
    return pipeline, ids
