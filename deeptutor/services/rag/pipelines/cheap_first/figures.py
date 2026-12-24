"""Deterministic figure candidate construction, selection and display projection.

icon/weak filters before judging, and ``choose_figures`` (threshold,
caps, degraded fallback, forced cited figures and medicine-only
borrowing, discipline route tie-break).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator, Sequence
from dataclasses import dataclass, field
import inspect
import json
import logging
import math
from typing import Any, Iterable, Mapping

from deeptutor.services.rag.source_visuals import FigureLabelParser
from deeptutor.services.rag.tm_blocks.caption_binding import nearest_page_group

_ORIGIN_RANK = {
    "explicit_label": 0,
    "block_ids": 1,
    "page_window": 2,
}

LabelKey = tuple[str, str]
logger = logging.getLogger(__name__)
# A uniquely matched label is forced only within
# this many pages of the anchor page; farther matches compete on probability.
UNIQUE_FORCE_MAX_PAGES = 20


def citable_reference(reference: Any) -> bool:
    """A citation names a numbered figure/table; "续表" and bare prefixes do not."""
    label = str(getattr(reference, "label", "") or "")
    if not label or getattr(reference, "continued", False):
        return False
    return any(character.isdigit() for character in label)


def citable_references(text: str) -> list[Any]:
    return [ref for ref in FigureLabelParser.references(text) if citable_reference(ref)]


@dataclass
class FigureCandidate:
    """One deduplicated asset and every source rule that recalled it."""

    asset_id: str
    document_key: str
    source_hash: str
    file_name: str
    visual_kind: str
    figure_label: str | None
    caption: str
    page_context: str
    page: int | None
    page_index: int | None
    block_id: str
    block_order: int
    origins: set[str] = field(default_factory=set)
    page_distance: float = math.inf
    explicit_occurrence: int = 1 << 30
    source_rank: int = 1 << 30
    for_chunk_ids: list[str] = field(default_factory=list)
    image_asset: Any | None = field(default=None, repr=False)
    # No caption, no label, not referenced; ranked after every other candidate
    weak_candidate: bool = False
    # Longest bbox side in PDF points; None when the bbox is unknown.
    bbox_longest_side_pt: float | None = None
    # The bound caption alone ("" when none was bound).
    bound_caption: str = ""
    # visual_blocks.image_sha256; same-image candidates are judged once.
    image_sha256: str | None = None
    # visual_blocks.mime_type / size, so image loading skips the manifest.
    mime_type: str | None = None
    size: int | None = None
    # Every (kind, label) key a citation matched in visual_labels;
    # None for candidates not made by the builder (matched on ``figure_label``).
    explicit_keys: set[LabelKey] | None = None
    # Keys for which the anchor source may force this asset (unique
    # match, or inside the nearest-page group); None outside the builder.
    forceable_keys: set[LabelKey] | None = None

    @property
    def origin(self) -> str:
        if not self.origins:
            return "page_window"
        return min(
            self.origins,
            key=lambda value: (_ORIGIN_RANK.get(value, 99), value),
        )

    @property
    def sort_key(self) -> tuple[Any, ...]:
        return (
            1 if self.weak_candidate else 0,
            _ORIGIN_RANK.get(self.origin, 99),
            self.page_distance,
            self.explicit_occurrence,
            int(self.block_order),
            self.block_id,
            self.source_rank,
        )


@dataclass(frozen=True)
class FigureCandidateSet:
    """The untruncated universe plus the bounded candidates sent to JEV."""

    candidates: tuple[FigureCandidate, ...]
    candidate_count: int
    # Every merged candidate before truncation (forced figures come from here).
    universe: tuple[FigureCandidate, ...] = ()


class FigureCandidateBuilder:
    """Apply the three-source union and the locked 8/12 truncation."""

    PER_SOURCE_LIMIT = 8
    TOTAL_LIMIT = 12

    @staticmethod
    def _source_pages(source: Mapping[str, Any]) -> tuple[int, ...]:
        values: list[int] = []
        page_index = source.get("page_index")
        if type(page_index) is int and page_index >= 0:
            values.append(page_index)
        elif isinstance(page_index, (list, tuple)):
            values.extend(
                value
                for value in page_index
                if type(value) is int and value >= 0
            )
        for key in ("page_indices", "page_range"):
            raw = source.get(key)
            if isinstance(raw, (list, tuple)):
                for value in raw:
                    if type(value) is int and value >= 0:
                        values.append(value)
            elif isinstance(raw, str):
                bounds = [
                    int(value)
                    for value in raw.replace("–", "-").replace("—", "-").split("-")
                    if value.strip().isdigit()
                ]
                if len(bounds) == 2 and bounds[0] <= bounds[1]:
                    values.extend(range(bounds[0], bounds[1] + 1))
        pages = source.get("pages")
        if isinstance(pages, (list, tuple)):
            for value in pages:
                if type(value) is int and value > 0:
                    values.append(value - 1)
        return tuple(dict.fromkeys(values))

    @staticmethod
    def _nearest_label_rows(
        rows: list[dict[str, Any]],
        citing_page: int | None,
    ) -> list[dict[str, Any]]:
        """A reference matching several figures of one book keeps the
        nearest adjacent-page group within 5 pages of the citing chunk. When no group is
        that near, or the chunk has no page, the rows are kept unchanged (nothing is
        deleted)."""
        kept, _forceable = FigureCandidateBuilder._label_groups(rows, citing_page, None)
        return kept

    @staticmethod
    def _display_key(row: Mapping[str, Any]) -> LabelKey:
        labels = FigureLabelParser.references(str(row.get("figure_label") or ""))
        return (labels[0].kind, labels[0].label) if labels else ("", "")

    @staticmethod
    def _label_groups(
        rows: list[dict[str, Any]],
        citing_page: int | None,
        matches: Mapping[str, set[LabelKey]] | None,
    ) -> tuple[list[dict[str, Any]], dict[str, set[LabelKey]]]:
        """Same-image retention plus the forcing rule, per matched label key.

        A key forces its asset when it matches one
        asset only and that asset is within ``UNIQUE_FORCE_MAX_PAGES`` (20) pages of the
        citing page, or when the asset is in the nearest page group (within 5 pages).
        Anything else (far unique match, ambiguous key without a near group, unknown
        pages) forces nothing but stays a normal, judged candidate.
        """
        groups: dict[LabelKey, list[dict[str, Any]]] = {}
        for row in rows:
            asset = str(row.get("asset_id") or "")
            keys = (matches or {}).get(asset) if matches is not None else None
            for key in keys or {FigureCandidateBuilder._display_key(row)}:
                groups.setdefault(key, []).append(row)
        kept_ids: set[int] = set()
        forceable: dict[str, set[LabelKey]] = {}
        for key, group in groups.items():
            pages = [
                int(row["page_index"])
                for row in group
                if type(row.get("page_index")) is int
            ]
            near = (
                nearest_page_group(citing_page, pages)
                if citing_page is not None and pages
                else None
            )
            if citing_page is not None and len(set(pages)) > 1 and near is not None:
                kept_ids.update(id(row) for row in group if row.get("page_index") in near)
            else:
                kept_ids.update(id(row) for row in group)
            if key == ("", ""):
                continue
            assets = {str(row.get("asset_id") or "") for row in group}
            for row in group:
                page = row.get("page_index")
                unique_near = (
                    len(assets) == 1
                    and citing_page is not None
                    and type(page) is int
                    and abs(page - citing_page) <= UNIQUE_FORCE_MAX_PAGES
                )
                if unique_near or (near is not None and page in near):
                    forceable.setdefault(str(row.get("asset_id") or ""), set()).add(key)
        if citing_page is None:
            kept = list(rows)
        else:
            kept = [row for row in rows if id(row) in kept_ids]
        return kept, forceable

    @staticmethod
    def _label_matches(
        reader: Any,
        document_key: str,
        source_hash: str,
        wanted: list[LabelKey],
    ) -> dict[str, set[LabelKey]] | None:
        """Asset -> matched keys, when the reader can tell (else None)."""
        lookup = getattr(reader, "label_matches", None)
        if lookup is None or not wanted:
            return None
        found: dict[str, set[LabelKey]] = {}
        for asset_id, kind, label in lookup(document_key, source_hash, wanted):
            found.setdefault(str(asset_id), set()).add((str(kind), str(label)))
        return found

    @staticmethod
    def _display_caption(row: Mapping[str, Any]) -> str:
        """OCR caption plus the additive bound caption (never replaced)."""
        own = str(row.get("caption") or "")
        bound = str(row.get("bound_caption") or "")
        return f"{own} {bound}".strip() if bound else own

    @staticmethod
    def _row_key(row: Mapping[str, Any]) -> str:
        return str(row.get("asset_id") or "")

    @classmethod
    def _reference_text(cls, source: Mapping[str, Any]) -> str:
        # A chunk's own leading caption line is never a citation, in both
        # the block_ids (reference_text) and the plain-text branch.
        raw = (
            source.get("reference_text")
            if source.get("block_ids")
            else source.get("text")
        )
        kept: list[str] = []
        for line in str(raw or "").splitlines():
            stripped = line.lstrip()
            if any(
                reference.start == 0
                for reference in FigureLabelParser.references(stripped)
            ):
                continue
            kept.append(line)
        return "\n".join(kept)

    @staticmethod
    def _merge(
        values: dict[str, FigureCandidate],
        row: Mapping[str, Any],
        *,
        origin: str,
        chunk_id: str,
        source_rank: int,
        page_distance: float,
        explicit_occurrence: int,
        explicit_keys: set[LabelKey] | None = None,
        forceable_keys: set[LabelKey] | None = None,
    ) -> FigureCandidate:
        key = FigureCandidateBuilder._row_key(row)
        candidate = values.get(key)
        if candidate is None:
            candidate = FigureCandidate(
                asset_id=key,
                document_key=str(row.get("document_key") or ""),
                source_hash=str(row.get("source_hash") or ""),
                file_name=str(row.get("file_name") or ""),
                visual_kind=str(row.get("kind") or "image"),
                figure_label=(
                    str(row["figure_label"])
                    if row.get("figure_label") not in (None, "")
                    else None
                ),
                caption=FigureCandidateBuilder._display_caption(row),
                page_context=str(row.get("page_context") or ""),
                page=row.get("page"),
                page_index=row.get("page_index"),
                block_id=str(row.get("block_id") or ""),
                block_order=int(row.get("block_order") or 0),
                weak_candidate=bool(row.get("weak_candidate")),
                bbox_longest_side_pt=bbox_longest_side(row.get("bbox_json")),
                bound_caption=str(row.get("bound_caption") or ""),
                image_sha256=str(row.get("image_sha256") or "") or None,
                mime_type=str(row.get("mime_type") or "") or None,
                size=row.get("size") if type(row.get("size")) is int else None,
            )
            values[key] = candidate
        candidate.origins.add(origin)
        if explicit_keys is not None:
            candidate.explicit_keys = (candidate.explicit_keys or set()) | explicit_keys
            candidate.forceable_keys = (candidate.forceable_keys or set()) | (
                forceable_keys or set()
            )
        candidate.page_distance = min(candidate.page_distance, page_distance)
        candidate.explicit_occurrence = min(
            candidate.explicit_occurrence,
            explicit_occurrence,
        )
        candidate.source_rank = min(candidate.source_rank, source_rank)
        if chunk_id and chunk_id not in candidate.for_chunk_ids:
            candidate.for_chunk_ids.append(chunk_id)
        return candidate

    def build(
        self,
        sources: list[dict[str, Any]],
        reader: Any,
        exclude_asset_ids: Sequence[str] = (),
    ) -> FigureCandidateSet:
        """``exclude_asset_ids``: figures the caller holds; they and copies of their image stay out."""
        held = set(exclude_asset_ids)
        held_images = reader.image_digests(exclude_asset_ids) if held else set()

        def new(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if not held:
                return rows
            return [
                row
                for row in rows
                if row.get("asset_id") not in held and row.get("image_sha256") not in held_images
            ]

        universe: dict[str, FigureCandidate] = {}
        selected: dict[str, FigureCandidate] = {}
        parser = FigureLabelParser()
        anchor_seen = False
        for source_rank, source in enumerate(sources, 1):
            if source.get("neighbor_of") is not None:
                continue
            document_key = str(source.get("document_key") or "")
            source_hash = str(source.get("source_digest") or "")
            chunk_id = str(source.get("chunk_id") or "")
            if not document_key or not source_hash:
                continue
            # Forcing is decided for the anchor (first usable source) only.
            is_anchor = not anchor_seen
            anchor_seen = True
            pages = self._source_pages(source)
            nearby_rows: list[dict[str, Any]] = []
            if pages:
                nearby_rows = new(reader.page_window(document_key, source_hash, pages))
            page_by_asset = {
                self._row_key(row): float(
                    min(abs(int(row.get("page_index")) - page) for page in pages)
                )
                for row in nearby_rows
                if type(row.get("page_index")) is int
            }
            # "续表" and unnumbered prefixes recall nothing.
            references = citable_references(self._reference_text(source))
            occurrence: dict[LabelKey, int] = {}
            for index, ref in enumerate(references):
                occurrence.setdefault((ref.kind, ref.label), index)
            wanted = [(ref.kind, ref.label) for ref in references]
            label_rows = new(reader.labels(document_key, source_hash, wanted))
            matches = self._label_matches(reader, document_key, source_hash, wanted)
            explicit_rows, forceable = self._label_groups(
                label_rows,
                pages[0] if pages else None,
                matches,
            )
            block_rows = new(
                reader.block_ids(document_key, source_hash, source.get("block_ids") or ())
            )
            per_source: dict[str, FigureCandidate] = {}
            for row in explicit_rows:
                asset = self._row_key(row)
                keys = (matches or {}).get(asset) if matches is not None else None
                keys = set(keys) if keys else {self._display_key(row)}
                keys.discard(("", ""))
                first = min((occurrence.get(key, 1 << 30) for key in keys), default=1 << 30)
                allowed = set(forceable.get(asset, set())) if is_anchor else set()
                for target in (universe, per_source):
                    self._merge(
                        target,
                        row,
                        origin="explicit_label",
                        chunk_id=chunk_id,
                        source_rank=source_rank,
                        page_distance=page_by_asset.get(asset, math.inf),
                        explicit_occurrence=first,
                        explicit_keys=keys,
                        forceable_keys=allowed,
                    )
            for origin, origin_rows in (("block_ids", block_rows), ("page_window", nearby_rows)):
                for row in origin_rows:
                    for target in (universe, per_source):
                        self._merge(
                            target,
                            row,
                            origin=origin,
                            chunk_id=chunk_id,
                            source_rank=source_rank,
                            page_distance=page_by_asset.get(self._row_key(row), math.inf),
                            explicit_occurrence=1 << 30,
                        )
            for candidate in sorted(per_source.values(), key=lambda item: item.sort_key)[
                : self.PER_SOURCE_LIMIT
            ]:
                existing = selected.get(candidate.asset_id)
                if existing is None:
                    existing = FigureCandidate(
                        asset_id=candidate.asset_id,
                        document_key=candidate.document_key,
                        source_hash=candidate.source_hash,
                        file_name=candidate.file_name,
                        visual_kind=candidate.visual_kind,
                        figure_label=candidate.figure_label,
                        caption=candidate.caption,
                        page_context=candidate.page_context,
                        page=candidate.page,
                        page_index=candidate.page_index,
                        block_id=candidate.block_id,
                        block_order=candidate.block_order,
                        weak_candidate=candidate.weak_candidate,
                        bbox_longest_side_pt=candidate.bbox_longest_side_pt,
                        bound_caption=candidate.bound_caption,
                        image_sha256=candidate.image_sha256,
                        mime_type=candidate.mime_type,
                        size=candidate.size,
                    )
                    selected[candidate.asset_id] = existing
                existing.origins.update(candidate.origins)
                if candidate.explicit_keys is not None:
                    existing.explicit_keys = (existing.explicit_keys or set()) | candidate.explicit_keys
                    existing.forceable_keys = (existing.forceable_keys or set()) | (
                        candidate.forceable_keys or set()
                    )
                existing.page_distance = min(
                    existing.page_distance,
                    candidate.page_distance,
                )
                existing.explicit_occurrence = min(
                    existing.explicit_occurrence,
                    candidate.explicit_occurrence,
                )
                existing.source_rank = min(existing.source_rank, candidate.source_rank)
                for value in candidate.for_chunk_ids:
                    if value not in existing.for_chunk_ids:
                        existing.for_chunk_ids.append(value)
        bounded = sorted(selected.values(), key=lambda item: item.sort_key)[
            : self.TOTAL_LIMIT
        ]
        return FigureCandidateSet(
            candidates=tuple(bounded),
            candidate_count=len(universe),
            universe=tuple(sorted(universe.values(), key=lambda item: item.sort_key)),
        )


# ---- selection -------------------------------------------------------

# Icon and weak-candidate size floors, in PDF points.
ICON_MIN_LONGEST_SIDE_PT = 25.0
WEAK_MIN_LONGEST_SIDE_PT = 50.0
# Remaining weak candidates are judged only when fewer non-weak candidates remain.
WEAK_JUDGE_MIN_NON_WEAK = 4
# Candidates sent to the judge in one call, forced ones included (builder total limit).
JUDGE_INPUT_LIMIT = FigureCandidateBuilder.TOTAL_LIMIT
# Forced (cited) figures per call; further cited figures compete normally.
MAX_FORCED = 4
FIGURE_KIND = "figure"
TABLE_KIND = "table"
# Figures per endpoint call (one blueprint step) and per whole question.
STEP_FIGURE_CAP = 2
# Coarse candidates per step shown to the tutor's planner (no JEV).
CANDIDATE_CAP = 4
CANDIDATES_MODE = "candidates"
WHOLE_QUESTION_FIGURE_CAP = 4
DEGRADED_WARNING = "figure_selection_degraded"

# Question discipline labels of
# doc_meta mapped onto figure routes, checked in the order math, engineering,
# physics, medicine; anything else is "other". Books carry a main discipline
# (``ScopeCatalog.raw_names`` emits it next to the fine label), so the main labels
# ``engineering``, ``cs`` and ``medical`` must map here too.
MATH_LABELS = frozenset({"math"})
ENGINEERING_LABELS = frozenset(
    {
        "engineering",
        "cs",
        "electronics",
        "signal",
        "embedded",
        "fpga",
        "computer_systems",
        "networking",
        "ml_optimization",
    }
)
PHYSICS_LABELS = frozenset({"physics"})
MEDICINE_LABELS = frozenset({"medicine", "medical", "medical_chemistry"})
DISCIPLINE_ROUTES = ("math", "engineering", "physics", "medicine", "other")
# Only this route may borrow figures from another book.
BORROW_ROUTE = "medicine"


def bbox_longest_side(raw: Any) -> float | None:
    """Longest side of an ``[x0, y0, x1, y1]`` bbox (JSON text or sequence); None if unknown."""
    value = raw
    if isinstance(value, (str, bytes)):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value[:4])
    except (TypeError, ValueError):
        return None
    side = max(abs(x1 - x0), abs(y1 - y0))
    if not math.isfinite(side) or side <= 0.0:
        return None
    return side


def filter_candidates_for_judging(
    candidates: Iterable[FigureCandidate],
    *,
    route: str | None = None,
) -> list[FigureCandidate]:
    """Drop icons and small weak candidates; weak ones join only when non-weak are few.

    Unknown bboxes are never excluded by size. Order is kept; weak candidates go last.
    With a route other than medicine, weak candidates are
    excluded entirely; ``route=None`` keeps the route-independent weak rule.
    """
    non_weak: list[FigureCandidate] = []
    weak: list[FigureCandidate] = []
    for candidate in candidates:
        side = getattr(candidate, "bbox_longest_side_pt", None)
        if side is not None and side < ICON_MIN_LONGEST_SIDE_PT:
            continue
        if getattr(candidate, "weak_candidate", False):
            if side is not None and side < WEAK_MIN_LONGEST_SIDE_PT:
                continue
            weak.append(candidate)
        else:
            non_weak.append(candidate)
    if route is not None and route != BORROW_ROUTE:
        return non_weak
    if len(non_weak) < WEAK_JUDGE_MIN_NON_WEAK:
        return non_weak + weak
    return non_weak


def dedup_by_image(
    candidates: Iterable[FigureCandidate],
    seen: set[str] | None = None,
) -> list[FigureCandidate]:
    """One candidate per ``image_sha256`` (first wins); unknown hashes are kept."""
    seen = set() if seen is None else seen
    values: list[FigureCandidate] = []
    for candidate in candidates:
        digest = getattr(candidate, "image_sha256", None)
        if digest:
            if digest in seen:
                continue
            seen.add(digest)
        values.append(candidate)
    return values


def _label_keys(label: str | None) -> set[tuple[str, str]]:
    raw = str(label or "").strip()
    if not raw:
        return set()
    parsed = FigureLabelParser.references(raw)
    if parsed:
        return {(ref.kind, ref.label) for ref in parsed if ref.label}
    # A bare label such as "3-1" carries no kind; it matches a figure or table reference.
    clean = FigureLabelParser._label(raw)  # noqa: SLF001 - the parser's own normalization
    return {("figure", clean), ("table", clean)} if clean else set()


def cited_explicit_candidates(
    candidates: Iterable[FigureCandidate],
    *,
    anchor_text: str,
    anchor_document_key: str,
) -> list[FigureCandidate]:
    """explicit_label candidates of the anchor document whose label the anchor text cites.

    "续表" and unnumbered references cite nothing; a builder
    candidate matches on every key it was recalled by but only on keys the
    anchor may force (unique, or in the nearest group); figure citations
    match image/chart assets and table citations match table assets.
    """
    cited = {(ref.kind, ref.label) for ref in citable_references(str(anchor_text or ""))}
    if not cited or not anchor_document_key:
        return []
    found: list[FigureCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate.asset_id in seen:
            continue
        if "explicit_label" not in (getattr(candidate, "origins", None) or ()):
            continue
        if getattr(candidate, "document_key", None) != anchor_document_key:
            continue
        keys = getattr(candidate, "explicit_keys", None)
        if keys is None:
            keys = _label_keys(getattr(candidate, "figure_label", None))
        allowed = getattr(candidate, "forceable_keys", None)
        if allowed is not None:
            keys = set(keys) & set(allowed)
        asset_kind = TABLE_KIND if getattr(candidate, "visual_kind", "") == "table" else FIGURE_KIND
        if any(kind == asset_kind for kind, _label in set(keys) & cited):
            found.append(candidate)
            seen.add(candidate.asset_id)
    return found


def forced_candidates(
    candidates: Iterable[FigureCandidate],
    *,
    anchor_text: str,
    anchor_document_key: str,
) -> list[FigureCandidate]:
    """The cited figures that are forced, first citations first, at most MAX_FORCED."""
    cited = cited_explicit_candidates(
        candidates,
        anchor_text=anchor_text,
        anchor_document_key=anchor_document_key,
    )
    ordered = sorted(
        enumerate(cited),
        key=lambda item: (
            getattr(item[1], "explicit_occurrence", 1 << 30),
            getattr(item[1], "page_distance", math.inf),
            int(getattr(item[1], "block_order", 0) or 0),
            item[0],
        ),
    )
    return [candidate for _index, candidate in ordered][:MAX_FORCED]


def resolve_discipline_route(labels: Sequence[str]) -> str:
    """Tie-break: math, then engineering, then physics, then medicine, else other."""
    names = {str(label).strip() for label in labels or () if str(label).strip()}
    if names & MATH_LABELS:
        return "math"
    if names & ENGINEERING_LABELS:
        return "engineering"
    if names & PHYSICS_LABELS:
        return "physics"
    if names & MEDICINE_LABELS:
        return "medicine"
    return "other"


# Decided discipline main -> figure route ("other" skips figures with reason "discipline_other").
DISCIPLINE_FIGURE_ROUTES: dict[str, str] = {
    "math": "math",
    "cs": "engineering",
    "engineering": "engineering",
    "physics": "physics",
    "medical": "medicine",
    "chemistry": "medicine",
    "other": "other",
}


@dataclass(frozen=True)
class FigureChoice:
    """Outcome of one figure selection (whole question or one blueprint step)."""

    chosen: tuple[FigureCandidate, ...] = ()
    # Aligned with ``chosen``; None for figures chosen without a judge score (degraded).
    probabilities: tuple[float | None, ...] = ()
    forced_asset_ids: frozenset[str] = frozenset()
    borrowed_asset_ids: frozenset[str] = frozenset()
    status: str = "ok"
    warnings: tuple[str, ...] = ()
    viz_suggested: bool = False
    # Every list sent to the judge with its aligned scores (None when the call failed).
    judged: tuple[tuple[tuple[FigureCandidate, ...], tuple[float | None, ...] | None], ...] = ()


def _probability(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        return None
    return number


def _scores(raw: Any, size: int) -> tuple[float | None, ...] | None:
    """Aligned judge scores, or None when the judge was unavailable or incomplete."""
    if raw is None or isinstance(raw, (str, bytes)):
        return None
    try:
        values = list(raw)
    except TypeError:
        return None
    if len(values) != size:
        return None
    return tuple(_probability(value) for value in values)


def _unique(candidates: Iterable[FigureCandidate], skip: set[str]) -> list[FigureCandidate]:
    values: list[FigureCandidate] = []
    for candidate in candidates:
        if candidate.asset_id in skip:
            continue
        skip.add(candidate.asset_id)
        values.append(candidate)
    return values


def _ranked(
    batch: Sequence[FigureCandidate],
    scores: Sequence[float | None],
    threshold: float,
    forced_ids: frozenset[str],
) -> list[tuple[FigureCandidate, float]]:
    kept = [
        (index, candidate, score)
        for index, (candidate, score) in enumerate(zip(batch, scores, strict=True))
        if score is not None and score >= threshold
    ]
    kept.sort(key=lambda item: (item[1].asset_id not in forced_ids, -item[2], item[0]))
    return [(candidate, score) for _index, candidate, score in kept]


_JudgeSteps = Generator[list[FigureCandidate], Any, FigureChoice]


def _choice_steps(
    *,
    route: str | None,
    anchor_candidates: Sequence[FigureCandidate],
    anchor_text: str,
    anchor_document_key: str,
    threshold: float,
    cap: int,
    borrow_pools: Sequence[Sequence[FigureCandidate]],
) -> _JudgeSteps:
    """Selection as a generator: yields each list to judge, receives its raw scores."""
    limit = max(0, int(cap))
    threshold = float(threshold)
    # Route None (unclassified question) keeps the route-free weak rule.
    filter_route = None if route is None else str(route or "other")
    route = str(route or "other")
    forced = _unique(
        forced_candidates(
            anchor_candidates,
            anchor_text=anchor_text,
            anchor_document_key=anchor_document_key,
        ),
        set(),
    )
    forced = dedup_by_image(forced)
    forced_ids = frozenset(candidate.asset_id for candidate in forced)
    rest = _unique(
        filter_candidates_for_judging(anchor_candidates, route=filter_route), set(forced_ids)
    )
    # Same image judged once, the forced/earlier candidate wins.
    # Forced figures count toward the judge-input limit.
    batch = dedup_by_image(forced + rest)[:JUDGE_INPUT_LIMIT]
    judged: list[tuple[tuple[FigureCandidate, ...], tuple[float | None, ...] | None]] = []
    scores: tuple[float | None, ...] | None = ()
    if batch:
        scores = _scores((yield list(batch)), len(batch))
        judged.append((tuple(batch), scores))
    if scores is None:
        # Only cited explicit figures of the anchor document; never borrow.
        chosen = tuple(forced[:limit])
        return FigureChoice(
            chosen=chosen,
            probabilities=tuple(None for _ in chosen),
            forced_asset_ids=frozenset(candidate.asset_id for candidate in chosen),
            status="degraded",
            warnings=(DEGRADED_WARNING,),
            viz_suggested=not chosen and route != BORROW_ROUTE,
            judged=tuple(judged),
        )
    ranked = _ranked(batch, scores, threshold, forced_ids)[:limit]
    anchor_forced = frozenset(
        candidate.asset_id for candidate, _score in ranked if candidate.asset_id in forced_ids
    )

    def anchor_only(**extra: Any) -> FigureChoice:
        return FigureChoice(
            chosen=tuple(candidate for candidate, _score in ranked),
            probabilities=tuple(score for _candidate, score in ranked),
            forced_asset_ids=anchor_forced,
            viz_suggested=not ranked and route != BORROW_ROUTE,
            judged=tuple(judged),
            **extra,
        )

    # Medicine fills the slots the anchor book leaves free from the other refs'
    # books, in ref order; anchor figures keep their place first.
    if len(ranked) >= limit or route != BORROW_ROUTE or not borrow_pools:
        return anchor_only()
    pools = (yield _BORROW_POOLS_REQUEST) if callable(borrow_pools) else borrow_pools
    if pools is _BORROW_POOLS_FAILED:
        # Building the borrow pools failed; keep the anchor figures.
        return anchor_only(status="degraded", warnings=(DEGRADED_WARNING,))
    seen = {candidate.asset_id for candidate in batch}
    merged = _unique((candidate for pool in pools or () for candidate in pool), seen)
    anchor_images = {
        digest
        for candidate in anchor_candidates
        if (digest := getattr(candidate, "image_sha256", None))
    }
    borrow_batch = dedup_by_image(
        filter_candidates_for_judging(merged, route=route), anchor_images
    )[:JUDGE_INPUT_LIMIT]
    if not borrow_batch:
        return anchor_only()
    borrow_scores = _scores((yield list(borrow_batch)), len(borrow_batch))
    judged.append((tuple(borrow_batch), borrow_scores))
    if borrow_scores is None:
        # Nothing borrowed without a judge score; anchor figures stay.
        return anchor_only(status="degraded", warnings=(DEGRADED_WARNING,))
    borrowed = _ranked(borrow_batch, borrow_scores, threshold, frozenset())[: limit - len(ranked)]
    chosen_pairs = [*ranked, *borrowed]
    return FigureChoice(
        chosen=tuple(candidate for candidate, _score in chosen_pairs),
        probabilities=tuple(score for _candidate, score in chosen_pairs),
        forced_asset_ids=anchor_forced,
        borrowed_asset_ids=frozenset(candidate.asset_id for candidate, _score in borrowed),
        judged=tuple(judged),
    )


class _BorrowPoolsRequest:
    """Yielded by the selection generator when lazy borrow pools are needed."""


_BORROW_POOLS_REQUEST = _BorrowPoolsRequest()
# Sent back by a driver when the lazy borrow_pools callable raised.
_BORROW_POOLS_FAILED = _BorrowPoolsRequest()


def _sync_borrow_pools(borrow_pools: Any) -> Any:
    """Call lazy pools for the sync driver; an awaitable is refused, errors degrade."""
    try:
        pools = borrow_pools()
    except Exception:  # noqa: BLE001 - the anchor result must survive
        logger.warning("figure borrow pools failed", exc_info=True)
        return _BORROW_POOLS_FAILED
    if inspect.isawaitable(pools):
        close = getattr(pools, "close", None)
        if close is not None:
            close()
        raise TypeError(
            "choose_figures needs a synchronous borrow_pools callable; use achoose_figures"
        )
    return pools


async def _async_borrow_pools(borrow_pools: Any) -> Any:
    """Call (and await) lazy pools for the async driver; errors degrade."""
    try:
        pools = borrow_pools()
        if inspect.isawaitable(pools):
            pools = await pools
    except Exception:  # noqa: BLE001 - CancelledError and BaseException propagate
        logger.warning("figure borrow pools failed", exc_info=True)
        return _BORROW_POOLS_FAILED
    return pools

BorrowPools = (
    Sequence[Sequence[FigureCandidate]]
    | Callable[[], Sequence[Sequence[FigureCandidate]] | Awaitable[Sequence[Sequence[FigureCandidate]]]]
)


def choose_figures(
    *,
    route: str | None,
    anchor_candidates: Sequence[FigureCandidate],
    anchor_text: str,
    anchor_document_key: str,
    judge: Callable[[list[FigureCandidate]], Sequence[float | None] | None],
    threshold: float,
    cap: int,
    borrow_pools: BorrowPools = (),
) -> FigureChoice:
    """Select figures with a synchronous judge (aligned scores, or None if it failed).

    ``borrow_pools`` may be a zero-argument callable; it is called only when borrowing
    actually happens.
    """
    steps = _choice_steps(
        route=route,
        anchor_candidates=anchor_candidates,
        anchor_text=anchor_text,
        anchor_document_key=anchor_document_key,
        threshold=threshold,
        cap=cap,
        borrow_pools=borrow_pools,
    )
    try:
        batch = next(steps)
        while True:
            if batch is _BORROW_POOLS_REQUEST:
                batch = steps.send(_sync_borrow_pools(borrow_pools))
            else:
                batch = steps.send(judge(batch))
    except StopIteration as stop:
        return stop.value


async def achoose_figures(
    *,
    route: str | None,
    anchor_candidates: Sequence[FigureCandidate],
    anchor_text: str,
    anchor_document_key: str,
    judge: Callable[[list[FigureCandidate]], Awaitable[Sequence[float | None] | None]],
    threshold: float,
    cap: int,
    borrow_pools: BorrowPools = (),
) -> FigureChoice:
    """``choose_figures`` with an awaitable judge; lazy borrow pools may be awaitable."""
    steps = _choice_steps(
        route=route,
        anchor_candidates=anchor_candidates,
        anchor_text=anchor_text,
        anchor_document_key=anchor_document_key,
        threshold=threshold,
        cap=cap,
        borrow_pools=borrow_pools,
    )
    try:
        batch = next(steps)
        while True:
            if batch is _BORROW_POOLS_REQUEST:
                batch = steps.send(await _async_borrow_pools(borrow_pools))
            else:
                batch = steps.send(await judge(batch))
    except StopIteration as stop:
        return stop.value


def coarse_candidates(
    *,
    route: str | None,
    anchor_candidates: Sequence[FigureCandidate],
    anchor_text: str,
    anchor_document_key: str,
    cap: int = CANDIDATE_CAP,
) -> FigureChoice:
    """The batch the judge would see, without judging it.

    Forced (cited) anchor figures first, then the size-filtered rest; one candidate per image
    and at most ``cap``. No borrowing (borrowing needs judge scores) and no scores, so
    ``probabilities`` are None. The caller (the tutor's planner) chooses among them.
    """
    filter_route = None if route is None else str(route or "other")
    forced = dedup_by_image(
        _unique(
            forced_candidates(
                anchor_candidates,
                anchor_text=anchor_text,
                anchor_document_key=anchor_document_key,
            ),
            set(),
        )
    )
    forced_ids = frozenset(candidate.asset_id for candidate in forced)
    rest = _unique(
        filter_candidates_for_judging(anchor_candidates, route=filter_route), set(forced_ids)
    )
    chosen = tuple(dedup_by_image(forced + rest)[: max(0, int(cap))])
    return FigureChoice(
        chosen=chosen,
        probabilities=tuple(None for _ in chosen),
        forced_asset_ids=frozenset(c.asset_id for c in chosen if c.asset_id in forced_ids),
    )


def with_forced_from_universe(
    candidate_set: FigureCandidateSet,
    *,
    anchor_text: str,
    anchor_document_key: str,
) -> list[FigureCandidate]:
    """Bounded candidates plus forced anchor figures the 8/12 truncation cut off."""
    candidates = list(candidate_set.candidates)
    present = {candidate.asset_id for candidate in candidates}
    for candidate in forced_candidates(
        candidate_set.universe,
        anchor_text=anchor_text,
        anchor_document_key=anchor_document_key,
    ):
        if candidate.asset_id not in present:
            present.add(candidate.asset_id)
            candidates.append(candidate)
    return candidates


class FigureResultPresenter:
    """Project selected internal candidates onto the wire contract."""

    @staticmethod
    def present(
        candidates: Iterable[FigureCandidate],
    ) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for candidate in candidates:
            values.append(
                {
                    "asset_id": candidate.asset_id,
                    "kind": (
                        "table"
                        if candidate.visual_kind == "table"
                        else "figure"
                    ),
                    "figure_label": candidate.figure_label,
                    "caption": candidate.caption,
                    "page": candidate.page,
                    "page_index": candidate.page_index,
                    "source_document_key": candidate.document_key,
                    "origin": candidate.origin,
                    "for_chunk_ids": list(candidate.for_chunk_ids),
                    "selected": True,
                    "source_hash": candidate.source_hash,
                }
            )
        return values


__all__ = [
    "DEGRADED_WARNING",
    "DISCIPLINE_FIGURE_ROUTES",
    "DISCIPLINE_ROUTES",
    "ENGINEERING_LABELS",
    "FigureCandidate",
    "FigureCandidateBuilder",
    "FigureCandidateSet",
    "FigureChoice",
    "FigureResultPresenter",
    "ICON_MIN_LONGEST_SIDE_PT",
    "JUDGE_INPUT_LIMIT",
    "MEDICINE_LABELS",
    "PHYSICS_LABELS",
    "STEP_FIGURE_CAP",
    "WEAK_JUDGE_MIN_NON_WEAK",
    "WEAK_MIN_LONGEST_SIDE_PT",
    "WHOLE_QUESTION_FIGURE_CAP",
    "achoose_figures",
    "bbox_longest_side",
    "choose_figures",
    "cited_explicit_candidates",
    "filter_candidates_for_judging",
    "dedup_by_image",
    "forced_candidates",
    "citable_reference",
    "MAX_FORCED",
    "UNIQUE_FORCE_MAX_PAGES",
    "resolve_discipline_route",
    "with_forced_from_universe",
]
