"""Window rescoring after a failed kb-level Q-GATE.

When no qualified candidate reaches J 2.0 after every round, the top JEV-ranked
chunks (J >= 1.0, at most ``window_seed_count``) become seeds. Each seed and its
previous and next chunk of the same document (chunk ids differ by one) form one
window, which JEV scores as a single candidate. Adjacent seeds share one window.
A window with J >= 2.0 and a qualified type makes the result a normal kb result
whose first source is the window. Seeds are ranked by J, never by BM25.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .chunk_types import ChunkIdentity
from .intent import type_fit

WINDOW_SEPARATOR = "\n"
# The longest overlap (at most 200 characters) between a chunk's end and
# the next chunk's start is kept once; a single shared character counts as
# coincidence (e.g. "$") and is kept (minimum 2).
OVERLAP_MAX = 200
OVERLAP_MIN = 2


def _score(row: Mapping[str, Any]) -> float | None:
    value = row.get("jev_score")
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_id(row: Mapping[str, Any]) -> int | None:
    value = row.get("chunk_id")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _identity(row: Mapping[str, Any]) -> Any:
    chunk = _int_id(row)
    if chunk is not None:
        return (str(row.get("document_key") or ""), chunk)
    return ChunkIdentity.of(row)[0]


def select_seeds(
    rows: Sequence[dict[str, Any]],
    *,
    count: int,
    min_j: float = 1.0,
) -> list[dict[str, Any]]:
    """Top ``count`` rows by J (ties keep input order), J >= ``min_j``, one per chunk."""
    eligible = [
        (index, row, score)
        for index, row in enumerate(rows)
        if (score := _score(row)) is not None and score >= float(min_j)
    ]
    eligible.sort(key=lambda item: (-item[2], item[0]))
    seeds: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for _index, row, _value in eligible:
        if len(seeds) >= max(0, int(count)):
            break
        key = _identity(row)
        if key in seen:
            continue
        seen.add(key)
        seeds.append(row)
    return seeds


def _text(row: Mapping[str, Any]) -> str:
    return str(row.get("content") or "")


def _overlap(left: str, right: str) -> int:
    """Length of the longest suffix of ``left`` that prefixes ``right`` (2..200, else 0)."""
    for size in range(min(OVERLAP_MAX, len(left), len(right)), OVERLAP_MIN - 1, -1):
        if left.endswith(right[:size]):
            return size
    return 0


def _joined(rows: Sequence[Mapping[str, Any]]) -> str:
    text = ""
    for index, row in enumerate(rows):
        part = _text(row)
        if index == 0:
            text = part
            continue
        text = text + WINDOW_SEPARATOR + part[_overlap(text, part):]
    return text


def _pages(rows: Sequence[Mapping[str, Any]]) -> list[int]:
    pages = {
        int(row["page"])
        for row in rows
        if isinstance(row.get("page"), int) and not isinstance(row.get("page"), bool)
    }
    return sorted(pages)


def build_windows(
    seeds: Sequence[dict[str, Any]],
    corpus: Sequence[dict[str, Any]],
    *,
    hit_offsets: Mapping[int, int] | None = None,
    char_limit: int = 4000,
) -> list[dict[str, Any]]:
    """One window per run of adjacent seeds: previous chunk + seeds + next chunk.

    Neighbours come from ``corpus`` (same ``document_key``, chunk id one below
    the first seed / one above the last). Over ``char_limit`` characters the
    neighbour farther from the hit is dropped (a tie drops the next side); the
    seed and the near side stay even if still long (the judge windows a long
    candidate around the query hit). A single neighbour that makes the window
    too long is dropped, and a seed left alone forms no window. Text that
    overlaps between adjacent members (2 to 200 characters) is kept once.
    ``page``, ``page_index`` and ``section`` come from the best-J seed. The
    hit is the first seed's
    ``hit_offsets[chunk_id]`` (default: half its length), counted from the
    start of the seed run. Windows keep seed order (best J first).
    """
    offsets = dict(hit_offsets or {})
    by_position: dict[tuple[str, int], dict[str, Any]] = {}
    for row in corpus:
        chunk = _int_id(row)
        if chunk is not None:
            by_position.setdefault((str(row.get("document_key") or ""), chunk), row)
    seed_positions: dict[tuple[str, int], dict[str, Any]] = {}
    for seed in seeds:
        chunk = _int_id(seed)
        if chunk is not None:
            seed_positions.setdefault((str(seed.get("document_key") or ""), chunk), seed)
    used: set[Any] = set()
    windows: list[dict[str, Any]] = []
    for seed in seeds:
        key = _identity(seed)
        if key in used:
            continue
        document_key = str(seed.get("document_key") or "")
        chunk = _int_id(seed)
        if chunk is None:
            run = [seed]
        else:
            low = high = chunk
            while (document_key, low - 1) in seed_positions:
                low -= 1
            while (document_key, high + 1) in seed_positions:
                high += 1
            run = [seed_positions[(document_key, value)] for value in range(low, high + 1)]
        used.update(_identity(item) for item in run)
        previous = next_row = None
        first_id = _int_id(run[0])
        last_id = _int_id(run[-1])
        if first_id is not None:
            previous = by_position.get((document_key, first_id - 1))
        if last_id is not None:
            next_row = by_position.get((document_key, last_id + 1))
        members = [*([previous] if previous else []), *run, *([next_row] if next_row else [])]
        if len(_joined(members)) > int(char_limit) and previous and next_row:
            block = _joined(run)
            position = next(index for index, item in enumerate(run) if item is seed)
            start = len(_joined(run[:position])) + len(WINDOW_SEPARATOR) if position else 0
            hit = offsets.get(chunk) if chunk is not None else None
            if hit is None:
                hit = len(_text(seed)) // 2
            hit = start + max(0, min(int(hit), len(_text(seed))))
            before = hit
            after = len(block) - hit
            if after >= before:
                members = [previous, *run]
            else:
                members = [*run, next_row]
        elif len(_joined(members)) > int(char_limit) and (previous or next_row):
            # A single neighbour that makes the window too long is dropped.
            members = list(run)
        if len(members) == 1:
            # The seed alone is not a window (same text, already judged).
            continue
        windows.append(
            {
                "document_key": document_key,
                "members": list(members),
                "seed": seed,
                "seeds": list(run),
                "page": seed.get("page"),
                "page_index": seed.get("page_index"),
                "section": seed.get("section"),
                "chunk_ids": [ChunkIdentity.of(row)[0] for row in members],
                "seed_chunk_ids": [ChunkIdentity.of(row)[0] for row in run],
                "pages": _pages(members),
                "text": _joined(members),
            }
        )
    return windows


def window_qualified(
    j: float | None,
    labels: Sequence[str] | None,
    required_types: Sequence[str] | None,
    threshold: float = 2.0,
) -> bool:
    """J >= ``threshold`` and, when types are required, a fitting label (Q-GATE rule)."""
    if j is None or isinstance(j, bool):
        return False
    try:
        value = float(j)
    except (TypeError, ValueError):
        return False
    if value < float(threshold):
        return False
    required = tuple(required_types or ())
    if not required:
        return True
    return type_fit(list(labels or []), required) > 0


__all__ = ["WINDOW_SEPARATOR", "build_windows", "select_seeds", "window_qualified"]
