"""Caption binding, label-parser fixes, nearest-page groups,
front-matter boundary and weak-candidate ranking (MIT project test; synthetic data only).

Interface contract (names and signatures):

1. deeptutor/services/rag/tm_blocks/caption_binding.py
   CAPTION_BIND_SOURCE = "bbox_bind"

   @dataclass(frozen=True) class CaptionBinding:
       kind: str             # "figure" (image/chart target) or "table"
       target_block_id: str
       caption_block_id: str
       caption: str          # readable text of the caption block, whitespace-normalized
       label: str            # FigureLabelParser normalized label, e.g. "11d-1", "3-1"
       side: str             # "below" or "above": caption position relative to the target
       gap: float            # pt; a negative gap is clamped to 0.0
       panel: bool           # True when bound by panel sharing (figures only)
       sub_caption: str      # target's own label-less caption such as "(a)"; "" if none
       caption_source: str   # always "bbox_bind"

   bind_page(blocks: Sequence[TmBlock], *, image_sizes: Mapping[str, int] | None = None)
       -> list[CaptionBinding]
       One page at a time. Pure: never mutates blocks (OCR captions are never overwritten).
       One binding per bound target, in target block order.
       image_sizes maps visual block_id to stored asset size in bytes. A missing entry means
       the size is unknown and the size test passes.
       A visual block is tiny when size < 3000 bytes or bbox area < 3000 pt^2.
       Targets: image/chart/table blocks with image_path, not tiny, and with no labelled own
       caption (own caption = caption list, else TmVisualBlockAssembler.adjacent_footnote_caption).

   nearest_page_group(citing_page_index: int, candidate_page_indices: Sequence[int],
                      *, max_distance: int = 5) -> tuple[int, ...] | None
       Adjacent pages form one cluster. Choose the cluster with the smallest distance to the
       citing page (distance = min absolute page difference). Return its sorted page indices,
       or None when that distance exceeds max_distance (also None for no candidates).
       Tie handling is not specified and is not tested.

   @dataclass(frozen=True) class FrontMatterDecision:
       page_index: int | None   # first page with a level-1 chapter-1 heading; None if undeterminable
       reason: str              # always non-empty; records why the decision was made

   front_matter_boundary(pages: Sequence[TmPage]) -> FrontMatterDecision
       Level-1 heading (heading_level == 1) whose text matches 第一章 / 第1章 / Chapter 1 /
       "1 " (digit 1 then whitespace), case-insensitive, first in page order.

   is_front_matter_page(page_index: int, decision: FrontMatterDecision) -> bool
       True iff decision.page_index is not None and page_index < decision.page_index.

   is_weak_candidate(*, caption: str, figure_label: str | None, referenced: bool) -> bool
       True iff caption is blank, figure_label is empty, and referenced is False.

2. deeptutor/services/rag/source_visuals.py, FigureLabelParser (existing, fixed in place):
       "Figure 11D.1"          -> label "11d-1"   (trailing letter, then optional .n)
       "Fig.26.12Reservation"  -> label "26-12"   (a letter followed by a letter is not taken)
       "Figs."                 -> matched before "Fig."
   Body references (figure_labels / figure_references) use the same parser.

3. deeptutor/services/rag/pipelines/library_search/figures.py, FigureCandidate (existing):
       new field  weak_candidate: bool = False
       sort_key puts weak_candidate=True after every non-weak candidate (first key element).
"""

from __future__ import annotations

from collections.abc import Sequence
import importlib

import pytest

from deeptutor.services.rag.pipelines.library_search.figures import FigureCandidate
from deeptutor.services.rag.source_visuals import figure_labels, figure_references
from deeptutor.services.rag.tm_blocks.models import TmBlock, TmPage

CB_MODULE = "deeptutor.services.rag.tm_blocks.caption_binding"
VISUAL_KINDS = frozenset({"image", "chart", "table"})
DEFAULT_SIZE = 10000

# Synthetic geometry (pt, top-left origin): target [x0, y0, x1, y1].
TARGET = (100.0, 100.0, 400.0, 300.0)
BELOW = (100.0, 320.0, 400.0, 350.0)  # gap 20 below TARGET
FAR_BELOW = (100.0, 400.0, 400.0, 430.0)  # gap 100 below TARGET


def _cb():
    """Import lazily so each test reports its own missing interface."""
    return importlib.import_module(CB_MODULE)


def _block(
    block_id: str,
    kind: str,
    bbox: tuple[float, float, float, float] | None,
    *,
    text: str = "",
    caption: Sequence[str] = (),
    image: bool = False,
    source_kind: str | None = None,
    heading_level: int | None = None,
) -> TmBlock:
    return TmBlock(
        block_id=block_id,
        kind=kind,
        text=text,
        heading_level=heading_level,
        bbox=bbox,
        caption=list(caption),
        image_path=f"images/{block_id}.webp" if image else None,
        source_kind=source_kind,
        origin="ovisocr",
    )


def _fig(block_id: str, bbox, *, caption: Sequence[str] = ()) -> TmBlock:
    return _block(block_id, "image", bbox, caption=caption, image=True)


def _tbl(block_id: str, bbox, *, caption: Sequence[str] = ()) -> TmBlock:
    return _block(block_id, "table", bbox, caption=caption, image=True)


def _cap(block_id: str, bbox, text: str, *, source_kind: str | None = None) -> TmBlock:
    return _block(block_id, "text", bbox, text=text, source_kind=source_kind)


def _bind(blocks: list[TmBlock], sizes: dict[str, int] | None = None):
    values = {b.block_id: DEFAULT_SIZE for b in blocks if b.kind in VISUAL_KINDS}
    values.update(sizes or {})
    return _cb().bind_page(blocks, image_sizes=values)


def _by_target(blocks: list[TmBlock], sizes: dict[str, int] | None = None):
    return {binding.target_block_id: binding for binding in _bind(blocks, sizes)}


def _candidate(asset_id: str, *, page_distance: float, origins: set[str], weak: bool = False):
    return FigureCandidate(
        asset_id=asset_id,
        document_key="synth-doc",
        source_hash="synth-hash",
        file_name="synth.pdf",
        visual_kind="image",
        figure_label=None,
        caption="",
        page_context="",
        page=1,
        page_index=0,
        block_id=asset_id,
        block_order=0,
        origins=origins,
        page_distance=page_distance,
        weak_candidate=weak,
    )


def _page(index: int, *blocks: TmBlock) -> TmPage:
    return TmPage(
        page_index=index,
        page_label=str(index + 1),
        blocks=list(blocks),
        visual_status="present",
    )


def _heading(block_id: str, text: str, level: int) -> TmBlock:
    return _block(
        block_id,
        "heading",
        (50.0, 50.0, 500.0, 80.0),
        text=text,
        heading_level=level,
    )


# ---------------------------------------------------------------- (1) target selection


@pytest.mark.parametrize("kind", ["image", "chart"])
def test_unlabelled_figure_target_binds_below_caption(kind):
    page = [_block("img", kind, TARGET, image=True), _cap("cap", BELOW, "Figure 1 合成结构")]
    binding = _by_target(page)["img"]
    assert binding.kind == "figure"
    assert binding.caption_block_id == "cap"
    assert binding.label == "1"


@pytest.mark.parametrize("size, bound", [(2999, False), (3000, True)])
def test_tiny_by_bytes_is_not_a_target(size, bound):
    page = [_fig("img", TARGET), _cap("cap", BELOW, "Figure 1 合成结构")]
    assert ("img" in _by_target(page, {"img": size})) is bound


@pytest.mark.parametrize("bbox, bound", [((100.0, 100.0, 150.0, 150.0), False), ((100.0, 100.0, 160.0, 160.0), True)])
def test_tiny_by_area_is_not_a_target(bbox, bound):
    # 50 x 50 = 2500 pt^2 (tiny); 60 x 60 = 3600 pt^2 (not tiny).
    page = [_fig("img", bbox), _cap("cap", (100.0, 170.0, 160.0, 200.0), "Figure 1 合成")]
    assert ("img" in _by_target(page)) is bound


def test_labelled_own_caption_is_untouched():
    page = [
        _fig("img", TARGET, caption=["Figure 5 OCR"]),
        _cap("cap", BELOW, "Figure 6 合成结构"),
    ]
    blocks_before = [list(b.caption) for b in page]
    assert _by_target(page) == {}
    assert [list(b.caption) for b in page] == blocks_before


def test_label_less_own_caption_keeps_target_status():
    page = [_fig("img", TARGET, caption=["(a)"]), _cap("cap", BELOW, "Figure 1 合成结构")]
    binding = _by_target(page)["img"]
    assert binding.label == "1"
    assert binding.sub_caption == "(a)"
    assert binding.panel is False


def test_labelled_vision_footnote_fallback_is_not_a_target():
    # The image's fallback caption (the following vision_footnote block) carries label 4,
    # so the image is labelled and untouched. Its candidates must not bind it.
    page = [
        _fig("img", TARGET),
        _block("fn", "page_footnote", (100.0, 302.0, 400.0, 314.0), text="Figure 4 OCR fallback", source_kind="vision_footnote"),
        _cap("cap", (100.0, 320.0, 400.0, 350.0), "Figure 9 合成结构"),
    ]
    assert _by_target(page) == {}


# ---------------------------------------------------------------- (2) caption candidates


@pytest.mark.parametrize(
    "text, label",
    [
        ("图 3-1 合成示意", "3-1"),
        ("圖3-1 合成示意", "3-1"),
        ("Figure 3-1 Synth structure", "3-1"),
        ("Fig. 3-1 Synth structure", "3-1"),
        ("Figs. 3-1 Synth structure", "3-1"),
        ("Fig.3-1 Synth structure", "3-1"),
    ],
)
def test_figure_caption_prefixes_are_candidates(text, label):
    page = [_fig("img", TARGET), _cap("cap", BELOW, text)]
    binding = _by_target(page)["img"]
    assert binding.kind == "figure"
    assert binding.label == label


@pytest.mark.parametrize(
    "text, label",
    [("表 2-1 合成表", "2-1"), ("Table 2-1 Synth table", "2-1")],
)
def test_table_caption_prefixes_bind_only_to_table_targets(text, label):
    page = [_tbl("tab", TARGET), _cap("cap", BELOW, text)]
    binding = _by_target(page)["tab"]
    assert binding.kind == "table"
    assert binding.label == label


def test_heading_block_is_a_caption_candidate():
    page = [_fig("img", TARGET), _block("cap", "heading", BELOW, text="Figure 3-1 Synth", heading_level=2)]
    assert _by_target(page)["img"].caption_block_id == "cap"


@pytest.mark.parametrize(
    "text",
    [
        "Figure3-1 Synth structure",  # Latin prefix must be followed by whitespace or a period
        'Figure 2 = uifigure(Name="Figure 2")',  # continuation starting with "="
        "Figure 2; synth",  # continuation starting with ";"
        "Figure 2 {synth}",  # continuation starting with "{"
        "图书馆 3-1 合成",  # 图 followed by a non-label character: no figure label
    ],
)
def test_non_caption_text_is_not_a_candidate(text):
    page = [_fig("img", TARGET), _cap("cap", BELOW, text)]
    assert _by_target(page) == {}


@pytest.mark.parametrize("text", ["图 3-1 所示为合成结构", "Figure 3-1 shows the synth structure"])
def test_plain_text_body_verb_continuation_is_rejected(text):
    page = [_fig("img", TARGET), _cap("cap", BELOW, text)]
    assert _by_target(page) == {}


@pytest.mark.parametrize("body_length, bound", [(220, True), (221, False)])
def test_plain_text_caption_is_limited_to_220_characters(body_length, bound):
    text = "Figure 3-1 " + "a" * (body_length - len("Figure 3-1 "))
    assert len(text) == body_length
    page = [_fig("img", TARGET), _cap("cap", BELOW, text)]
    assert ("img" in _by_target(page)) is bound


@pytest.mark.parametrize("body_length, bound", [(600, True), (1500, True), (1501, False)])
def test_figure_title_caption_is_limited_to_1500_characters(body_length, bound):
    text = "Figure 3-1 " + "a" * (body_length - len("Figure 3-1 "))
    assert len(text) == body_length
    page = [_fig("img", TARGET), _cap("cap", BELOW, text, source_kind="figure_title")]
    assert ("img" in _by_target(page)) is bound


def test_candidate_duplicating_a_labelled_page_image_is_dropped():
    # Image A is labelled "Figure 2" by OCR. Image B's caption also says Figure 2: dropped.
    duplicate = [
        _fig("a", (100.0, 20.0, 400.0, 80.0), caption=["Figure 2 OCR"]),
        _fig("b", TARGET),
        _cap("cap", BELOW, "Figure 2 dup"),
    ]
    assert _by_target(duplicate) == {}
    distinct = [
        _fig("a", (100.0, 20.0, 400.0, 80.0), caption=["Figure 2 OCR"]),
        _fig("b", TARGET),
        _cap("cap", BELOW, "Figure 3 new"),
    ]
    assert _by_target(distinct)["b"].label == "3"


@pytest.mark.parametrize(
    "text, label",
    [
        ("Figure 11D.1 Synth", "11d-1"),
        ("Fig.26.12Reservation synth", "26-12"),
        ("Figs. 3-1 Synth", "3-1"),
    ],
)
def test_caption_label_uses_fixed_parser(text, label):
    page = [_fig("img", TARGET), _cap("cap", BELOW, text, source_kind="figure_title")]
    assert _by_target(page)["img"].label == label


# ---------------------------------------------------------------- label parser (in place)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Figure 11D.1", ["figure:11d-1"]),
        ("Fig.26.12Reservation", ["figure:26-12"]),
        ("Figs. 3-1", ["figure:3-1"]),
        ("Fig. 3-1", ["figure:3-1"]),
    ],
)
def test_label_parser_fixes(text, expected):
    assert figure_references(text) == expected


def test_body_reference_shares_the_fixed_parser():
    assert figure_labels("see Figure 11D.1 and Fig.26.12Reservation") == ["11d-1", "26-12"]


# ---------------------------------------------------------------- (3) geometry


def test_horizontal_overlap_at_half_is_accepted_and_below_is_rejected():
    # Overlap / min(width) = 100 / 200 = 0.5 accepted; 98 / 200 = 0.49 rejected.
    accepted = [_fig("img", TARGET), _cap("cap", (300.0, 320.0, 500.0, 350.0), "Figure 1 合成")]
    rejected = [_fig("img", TARGET), _cap("cap", (302.0, 320.0, 502.0, 350.0), "Figure 1 合成")]
    assert "img" in _by_target(accepted)
    assert _by_target(rejected) == {}


@pytest.mark.parametrize("caption_y0, bound", [(450.0, True), (451.0, False)])
def test_gap_of_150_is_accepted_and_151_is_rejected(caption_y0, bound):
    page = [_fig("img", TARGET), _cap("cap", (100.0, caption_y0, 400.0, caption_y0 + 30.0), "Figure 1 合成")]
    assert ("img" in _by_target(page)) is bound


def test_negative_gap_down_to_minus_12_is_clamped_to_zero():
    accepted = [_fig("img", TARGET), _cap("cap", (100.0, 288.0, 400.0, 318.0), "Figure 1 合成")]
    binding = _by_target(accepted)["img"]
    assert binding.gap == 0.0
    assert binding.side == "below"
    rejected = [_fig("img", TARGET), _cap("cap", (100.0, 287.0, 400.0, 317.0), "Figure 1 合成")]
    assert _by_target(rejected) == {}


def test_caption_above_target_binds_with_side_above():
    page = [_fig("img", TARGET), _cap("cap", (100.0, 50.0, 400.0, 80.0), "Figure 1 合成")]
    binding = _by_target(page)["img"]
    assert binding.side == "above"
    assert binding.gap == 20.0


# ---------------------------------------------------------------- (4) guards


def test_guard_a_rejects_a_long_text_block_inside_the_gap():
    long_text = "测" * 60  # 60 characters, not 60 bytes
    page = [
        _fig("img", TARGET),
        _block("body", "text", (120.0, 320.0, 380.0, 380.0), text=long_text),
        _cap("cap", FAR_BELOW, "Figure 1 合成"),
    ]
    assert _by_target(page) == {}


def test_guard_a_passes_a_59_character_text_block():
    page = [
        _fig("img", TARGET),
        _block("body", "text", (120.0, 320.0, 380.0, 380.0), text="测" * 59),
        _cap("cap", FAR_BELOW, "Figure 1 合成"),
    ]
    assert _by_target(page)["img"].gap == 100.0


def test_guard_a_requires_horizontal_overlap_with_the_target():
    page = [
        _fig("img", TARGET),
        _block("body", "text", (420.0, 320.0, 700.0, 380.0), text="测" * 60),
        _cap("cap", FAR_BELOW, "Figure 1 合成"),
    ]
    assert _by_target(page)["img"].gap == 100.0


def test_guard_b_closer_same_kind_visual_takes_the_caption():
    page = [
        _fig("far", TARGET),
        _fig("near", (100.0, 320.0, 400.0, 380.0)),
        _cap("cap", FAR_BELOW, "Figure 1 合成"),
    ]
    bindings = _by_target(page)
    assert set(bindings) == {"near"}
    assert bindings["near"].gap == 20.0


def test_guard_b_ignores_a_tiny_visual_between():
    page = [
        _fig("far", TARGET),
        _fig("tiny", (100.0, 320.0, 400.0, 380.0)),
        _cap("cap", FAR_BELOW, "Figure 1 合成"),
    ]
    bindings = _by_target(page, {"tiny": 100})
    assert set(bindings) == {"far"}
    assert bindings["far"].gap == 100.0


# ---------------------------------------------------------------- (5) one-to-one greedy


def test_figure_prefers_below_caption_even_when_above_is_closer():
    page = [
        _fig("a", (100.0, 100.0, 400.0, 240.0)),  # caption below it, gap 50
        _cap("k", (100.0, 290.0, 400.0, 320.0), "Figure 4 合成"),
        _fig("b", (100.0, 330.0, 400.0, 450.0)),  # caption above it, gap 10
    ]
    bindings = _by_target(page)
    assert set(bindings) == {"a"}
    assert bindings["a"].side == "below"
    assert bindings["a"].gap == 50.0


def test_table_prefers_caption_above():
    page = [
        _tbl("t1", (100.0, 330.0, 400.0, 450.0)),  # caption above it, gap 10
        _cap("k", (100.0, 290.0, 400.0, 320.0), "表 2-1 合成表"),
        _tbl("t2", (100.0, 100.0, 400.0, 240.0)),  # caption below it, gap 50
    ]
    bindings = _by_target(page)
    assert set(bindings) == {"t1"}
    assert bindings["t1"].side == "above"


def test_one_to_one_one_caption_binds_one_target():
    page = [
        _fig("a", TARGET),
        _cap("k1", (100.0, 310.0, 400.0, 340.0), "Figure 1 below"),
        _cap("k2", (100.0, 50.0, 400.0, 90.0), "Figure 2 above"),
    ]
    bindings = _bind(page)
    assert len(bindings) == 1
    assert bindings[0].caption_block_id == "k1"
    assert bindings[0].side == "below"


# ---------------------------------------------------------------- (6) panel sharing


def test_row_panels_share_a_spanning_caption():
    page = [
        _fig("a", (100.0, 100.0, 290.0, 400.0), caption=["(a) 左"]),
        _fig("b", (310.0, 100.0, 500.0, 400.0), caption=["(b) 右"]),
        _cap("k", (100.0, 420.0, 500.0, 450.0), "Figure 1 合成"),
    ]
    bindings = _by_target(page)
    assert set(bindings) == {"a", "b"}
    assert sorted(b.panel for b in bindings.values()) == [False, True]
    assert bindings["a"].sub_caption == "(a) 左"
    assert bindings["b"].sub_caption == "(b) 右"
    assert all(b.caption_block_id == "k" and b.label == "1" for b in bindings.values())


def test_row_panel_with_narrow_caption_is_not_shared():
    # Union x-extent 100..540 = 440; 60 percent = 264 > caption width 240.
    page = [
        _fig("a", (100.0, 100.0, 300.0, 400.0)),
        _fig("b", (340.0, 100.0, 540.0, 400.0)),
        _cap("k", (200.0, 420.0, 440.0, 450.0), "Figure 1 合成"),
    ]
    assert len(_bind(page)) == 1


def test_stacked_panel_shares_the_caption_of_the_image_below_it():
    page = [
        _fig("a", (100.0, 50.0, 500.0, 250.0)),
        _fig("b", (100.0, 270.0, 500.0, 450.0)),
        _cap("k", (100.0, 470.0, 500.0, 500.0), "Figure 1 合成"),
    ]
    bindings = _by_target(page)
    assert set(bindings) == {"a", "b"}
    assert bindings["b"].panel is False
    assert bindings["a"].panel is True
    assert bindings["a"].caption_block_id == "k"


# ---------------------------------------------------------------- (7) output fields


def test_output_fields_and_no_mutation():
    img = _fig("img-1", TARGET)
    cap = _cap("cap-1", (100.0, 340.0, 400.0, 370.0), "Figure 11D.1 Synth structure", source_kind="figure_title")
    page = [img, cap]
    binding = _by_target(page)["img-1"]
    assert binding.kind == "figure"
    assert binding.target_block_id == "img-1"
    assert binding.caption_block_id == "cap-1"
    assert binding.caption == "Figure 11D.1 Synth structure"
    assert binding.label == "11d-1"
    assert binding.side == "below"
    assert binding.gap == 40.0
    assert binding.panel is False
    assert binding.sub_caption == ""
    assert binding.caption_source == "bbox_bind"
    assert img.caption == []
    assert cap.text == "Figure 11D.1 Synth structure"


def test_ocr_caption_is_never_overwritten_and_sub_caption_is_kept():
    img = _fig("img", TARGET, caption=["(a) 左"])
    page = [img, _cap("k", BELOW, "Figure 1 合成")]
    binding = _by_target(page)["img"]
    assert binding.label == "1"
    assert binding.sub_caption == "(a) 左"
    assert img.caption == ["(a) 左"]


# ---------------------------------------------------------------- (8) deliberately unbound


def test_caption_without_horizontal_overlap_is_unbound():
    page = [_fig("img", TARGET), _cap("cap", (500.0, 320.0, 700.0, 350.0), "Figure 1 合成")]
    assert _by_target(page) == {}


def test_caption_overlapping_the_target_beyond_minus_12_is_unbound():
    page = [_fig("img", TARGET), _cap("cap", (100.0, 280.0, 400.0, 310.0), "Figure 1 合成")]
    assert _by_target(page) == {}


def test_caption_without_any_image_block_is_unbound():
    page = [_cap("cap", BELOW, "Figure 1 合成")]
    assert _by_target(page) == {}


def test_table_caption_does_not_bind_a_figure_target():
    page = [_fig("img", TARGET), _cap("cap", BELOW, "表 2-1 合成表")]
    assert _by_target(page) == {}


def test_figure_caption_does_not_bind_a_table_target():
    page = [_tbl("tab", TARGET), _cap("cap", BELOW, "Figure 2-1 合成")]
    assert _by_target(page) == {}


# ---------------------------------------------------------------- nearest-page groups


@pytest.mark.parametrize(
    "citing, pages, expected",
    [
        (12, [9], (9,)),
        (12, [10, 11], (10, 11)),
        (12, [10, 11, 20], (10, 11)),
        (12, [7], (7,)),  # distance 5 is accepted
        (12, [9, 30], (9,)),
        (12, [3], None),  # distance 9 is beyond 5
        (12, [5, 20], None),  # nearest distance 7 is beyond 5
        (12, [], None),
    ],
)
def test_nearest_page_group_within_five_pages(citing, pages, expected):
    assert _cb().nearest_page_group(citing, pages) == expected


# ---------------------------------------------------------------- front-matter boundary


@pytest.mark.parametrize(
    "heading",
    ["第一章 绪论", "第1章 绪论", "Chapter 1 Introduction", "1 Introduction"],
)
def test_front_matter_ends_at_first_chapter_one_heading(heading):
    pages = [
        _page(0, _block("cover", "text", (50.0, 50.0, 500.0, 80.0), text="synth cover")),
        _page(1, _heading("toc", "目录", 1)),
        _page(2, _heading("ch", heading, 1)),
    ]
    decision = _cb().front_matter_boundary(pages)
    assert decision.page_index == 2
    assert decision.reason
    assert _cb().is_front_matter_page(0, decision) is True
    assert _cb().is_front_matter_page(1, decision) is True
    assert _cb().is_front_matter_page(2, decision) is False


def test_level_two_chapter_heading_is_not_a_boundary():
    pages = [_page(0), _page(1, _heading("h2", "第一章 绪论", 2)), _page(2, _heading("h1", "第一章 绪论", 1))]
    assert _cb().front_matter_boundary(pages).page_index == 2


@pytest.mark.parametrize("heading, level", [("第一章 绪论", 2), ("1.1 Overview", 1), ("第二章 方法", 1)])
def test_undeterminable_boundary_excludes_nothing_and_records_reason(heading, level):
    pages = [_page(0), _page(1, _heading("h", heading, level))]
    decision = _cb().front_matter_boundary(pages)
    assert decision.page_index is None
    assert decision.reason
    assert _cb().is_front_matter_page(0, decision) is False
    assert _cb().is_front_matter_page(1, decision) is False


def test_first_chapter_one_heading_wins():
    pages = [
        _page(0),
        _page(1),
        _page(4, _heading("a", "第一章 绪论", 1)),
        _page(7, _heading("b", "第一章 再版", 1)),
    ]
    decision = _cb().front_matter_boundary(pages)
    assert decision.page_index == 4
    assert _cb().is_front_matter_page(1, decision) is True


# ---------------------------------------------------------------- weak candidates


def test_weak_candidate_predicate():
    weak = _cb().is_weak_candidate
    assert weak(caption="", figure_label=None, referenced=False) is True
    assert weak(caption="(a)", figure_label=None, referenced=False) is False
    assert weak(caption="", figure_label="2", referenced=False) is False
    assert weak(caption="", figure_label=None, referenced=True) is False


def test_weak_candidate_ranks_last_among_figure_candidates():
    weak = _candidate("weak", page_distance=0.0, origins={"explicit_label"}, weak=True)
    normal = _candidate("normal", page_distance=9.0, origins={"page_window"}, weak=False)
    ordered = sorted([weak, normal], key=lambda item: item.sort_key)
    assert [item.asset_id for item in ordered] == ["normal", "weak"]


def test_figure_candidate_is_not_weak_by_default():
    candidate = _candidate("plain", page_distance=0.0, origins={"page_window"})
    assert candidate.weak_candidate is False
