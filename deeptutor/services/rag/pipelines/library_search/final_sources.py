# MIT-licensed project file (not derived from DeepTutor sources).
"""Final-source hygiene and legacy window helpers.

The production KB path uses content deduplication before the top-k cut.
Optional floors and window helpers remain for legacy callers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import math
from typing import Any
import unicodedata

from .chunk_types import ChunkIdentity


def content_hash(text: Any) -> str:
    """sha1 of the NFKC, whitespace-free, case-folded text."""
    value = unicodedata.normalize("NFKC", str(text if text is not None else ""))
    folded = "".join(value.split()).casefold()
    return hashlib.sha1(folded.encode("utf-8", "replace")).hexdigest()


def dedup_by_content(candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the first of rows with identical normalized text in one document and page.

    Two copies of one file are one document; equal text in different files is kept.
    The input order (the ranking) decides which row survives. Rows without text are kept.
    """
    seen: set[tuple[Any, ...]] = set()
    kept: list[dict[str, Any]] = []
    for row in candidates:
        text = row.get("content")
        if not str(text or "").strip():
            kept.append(row)
            continue
        document = row.get("source_digest") or row.get("document_key")
        key = (document, row.get("page_index"), content_hash(text))
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return kept


def apply_final_floor(candidates: Sequence[dict[str, Any]], floor: float) -> list[dict[str, Any]]:
    """Legacy optional match-score floor; not used by the production KB path.

    ``floor <= 0`` keeps every row. When the floor is on, only judged rows at or above it
    stay: an unjudged row (no match score) may not displace a judged row, so it is dropped
    too. If no row at all was judged the floor does not act (nothing to compare), and the
    result is never empty when the input was not: the caller keeps the unfloored rows then.
    """
    if not floor or floor <= 0:
        return list(candidates)

    def judged(row: dict[str, Any]) -> float | None:
        raw = row.get("score")
        if raw is None or isinstance(raw, bool):
            return None
        try:
            score = float(raw)
        except (TypeError, ValueError):
            return None
        return score if math.isfinite(score) else None

    scores = [judged(row) for row in candidates]
    if all(score is None for score in scores):
        return list(candidates)
    kept = [
        row
        for row, score in zip(candidates, scores, strict=True)
        if score is not None and score >= floor
    ]
    return kept or list(candidates)


def order_with_windows(
    candidates: Sequence[dict[str, Any]], window_members: set[Any]
) -> list[dict[str, Any]]:
    """Window front-loading, per layer.

    Accepted windows lead their own layer and replace their member chunks; a window made
    from a back-fill seed inherits the seed's ``backfill`` mark, so it can only lead the
    back-fill layer. The in-discipline layer always comes first.
    """
    out: list[dict[str, Any]] = []
    for layer in (False, True):
        rows = [c for c in candidates if bool(c.get("backfill")) is layer]
        out.extend(c for c in rows if c.get("window_of"))
        out.extend(
            c
            for c in rows
            if not c.get("window_of") and ChunkIdentity.of(c)[0] not in window_members
        )
    return out


def select_layered(
    candidates: Sequence[dict[str, Any]],
    top_k: int,
    select: Any,
) -> list[dict[str, Any]]:
    """Run ``select(rows)`` on the in-discipline layer, then fill the rest from the back-fill layer."""
    primary = [c for c in candidates if not c.get("backfill")]
    extra = [c for c in candidates if c.get("backfill")]
    chosen = list(select(primary)) if extra else list(select(list(candidates)))
    room = max(0, int(top_k)) - len(chosen)
    return [*chosen, *extra[:room]] if extra and room > 0 else chosen


def floor_summary(
    before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]], floor: float
) -> dict[str, Any]:
    return {
        "floor": floor,
        "candidates": len(before),
        "kept": len(after),
        "dropped": len(before) - len(after),
    }


__all__ = [
    "apply_final_floor",
    "content_hash",
    "dedup_by_content",
    "floor_summary",
    "order_with_windows",
    "select_layered",
]
