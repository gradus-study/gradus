"""Synthetic document registration and bibliography fixtures."""

import json
from pathlib import Path

from tests._support.document_registry import register_documents


def write_document_metadata(kb_dir: Path, entries: dict) -> dict[str, str]:
    """Write synthetic entries under registered ids; return their path-to-id map."""
    kb_dir.mkdir(parents=True, exist_ok=True)
    ids = register_documents(kb_dir / "metadata.json", list(entries))
    (kb_dir / "doc_meta.json").write_text(
        json.dumps({ids[path]: entry for path, entry in entries.items()}, ensure_ascii=False),
        encoding="utf-8",
    )
    return ids
