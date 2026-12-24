"""Read-only guard for raw-path changes that would invalidate document references."""

from __future__ import annotations

import json
from pathlib import Path


def assert_raw_move_safe(kb_dir: Path, source: str) -> None:
    """Reject before any mutation when index absence cannot be established.

    Provider stores have no complete shared per-document inventory. Any retained
    provider version therefore freezes raw paths for the whole KB. Bibliographic
    records alone only freeze their own path (and containing folders).
    """
    message = (
        "Cannot move indexed files or folders: document_key is the path under raw/. "
        "Retained indexes, bibliography and catalog references must keep that path."
    )
    try:
        for name in ("doc_meta.json", "metadata.json"):
            path = kb_dir / name
            if not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            keys = payload if name == "doc_meta.json" else payload.get("file_hashes", {})
            if not isinstance(keys, dict):
                raise ValueError(message)
            moved_path = (kb_dir / "raw" / source).resolve()
            for key in keys:
                indexed_path = (kb_dir / "raw" / key).resolve()
                if (
                    key == source
                    or key.startswith(source + "/")
                    or indexed_path == moved_path
                    or indexed_path.is_relative_to(moved_path)
                ):
                    raise ValueError(message)
        for child in kb_dir.iterdir():
            if (
                child.name.startswith("version-")
                or child.name
                in {
                    "index_versions",
                    "lightrag_storage",
                    "graphrag_storage",
                    ".indexing-run.json",
                    "tm_fts.sqlite3",
                    "source_pages.json",
                    "parse_signatures.json",
                }
                or child.name.startswith("p1b11d_")
            ):
                raise ValueError(message)
    except (OSError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Cannot verify that this file has no index references; move refused."
        ) from exc
