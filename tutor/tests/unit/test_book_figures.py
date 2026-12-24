"""Placing book figures in a reply, and taking out pictures that cannot be shown."""

from __future__ import annotations

import re

import pytest

from tm.services.book_figures import (PlacedFigures, cite_figures, figure_ids, figures_as_words, figures_block,
                                      place_figures, render_figures)
from tm.services.bridge import BridgeFigure, BridgeSource
from tm.services.dialogue_turn import handout_citations

FIGURES = {f"fig-{n}": BridgeFigure(asset_id=f"a{n}", library_ref="kb", label=f"图 3-{n}", caption=f"图 3-{n} 题{n}",
                                    page=n, document_key="book.pdf") for n in (1, 2)}


def show(reply, figures=FIGURES, *, english=False, named=(), given=(1, 2, 3)):
    """The reply with ``<1|caption>`` for each figure directive and ``{N}`` for each citation, and what was removed."""
    placed = place_figures(reply, figures, named=named)
    text, _ = handout_citations(placed.text, given)
    text = cite_figures(text, {fid: 9 for fid in placed.captions})
    text = render_figures(re.sub(r"\[c:([\d,]+)\]", r":cite[\1]", text), placed, figures, english=english, given=given)
    text = re.sub(r'::figure\[(.*)\]\{n="(\d+)"[^\n]*\}', r"<\2|\1>", text)
    return re.sub(r":cite\[([\d,]+)\]", r"{\1}", text), placed.removed


@pytest.mark.parametrize("reply", [
    "", "没有图。\n\n\n\n  两段之间多空几行 \n",
    "```md\n![x](images/a.jpg)\n```\n用 `![说明](地址)` 插图。",
    "1. 代码：\n\n    ```md\n    甲\n\n\n\n    ![x](images/a.jpg)\n    ```\n\n2. 完",
    "- ~~~\n  ![x](a.png)\n  ~~~\n\n~~~\n没有闭合 ![x](a.png)",
    "| a | b |\n|---|---|\n| $|x|$ | x[0] [1] |\n\n甲 | 乙\n---|---\n1 | 2",
    "$$\na_{fig} ![m](x)\n\\\\[6pt]\n$$\n\n$n![m](x)$、\\(n![m](x)\\) 与 $[0,1)$。",
    "注意![甲] 这一段，见 [链接](http://x) 完。阶乘 a![0] 和 [b](c)。",
    "* a\n    * b\n\n      续\n1) c\n\n\n> 引用\n>\n> - d",
    "As shown in the figure below, Figure 2 costs $5 or $6: see [1][2] and `a``b`.",
    "HTML 里写 id=\"x\"，如下图所示："])
def test_a_reply_without_pictures_is_untouched(reply):
    for figures in ({}, FIGURES):
        assert place_figures(reply, figures) == PlacedFigures(reply)


@pytest.mark.parametrize("reply", [
    "正文用 [fig-1] 指它，LaTeX 写 \\label{fig-1}，文件叫 fig-1.png。", "[fig-1]", "看 fig-1 和【fig-2】。"])
def test_ids_are_content_when_the_plan_names_none(reply):
    assert place_figures(reply, {}) == PlacedFigures(reply)


@pytest.mark.parametrize(("reply", "expected"), [
    ("甲。\n![走向](fig-2)\n乙。", "甲。\n\n<1|走向>\n\n乙。"),
    ("甲。\n\n[fig-1]\n\n乙。", "甲。\n\n<1|题1>\n\n乙。"),
    ("甲。\n\n`![走向](fig-1)`", "甲。\n\n<1|走向>"),
    ("甲![走向 [2]](fig-1)，乙。", "甲，乙。\n\n<1|走向>"),
    ("先看图 [fig-2]。\n\n![](fig-1)\n\n再看 [fig-1]。", "先看图 1。\n\n<1|题2>\n\n<2|题1>\n\n再看图 2。"),
    ("[fig-1] 把几条曲线画在一起。\n\n![](fig-1)", "图 1 把几条曲线画在一起。\n\n<1|题1>"),
    ("一个 $5，看 [fig-1]，两个 $9。", "一个 $5，看图 1，两个 $9。\n\n<1|题1>"),
    ("你的 `fig-1` 和 \\ref{fig-1}，见 [fig-1]。", "你的 `fig-1` 和 \\ref{fig-1}，见图 1。\n\n<1|题1>"),
])
def test_a_figure_stands_on_its_own_line_with_its_number(reply, expected):
    assert show(reply) == (expected, ())


@pytest.mark.parametrize(("reply", "expected"), [
    ("1. ![甲](fig-1)\n2. 乙", "1. 图 1\n2. 乙\n\n<1|甲>"),
    ("1. 见 [fig-1]\n\n    续段\n\n2. 乙\n\n完。", "1. 见图 1\n\n    续段\n\n2. 乙\n\n<1|题1>\n\n完。"),
    ("1. 见 [fig-1]\n    - 子项\n2. 乙\n\n完。", "1. 见图 1\n    - 子项\n2. 乙\n\n<1|题1>\n\n完。"),
    ("- 甲\n\n  ![走向](fig-1)\n\n  续段\n- 乙", "- 甲\n\n  图 1\n\n  续段\n- 乙\n\n<1|走向>"),
    ("- 甲\n![走向](fig-1)\n- 乙", "- 甲\n图 1\n- 乙\n\n<1|走向>"),
    ("- 甲\n\n![走向](fig-1)\n\n  续段", "- 甲\n\n  图 1\n\n  续段\n\n<1|走向>"),
    ("- 开口向上：![甲](fig-1)\n- 开口向下：\n  ![乙](fig-2)", "- 开口向上：图 1\n- 开口向下：\n  图 2\n\n<1|甲>\n\n<2|乙>"),
    ("- 甲\n\n![走向](fig-1)\n\n乙。", "- 甲\n\n<1|走向>\n\n乙。"),
    ("见 [fig-1]。\n\n1. 甲\n2. 乙", "见图 1。\n\n<1|题1>\n\n1. 甲\n2. 乙"),
    ("见 [fig-1]，\n同一段。\n\n乙。", "见图 1，\n同一段。\n\n<1|题1>\n\n乙。"),
    ("> 见 [fig-1]\n>\n> 续\n\n乙。", "> 见图 1\n>\n> 续\n\n<1|题1>\n\n乙。"),
    ("甲 | 乙\n---|---\n见 [fig-1] | 1\n丙 | 2\n\n完。", "甲 | 乙\n---|---\n见图 1 | 1\n丙 | 2\n\n<1|题1>\n\n完。"),
    ("| 甲 | 乙 |\n|---|---|\n| ![走向](fig-1) | 1 |\n| 丙 | 2 |\n\n完。",
     "| 甲 | 乙 |\n|---|---|\n| 图 1 | 1 |\n| 丙 | 2 |\n\n<1|走向>\n\n完。"),
])
def test_a_figure_does_not_split_the_block_it_is_in(reply, expected):
    assert show(reply) == (expected, ())


@pytest.mark.parametrize(("reply", "expected"), [
    ("见 [fig-1][2]。如 [fig-1][2] 所示。", "见图 1{2}。如图 1{2} 所示。\n\n<1|题1>"),
    ("见 [fig-1] [2]，x[0] 不是引用。", "见图 1 {2}，x[0] 不是引用。\n\n<1|题1>"),
])
def test_a_citation_after_a_figure_number_is_kept(reply, expected):
    assert show(reply) == (expected, ())


@pytest.mark.parametrize(("caption", "expected"), [
    (r"区间 $[0,1)$ 上", r"区间 $\lbrack0,1)$ 上"),
    (r"区间 $(0,a]$、$]a,b[$", r"区间 $(0,a\rbrack$、$\rbrack a,b\lbrack$"),
    (r"\([0,1)\) 上", r"$\lbrack0,1)$ 上"),
    (r"$f[n](x)$ 与 $\sqrt[3]{x}$", r"$f[n](x)$ 与 $\sqrt[3]{x}$"),
    ("区间 [0,1) 与 (0,1] 上", r"区间 \[0,1) 与 (0,1\] 上"),
    ("采样 x[0]、f(x)[2] 与 $x[1]$ [2]", r"采样 x\[0\]、f(x)\[2\] 与 $x[1]$"),
    ("[0, 1] 上的密度[3]", r"\[0, 1\] 上的密度"),
    ("比值 A:B，12:30", r"比值 A\:B，12\:30"),
    ("[fig-1] 与 [fig-2] 对比 [fig-9]", "与图 2 对比"),
    ("图 3-1 与图 3-2 的区别", "图 3-1 与图 3-2 的区别"),
    ("图 12 和 13", "图 12 和 13"), ("Figure 2 and Figure 3", "Figure 2 and Figure 3"),
    ("图 3-1：走向", "走向"), ("图 3-1、走向", "走向"), ("图 3-1 走向", "走向"), ("Figure eights", "Figure eights"),
])
def test_what_a_caption_keeps(caption, expected):
    second = "\n\n![乙](fig-2)" if "fig-2" in caption else ""
    text, removed = show(f"![{caption}](fig-1){second}")
    expected = expected.replace("与图 2 对比", "图 1 与图 2 对比") if second else expected
    assert text.split("\n\n")[0] == f"<1|{expected}>" and not removed
    if not second:
        figures = {"fig-1": BridgeFigure(asset_id="a", library_ref="kb", caption=caption)}
        assert show("![](fig-1)", figures)[0] == f"<1|{expected}>"


@pytest.mark.parametrize(("reply", "expected"), [
    ("[看这张图](fig-1)，[网址](http://a.test)。", "看这张图（图 1），[网址](http://a.test)。\n\n<1|题1>"),
    ("图像 [fig-1] 与图像[fig-1]", "图像 图 1 与图像 图 1\n\n<1|题1>"),
])
def test_a_figure_in_the_words_of_a_sentence(reply, expected):
    assert show(reply) == (expected, ())


def test_a_link_to_an_id_is_content_when_the_plan_names_none():
    reply = "[看这张图](fig-1)，注意![甲] 见 [乙](fig-1)"
    assert place_figures(reply, {}) == PlacedFigures(reply)


def test_english_numbers():
    assert show("Look at [this curve](fig-1).", english=True)[0] == "Look at this curve (Figure 1).\n\n<1|题1>"
    assert show("As [fig-1] shows, it turns.\n\n![Path](fig-1)", english=True)[0] == (
        "As Figure 1 shows, it turns.\n\n<1|Path>")


@pytest.mark.parametrize(("reply", "expected", "removed"), [
    ("甲。\n\n![走向](fig-9)\n\n乙。", "甲。\n\n乙。", ("unknown_id",)),
    ("教材里的原图如下：\n\n![](images/a.jpg)\n\n乙。", "教材里的原图如下：\n\n乙。", ("address",)),
    ("1. ![](images/a.jpg)\n2. 乙", "2. 乙", ("address",)),
    ("甲（见 [fig-9]）。", "甲（见原书的图）。", ("unknown_mention",)),
    ("甲。\n\n::figure[走向]{n=1 label=\"图 1\" src=\"/x\"}\n\n乙。", "甲。\n\n乙。", ("written_directive",)),
])
def test_a_picture_that_cannot_be_shown_is_taken_out(reply, expected, removed):
    assert show(reply) == (expected, removed)


def test_a_figure_is_shown_once():
    assert show("[fig-1]\n\n中。\n\n![乙](fig-1)\n\n完。") == ("<1|乙>\n\n中。\n\n完。", ("repeated",))


def test_an_address_is_removed_although_the_plan_named_no_figure():
    assert show("甲。\n\n![](images/a.jpg)", {}) == ("甲。", ("address",))


def test_ids_the_plan_named_in_vain_do_not_reach_the_student():
    assert show("看 [fig-7]。", {}, named=("fig-7",)) == ("看原书的图。", ("unknown_mention",))


def test_a_caption_loses_its_printed_number_but_not_its_brackets():
    figures = {"fig-1": BridgeFigure(asset_id="a", library_ref="kb", label="Fig. 11.4a",
                                     caption="Fig. 11.4a. 3D model of $x[n]$")}
    placed = place_figures("![](fig-1)", figures)
    text = render_figures("::figure[fig-1]:cite[4]", placed, figures, english=True)
    assert text == ('::figure[3D model of $x[n]$]{n="1" label="Figure 1" src="/api/knowledge-bases/kb/visual-assets/a" '
                    'source="4" note="（资料来源：文献[4]，Fig. 11.4a）"}')
    assert figures_as_words(text) == "(Figure 1 was shown here: 3D model of $x[n]$)"
    assert figures_as_words(r'::figure[A\:B]{n="1" label="图 1" src="/x"}') == "（这里放了图 1：A:B）"


def test_the_block_names_no_address():
    block = figures_block(FIGURES)
    assert 'id="fig-1" label="图 3-1" book="book" page="1"' in block and '"a1"' not in block and "kb" not in block
    assert figures_block({}) == ""


def test_the_ids_a_plan_names():
    assert figure_ids("看 [fig-2]，再看 [fig-1] 和 [fig-2]") == ("fig-2", "fig-1")
    assert figure_ids("[fig-1, fig-2]、[fig-3: x[n] rises]、【fig-4】") == ("fig-1", "fig-2", "fig-3", "fig-4")
    # As planners wrote it in real turns.
    assert figure_ids("Show the figure here: fig-1 (a public DSP reference's Fig. 2-4, p. 46)") == ("fig-1",)
    assert figure_ids("show fig-2 (图 7-16 心传导系模式图)，再展示fig-1。") == ("fig-2", "fig-1")
    assert figure_ids("the panels of fig-3.") == ("fig-3",)


def test_an_id_in_the_students_own_text_is_not_a_figure():
    assert figure_ids(r"学生的 \label{fig-3}、\ref{fig-1}、fig-2.png、img/fig-1、my-fig-1、fig-1-old") == ()


def test_the_students_own_figure_keeps_its_name_when_no_book_figure_was_found():
    reply = "你的 fig-1 里坐标轴没有标单位，fig-1 的标题也太长。"
    assert place_figures(reply, {}, named=("fig-1",)).text == reply


def test_a_passage_does_not_carry_the_addresses_of_its_recognized_pictures():
    row = {"chunk_id": "c", "text": "甲\n![图 1](images/a.jpg)\n乙 ![](https://example.test/b.png)"}
    assert BridgeSource.from_row(row).text == "甲\n图 1\n乙 ![](https://example.test/b.png)"
    assert BridgeSource.from_row({"chunk_id": "c", "text": "![](images/a.jpg)"}) is None
