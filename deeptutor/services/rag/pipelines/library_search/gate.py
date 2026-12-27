"""Rank JEV-scored candidates and keep a soft per-concept seat in the returned top-k."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .config import DEFAULT_CONCEPT_SOFT_MIN_JEV as CONCEPT_SOFT_MIN_JEV
from .intent import type_fit


def _score_value(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def rank_scored_candidates(
    candidates: Sequence[dict[str, Any]],
    *,
    required_types: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """Order by JEV desc (unscored last), then type fit, BM25, first index."""
    required = tuple(required_types or ())

    def key(item: dict[str, Any]) -> tuple[Any, ...]:
        jev = _score_value(item.get("jev_score"))
        return (
            1 if item.get("backfill") else 0,  # In-discipline layer first
            1 if jev is None else 0,
            -(jev or 0.0),
            -type_fit(list(item.get("chunk_types") or []), required),
            -float(item.get("bm25_score") or 0.0),
            int(item.get("_first_index") or 0),
        )

    return sorted(candidates, key=key)


class ConceptQuota:
    """Per-concept seats inside the returned top-k of a multi-concept question.

    Each concept keeps up to ``minimum`` *qualified* seats (the
    existing quota). There is also a soft seat: a concept with no row in
    the top-k gets its best row with ``jev_score >= soft_min_jev`` (inclusive),
    which replaces the lowest-ranked row that is not protected. Protected rows
    are the qualified-quota rows, soft seats already added, and the only top-k
    row of another concept (so every concept that had a seat keeps one). Absent
    concepts are served in concept order; with no unprotected row left, or no
    row at the threshold, nothing is inserted and the top-k is unchanged.
    Rows without a JEV score and marked back-fill rows never take a soft seat.
    """

    def __init__(
        self,
        *,
        top_k: int,
        concepts: Sequence[str],
        minimum: int = 3,
        soft_min_jev: float = CONCEPT_SOFT_MIN_JEV,
    ) -> None:
        self.limit = max(0, int(top_k))
        self.floor = max(0, int(minimum))
        self.concepts = tuple(concepts)
        self.soft_min_jev = float(soft_min_jev)

    def _qualified(self, ranked: Sequence[dict[str, Any]]) -> list[int]:
        reserved: set[int] = set()
        for concept in self.concepts:
            taken = 0
            for index, item in enumerate(ranked):
                if taken >= self.floor:
                    break
                if index in reserved:
                    continue
                if item.get("concept") == concept and item.get("qualified") is True:
                    reserved.add(index)
                    taken += 1
        return sorted(reserved)[: self.limit]

    def _best_soft_row(
        self, ranked: Sequence[dict[str, Any]], concept: str, chosen: set[int]
    ) -> int | None:
        best: tuple[float, int] | None = None
        for index, item in enumerate(ranked):
            if index in chosen or item.get("concept") != concept or item.get("backfill"):
                continue
            jev = _score_value(item.get("jev_score"))
            if jev is None or jev < self.soft_min_jev:
                continue
            if best is None or jev > best[0]:
                best = (jev, index)
        return best[1] if best is not None else None

    def _victim(
        self, ranked: Sequence[dict[str, Any]], chosen: set[int], protected: set[int]
    ) -> int | None:
        counts: dict[Any, int] = {}
        for index in chosen:
            owner = ranked[index].get("concept")
            counts[owner] = counts.get(owner, 0) + 1
        for index in sorted(chosen, reverse=True):
            if index in protected:
                continue
            owner = ranked[index].get("concept")
            if owner in self.concepts and counts.get(owner, 0) <= 1:
                continue
            return index
        return None

    def _add_soft_seats(
        self, ranked: Sequence[dict[str, Any]], chosen: set[int], protected: set[int]
    ) -> None:
        for concept in self.concepts:
            if any(ranked[index].get("concept") == concept for index in chosen):
                continue
            best = self._best_soft_row(ranked, concept, chosen)
            if best is None:
                continue
            victim = self._victim(ranked, chosen, protected)
            if victim is None:
                continue
            chosen.discard(victim)
            chosen.add(best)
            protected.add(best)

    def select(self, ranked: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        keep = self._qualified(ranked)
        chosen = set(keep)
        for index in range(len(ranked)):
            if len(chosen) >= self.limit:
                break
            chosen.add(index)
        self._add_soft_seats(ranked, chosen, set(keep))
        return [ranked[index] for index in sorted(chosen)]


def select_top_with_concept_quota(
    ranked: Sequence[dict[str, Any]],
    *,
    top_k: int,
    concepts: Sequence[str],
    minimum: int = 3,
) -> list[dict[str, Any]]:
    """Qualified seats per concept plus the soft seat (``ConceptQuota``)."""
    return ConceptQuota(top_k=top_k, concepts=concepts, minimum=minimum).select(ranked)


__all__ = [
    "CONCEPT_SOFT_MIN_JEV",
    "ConceptQuota",
    "rank_scored_candidates",
    "select_top_with_concept_quota",
]
