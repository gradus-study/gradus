"""Read-only guard for raw-path changes that would invalidate document references."""

from __future__ import annotations

import json
from pathlib import Path


def assert_raw_move_safe(kb_dir: Path, source: str) -> None:
    """Reject an old path-keyed bibliography record before it can become orphaned."""
    message = (
        "Cannot move indexed files or folders: bibliography metadata is still keyed by "
        "path under raw/. Retained bibliography references must keep that path."
    )
    try:
        bibliography_file = kb_dir / "doc_meta.json"
        if bibliography_file.exists():
            payload = json.loads(bibliography_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(message)
            from deeptutor.knowledge.document_registry import document_registry

            registered_ids = set(document_registry(kb_dir / "metadata.json"))
            moved_path = (kb_dir / "raw" / source).resolve()
            for key in payload:
                if key in registered_ids:
                    continue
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
