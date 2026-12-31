"""Parse-cache signatures of the documents indexed in a library."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from pathlib import Path
from typing import Any

from deeptutor.services.file_io import atomic_write_json

PARSE_SIGNATURES_FILENAME = "parse_signatures.json"


def read_parse_signatures(storage_dir: Path) -> dict[str, dict[str, str]]:
    """``document_key -> {source_digest, engine, parser_signature}`` of one library.

    Records which parse-cache signature each document was indexed from, so the
    tree catalog and section view read the tm_blocks file of that signature.
    Missing or unreadable file: empty mapping.
    """
    try:
        payload = json.loads(
            (Path(storage_dir) / PARSE_SIGNATURES_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    records = payload.get("documents") if isinstance(payload, dict) else None
    if not isinstance(records, dict):
        return {}
    return {
        str(key): {str(k): str(v) for k, v in value.items()}
        for key, value in records.items()
        if isinstance(value, dict)
    }


def write_parse_signatures(
    storage_dir: Path,
    records: Mapping[str, Mapping[str, str]],
    *,
    replaced: Iterable[str] = (),
    merge: bool = False,
) -> None:
    """Write the signature records; with ``merge`` keep other documents' entries."""
    merged: dict[str, Any] = {}
    if merge:
        gone = {str(key) for key in replaced}
        merged = {
            key: value
            for key, value in read_parse_signatures(storage_dir).items()
            if key not in gone
        }
    merged.update({str(key): dict(value) for key, value in records.items()})
    if not merged and not merge:
        return
    atomic_write_json(
        Path(storage_dir) / PARSE_SIGNATURES_FILENAME, {"version": 1, "documents": merged}
    )


__all__ = [
    "PARSE_SIGNATURES_FILENAME",
    "read_parse_signatures",
    "write_parse_signatures",
]
