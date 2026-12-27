# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from dataclasses import replace

from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.tm_blocks import (
    AdapterIdentity,
    AlignmentChunkKey,
    DocumentFinalizer,
    HtmlTableToMarkdown,
    PageText,
    PageTextBuilder,
    SearchViewBuilder,
    SourceIdentity,
    TmBlock,
    TmBlocksChunker,
    TmBlocksDocument,
    TmPage,
)

PLAIN_TABLE = (
    "<table>"
    "<tr><th>参数</th><th>数值</th></tr>"
    "<tr><td>压力</td><td>10 kPa</td></tr>"
    "<tr><td>流量</td><td>2 L/min</td></tr>"
    "</table>"
)

HEADER_ONLY_TABLE = "<table><tr><th>项目</th><th>数值</th></tr></table>"


def _document(*pages: TmPage) -> TmBlocksDocument:
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="test", version="1"),
        source=SourceIdentity(
            source_hash="a" * 64,
            parser_signature="parser",
            engine="mineru",
            file_name="book.pdf",
        ),
        locator_kind="page",
        page_count=len(pages),
        pages=list(pages),
    )
    document.assign_block_ids()
    DocumentFinalizer().finalize(document)
    return document


def _page(*blocks: TmBlock) -> TmPage:
    return TmPage(
        page_index=0,
        page_label="1",
        blocks=list(blocks),
        visual_status="unknown",
    )


def _table(
    table_html: str,
    *,
    caption: list[str] | None = None,
) -> TmBlock:
    return TmBlock(
        block_id="temporary",
        kind="table",
        text="",
        table_html=table_html,
        caption=list(caption or []),
        origin="mineru",
    )


def _page_text(*blocks: TmBlock) -> str:
    return PageTextBuilder().build(_document(_page(*blocks)))[0].text


def _page_view(*blocks: TmBlock) -> PageText:
    return PageTextBuilder().build(_document(_page(*blocks)))[0]


def test_plain_table_renders_markdown_header_and_rows() -> None:
    assert HtmlTableToMarkdown().render(PLAIN_TABLE) == (
        "| 参数 | 数值 |\n"
        "| --- | --- |\n"
        "| 压力 | 10 kPa |\n"
        "| 流量 | 2 L/min |"
    )


def test_short_rows_are_padded_without_moving_values_between_columns() -> None:
    table = (
        "<table>\n<tr><th>A</th><th>B</th><th>C</th></tr>"
        "<tr><td>x</td></tr><tr><td>y</td><td>z</td></tr></table>"
    )
    assert HtmlTableToMarkdown().render(table) == (
        "| A | B | C |\n| --- | --- | --- |\n| x |  |  |\n| y | z |  |"
    )


def test_one_cell_spanning_rows_and_columns_repeats_in_each_owned_position() -> None:
    table = (
        "<table><tr><th>A</th><th>B</th><th>C</th></tr>"
        '<tr><td rowspan="3" colspan="2">shared</td><td>x</td></tr>'
        "<tr><td>y</td></tr><tr><td>z</td></tr></table>"
    )
    assert HtmlTableToMarkdown().render(table) == (
        "| A | B | C |\n| --- | --- | --- |\n"
        "| shared | shared | x |\n| shared | shared | y |\n| shared | shared | z |"
    )


def test_nonnumeric_and_zero_spans_keep_single_cell_boundaries() -> None:
    table = (
        "<table><tr><th>A</th><th>B</th></tr>"
        '<tr><td rowspan="bad" colspan="0">x</td><td>y</td></tr>'
        '<tr><td rowspan="" colspan="oops">z</td><td>w</td></tr></table>'
    )
    assert HtmlTableToMarkdown().render(table) == (
        "| A | B |\n| --- | --- |\n| x | y |\n| z | w |"
    )


def test_empty_table_keeps_caption_and_original_markup_in_writer_view() -> None:
    table = "<table><caption>Empty observations</caption><tr></tr></table>"
    assert HtmlTableToMarkdown().render(table) is None
    view = _page_view(_table(table, caption=["Table 2"]))
    assert view.writer_slice(0, len(view.text)) == (
        "<table><caption>Empty observations</caption><tr></tr></table>\nTable 2"
    )


def test_nested_table_keeps_original_cells_in_writer_view() -> None:
    table = (
        "<table><tr><th>A</th><th>B</th></tr>"
        "<tr><td><table><tr><td>inner</td></tr></table></td><td>y</td></tr></table>"
    )
    assert HtmlTableToMarkdown().render(table) is None
    view = _page_view(_table(table))
    assert view.writer_slice(0, len(view.text)) == table


def test_self_closing_break_and_omitted_cell_end_tags_preserve_values() -> None:
    table = "<table><tr><th>A<th>B<tr><td>x<br/>y<td>z</table>"
    assert HtmlTableToMarkdown().render(table) == "| A | B |\n| --- | --- |\n| x y | z |"


def test_rowspan_and_colspan_repeat_the_value() -> None:
    table = (
        "<table>"
        "<tr><th>A</th><th>B</th><th>C</th></tr>"
        '<tr><td rowspan="2">x</td><td colspan="2">y</td></tr>'
        "<tr><td>1</td><td>2</td></tr>"
        "</table>"
    )
    assert HtmlTableToMarkdown().render(table) == (
        "| A | B | C |\n"
        "| --- | --- | --- |\n"
        "| x | y | y |\n"
        "| x | 1 | 2 |"
    )


def test_malformed_or_degenerate_tables_return_none() -> None:
    converter = HtmlTableToMarkdown()
    assert converter.render("<table><tr><td>a</td><td>b</td>") is None
    # Cut off in the last row: turning it into a table would drop that row without a word.
    cut_off = (
        "<table><tr><td>A</td><td>B</td></tr><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4"
    )
    assert converter.render(cut_off) is None
    assert converter.render("<table></table>") is None
    assert converter.render("<table><tr><td>only</td></tr></table>") is None
    assert (
        converter.render(
            "<table><tr><th>a</th><th>b</th></tr>"
            "<tr><td>1</td><td>2</td><td>3</td></tr></table>"
        )
        is None
    )
    assert converter.render("no table here") is None


def test_malformed_table_keeps_todays_plain_page_text() -> None:
    broken = "<table><tr><td>a</td><td>b</td>"
    text = _page_text(_table(broken, caption=["表 1"]))
    assert text == f"{broken}\n表 1"


def test_text_around_a_table_is_never_dropped_by_the_markdown_view() -> None:
    html = f"<p>lead</p>{PLAIN_TABLE}<p>tail</p>"
    # The converter only renders the table element, so text beside it makes
    # the block unconvertible rather than replacing the whole range with the
    # grid and silently deleting that text.
    assert HtmlTableToMarkdown().render(html) is None

    view = _page_view(_table(html, caption=["表 1"]))
    assert view.table_spans == ()
    assert view.text == f"{html}\n表 1"
    assert view.writer_slice(0, len(view.text)) == view.text


def test_leading_whitespace_before_a_first_block_table_keeps_markdown() -> None:
    # Whitespace ahead of ``<table>`` is stripped with the rest of the page's
    # leading whitespace; the span must start at the tag so the page still
    # converts, and its row offsets must survive the trim.
    view = _page_view(_table(f"\n\t {PLAIN_TABLE}", caption=["表 1 参数"]))

    assert len(view.table_spans) == 1
    assert view.text == f"{PLAIN_TABLE}\n表 1 参数"
    assert view.writer_slice(0, len(view.text)) == (
        "表 1 参数\n"
        "| 参数 | 数值 |\n"
        "| --- | --- |\n"
        "| 压力 | 10 kPa |\n"
        "| 流量 | 2 L/min |"
    )


def test_leading_whitespace_table_keeps_row_offsets_across_chunks() -> None:
    rows = "".join(
        f"<tr><td>项目 {index}</td><td>{index * 10}</td></tr>"
        for index in range(1, 41)
    )
    table = f"<table><tr><th>项目</th><th>数值</th></tr>{rows}</table>"
    view = _page_view(
        TmBlock(
            block_id="temporary",
            kind="text",
            text="前言。" * 150,
            origin="mineru",
        ),
        _table(f"\n  {table}", caption=["表 2 长表"]),
    )
    views = TmBlocksChunker().views(view)
    touching = [item for item in views if "<td>" in item.search_text]

    assert len(touching) > 1
    for item in touching:
        assert "<td>" not in item.content
        assert "| 项目 | 数值 |" in item.content
    assert "| 项目 40 | 400 |" in views[-1].content


def test_caption_prefers_the_block_caption_and_keeps_one_line() -> None:
    table = (
        "<table><caption>Table 1.1 Raw</caption>"
        "<tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>"
    )
    assert HtmlTableToMarkdown().render(table) == (
        "Table 1.1 Raw\n| a | b |\n| --- | --- |\n| 1 | 2 |"
    )
    assert HtmlTableToMarkdown().render(table, caption="表 9 结果") == (
        "表 9 结果\n| a | b |\n| --- | --- |\n| 1 | 2 |"
    )


def test_footnote_stays_after_the_table_in_its_plain_position() -> None:
    block = _table(PLAIN_TABLE, caption=["表 1 参数"])
    block.footnote = ["注：单位 kPa。"]
    view = _page_view(block)

    assert view.text == f"{PLAIN_TABLE}\n表 1 参数\n注：单位 kPa。"
    content = view.writer_slice(0, len(view.text))
    assert content == (
        "表 1 参数\n"
        "| 参数 | 数值 |\n"
        "| --- | --- |\n"
        "| 压力 | 10 kPa |\n"
        "| 流量 | 2 L/min |\n"
        "注：单位 kPa。"
    )
    assert content.count("注：单位 kPa。") == 1
    assert content.index("注：单位 kPa。") > content.index("| 流量 | 2 L/min |")


def test_header_only_table_is_degenerate_and_keeps_plain_text() -> None:
    assert HtmlTableToMarkdown().render(HEADER_ONLY_TABLE) is None
    view = _page_view(_table(HEADER_ONLY_TABLE, caption=["表 1"]))
    assert view.table_spans == ()

    views = TmBlocksChunker().views(view)
    assert len(views) == 1
    assert views[0].content == views[0].search_text
    assert views[0].content.strip()


def test_tail_chunk_overlapping_only_the_caption_keeps_it() -> None:
    caption = "表 9 尾部说明"
    probe = _page_view(_table(PLAIN_TABLE, caption=[caption]))
    assert len(probe.table_spans) == 1

    # Place the table so the caption starts exactly on the 800/100 chunk
    # boundary and a trailing prose block pushes the page past one chunk; the
    # following chunk then covers only the caption, with no data row in its
    # slice.
    pad_length = 697 - len(PLAIN_TABLE)
    assert pad_length > 0
    view = _page_view(
        TmBlock(
            block_id="temporary",
            kind="text",
            text="前" * pad_length,
            origin="mineru",
        ),
        _table(PLAIN_TABLE, caption=[caption]),
        TmBlock(
            block_id="temporary",
            kind="text",
            text="尾" * 200,
            origin="mineru",
        ),
    )
    assert len(view.text) > 800

    views = TmBlocksChunker().views(view)
    assert len(views) == 2
    tail = views[-1]
    assert tail.search_text.startswith(caption)
    assert tail.content.startswith(caption)
    assert "| 参数 | 数值 |" not in tail.content


def test_chunk_key_uses_plain_search_text_like_the_alignment_inventory() -> None:
    view = _page_view(_table(PLAIN_TABLE, caption=["表 1"]))
    content = view.writer_slice(0, len(view.text))
    assert "| --- | --- |" in content
    plain_key = AlignmentChunkKey.of(view.metadata, view.text)
    assert plain_key != AlignmentChunkKey.of(view.metadata, content)

    class _Locator:
        def chunk_fields(self) -> dict[str, object]:
            return {
                "page_index": 7,
                "page": 8,
                "page_label": "8",
                "page_source": "aligned",
                "alignment_score": 0.9,
                "alignment_method": "text_alignment",
            }

    page = replace(view, chunk_locators={plain_key: _Locator()})
    _catalog, chunks = FulltextIndex._chunk_documents([page])
    assert chunks[0]["page_source"] == "aligned"
    assert chunks[0]["page_index"] == 7


def test_table_without_caption_has_no_caption_line() -> None:
    rendered = HtmlTableToMarkdown().render(PLAIN_TABLE)
    assert rendered is not None
    assert rendered.splitlines()[0] == "| 参数 | 数值 |"


def test_pipe_inside_a_cell_is_escaped() -> None:
    table = (
        "<table><tr><th>a|b</th><th>c</th></tr>"
        "<tr><td>x|y</td><td>2</td></tr></table>"
    )
    assert HtmlTableToMarkdown().render(table) == (
        "| a\\|b | c |\n| --- | --- |\n| x\\|y | 2 |"
    )


def test_html_entities_and_inner_whitespace_are_cleaned_without_moving_boundaries() -> None:
    table = (
        "<table><tr><th> a&nbsp;|&nbsp;b </th><th>c</th></tr>"
        "<tr><td> x &amp; y </td><td><b>2</b><br>kg</td></tr></table>"
    )

    assert HtmlTableToMarkdown().render(table) == (
        "| a \\| b | c |\n| --- | --- |\n| x & y | 2 kg |"
    )


def test_fts_text_for_a_table_page_is_byte_identical_to_plain_text() -> None:
    document = _document(_page(
        TmBlock(block_id="temporary", kind="text", text="下面给出参数表。", origin="mineru"),
        _table(PLAIN_TABLE, caption=["表 1 参数"]),
        TmBlock(block_id="temporary", kind="text", text="以上为全部参数。", origin="mineru"),
    ))
    page = PageTextBuilder().build(document)[0]
    page_text = page.text
    views = TmBlocksChunker().views(page, include_reference=True)

    assert len(views) == 1
    assert "表 1 参数\n| 参数 | 数值 |" in views[0].content
    assert "| 参数 | 数值 |" in views[0].content
    # The FTS side must stay exactly the slice it always was.
    assert views[0].search_text == page_text
    assert SearchViewBuilder().build(views[0].search_text) == (
        SearchViewBuilder().build(page_text)
    )


def test_chunk_documents_sends_markdown_to_writer_and_plain_to_fts() -> None:
    document = _document(_page(
        TmBlock(block_id="temporary", kind="text", text="下面给出参数表。", origin="mineru"),
        _table(PLAIN_TABLE, caption=["表 1 参数"]),
    ))
    pages = PageTextBuilder().build(document)
    _catalog, chunks = FulltextIndex._chunk_documents(pages)

    assert len(chunks) == 1
    assert "| --- | --- |" in chunks[0]["content"]
    assert chunks[0]["search_view"] == SearchViewBuilder().build(
        pages[0].text
    )
    assert "|" not in chunks[0]["search_view"].replace("\\|", "")


def test_table_split_by_a_chunk_boundary_keeps_header_and_rows() -> None:
    rows = "".join(
        f"<tr><td>项目 {index}</td><td>{index * 10}</td></tr>"
        for index in range(1, 41)
    )
    table = f"<table><tr><th>项目</th><th>数值</th></tr>{rows}</table>"
    document = _document(_page(
        TmBlock(
            block_id="temporary",
            kind="text",
            text="前言。" * 150,
            origin="mineru",
        ),
        _table(table, caption=["表 2 长表"]),
    ))
    page = PageTextBuilder().build(document)[0]
    views = TmBlocksChunker().views(page)
    touching = [view for view in views if "<td>" in view.search_text]

    assert len(touching) > 1  # the table really crosses chunk boundaries
    for view in touching:
        assert "<td>" not in view.content
        assert "| 项目 | 数值 |" in view.content
        assert "| --- | --- |" in view.content
    assert "| 项目 40 | 400 |" in views[-1].content


def test_front_matter_tables_keep_their_plain_text() -> None:
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="test", version="1"),
        source=SourceIdentity(
            source_hash="a" * 64,
            parser_signature="parser",
            engine="mineru",
            file_name="book.pdf",
        ),
        locator_kind="page",
        page_count=2,
        pages=[
            TmPage(
                page_index=0,
                page_label="i",
                visual_status="unknown",
                blocks=[
                    TmBlock(
                        block_id="temporary",
                        kind="heading",
                        text="目录",
                        heading_level=1,
                        origin="mineru",
                    ),
                    _table(PLAIN_TABLE),
                ],
            ),
            TmPage(
                page_index=1,
                page_label="1",
                visual_status="unknown",
                blocks=[
                    TmBlock(
                        block_id="temporary",
                        kind="heading",
                        text="第一章 绪论",
                        heading_level=1,
                        origin="mineru",
                    ),
                    TmBlock(
                        block_id="temporary",
                        kind="text",
                        text="正文。",
                        origin="mineru",
                    ),
                ],
            ),
        ],
    )
    document.assign_block_ids()
    DocumentFinalizer().finalize(document)
    pages = PageTextBuilder().build(document)

    front = next(page for page in pages if page.page_index == 0)
    assert front.table_spans == ()
    assert "<table>" in front.text
