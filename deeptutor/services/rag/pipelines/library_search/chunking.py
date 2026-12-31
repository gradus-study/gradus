"""Bounded character chunks shared by library page parsing and block inventories."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

CHUNK_SIZE = 800
CHUNK_OVERLAP = 100


def chunk_page(
    text: str,
    *,
    size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    """Return bounded character chunks with deterministic adjacent overlap."""
    value = str(text or "")
    if not value.strip():
        return []
    if len(value) <= size:
        return [value]
    step = max(1, size - overlap)
    return [
        value[start : start + size]
        for start in range(0, len(value), step)
        if value[start : start + size].strip()
    ]


__all__ = ["CHUNK_OVERLAP", "CHUNK_SIZE", "chunk_page"]
