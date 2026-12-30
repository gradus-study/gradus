"""Synthetic raw-document identities for fixtures that do not exercise ingestion."""

import json
from pathlib import Path

from deeptutor.knowledge.document_registry import register_library_document

_FIXTURE_LIBRARY_LABEL = "00000000-0000-4000-8000-000000000027"


def register_documents(
    metadata_file: Path, paths: list[str], *, raw_dir: Path | None = None
) -> dict[str, str]:
    metadata = json.loads(metadata_file.read_text()) if metadata_file.exists() else {}
    metadata.setdefault("library_search_label", _FIXTURE_LIBRARY_LABEL)
    metadata_file.write_text(json.dumps(metadata), encoding="utf-8")
    return {path: register_library_document(metadata_file, path)[1] for path in paths}
