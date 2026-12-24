"""Deterministic caption binding, nearest-page groups, front matter.

Frozen gates: ``tests/acceptance/figure_caption_binding/test_figure_caption_binding.py``.
Everything here is a pure function of page blocks: no I/O, no model calls. Binding is
an additive result; the OCR caption of a block is never modified.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
import re
import unicodedata

from deeptutor.services.rag.source_visuals import FigureLabelParser, FigureReference

from .models import TmBlock, TmPage

CAPTION_BIND_SOURCE = "bbox_bind"

TINY_BYTES = 3000
TINY_AREA = 3000.0
MIN_HORIZONTAL_OVERLAP = 0.5
MIN_GAP = -12.0
MAX_GAP = 150.0
GUARD_TEXT_MIN_CHARS = 60
GUARD_TEXT_OVERLAP = 0.3
PLAIN_CAPTION_MAX_CHARS = 220
TITLE_CAPTION_MAX_CHARS = 1500  # Capbind truncated to 400 before measuring, never applied
PARAGRAPH_TITLE_MAX_CHARS = 160
GUARD_B_TOLERANCE = 5.0
PANEL_SIDE_TOLERANCE = 12.0
PANEL_STACK_GAP = 60.0
PANEL_ROW_OVERLAP = 0.5
# Decision (gate conflict, see report): a stacked panel must be comparable in height
# to its anchor, otherwise a small closer figure would drag a distant one along.
PANEL_STACK_MIN_HEIGHT_RATIO = 0.5
PANEL_CAPTION_WIDTH = 0.6

VISUAL_KINDS = frozenset({"image", "chart", "table"})
_CAPTION_BLOCK_KINDS = frozenset({"text", "heading", "aside_text", "page_footnote"})
_EXCLUDED_CATEGORIES = frozenset(
    {"algorithm", "reference_content", "content", "abstract", "formula_number", "doc_title"}
)
_LATIN_PREFIX = re.compile(
    r"(?:figures?|figs?|abbildung|abb|tables?|tabelle|tab)(?=[\s.])", re.I
)
_JUNK = re.compile(r"^[\s*_#>|`~\-]+")
_REJECT_CONTINUATION = ("=", ";", "{")
_ZH_BODY_VERBS = (
    "所示", "表示", "给出", "显示", "说明", "可以", "是", "为", "中",
)
# Body verbs that follow a label in running text (word-boundary match after the label).
_EN_BODY = re.compile(
    r"^\s*(?:shows?|illustrates?|depicts?|presents?|gives?|is|are|was|were|can|has|have"
    r"|summari[sz]es|lists?|describes?|and|,|compares?|displays?|indicates?"
    r"|demonstrates?|represents?|provides?|reveals?|contains?|will|may|also|to|that|in|of)\b",
    re.I,
)
# Leading noise allowed before an anchored label (reference LEAD).
_LEAD_NOISE = re.compile(r"^[\s#*_>|\-\[\(（【`~]+")


@dataclass(frozen=True)
class CaptionBinding:
    kind: str
    target_block_id: str
    caption_block_id: str
    caption: str
    label: str
    side: str
    gap: float
    panel: bool
    sub_caption: str
    caption_source: str = CAPTION_BIND_SOURCE


@dataclass(frozen=True)
class _Candidate:
    block: TmBlock
    kind: str
    text: str
    reference: FigureReference


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split())


def _own_caption(blocks: Sequence[TmBlock], index: int) -> str:
    from .visuals import TmVisualBlockAssembler  # lazy: visuals imports this module

    block = blocks[index]
    own = " ".join(v.strip() for v in block.caption if str(v).strip())
    if not own:
        own = TmVisualBlockAssembler.adjacent_footnote_caption(blocks, index, block)
    return own


def _anchored_references(text: str) -> list[FigureReference]:
    """References that start the caption: ``(a) ... of Figure 9.1`` has none."""
    normalized = _LEAD_NOISE.sub("", unicodedata.normalize("NFKC", str(text or "")))
    return [r for r in FigureLabelParser.references(normalized) if r.start == 0 and r.label]


def _has_label(text: str) -> bool:
    return bool(_anchored_references(text))


def _first_label(text: str) -> tuple[str, str] | None:
    for ref in _anchored_references(text):
        if ref.label != "续表":
            return ref.kind, ref.label
    return None


def _is_tiny(block: TmBlock, sizes: Mapping[str, int] | None) -> bool:
    if sizes is not None:
        size = sizes.get(block.block_id)
        if size is not None and size < TINY_BYTES:
            return True
    if block.bbox is None:
        return True
    x0, y0, x1, y1 = block.bbox
    return (x1 - x0) * (y1 - y0) < TINY_AREA


def _hov(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Horizontal overlap divided by the narrower width."""
    overlap = min(a[2], b[2]) - max(a[0], b[0])
    narrow = min(a[2] - a[0], b[2] - b[0])
    return overlap / narrow if overlap > 0 and narrow > 0 else 0.0


def _candidate(block: TmBlock) -> _Candidate | None:
    """Caption-candidate recognition."""
    if block.kind not in _CAPTION_BLOCK_KINDS or block.bbox is None:
        return None
    category = (block.source_kind or "").casefold()
    if category in _EXCLUDED_CATEGORIES:
        return None
    text = _normalized(block.readable_text())
    text = _JUNK.sub("", text)
    if not text:
        return None
    title = category == "figure_title"
    # Text blocks; paragraph-title headings (<= 160 chars); figure_title (<= 1500).
    if not title and block.kind != "text":
        if block.kind != "heading" or category not in ("", "paragraph_title"):
            return None
        if len(text) > PARAGRAPH_TITLE_MAX_CHARS:
            return None
    limit = TITLE_CAPTION_MAX_CHARS if title else PLAIN_CAPTION_MAX_CHARS
    if len(text) > limit:
        return None
    if text[0].isascii() and text[0].isalpha() and not _LATIN_PREFIX.match(text):
        return None  # Latin prefix must be followed by whitespace or a period
    reference = next(
        (
            ref
            for ref in FigureLabelParser.references(text)
            if ref.start == 0 and ref.label and ref.label != "续表"
        ),
        None,
    )
    if reference is None:
        return None
    rest = text[reference.end :]
    if rest.lstrip().startswith(_REJECT_CONTINUATION):
        return None
    if not title:
        if rest.lstrip(":.,，、 ").startswith(_ZH_BODY_VERBS):
            return None
        if _EN_BODY.match(rest) and text[0].isascii():
            return None
    return _Candidate(block, reference.kind, text, reference)


def bind_page(
    blocks: Sequence[TmBlock],
    *,
    image_sizes: Mapping[str, int] | None = None,
    unavailable: Collection[str] = (),
) -> list[CaptionBinding]:
    """Bind captions to uncaptioned or label-less visuals on one page.

    ``unavailable``: block ids whose image file is missing or not indexed; they
    are ignored entirely (never a target, never a "closer figure" for guard (b)).
    """
    blocks = list(blocks)
    skipped = set(unavailable)
    labelled: set[tuple[str, str]] = set()
    targets: list[tuple[int, TmBlock]] = []
    visuals: list[TmBlock] = []  # non-tiny, with bbox
    for index, block in enumerate(blocks):
        if block.kind not in VISUAL_KINDS or block.bbox is None or block.block_id in skipped:
            continue
        own = _own_caption(blocks, index)
        label = _first_label(own)
        if label is not None:
            labelled.add(label)
        if _is_tiny(block, image_sizes):
            continue
        visuals.append(block)
        if str(block.image_path or "").strip() and not _has_label(own):
            targets.append((index, block))
    if not targets:
        return []
    kind_of = {b.block_id: ("table" if b.kind == "table" else "figure") for b in visuals}
    candidates = [
        c
        for block in blocks
        if (c := _candidate(block)) is not None and (c.kind, c.reference.label) not in labelled
    ]
    if not candidates:
        return []
    texts = [
        b
        for b in blocks
        if b.kind == "text" and (b.source_kind in (None, "text")) and b.bbox is not None
        and len(_normalized(b.text)) >= GUARD_TEXT_MIN_CHARS
    ]

    pairs: list[tuple[int, float, int, int, str]] = []
    for ti, (_, target) in enumerate(targets):
        tk = kind_of[target.block_id]
        tb = target.bbox
        for ci, cand in enumerate(candidates):
            if cand.kind != tk or cand.block is target:
                continue
            cb = cand.block.bbox
            if _hov(tb, cb) < MIN_HORIZONTAL_OVERLAP:
                continue
            for side in ("below", "above"):
                raw = cb[1] - tb[3] if side == "below" else tb[1] - cb[3]
                if not MIN_GAP <= raw <= MAX_GAP:
                    continue
                gap = max(0.0, raw)
                if _guarded(target, cand.block, side, tk, visuals, kind_of, texts):
                    continue
                first = "above" if tk == "table" else "below"
                pairs.append((0 if side == first else 1, gap, ti, ci, side))
    pairs.sort(key=lambda p: (p[0], p[1], p[2], p[3]))

    bound: dict[int, tuple[int, str, float, bool]] = {}
    used_captions: set[int] = set()
    for _rank, gap, ti, ci, side in pairs:
        if ti in bound or ci in used_captions:
            continue
        bound[ti] = (ci, side, gap, False)
        used_captions.add(ci)

    # Two different caption blocks with the same label on one page: keep the one
    # with the smaller gap (panel sharing of one caption block is not affected).
    by_label: dict[tuple[str, str], dict[int, float]] = {}
    for ti, (ci, _side, gap, _p) in bound.items():
        key = (candidates[ci].kind, candidates[ci].reference.label)
        by_label.setdefault(key, {})[ci] = min(gap, by_label.get(key, {}).get(ci, gap))
    for caption_gaps in by_label.values():
        if len(caption_gaps) > 1:
            keep = min(caption_gaps, key=lambda c: (caption_gaps[c], c))
            for ti in [t for t, v in bound.items() if v[0] in caption_gaps and v[0] != keep]:
                del bound[ti]

    changed = True
    while changed:
        changed = False
        for ti, (_, target) in enumerate(targets):
            if ti in bound or kind_of[target.block_id] != "figure":
                continue
            best: tuple[float, int, int, str] | None = None
            pb = target.bbox
            for bi, (ci, side, _g, _p) in bound.items():
                anchor = targets[bi][1]
                if kind_of[anchor.block_id] != "figure":
                    continue
                cb = candidates[ci].block.bbox
                ab = anchor.bbox
                if _hov(pb, cb) < MIN_HORIZONTAL_OVERLAP:
                    continue
                v_overlap = min(pb[3], ab[3]) - max(pb[1], ab[1])
                shorter = min(pb[3] - pb[1], ab[3] - ab[1])
                row = shorter > 0 and v_overlap >= PANEL_ROW_OVERLAP * shorter
                v_gap = max(pb[1] - ab[3], ab[1] - pb[3], 0.0)
                heights = sorted((pb[3] - pb[1], ab[3] - ab[1]))
                stacked = (
                    _hov(pb, ab) >= MIN_HORIZONTAL_OVERLAP
                    and v_gap <= PANEL_STACK_GAP
                    and heights[1] > 0
                    and heights[0] / heights[1] >= PANEL_STACK_MIN_HEIGHT_RATIO
                )
                if not (row or stacked):
                    continue
                if side == "below" and pb[3] > cb[1] + PANEL_SIDE_TOLERANCE:
                    continue
                if side == "above" and pb[1] < cb[3] - PANEL_SIDE_TOLERANCE:
                    continue
                if not stacked:  # Stacked panels skip the caption-width check
                    union = max(pb[2], ab[2]) - min(pb[0], ab[0])
                    if (cb[2] - cb[0]) < PANEL_CAPTION_WIDTH * union:
                        continue
                distance = abs(pb[0] - ab[0]) + v_gap
                if best is None or (distance, bi) < (best[0], best[1]):
                    best = (distance, bi, ci, side)
            if best is not None:
                _d, _bi, ci, side = best
                cb = candidates[ci].block.bbox
                raw = cb[1] - pb[3] if side == "below" else pb[1] - cb[3]
                bound[ti] = (ci, side, max(0.0, raw), True)
                changed = True

    result: list[CaptionBinding] = []
    for ti, (index, target) in enumerate(targets):
        if ti not in bound:
            continue
        ci, side, gap, panel = bound[ti]
        cand = candidates[ci]
        result.append(
            CaptionBinding(
                kind=kind_of[target.block_id],
                target_block_id=target.block_id,
                caption_block_id=cand.block.block_id,
                caption=cand.text,
                label=cand.reference.label,
                side=side,
                gap=float(gap),
                panel=panel,
                sub_caption=_own_caption(blocks, index),
            )
        )
    return result


def _guarded(
    target: TmBlock,
    caption: TmBlock,
    side: str,
    kind: str,
    visuals: Sequence[TmBlock],
    kind_of: Mapping[str, str],
    texts: Sequence[TmBlock],
) -> bool:
    tb, cb = target.bbox, caption.bbox
    if side == "below":
        lo, hi = tb[3], cb[1]
    else:
        lo, hi = cb[3], tb[1]
    # (a) a body-text block of 60+ characters completely inside the gap
    for text in texts:
        x = text.bbox
        if x[1] >= lo and x[3] <= hi and _target_overlap(tb, x) > GUARD_TEXT_OVERLAP:
            return True
    # (b) another non-tiny same-kind visual between target and caption
    for other in visuals:
        if other is target or kind_of[other.block_id] != kind:
            continue
        ob = other.bbox
        # Completely between target and caption, within +-5 pt
        if (
            ob[1] >= lo - GUARD_B_TOLERANCE
            and ob[3] <= hi + GUARD_B_TOLERANCE
            and _hov(ob, cb) >= MIN_HORIZONTAL_OVERLAP
        ):
            return True
    return False


def _target_overlap(target: tuple[float, ...], other: tuple[float, ...]) -> float:
    """Horizontal overlap divided by the TARGET width."""
    overlap = min(target[2], other[2]) - max(target[0], other[0])
    width = target[2] - target[0]
    return overlap / width if overlap > 0 and width > 0 else 0.0


# ------------------------------------------------------------------ nearest page group


def nearest_page_group(
    citing_page_index: int,
    candidate_page_indices: Sequence[int],
    *,
    max_distance: int = 5,
) -> tuple[int, ...] | None:
    """Adjacent pages form a cluster; pick the cluster nearest the citing page.

    Ties prefer the cluster whose nearest page is on or after the citing page.
    """
    pages = sorted({int(p) for p in candidate_page_indices})
    if not pages:
        return None
    clusters: list[list[int]] = [[pages[0]]]
    for page in pages[1:]:
        if page == clusters[-1][-1] + 1:
            clusters[-1].append(page)
        else:
            clusters.append([page])

    def key(cluster: list[int]) -> tuple[int, int, int]:
        nearest = min(cluster, key=lambda p: (abs(p - citing_page_index), p))
        return (
            abs(nearest - citing_page_index),
            0 if nearest >= citing_page_index else 1,
            cluster[0],
        )

    best = min(clusters, key=key)
    if key(best)[0] > max_distance:
        return None
    return tuple(best)


# ------------------------------------------------------------------ front matter


@dataclass(frozen=True)
class FrontMatterDecision:
    page_index: int | None
    reason: str


# A level-1 heading that starts main text. Preface (序/前言/Preface/
# Foreword), cover, editor and contents headings are not boundaries.
_CHAPTER_ONE = (
    ("chapter_1_zh", re.compile(r"^第\s*(?:一|1)\s*(?:章|篇|部分)")),
    ("intro_zh", re.compile(r"^(?:绪\s*论|绪\s*言|引\s*言|导\s*论)")),
    ("chapter_1_en", re.compile(r"^chapter\s*(?:1(?!\d)|one\b)", re.I)),
    ("part_1_en", re.compile(r"^part\s+(?:i|1|one)\b", re.I)),
    ("introduction_en", re.compile(r"^introduction\b", re.I)),
    ("numbered_1", re.compile(r"^1(?:\s|\.(?![\d]))")),
)


_TOC_TITLE = re.compile(r"^(?:目\s*录|contents|table\s+of\s+contents)\b", re.I)
_PAGE_NUMBER_TAIL = re.compile(r"\s\d+$")
TOC_MAX_GAP = 3
BOUNDARY_CAP_MIN = 40
BOUNDARY_CAP_RATIO = 0.15


def _heading_texts(page: TmPage, max_level: int) -> list[tuple[int, str]]:
    values: list[tuple[int, str]] = []
    for block in page.blocks:
        if block.kind != "heading" or block.heading_level is None:
            continue
        if block.heading_level > max_level:
            continue
        text = _JUNK.sub("", unicodedata.normalize("NFKC", block.text or "").strip())
        values.append((block.heading_level, text))
    return values


def _is_chapter_heading(text: str) -> str | None:
    for name, pattern in _CHAPTER_ONE:
        if pattern.match(text):
            return name
    return None


def _is_toc_page(page: TmPage) -> bool:
    texts = [text for _level, text in _heading_texts(page, 9)]
    if any(_TOC_TITLE.match(text) for text in texts):
        return True
    if sum(1 for text in texts if _PAGE_NUMBER_TAIL.search(text)) >= 2:
        return True
    return sum(1 for text in texts if _is_chapter_heading(text)) >= 2


def front_matter_boundary(pages: Sequence[TmPage]) -> FrontMatterDecision:
    """First main-text page: the first chapter-1/introduction heading after the contents.

    Contents-like pages (a contents title, 2+ headings ending in a page number, or 2+
    chapter-opening headings) must be consecutive or at most ``TOC_MAX_GAP`` pages
    apart; the last page of the first such run is ``toc_end``. Candidate headings are
    level <= 2 once a contents run exists (many books give 绪论 level 2); without a
    contents run only level 1 counts. A boundary beyond max(40, 15% of the pages) is
    judged undeterminable and nothing is excluded.
    """
    ordered = sorted(pages, key=lambda p: p.page_index)
    toc_end: int | None = None
    previous: int | None = None
    for page in ordered:
        if not _is_toc_page(page):
            continue
        if previous is not None and page.page_index - previous > TOC_MAX_GAP:
            break
        toc_end = previous = page.page_index
    max_level = 2 if toc_end is not None else 1
    cap = max(BOUNDARY_CAP_MIN, int(len(ordered) * BOUNDARY_CAP_RATIO))
    for page in ordered:
        if toc_end is not None and page.page_index <= toc_end:
            continue
        for level, text in _heading_texts(page, max_level):
            name = _is_chapter_heading(text)
            if name is None or (name == "numbered_1" and level > 1):
                continue  # A bare "1 ..." heading only counts at level 1
            where = "after contents ending" if toc_end is not None else "no contents page;"
            detail = f"{where} {toc_end if toc_end is not None else ''}".strip()
            if page.page_index > cap:
                return FrontMatterDecision(
                    None,
                    f"boundary page_index {page.page_index} ({name}; {detail}) exceeds cap {cap}; "
                    "nothing excluded",
                )
            return FrontMatterDecision(
                page.page_index,
                f"first main-text heading ({name}) on page_index {page.page_index}; {detail}",
            )
    return FrontMatterDecision(
        None,
        f"no chapter-1/introduction heading found in {len(ordered)} pages"
        f"{'' if toc_end is None else f' after contents ending {toc_end}'}; nothing excluded",
    )


def is_front_matter_page(page_index: int, decision: FrontMatterDecision) -> bool:
    return decision.page_index is not None and page_index < decision.page_index


# ------------------------------------------------------------------ weak candidates


def is_weak_candidate(
    *, caption: str, figure_label: str | None, referenced: bool
) -> bool:
    return not str(caption or "").strip() and not figure_label and not referenced


def reference_keys(texts: Iterable[str]) -> set[tuple[str, str]]:
    """``(kind, label)`` keys of every body-text reference in ``texts``."""
    keys: set[tuple[str, str]] = set()
    for text in texts:
        for ref in FigureLabelParser.references(text):
            if ref.label and ref.label != "续表":
                keys.add((ref.kind, ref.label))
    return keys


__all__ = [
    "CAPTION_BIND_SOURCE",
    "CaptionBinding",
    "FrontMatterDecision",
    "bind_page",
    "front_matter_boundary",
    "is_front_matter_page",
    "is_weak_candidate",
    "nearest_page_group",
    "reference_keys",
]
