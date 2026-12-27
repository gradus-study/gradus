"""Caption binding wiring: labels and boundaries, build wiring and the additive visual_extras table.

Synthetic data only. The acceptance tests live in tests/acceptance/figure_caption_binding.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import sqlite3

from PIL import Image
import pytest

from deeptutor.services.rag.pipelines.library_search.figures import FigureCandidateBuilder
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.source_visuals import figure_references
from deeptutor.services.rag.tm_blocks.caption_binding import (
    bind_page,
    front_matter_boundary,
    nearest_page_group,
)
from deeptutor.services.rag.tm_blocks.models import (
    AdapterIdentity,
    DerivationRule,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
)
from deeptutor.services.rag.tm_blocks.visuals import (
    TmVisualAssetCandidateFactory,
    TmVisualBlockAssembler,
)

TARGET = (100.0, 100.0, 400.0, 300.0)
BELOW = (100.0, 320.0, 400.0, 350.0)


def _blk(block_id, kind, bbox, *, text="", caption=(), image=False, heading_level=None, source_kind=None):
    return TmBlock(
        block_id=block_id, kind=kind, bbox=bbox, text=text, caption=list(caption),
        image_path=f"{block_id}.png" if image else None, heading_level=heading_level,
        source_kind=source_kind, origin="ovisocr",
    )


def _page(index, *blocks):
    return TmPage(page_index=index, page_label=str(index + 1), blocks=list(blocks), visual_status="present")


def _heading(text, level=1):
    return _blk("h", "heading", (50.0, 50.0, 500.0, 80.0), text=text, heading_level=level)


# ---------------------------------------------------------------- German and plural labels


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Abb. 4-2", ["figure:4-2"]),
        ("Abbildung 4-2", ["figure:4-2"]),
        ("Tab. 2", ["table:2"]),
        ("Tabelle 2", ["table:2"]),
        ("Figures 3", ["figure:3"]),
    ],
)
def test_german_and_plural_prefixes_parse(text, expected):
    assert figure_references(text) == expected


@pytest.mark.parametrize("text", ["Abb. 4-2 Aufbau", "Abbildung 4-2 Aufbau"])
def test_german_figure_caption_binds_a_figure(text):
    page = [_blk("img", "image", TARGET, image=True), _blk("cap", "text", BELOW, text=text)]
    (binding,) = bind_page(page)
    assert (binding.kind, binding.label) == ("figure", "4-2")


@pytest.mark.parametrize("text", ["Tab. 2 Werte", "Tabelle 2 Werte"])
def test_german_table_caption_binds_a_table(text):
    page = [_blk("t", "table", TARGET, image=True), _blk("cap", "text", BELOW, text=text)]
    (binding,) = bind_page(page)
    assert (binding.kind, binding.label) == ("table", "2")


# ---------------------------------------------------------------- page-group ties


def test_nearest_page_group_tie_prefers_cluster_on_or_after_citing_page():
    assert nearest_page_group(10, [8, 12]) == (12,)
    assert nearest_page_group(10, [7, 8, 12, 13]) == (12, 13)
    assert nearest_page_group(10, [10, 8]) == (10,)


# ---------------------------------------------------------------- main-text boundaries


@pytest.mark.parametrize("heading", ["绪论", "引言", "导论", "Introduction", "第一部分 基础", "Part I Basics", "Chapter One", "CHAPTER 1", "1. Overview"])
def test_main_text_headings_are_boundaries(heading):
    pages = [_page(0, _heading("目录")), _page(1, _heading(heading))]
    assert front_matter_boundary(pages).page_index == 1


def test_introduction_chapter_before_chapter_one_is_main_text():
    pages = [_page(0), _page(1, _heading("Preface")), _page(2, _heading("Introduction")), _page(5, _heading("Chapter 1 Basics"))]
    assert front_matter_boundary(pages).page_index == 2


def test_xulun_before_chapter_one_is_main_text():
    pages = [_page(0), _page(1, _heading("前言")), _page(2, _heading("绪论")), _page(4, _heading("第一章 基础"))]
    assert front_matter_boundary(pages).page_index == 2


@pytest.mark.parametrize("heading", ["前言", "序", "Preface", "Foreword", "目录", "Contents", "Chapter 10 Later", "1.1 Overview"])
def test_front_matter_headings_are_not_boundaries(heading):
    decision = front_matter_boundary([_page(0), _page(1, _heading(heading))])
    assert decision.page_index is None and decision.reason


# ---------------------------------------------------------------- horizontal overlap


def test_guard_a_overlap_is_divided_by_the_target_width():
    # Body text spans only 50 of the 300 pt target width: 50/300 = 0.17 <= 0.3, no guard
    # (a narrower-width denominator would give 1.0 and reject the binding).
    far = (100.0, 400.0, 400.0, 430.0)
    narrow_body = _blk("body", "text", (100.0, 320.0, 150.0, 380.0), text="测" * 60)
    wide_body = _blk("body2", "text", (100.0, 320.0, 200.0, 380.0), text="测" * 60)
    img = _blk("img", "image", TARGET, image=True)
    cap = _blk("cap", "text", far, text="Figure 1 合成")
    assert len(bind_page([img, narrow_body, cap])) == 1
    assert bind_page([img, wide_body, cap]) == []  # 100/300 = 0.33 > 0.3


# ---------------------------------------------------------------- build wiring


def _png(path: Path) -> None:
    import random

    rnd = random.Random(1)
    image = Image.frombytes("RGB", (64, 64), bytes(rnd.randrange(256) for _ in range(64 * 64 * 3)))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    path.write_bytes(buffer.getvalue())


def _document(pages):
    return TmBlocksDocument(
        adapter=AdapterIdentity(name="ovisocr", version="3"),
        source=SourceIdentity(source_hash="d" * 64, parser_signature="sig", engine="ovisocr", file_name="book.pdf"),
        locator_kind="page",
        page_count=len(pages),
        pages=pages,
        derivations={"search_view": DerivationRule(name="search_view", version="1")},
    )


def _assemble(tmp_path, pages):
    images = tmp_path / "images"
    images.mkdir()
    for page in pages:
        for block in page.blocks:
            if block.image_path:
                _png(images / block.image_path)
    source = tmp_path / "book.pdf"
    source.write_bytes(b"s")
    document = _document(pages)
    assembler = TmVisualBlockAssembler(images)
    return [
        v
        for page in document.pages
        for v in assembler.build(document, page, source_path=source, document_key="book.pdf")
    ]


def test_build_adds_bound_caption_without_touching_the_ocr_caption(tmp_path):
    pages = [
        _page(0, _blk("cover", "image", TARGET, image=True)),
        _page(1, _heading("绪论")),
        _page(
            2,
            _blk("img", "image", TARGET, image=True, caption=["(a)"]),
            _blk("cap", "text", BELOW, text="图 2-1 合成结构"),
        ),
    ]
    by_id = {v.block_id: v for v in _assemble(tmp_path, pages)}
    bound = by_id["img"]
    assert bound.caption == "(a)"  # OCR caption untouched
    assert bound.bound_caption == "图 2-1 合成结构"
    assert bound.caption_source == "bbox_bind" and bound.bind_side == "below"
    assert bound.figure_label == "图 2-1"
    assert bound.front_matter is False
    assert by_id["cover"].front_matter is True  # before the 绪论 boundary page
    assert by_id["cover"].caption_source == ""


def test_weak_candidate_is_no_caption_not_bound_and_no_label(tmp_path):
    pages = [
        _page(
            1,
            _blk("plain", "image", TARGET, image=True),
            _blk("capped", "image", (100.0, 400.0, 400.0, 600.0), image=True, caption=["note only"]),
            _blk("bound", "image", (100.0, 700.0, 400.0, 900.0), image=True),
            _blk("cap", "text", (100.0, 920.0, 400.0, 950.0), text="Figure 1-1 Synth"),
        )
    ]
    marked = {v.block_id: v.weak_candidate for v in _assemble(tmp_path, pages)}
    assert marked == {"plain": True, "capped": False, "bound": False}


# ---------------------------------------------------------------- additive storage


def _record(tmp_path, visual):
    (tmp_path / "kb").mkdir(exist_ok=True)
    return TmVisualAssetCandidateFactory().candidate(visual, kb_dir=tmp_path / "kb").record


def test_visual_extras_round_trip_and_front_matter_is_excluded(tmp_path):
    pages = [
        _page(0, _blk("cover", "image", TARGET, image=True)),
        _page(1, _heading("Chapter 1 Basics")),
        _page(
            2,
            _blk("img", "image", TARGET, image=True),
            _blk("cap", "text", BELOW, text="Figure 2-1 Synth"),
        ),
    ]
    visuals = _assemble(tmp_path, pages)
    records = [_record(tmp_path, v) for v in visuals]
    db = tmp_path / "t.sqlite3"
    connection = storage.LocatorSchema.create(db)
    with connection:
        storage.VisualIndexStore.replace_document(connection, document_key="book.pdf", records=records)
    connection.close()
    with storage.VisualBlockReader(db) as reader:
        rows = reader.page_window("book.pdf", "d" * 64, [0, 1, 2])
        assert [r["block_id"] for r in rows] == ["img"]  # cover (front matter) excluded
        assert rows[0]["bound_caption"] == "Figure 2-1 Synth"
        assert rows[0]["caption_source"] == "bbox_bind"
        assert rows[0]["weak_candidate"] is False
        assert [r["block_id"] for r in reader.labels("book.pdf", "d" * 64, [("figure", "2-1")])] == ["img"]
        assert reader.block_ids("book.pdf", "d" * 64, ["cover"]) == []
    candidate_caption = FigureCandidateBuilder._display_caption(rows[0])
    assert candidate_caption == "Figure 2-1 Synth"


def test_index_without_visual_extras_still_reads(tmp_path):
    db = tmp_path / "old.sqlite3"
    connection = storage.LocatorSchema.create(db)
    connection.execute("DROP TABLE visual_extras")  # an older index without visual_extras
    connection.execute(
        "INSERT INTO visual_blocks(asset_id, document_key, source_digest, parser_signature, file_name,"
        " block_id, block_order, kind, page_index, page, image_sha256, mime_type, size)"
        " VALUES ('a','k','s','p','f','b',0,'image',0,1,'h','image/png',10)"
    )
    connection.commit()
    connection.close()
    with storage.VisualBlockReader(db) as reader:
        (row,) = reader.page_window("k", "s", [0])
    assert row["bound_caption"] == "" and row["weak_candidate"] is False
    # replace_document on an old index recreates the additive table
    connection = sqlite3.connect(db)
    storage.VisualIndexStore.delete_document(connection, "k")
    storage.VisualExtrasSchema.ensure(connection)
    assert storage.VisualExtrasSchema.exists(connection)
    connection.close()


# ---------------------------------------------------------------- front matter with contents pages


def _h(block_id, text, level):
    return _blk(block_id, "heading", (50.0, 50.0, 500.0, 80.0), text=text, heading_level=level)


def _anatomy_like(intro_page=27, chapter_page=32, total=200):
    pages = [_page(i) for i in range(total)]
    pages[15] = _page(15, _h("a", "目录", 1), _h("b", "绪论", 2), _h("c", "第一章 运动系统", 1))
    pages[17] = _page(17, _h("d", "第二章 消化系统 90", 2), _h("e", "第三章 呼吸系统 120", 2))
    pages[23] = _page(23, _h("f", "第九章 感觉器 300", 2))
    pages[intro_page] = _page(intro_page, _h("g", "绪论", 2))
    pages[chapter_page] = _page(chapter_page, _h("h", "第一章 运动系统", 1))
    return pages


def test_contents_pages_with_level_two_introduction_put_the_boundary_on_the_introduction():
    decision = front_matter_boundary(_anatomy_like())
    assert decision.page_index == 27
    assert decision.reason


def test_boundary_beyond_the_cap_is_undeterminable():
    decision = front_matter_boundary(_anatomy_like(intro_page=90, chapter_page=95, total=200))
    assert decision.page_index is None
    assert "cap" in decision.reason


def test_contents_run_stops_at_a_gap_larger_than_three_pages():
    pages = [_page(i) for i in range(60)]
    pages[3] = _page(3, _h("a", "Contents", 1))
    pages[20] = _page(20, _h("b", "Chapter 1 A 5", 2), _h("c", "Chapter 2 B 9", 2))  # separate run
    pages[8] = _page(8, _h("d", "Introduction", 2))
    assert front_matter_boundary(pages).page_index == 8


# ---------------------------------------------------------------- review fixes (R1-R12)


def test_long_figure_title_binds_up_to_1500():
    text = "Figure 3-1 " + "a" * 589
    page = [_blk("img", "image", TARGET, image=True), _blk("cap", "text", BELOW, text=text, source_kind="figure_title")]
    assert len(bind_page(page)) == 1


@pytest.mark.parametrize("verb", ["summarizes", "lists", "provides", "represents", "describes"])
def test_english_body_verbs_do_not_bind(verb):
    page = [_blk("img", "image", TARGET, image=True), _blk("cap", "text", BELOW, text=f"Figure 16.4 {verb} the data")]
    assert bind_page(page) == []


def test_label_deep_in_own_caption_does_not_label_the_target():
    page = [
        _blk("img", "image", TARGET, image=True, caption=["(a) min-max-heap of Figure 9.1 after inserting 5"]),
        _blk("cap", "text", BELOW, text="Figure 9.2 Synth"),
    ]
    (binding,) = bind_page(page)
    assert binding.label == "9-2"


def test_candidate_scope():
    img = _blk("img", "image", TARGET, image=True)
    # formula_number, long paragraph_title and non-title footnotes are not candidates
    assert bind_page([img, _blk("c", "text", BELOW, text="Figure 1 x", source_kind="formula_number")]) == []
    long_title = _blk("c", "heading", BELOW, text="Figure 1 " + "a" * 160, source_kind="paragraph_title")
    assert bind_page([img, long_title]) == []
    assert bind_page([img, _blk("c", "page_footnote", BELOW, text="Figure 1 x")]) == []
    ok = _blk("c", "heading", BELOW, text="Figure 1 " + "a" * 100, source_kind="paragraph_title")
    assert len(bind_page([img, ok])) == 1


def test_unavailable_visual_is_not_a_target_and_does_not_block_guard_b():
    far = _blk("far", "image", TARGET, image=True)
    ghost = _blk("ghost", "image", (100.0, 320.0, 400.0, 380.0), image=True)
    cap = _blk("cap", "text", (100.0, 400.0, 400.0, 430.0), text="Figure 1 Synth")
    assert [b.target_block_id for b in bind_page([far, ghost, cap], unavailable={"ghost"})] == ["far"]


def test_stacked_panels_skip_the_caption_width_check():
    # caption 160 wide < 0.6 * 400 union, stacked equal-height panels still share it
    page = [
        _blk("a", "image", (100.0, 50.0, 500.0, 250.0), image=True),
        _blk("b", "image", (100.0, 270.0, 500.0, 470.0), image=True),
        _blk("k", "text", (100.0, 490.0, 260.0, 520.0), text="Figure 1 Synth"),
    ]
    assert {b.target_block_id for b in bind_page(page)} == {"a", "b"}


def test_guard_b_needs_the_other_visual_completely_between():
    far = _blk("far", "image", TARGET, image=True)
    straddle = _blk("mid", "image", (100.0, 296.0, 400.0, 336.0), image=True)  # starts 4 pt above far.y1: within 5
    outside = _blk("mid", "image", (100.0, 290.0, 400.0, 336.0), image=True)  # 10 pt above: not "between"
    cap = _blk("cap", "text", (100.0, 350.0, 400.0, 380.0), text="Figure 1 Synth")
    assert {b.target_block_id for b in bind_page([far, straddle, cap])} == {"mid"}
    from deeptutor.services.rag.tm_blocks.caption_binding import _guarded

    kinds = {"far": "figure", "mid": "figure"}
    assert _guarded(far, cap, "below", "figure", [far, straddle], kinds, []) is True
    assert _guarded(far, cap, "below", "figure", [far, outside], kinds, []) is False


def test_duplicate_label_on_one_page_keeps_the_nearer_caption():
    page = [
        _blk("a", "image", (100.0, 50.0, 400.0, 150.0), image=True),
        _blk("c1", "text", (100.0, 160.0, 400.0, 190.0), text="Figure 1 first"),
        _blk("b", "image", (100.0, 300.0, 400.0, 400.0), image=True),
        _blk("c2", "text", (100.0, 450.0, 400.0, 480.0), text="Figure 1 second"),
    ]
    result = bind_page(page)
    assert [(x.target_block_id, x.caption_block_id) for x in result] == [("a", "c1")]


@pytest.mark.parametrize(
    "text, expected",
    [("Figure 3A. 12 patients were", ["figure:3a"]), ("Table 2a. 1990 data", ["table:2a"]), ("Figure 11D.1", ["figure:11d-1"])],
)
def test_no_whitespace_between_panel_letter_and_number(text, expected):
    assert figure_references(text) == expected


def test_numbered_one_heading_at_level_two_is_not_a_boundary_after_contents():
    pages = [_page(0, _h("a", "目录", 1)), _page(1, _h("b", "1. 运动对心血管系统的影响", 2)), _page(5, _h("c", "第一章 绪论", 1))]
    assert front_matter_boundary(pages).page_index == 5


def test_labelled_visual_before_the_boundary_is_not_front_matter(tmp_path):
    pages = [
        _page(
            0,
            _blk("lab", "image", TARGET, image=True, caption=["图1-1 合成"]),
            _blk("bare", "image", (100.0, 400.0, 400.0, 600.0), image=True),
        ),
        _page(1, _h("h", "第一章 基础", 1)),
    ]
    flags = {v.block_id: v.front_matter for v in _assemble(tmp_path, pages)}
    assert flags == {"lab": False, "bare": True}


def test_locator_and_reader_agree_on_front_matter(tmp_path):
    from deeptutor.services.rag.pipelines.library_search.figure_locator import figure_locator_rows

    pages = [
        _page(0, _blk("lab", "image", TARGET, image=True, caption=["图1-1 合成"])),
        _page(1, _h("h", "第一章 基础", 1)),
    ]
    records = [_record(tmp_path, v) for v in _assemble(tmp_path, pages)]
    db = tmp_path / "t.sqlite3"
    connection = storage.LocatorSchema.create(db)
    with connection:
        storage.VisualIndexStore.replace_document(connection, document_key="book.pdf", records=records)
        connection.execute("UPDATE visual_extras SET front_matter = 1")  # force-flag
    connection.close()
    with storage.VisualBlockReader(db) as reader:
        assert reader.labels("book.pdf", "d" * 64, [("figure", "1-1")]) == []
    connection = sqlite3.connect(db)
    connection.execute("UPDATE visual_extras SET front_matter = 0")
    connection.commit()
    with storage.VisualBlockReader(db) as reader:  # labelled and unflagged: found
        assert len(reader.labels("book.pdf", "d" * 64, [("figure", "1-1")])) == 1
    connection.close()


def _row(asset, page, label="图 3-2"):
    return {"asset_id": asset, "page_index": page, "figure_label": label}


def test_reference_keeps_the_nearest_page_group():
    rows = [_row("far", 40), _row("near1", 11), _row("near2", 12)]
    kept = FigureCandidateBuilder._nearest_label_rows(rows, 10)
    assert [r["asset_id"] for r in kept] == ["near1", "near2"]


def test_nothing_within_five_pages_keeps_every_row():
    rows = [_row("a", 40), _row("b", 60)]
    assert FigureCandidateBuilder._nearest_label_rows(rows, 10) == rows


def test_no_citing_page_or_single_page_is_unchanged():
    rows = [_row("a", 4), _row("b", 4)]
    assert FigureCandidateBuilder._nearest_label_rows(rows, None) == rows
    assert FigureCandidateBuilder._nearest_label_rows(rows, 5) == rows


def test_front_matter_boundary_is_passed_explicitly(tmp_path):
    from deeptutor.services.rag.tm_blocks.caption_binding import FrontMatterDecision

    pages = [_page(0, _blk("x", "image", TARGET, image=True))]
    flagged = _assemble_with(tmp_path, pages, FrontMatterDecision(5, "forced"))
    assert flagged[0].front_matter is True


def _assemble_with(tmp_path, pages, decision):
    images = tmp_path / "images"
    images.mkdir()
    for page in pages:
        for block in page.blocks:
            if block.image_path:
                _png(images / block.image_path)
    source = tmp_path / "book.pdf"
    source.write_bytes(b"s")
    document = _document(pages)
    return list(
        TmVisualBlockAssembler(images).build(
            document, document.pages[0], source_path=source, document_key="book.pdf", front_matter=decision
        )
    )


def test_second_contents_run_more_than_three_pages_later_is_ignored():
    pages = [_page(i) for i in range(60)]
    pages[2] = _page(2, _h("a", "目录", 1))
    pages[3] = _page(3, _h("b", "第二章 x 10", 2), _h("c", "第三章 y 20", 2))
    pages[9] = _page(9, _h("d", "目录", 1))  # gap 6 pages: a separate run, not toc_end
    pages[6] = _page(6, _h("e", "绪论", 2))
    assert front_matter_boundary(pages).page_index == 6
