# MIT-licensed project file (not derived from DeepTutor sources).
"""A Word document from Markdown keeps what the text says; formulas become Word's own equations."""

from __future__ import annotations

import asyncio
from io import BytesIO
import re
import time

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from PIL import Image, features
import pytest

from deeptutor.capabilities.academic.export import document, spans
from deeptutor.capabilities.academic.export.document import build, pictures_in
from deeptutor.capabilities.academic.export.latex_omml import UnsupportedFormula, convert
from deeptutor.capabilities.academic.export.spans import Spans
from deeptutor.runtime.isolated_worker import run_in_isolated_process

M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"


def _png(size=(40, 30)) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, "white").save(output, "PNG")
    return output.getvalue()


def _open(text: str, pictures=None, **options):
    built = build(text, pictures or {}, **options)
    return Document(BytesIO(built["data"])), built


def _words(part) -> str:
    """All text in order, equations included."""
    return "".join(
        "\n" if node.tag in {qn("w:p"), qn("w:br")} else node.text or ""
        for node in part.element.body.iter(qn("w:t"), qn("w:p"), qn("w:br"), f"{M}t")
    )


def _words_of(element) -> str:
    return "".join(node.text or "" for node in element.iter(qn("w:t"), f"{M}t")).strip()


def _formula(source: str, *, display: bool = True) -> str:
    """The signs of a formula in reading order."""
    body = convert(source, display=display)
    return re.sub(r"<[^>]*>|[\u200b\u2000-\u200a\u00a0]", "", body)


# ---- text ----------------------------------------------------------------------


def test_headings_emphasis_and_scripts():
    doc, built = _open(
        "# 复习笔记\n\n## 一、定义\n\n### 细节\n\n**重点：**后文，*斜* H<sub>2</sub>O x<sup>2</sup>，\n接下一行。"
    )
    assert built["title"] == "复习笔记"
    assert [(p.style.name, p.text) for p in doc.paragraphs[:3]] == [
        ("Heading 1", "复习笔记"),
        ("Heading 2", "一、定义"),
        ("Heading 3", "细节"),
    ]
    body = doc.paragraphs[3]
    assert body.text == "重点：后文，斜 H2O x2，接下一行。"
    looks = {run.text: run for run in body.runs}
    assert looks["重点："].bold and not looks["后文，"].bold
    assert [r.text for r in body.runs if r.font.subscript] == ["2"]
    assert [r.text for r in body.runs if r.font.superscript] == ["2"]


def test_lists_nest_and_each_starts_its_own_count():
    doc, _ = _open(
        "1. a\n   - b\n     - c\n\n   more of a\n2. d\n\ntext\n\n1. e\n\nagain\n\n5. f\n"
    )
    found = {}
    for paragraph in doc.paragraphs:
        numbering = paragraph._p.pPr.numPr if paragraph._p.pPr is not None else None
        found[paragraph.text] = (
            (numbering.ilvl.val, numbering.numId.val) if numbering is not None else None
        )
    assert [found[key][0] for key in "abcd"] == [0, 1, 2, 0]
    assert found["more of a"] is None
    assert found["a"][1] == found["d"][1] != found["e"][1] != found["f"][1]
    [last] = [
        node
        for node in doc.part.numbering_part.element.findall(qn("w:num"))
        if int(node.get(qn("w:numId"))) == found["f"][1]
    ]
    assert last.find(".//" + qn("w:startOverride")).get(qn("w:val")) == "5"


def test_a_table_keeps_a_formula_with_bars_in_its_cell():
    doc, _ = _open(
        "| 名 | 值 |\n|:-:|--:|\n| **甲** | $|a|<1$ |\n| 乙 | `x|y` 2 |\n".replace("x|y", "xy")
    )
    [table] = doc.tables
    assert [len(row.cells) for row in table.rows] == [2, 2, 2]
    cell = table.rows[1].cells[1]
    assert "".join(node.text for node in cell._tc.iter(f"{M}t")) == "|a|<1"
    assert table.rows[1].cells[0].paragraphs[0].runs[0].bold


def test_code_money_and_escapes_are_not_formulas():
    doc, built = _open("从 $5 到 $10，`$x$`，\\$y\\$\n\n```python\nprice = '$a$'  # _b_\n```\n")
    assert _words(doc).split("\n")[1:] == ["从 $5 到 $10，$x$，$y$", "price = '$a$'  # _b_"]
    assert not built["formulas_as_source"]


def test_a_plain_text_file_keeps_every_line_as_it_is():
    text = "# not a heading\n1) *a*\n\n  $x$"
    doc, built = _open(text, markdown=False)
    assert "\n".join(p.text for p in doc.paragraphs) == text
    assert built["title"] == "# not a heading"


def test_front_matter_names_the_document():
    doc, built = _open("---\ntitle: 我的笔记\ntags: [a]\n---\n正文")
    assert built["title"] == "我的笔记" and doc.paragraphs[0].text == "正文"


# ---- formulas ------------------------------------------------------------------


@pytest.mark.parametrize(
    "source, tags, signs",
    [
        (r"\frac{a+b}{c}", ["f"], "a+bc"),
        (r"\int_{-\infty}^{\infty} x(t)\,e^{-j\omega t}\,dt", ["nary", "sSup"], "−∞∞x(t)e−jωtdt"),
        (r"\sum_{i=1}^{n} a_i + 1", ["nary", "sSub"], "i=1nai+1"),
        (r"\begin{pmatrix}1&2\\3&4\end{pmatrix}", ["d", "m"], "1234"),
        (r"\begin{cases}1,&t\ge0\\0,&t<0\end{cases}", ["d", "m"], "1,t≥00,t&lt;0"),
        (r"\sqrt[3]{x}+\sqrt{y}", ["rad"], "3x+y"),
        (r"\hat f+\overline{z}+\vec{v}", ["acc", "bar"], "f+z+v"),
        (r"\lim_{x\to0}\frac{\sin x}{x}=1", ["limLow", "func", "f"], "limx→0sinxx=1"),
        (r"\left.\frac{dy}{dx}\right|_{x=0}", ["d", "sSub"], "dydxx=0"),
        (r"\mathbb{R}\,\mathcal{F}\,\mathbf{v}\,\boldsymbol{\alpha}", ["r"], "ℝℱ𝐯𝜶"),
        (r"\text{当 }x>0\text{ 时}", ["r"], "当 x&gt;0 时"),
        (r"\left[\begin{array}{c|c}1&2\end{array}\right]", ["d", "m"], "1|2"),
        (r"\ce{2H2 + SO4^{2-} -> H2O}", ["sSub", "sSubSup"], "2H2+SO42−→H2O"),
        (r"f'(x)\not\in A", ["sSup"], "f′(x)∉A"),
        (r"V=\operatorname{span}\{(1,0)\}", ["r"], "V=span{(1,0)}"),
        (r"50%", ["r"], "50%"),
    ],
)
def test_a_formula_becomes_an_equation(source, tags, signs):
    body = convert(source, display=True)
    for tag in tags:
        assert f"<m:{tag}>" in body
    assert _formula(source) == signs


def test_lines_of_a_derivation_stay_apart_and_keep_their_numbers():
    source = r"\begin{aligned}y&=a+b\tag{1}\\&=c\end{aligned}"
    body = convert(source, display=True)
    assert body.count("<m:mr>") == 2 and _formula(source) == "y=a+b(1)=c"
    assert _formula(r"\begin{aligned}a&=b\\&=c\end{aligned}\tag{7}") == "a=b=c(7)"
    # LibreOffice shows the ampersand of Word's own equation array.
    assert "&amp;" not in body


@pytest.mark.parametrize(
    "source",
    [
        r"\cancel{x}",
        r"\foo",
        r"\frac{1}",
        r"x^",
        "{a",
        "a}",
        r"\left(a",
        r"a & b",
        r"x^2^3",
        "",
        "{" * 200,
    ],
)
def test_a_formula_that_cannot_be_written_is_refused_whole(source):
    with pytest.raises(UnsupportedFormula):
        convert(source, display=False)


def test_such_a_formula_stays_readable_and_is_reported():
    doc, built = _open("前 $\\cancel{x}+1$ 后\n\n$$\\foo$$")
    assert built["formulas_as_source"] == ["$\\cancel{x}+1$", "$$\\foo$$"]
    assert _words(doc) == "\n前 $\\cancel{x}+1$ 后\n$$\\foo$$"


def test_displayed_formulas_break_the_paragraph_they_stand_in():
    doc, _ = _open("由此\n$$x=1$$\n可知 \\(y\\)，\\[z=2\\]\n\n> 引\n> $$\n> a\n> = b\n> $$")
    paras = list(doc.element.body.iter(f"{M}oMathPara"))
    assert ["".join(t.text for t in p.iter(f"{M}t")) for p in paras] == ["x=1", "z=2", "a=b"]
    assert [p.text for p in doc.paragraphs if p.text] == ["由此", "可知 ，", "引"]


def test_a_pdf_shows_the_source_of_a_formula_that_no_font_here_can_draw(monkeypatch):
    monkeypatch.setattr(document, "_has_glyph", lambda char: char != "↦")
    _, built = _open("$x\\mapsto y$ 与 $x\\to y$ 与 $\\hat f$", formulas="pdf")
    assert built["formulas_as_source"] == ["$x\\mapsto y$"]
    _, built = _open("$x\\to y$", formulas="source")
    assert built["formulas_as_source"] == ["$x\\to y$"]


# ---- pictures ------------------------------------------------------------------


def test_pictures_are_put_in_and_a_missing_one_is_named():
    text = "![图 1 脉冲](a%20b.png)\n\n![丢失的图](gone.png)\n\n![坏](bad.png)"
    assert pictures_in(text) == ["a b.png", "gone.png", "bad.png"]
    doc, built = _open(text, {"a b.png": _png((4000, 300)), "bad.png": b"no picture"})
    [shape] = doc.inline_shapes
    assert shape.width.cm <= 16.01
    assert built["missing_pictures"] == ["丢失的图", "坏"]
    words = _words(doc)
    assert "图 1 脉冲" in words and "[图片未能放入：丢失的图]" in words


# ---- answers of teaching -------------------------------------------------------

ANSWER = r"""## 特征值

只改变长度:cite[1,3]{loc="第 23 页"}，见:eqref[式 (1)]{n=1}，代码 `a:cite[1]`。

::figure[单位圆在 $A$ 下的像]{n=1 label="图 1" src="/api/knowledge-bases/lib/visual-assets/a1?dt_workspace=w" source=1 note="资料来源：文献[1]"}

:::table[两种情形]{n=1 label="表 1" note="据文献[2]整理"}
| 甲 | $|x|$ |
|---|---|
| 1 | 2 |
:::

::viz[拖动向量]{handle="v" status=ready}

:::references[参考与引用]
::ref[*线性代数*，第 23 页]{n=1}
::ref[讲义 [第二版]]{n=3}
:::
"""


def test_citations_and_figures_of_an_answer_survive_on_paper():
    [address] = pictures_in(ANSWER, answer=True)
    assert address == "/api/knowledge-bases/lib/visual-assets/a1?dt_workspace=w"
    doc, built = _open(ANSWER, {address: _png()}, answer=True)
    lines = [p.text for p in doc.paragraphs if p.text]
    assert lines == [
        "特征值",
        "只改变长度[1, 3, 第 23 页]，见式 (1)，代码 a:cite[1]。",
        "图 1\u3000单位圆在  下的像",
        "资料来源：文献[1]",
        "表 1\u3000两种情形",
        "据文献[2]整理",
        "拖动向量",
        "参考与引用",
        "[1] 线性代数，第 23 页",
        "[3] 讲义 [第二版]",
    ]
    marks = [run.text for p in doc.paragraphs for run in p.runs if run.font.superscript]
    assert marks == ["[1, 3, 第 23 页]"]
    assert len(doc.inline_shapes) == len(doc.tables) == 1
    assert built["interactive"] == ["拖动向量"] and not built["missing_pictures"]


def test_a_note_of_the_student_is_not_read_as_an_answer():
    doc, _ = _open("比例 a:b[1]，:cite[1]")
    assert doc.paragraphs[0].text == "比例 a:b[1]，:cite[1]"


# ---- nothing is lost in silence -------------------------------------------------


@pytest.mark.parametrize(
    ("source", "kept"),
    [
        (
            "采样率要够高[^1]。\n\n[^1]: 奈奎斯特采样定理,见课本第三章。\n[^2]: Oppenheim, ch. 7",
            [
                "采样率要够高[^1]。",
                "[^1]: 奈奎斯特采样定理,见课本第三章。",
                "[^2]: Oppenheim, ch. 7",
            ],
        ),
        (
            "见[1]。\n\n[1]: 奥本海姆《信号与系统》\n[2]: https://example.com/a_b",
            ["见[1]。", "[1]: 奥本海姆《信号与系统》", "[2]: https://example.com/a_b"],
        ),
        ("- a\n\n  [n]: b.html\n", ["a", "[n]: b.html"]),
        ("---\n先看这段正文。\n\n- 要点: 一\n---\n后文", ["先看这段正文。", "要点: 一", "后文"]),
        ("---\n结论: 三倍\n---\n后文", ["结论: 三倍", "后文"]),
        (
            "用 std::vector<int> 和 vector<b>，x <y> z<br>末",
            ["用 std::vector<int> 和 vector<b>，x <y> z", "末"],
        ),
        ("<config>\n<value>3</value>\n</config>", ["<config>", "<value>3</value>", "</config>"]),
    ],
)
def test_what_markdown_would_swallow_stays_as_written(source, kept):
    doc, built = _open(source)
    assert [line for line in _words(doc).split("\n") if line] == kept
    assert not built["lost_characters"]


def test_a_definition_in_use_is_a_link_and_front_matter_gives_the_title():
    doc, built = _open(
        "---\ntitle: 笔记\ntags:\n  - 信号\n---\n看[文档][d]。\n\n[d]: https://example.com/a\n"
    )
    assert built["title"] == "笔记" and not built["lost_characters"]
    assert _words(doc).strip() == "看文档。"
    assert "https://example.com/a" in {r.target_ref for r in doc.part.rels.values()}


@pytest.mark.parametrize("source", ['前 <img alt="图 a > b" src="p.png"> 后', "<img src='p.png'>"])
def test_a_picture_written_as_html_is_a_picture(source):
    assert pictures_in(source) == ["p.png"]
    doc, built = _open(source, {"p.png": _png()})
    assert len(doc.inline_shapes) == 1 and not built["missing_pictures"]
    doc, built = _open(source)
    assert len(built["missing_pictures"]) == 1
    assert re.search("图片未能放入|Picture not included", _words(doc))


def test_deep_nesting_keeps_its_text_on_the_page():
    lists = "".join(f"{'  ' * level}- 层{level}\n" for level in range(30))
    quotes = "\n".join(f"{'>' * level} 引{level}\n" for level in range(1, 30))
    doc, built = _open(lists + "\n段\n\n" + quotes)
    words = _words(doc)
    assert all(f"层{level}\n" in words + "\n" for level in range(30))
    assert all(f"引{level}\n" in words + "\n" for level in range(1, 30))
    assert not built["lost_characters"]
    assert all((p.paragraph_format.left_indent or 0) < Cm(11) for p in doc.paragraphs)


def test_text_that_goes_missing_is_noticed(monkeypatch):
    whole = "# 题\n\n第一段 $x^2$ 有 [链接](a.html)。\n\n第二段说了**别的**事情，而且不短。"
    assert not _open(whole)[1]["lost_characters"]
    write = document._Writer.write
    monkeypatch.setattr(document._Writer, "write", lambda self, tokens: write(self, tokens[:-3]))
    assert _open(whole)[1]["lost_characters"] == len("第二段说了别的事情而且不短")


def test_addresses_that_word_cannot_follow_are_written_out():
    doc, built = _open(
        "[讲义](./notes/第三章.md)，<a href='b.html'>乙</a>，[网](https://e.com)，[坏](javascript:alert(1))，"
        "[节](#a)，<https://e.org>"
    )
    text = doc.paragraphs[0].text
    assert text == "讲义（./notes/第三章.md），乙（b.html），网，坏，节，https://e.org"
    assert {r.target_ref for r in doc.part.rels.values() if r.is_external} == {
        "https://e.com",
        "https://e.org",
    }
    assert not built["lost_characters"]


@pytest.mark.parametrize(
    ("source", "formulas"),
    [
        ("花了 $5 到 $10,$x$ 元", ["$x$"]),
        ("票价 $5-$10 一张", []),
        ("It costs $5 and the value of $x$ is 2.", ["$x$"]),
        ("价格 $100 起，另加 $20 运费和 $5 税。", []),
        ("已知 $速度 = 路程/时间$，$ x + y $，$a$5", ["$速度 = 路程/时间$", "$ x + y $", "$a$"]),
        ("$x_1\n+y$ 跨行", ["$x_1\n+y$"]),
        ("| $5 | a |\n| $6 | b |", []),
        ("from $5 to $10 each", []),
        ("US$5, HK$6 and A$7, or C$8", []),
        ("US$ 5 or US$ 6; $.50/$1; ($5)/($6); $5M-$10M", []),
        ("$-5 to $-10; $US or $HK; $US5, $HK6", []),
        ("$-1$、$-5 + x$、$US = 3$", ["$-1$", "$-5 + x$", "$US = 3$"]),
        ("$5/月,共$x$ 个月", ["$x$"]),
        ("between $5 and $n$, $5 + $x$", ["$n$", "$x$"]),
        (
            "$5x$、$n$ 到 $m$、$5$、$2 + 3$、$2x + ab$、$2 sin x$、$5 kg$、$3xy$、$(2, 3)$、$2n+1$ 个",
            [
                "$5x$",
                "$n$",
                "$m$",
                "$5$",
                "$2 + 3$",
                "$2x + ab$",
                "$2 sin x$",
                "$5 kg$",
                "$3xy$",
                "$(2, 3)$",
                "$2n+1$",
            ],
        ),
        (r"\(x\)、\[y=1\]、\[1\]", [r"\(x\)", r"\[y=1\]"]),
        ("见 https://a.com/?p=$1&q=$2 与 [表](https://a.com/?p=$1&q=$2)，$x$", ["$x$"]),
        ("<https://a.com/$x$>", []),
    ],
)
def test_money_and_addresses_are_not_formulas(source, formulas):
    assert [span.source for span in Spans(source)._spans] == formulas


def test_an_address_with_dollars_is_kept_whole():
    address = "https://a.com/?p=$1&q=$2"
    doc, _ = _open(f"见 {address} 与 [表]({address})")
    assert doc.paragraphs[0].text == f"见 {address} 与 表"
    assert address in {r.target_ref for r in doc.part.rels.values()}


@pytest.mark.parametrize(
    "opening", [r"\(", r"\[", "$$ ", "$", "$a ", "](", "[", "`a", "<a ", "**a"]
)
def test_marks_that_never_close_cost_no_time(opening):
    started = time.thread_time()
    Spans(opening * 50_000)
    assert time.thread_time() - started < 3


# ---- pictures of any size -------------------------------------------------------


def test_a_photo_is_turned_upright_and_made_smaller():
    output = BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (6000, 4000), "white").save(output, "JPEG", exif=exif)
    doc, built = _open("![a](p.jpg)", {"p.jpg": output.getvalue()})
    assert not built["missing_pictures"]
    [shape] = doc.inline_shapes
    assert shape.height > shape.width


def test_a_picture_too_large_to_decode_is_named_and_the_rest_goes_on(monkeypatch):
    monkeypatch.setattr(document, "_PICTURE_PIXELS", 1000)
    doc, built = _open(
        "![大图](a.png)\n\n后文 ![小](b.png)", {"a.png": _png(), "b.png": _png((9, 9))}
    )
    assert built["missing_pictures"] == ["大图"] and "后文" in _words(doc)
    assert len(doc.inline_shapes) == 1


def test_dollar_signs_taken_for_a_formula_are_noticed(monkeypatch):
    assert not _open("from $5 to $10 each, $5x$")[1]["lost_characters"]
    monkeypatch.setattr(spans, "_is_math", lambda *_: True)
    assert _open("from $5 to $10 each")[1]["lost_characters"] == 2
    assert _open("US$5, HK$6")[1]["lost_characters"] == 2
    assert not _open("$5x$, $2 + 3$, $(2, 3)$")[1]["lost_characters"]


_LARGE = [
    *((kind, mode, 64_000_000) for kind, mode in [("PNG", "RGB"), ("GIF", "P")]),
    *(("PNG", mode, 48_000_000) for mode in ("RGBA", "LA", "P")),
    ("TIFF", "CMYK", 64_000_000),
    ("TIFF", "RGBA", 48_000_000),
    ("WEBP", "RGB", 24_000_000),
    ("WEBP", "RGBA", 20_000_000),
    ("AVIF", "RGB", 24_000_000),
    ("AVIF", "RGBA", 20_000_000),
]


@pytest.mark.parametrize(
    ("kind", "mode", "height", "fits"),
    [
        *(
            (kind, mode, limit // 8000 + more, not more)
            for kind, mode, limit in _LARGE
            for more in (0, 500)
        ),
        *(("WEBP", mode, 4500, False) for mode in ("RGB", "RGBA")),
        *(("AVIF", mode, 6000, False) for mode in ("RGB", "RGBA")),
        ("JPEG", "CMYK", 8000, True),
    ],
)
def test_a_large_picture_never_costs_the_document(kind, mode, height, fits):
    """In the process that builds documents, with its memory limit, as the tool does it."""
    if kind == "AVIF" and not features.check("avif"):
        pytest.skip("Pillow cannot write AVIF here")
    output = BytesIO()
    more = {
        "PNG": {"compress_level": 1},
        "TIFF": {"compression": "tiff_lzw"},
        "AVIF": {"speed": 10},
    }.get(kind, {})
    if (kind, mode) == ("PNG", "P"):
        more["transparency"] = 0
    Image.new(mode, (8000, height)).save(output, kind, **more)

    async def run():
        return await run_in_isolated_process(
            f"{document.__name__}:build",
            "前文\n\n![图](a.png)\n\n后文",
            {"a.png": output.getvalue()},
            timeout=30,
            wait=30,
        )

    built = asyncio.run(run())
    assert built["missing_pictures"] == ([] if fits else ["图"])
    assert "后文" in _words(Document(BytesIO(built["data"])))


def test_a_table_written_as_html_is_a_table():
    doc, built = _open(
        "<table>\n<caption>表 1</caption>\n<thead><tr><th>名</th><th align='right'>值</th></tr></thead>\n\n"
        "<tr><td>甲 $x^2$</td><td><b>12</b></td></tr>\n<tr>\n  <td>乙\n  <td>34\n</table>\n\n后文"
    )
    [table] = doc.tables
    assert [[_words_of(cell._tc) for cell in row.cells] for row in table.rows] == [
        ["名", "值"],
        ["甲 x2", "12"],
        ["乙", "34"],
    ]
    assert "表 1" in _words(doc) and not built["tables_as_text"] and not built["lost_characters"]


def test_a_table_in_a_comment_stays_out_and_columns_are_layout():
    doc, built = _open("<!-- <table><tr><td>旧</td></tr></table> -->\n\n正文")
    assert _words(doc).strip() == "正文" and not doc.tables and not built["lost_characters"]
    doc, built = _open(
        "<table><colgroup><col width='30%'><col></colgroup><tr><td>1</td><td>2</td></tr></table>"
    )
    assert len(doc.tables) == 1 and not built["lost_characters"]


def test_paragraphs_inside_a_cell_are_lines():
    doc, built = _open("<TABLE border=1><TR><TD>1<br>2<!-- x --><TD><p>x</p><p>y</p></TABLE>尾巴")
    [table] = doc.tables
    assert [cell.text for cell in table.rows[0].cells] == ["1\n2", "x\ny"]
    assert "尾巴" in _words(doc) and not built["lost_characters"]


@pytest.mark.parametrize(
    ("source", "lines"),
    [
        (
            "<table><tr><td colspan=2>12</td></tr>\n<tr>\n<td>34</td>\n<td>56</td></tr></table>",
            ["12", "34 | 56"],
        ),
        ("见 <table><tr><td>12</td><td>34</td></tr></table>", ["见 ", "12 | 34"]),
        (
            "<table><tr><td colspan=2>1<br>2</td><td>3</td></tr><tr><td></td><td>4<br></td><td>5</td></tr></table>尾",
            ["1", "2 | 3", " | 4", "5", "尾"],
        ),
        (
            "<table><tr><td><pre>a\nb</pre></td><td><p>c</p></td><td>d</td></tr></table>",
            ["a", "b | c", "d"],
        ),
        ("<table><tr><td>1<table><tr><td>2</td><td>3</td></tr></table></td></tr></table>", None),
    ],
)
def test_cells_of_a_table_that_cannot_be_kept_stay_apart(source, lines):
    doc, built = _open(source)
    assert not doc.tables and built["tables_as_text"] >= 1 and not built["lost_characters"]
    if lines:
        assert [line for line in _words(doc).split("\n") if line] == lines


def test_fields_in_front_of_the_text_are_named_and_a_heading_there_stays():
    _, built = _open("---\ntitle: 甲\nauthor: 乙\nabstract: 很长\ndraft:\n---\n正文")
    assert built["title"] == "甲" and built["header_fields"] == ["author", "abstract"]
    doc, built = _open("---\n# 标题\n---\n正文")
    assert "标题" in _words(doc) and not built["header_fields"]


@pytest.mark.parametrize(
    "source",
    [
        "Node<Table>、List<Section>、Array<Font>、Map<String, List<Table>>",
        "T<Table extends Base> 和 <Table> 组件",
        "<Section> 是一个类型",
        "<Summary> 与 <Li> 也是",
        "vector<table> 与 list<font>",
    ],
)
def test_types_named_like_tags_stay(source):
    doc, built = _open(source)
    assert doc.paragraphs[0].text == source and not built["lost_characters"]


def test_tags_glued_to_words_still_format():
    doc, _ = _open("H<sub>2</sub>O 上<br>下 a<br>b x<sup>2</sup> <CENTER>中</CENTER>")
    assert doc.paragraphs[0].text == "H2O 上\n下 a\nb x2 中"


def test_preformatted_html_keeps_its_indentation():
    doc, built = _open(
        "前\n\n<pre><code>if a &lt; b:\n    return $x$\n\n        c</code></pre>\n\n后"
    )
    assert "if a < b:\n    return $x$\n\n        c" in _words(doc)
    assert not built["lost_characters"]


@pytest.mark.parametrize(
    ("source", "title"),
    [
        ("好的，下面讲采样定理。先看", "下面讲采样定理"),
        ("采样率[1]要满足 $f_s$ 大于两倍，否则", "采样率要满足 f_s 大于两倍"),
        ("由 $\\frac{1}{T}$ 得到周期延拓的结论。", "得到周期延拓的结论"),
        ("取值 3.14 时误差最小。后文", "取值 3.14 时误差最小"),
        ("$$\\frac{1}{T}$$\n\n第二段才有文字。", "第二段才有文字"),
        ("The spectrum of a rectangular window is its Fourier transform.", None),
        ("把一个很长的没有任何标点的中文句子放在这里看看名字和版面会不会从中间断开", None),
        ("$x$", "x"),
        ("```\ncode\n```", ""),
    ],
)
def test_a_text_without_a_title_is_named_by_its_first_words(source, title):
    doc, built = _open(source)
    assert doc.core_properties.title == built["title"]
    if title is None:
        assert len(built["title"]) < len(source) - 5
        following = source[len(built["title"]) :]
        assert source.startswith(built["title"]) and following[0] in " 的"
    else:
        assert built["title"] == title


def test_text_of_one_row_stands_on_one_line():
    doc, _ = _open(
        "| 矩形 | 2 | $T$ | $\\frac{1}{T}$ | ![a](p.png) |\n|-|-|-|-|-|\n| a | b | c | d | e |",
        {"p.png": _png()},
    )
    cells = doc.tables[0].rows[0].cells
    assert {cell.vertical_alignment for cell in cells} == {WD_ALIGN_VERTICAL.CENTER}
    spacing = [cell.paragraphs[0].paragraph_format.line_spacing for cell in cells]
    assert spacing[0] == spacing[1] == spacing[2] == Pt(17)
    assert spacing[3:] == [1.0, 1.0]  # A fixed line would cut these off.
