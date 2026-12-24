"""Upstream provenance in a parse-cache entry's ``manifest.json``."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path

from .merge import atomic_write_json

UPSTREAM_KEYS = ("dt_commit", "ocr_serving_commit", "model_revision", "engines")


def add_upstream(entry_dir: Path, upstream: dict) -> dict:
    """Set ``upstream`` in ``entry_dir/manifest.json``; every other key is kept as it is."""
    if not isinstance(upstream, dict):
        raise ValueError("upstream must be an object")
    missing = [k for k in UPSTREAM_KEYS if k not in upstream]
    if missing:
        raise ValueError(f"upstream lacks {missing}")
    path = Path(entry_dir) / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"{path} does not exist") from exc
    except ValueError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError(f"{path} must hold an object")
    manifest["upstream"] = json.loads(json.dumps(upstream))
    atomic_write_json(path, manifest, indent=2)
    return manifest
