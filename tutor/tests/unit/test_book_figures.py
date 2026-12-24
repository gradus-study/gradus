"""Placing book figures in a reply, and taking out pictures that cannot be shown."""

from __future__ import annotations

import pytest

from tm.services.book_figures import (cite_figures, figure_ids, figures_as_words, figures_block, place_figures,
                                      render_figures)
from tm.services.bridge import BridgeFigure, BridgeSource

FIGURES = {f"fig-{n}": BridgeFigure(asset_id=f"a{n}", library_ref="kb", label=f"图 3-{n}", caption=f"图 3-{n} 题{n}",
                                    page=n, document_key="book.pdf") for n in (1, 2)}


def show(reply, figures=FIGURES, *, english=False, named=()):
    """The reply with ``<1|caption>`` for each figure directive, and what was removed."""
    placed = place_figures(reply, figures, english=english, named=named)
    text = cite_figures(placed.text, {fid: 1 for fid in placed.captions}).replace("[c:1]", ":cite[1]")
    text = render_figures(text, placed, figures, english=english)
    import re
    return re.sub(r'::figure\[(.*?)\]\{n="(\d+)"[^\n]*\}', r"<\2|\1>", text), placed.removed


@pytest.mark.parametrize("reply", [
    "没有图。\n\n\n\n  两段之间多空几行 \n", "", "```md\n![x](images/a.jpg)\n```\n用 `![说明](地址)` 插图。",
    "HTML 里写 id=\"fig-1\"，正文用 [fig-1] 指它。"])
def test_a_reply_without_pictures_is_untouched(reply):
    assert place_figures(reply, {}, english=False).text == reply


@pytest.mark.parametrize(("reply", "expected"), [
    ("甲。\n![走向](fig-2)\n乙。", "甲。\n\n<1|走向>\n\n乙。"),
    ("甲。\n\n[fig-1]\n\n乙。", "甲。\n\n<1|题1>\n\n乙。"),
    ("甲。\n\n`![走向](fig-1)`", "甲。\n\n<1|走向>"),
    ("甲![走向 [2]](fig-1)，乙。", "甲，乙。\n\n<1|走向>"),
    ("先看图 [fig-2]。\n\n![](fig-1)\n\n再看 [fig-1]。", "先看图 1。\n\n<1|题2>\n\n<2|题1>\n\n再看图 2。"),
    ("[fig-1] 把几条曲线画在一起。\n\n![](fig-1)", "图 1 把几条曲线画在一起。\n\n<1|题1>"),
    ("| 甲 | 乙 |\n|---|---|\n| ![走向](fig-1) | 1 |\n| 丙 | 2 |\n\n完。",
     "| 甲 | 乙 |\n|---|---|\n|  | 1 |\n| 丙 | 2 |\n\n<1|走向>\n\n完。"),
])
def test_a_figure_stands_on_its_own_line_with_its_number(reply, expected):
    assert show(reply) == (expected, ())


def test_english_numbers():
    assert show("As [fig-1] shows, it turns.\n\n![Path](fig-1)", english=True)[0] == (
        "As Figure 1 shows, it turns.\n\n<1|Path>")


@pytest.mark.parametrize(("reply", "expected", "removed"), [
    ("甲。\n\n![走向](fig-9)\n\n乙。", "甲。\n\n乙。", ("unknown_id",)),
    ("甲。\n\n教材里的原图如下：\n\n![](images/a.jpg)\n\n乙。", "甲。\n\n乙。", ("address",)),
    ("Blood leaves the node. The figure is shown below:\n\n![](images/a.jpg)", "Blood leaves the node.", ("address",)),
    ("甲（见 [fig-9]）。如 [fig-9] 所示，乙。", "甲。乙。", ("unknown_mention",) * 2),
    ("甲由 [fig-9] 给出。", "甲由原书的图给出。", ("unknown_mention",)),
    ("甲。\n\n::figure[走向]{n=1 label=\"图 1\" src=\"/x\"}\n\n乙。", "甲。\n\n乙。", ("written_directive",)),
    # The words before the picture say more than that it follows, so they stay and are logged.
    ("下图里窦房结在右心房。\n\n![](images/a.jpg)\n\n乙。", "下图里窦房结在右心房。\n\n乙。", ("address", "pointer_left")),
])
def test_a_picture_that_cannot_be_shown_is_taken_out(reply, expected, removed):
    assert show(reply) == (expected, removed)


def test_a_figure_is_shown_once():
    assert show("![甲](fig-1)\n\n中。\n\n![乙](fig-1)\n\n完。") == ("<1|甲>\n\n中。\n\n完。", ("repeated",))


def test_an_address_is_removed_although_the_plan_named_no_figure():
    assert show("甲。\n\n![](images/a.jpg)", {}) == ("甲。", ("address",))


def test_ids_the_plan_named_in_vain_do_not_reach_the_student():
    assert show("看 [fig-7]。", {}, named=("fig-7",)) == ("看原书的图。", ("unknown_mention",))


def test_a_caption_loses_its_printed_number_but_not_its_brackets():
    figures = {"fig-1": BridgeFigure(asset_id="a", library_ref="kb", label="Fig. 11.4a",
                                     caption="Fig. 11.4a. 3D model of $x[n]$")}
    placed = place_figures("![](fig-1)", figures, english=True)
    text = render_figures("::figure[fig-1]:cite[4]", placed, figures, english=True)
    assert text == ('::figure[3D model of $x[n]$]{n="1" label="Figure 1" src="/api/knowledge-bases/kb/visual-assets/a" '
                    'source="4" note="（资料来源：文献[4]，Fig. 11.4a）"}')
    assert figures_as_words(text) == "(Figure 1 was shown here: 3D model of $x[n]$)"


def test_the_block_names_no_address():
    block = figures_block(FIGURES)
    assert 'id="fig-1" label="图 3-1" book="book" page="1"' in block and '"a1"' not in block and "kb" not in block
    assert figures_block({}) == ""
    assert figure_ids("看 [fig-2]，再看 fig-1 和 [fig-2]") == ("fig-2", "fig-1")


def test_a_passage_does_not_carry_the_addresses_of_its_recognized_pictures():
    row = {"chunk_id": "c", "text": "甲\n![图 1](images/a.jpg)\n乙 ![](https://example.test/b.png)"}
    assert BridgeSource.from_row(row).text == "甲\n图 1\n乙 ![](https://example.test/b.png)"
    assert BridgeSource.from_row({"chunk_id": "c", "text": "![](images/a.jpg)"}) is None
