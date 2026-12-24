# MIT-licensed project file (not derived from DeepTutor sources).
"""Per-document score multipliers from tag weights.

A knowledge base may carry ``<kb>/doc_meta.json`` (``{document_key: {tags: [...], ...}}``)
and a ``tag_weights`` map (``{tag: multiplier}``) in its ``kb_config.json`` entry. A
document's multiplier is the product of the weights of all its tags (unknown tags count
as 1.0). Without ``doc_meta.json`` or without ``tag_weights`` the result is empty, so
retrieval is unchanged.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

DOC_META_FILENAME = "doc_meta.json"
KB_CONFIG_FILENAME = "kb_config.json"


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def kb_config_entry(kb_base_dir: Path, kb_name: str) -> dict:
    """The ``kb_config.json`` entry of ``kb_name`` under ``kb_base_dir`` (``{}`` if absent)."""
    payload = _read_json(Path(kb_base_dir) / KB_CONFIG_FILENAME)
    entries = payload.get("knowledge_bases") if isinstance(payload, dict) else None
    entry = entries.get(kb_name) if isinstance(entries, dict) else None
    return entry if isinstance(entry, dict) else {}


def tag_weights_of(
    kb_dir: Path, *, kb_base_dir: Path | None = None, kb_name: str | None = None
) -> dict[str, float]:
    """Valid ``tag_weights`` of one KB (finite numbers above zero), or ``{}``.

    The config entry is looked up by ``(kb_base_dir, kb_name)``; without them by the
    conventional ``(kb_dir.parent, kb_dir.name)``. Linked KBs must pass them.
    """
    kb_dir = Path(kb_dir)
    entry = kb_config_entry(kb_base_dir or kb_dir.parent, kb_name or kb_dir.name)
    raw = entry.get("tag_weights")
    if not isinstance(raw, dict):
        return {}
    weights: dict[str, float] = {}
    for tag, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = float(value)
        if math.isfinite(number) and number > 0:
            weights[str(tag)] = number
    return weights


def doc_multipliers(
    kb_dir: Path, *, kb_base_dir: Path | None = None, kb_name: str | None = None
) -> dict[str, float]:
    """``{document_key: multiplier}`` for documents whose tags carry a weight.

    Documents whose multiplier is exactly 1.0 are omitted. Returns ``{}`` when the KB
    has no ``doc_meta.json`` or no ``tag_weights``. ``doc_meta.json`` is read from
    ``kb_dir``; the tag weights from the ``(kb_base_dir, kb_name)`` config entry.
    """
    kb_dir = Path(kb_dir)
    weights = tag_weights_of(kb_dir, kb_base_dir=kb_base_dir, kb_name=kb_name)
    if not weights:
        return {}
    meta = _read_json(kb_dir / DOC_META_FILENAME)
    if not isinstance(meta, dict):
        return {}
    multipliers: dict[str, float] = {}
    for key, entry in meta.items():
        tags = entry.get("tags") if isinstance(entry, dict) else None
        if not isinstance(tags, list):
            continue
        factor = 1.0
        for tag in tags:
            factor *= weights.get(str(tag), 1.0)
        if factor != 1.0:
            multipliers[str(key)] = factor
    return multipliers
