"""Rank rows of one full-text query that ran in an AND phase and an OR phase."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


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


__all__ = ["phase_normalized"]
