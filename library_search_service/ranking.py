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


def phase_normalized(scores: Sequence[float], stages: Sequence[Any]) -> list[float]:
    """Per-query normalized scores that keep AND-stage rows ahead of OR-fill rows.

    ``search_database`` returns the AND phase first and fills with the OR phase; in a
    large index an OR row can have a higher raw BM25 than an AND row, so a plain
    divide-by-max would demote a rank-1 AND hit below OR rows. With both
    phases present, AND rows are scaled by the AND maximum and OR rows by the OR
    maximum, then compressed below the weakest AND row. Without stage information
    (``stages`` all falsy) or with one phase only, the result is ``score / max``.
    """
    ands = [i for i, st in enumerate(stages) if st == "AND"]
    ors = [i for i, st in enumerate(stages) if st == "OR"]
    top = max(scores, default=0.0)
    scale_all = top if top > 0 else 1.0
    if not ands or not ors:
        return [score / scale_all for score in scores]
    and_top = max(scores[i] for i in ands)
    and_scale = and_top if and_top > 0 else 1.0
    or_top = max(scores[i] for i in ors)
    or_scale = or_top if or_top > 0 else 1.0
    floor_and = min(scores[i] / and_scale for i in ands)
    out = [0.0] * len(scores)
    for i in ands:
        out[i] = scores[i] / and_scale
    for i in ors:
        out[i] = (scores[i] / or_scale) * floor_and * 0.999
    for i, st in enumerate(stages):
        if st not in ("AND", "OR"):
            out[i] = scores[i] / scale_all
    return out
