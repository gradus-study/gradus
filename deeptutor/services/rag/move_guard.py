"""Read-only guard for raw-path changes that would invalidate document references."""

from __future__ import annotations

import json
from pathlib import Path

from deeptutor.knowledge.document_registry import document_registry


def assert_raw_move_safe(kb_dir: Path, source: str) -> None:
    """Reject before any mutation when the registry contains a moved document."""
    message = (
        "Cannot move indexed files or folders: document_key is the path under raw/. "
        "Retained indexes, bibliography and catalog references must keep that path."
    )
    try:
        metadata_file = kb_dir / "metadata.json"
        if metadata_file.exists():
            for entry in document_registry(metadata_file).values():
                indexed_path = entry.get("path")
                if (
                    isinstance(indexed_path, str)
                    and (indexed_path == source or indexed_path.startswith(source + "/"))
                ):
                    raise ValueError(message)

        bibliography_file = kb_dir / "doc_meta.json"
        if bibliography_file.exists():
            payload = json.loads(bibliography_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(message)
            moved_path = (kb_dir / "raw" / source).resolve()
            for key in payload:
                indexed_path = (kb_dir / "raw" / key).resolve()
                if (
                    key == source
                    or key.startswith(source + "/")
                    or indexed_path == moved_path
                    or indexed_path.is_relative_to(moved_path)
                ):
                    raise ValueError(message)
    except (OSError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Cannot verify that this file has no index references; move refused."
        ) from exc
