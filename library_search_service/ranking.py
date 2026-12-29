"""Rank fusion for independently ordered recall lists."""

from collections.abc import Sequence
from typing import Any


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[dict[str, Any]]],
    *,
    k: int = 60,
    limit: int = 50,
    weights: Sequence[float] | None = None,
) -> list[dict[str, Any]]:
    """Cormack et al. RRF: one vote per chunk per list; ties retain first-seen order.

    No standalone maintained RRF function is present in the production dependencies.
    Raw FTS and vector scores are deliberately not compared.
    """
    scores: dict[str, float] = {}
    rows: dict[str, dict[str, Any]] = {}
    for number, ranking in enumerate(rankings):
        seen: set[str] = set()
        for row in ranking:
            identity = str(row["chunk_id"])
            if identity in seen:
                continue
            seen.add(identity)
            rows.setdefault(identity, row)
            scores[identity] = scores.get(identity, 0.0) + (weights[number] if weights else 1.0) / (
                k + len(seen)
            )
    return [rows[key] for key in sorted(scores, key=lambda key: -scores[key])[:limit]]
