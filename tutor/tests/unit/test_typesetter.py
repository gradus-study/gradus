"""Deterministic draft typography: conservative rewrites and protected spans."""

from __future__ import annotations

from collections import Counter
import re

import pytest

from tm.services.typesetter import RULES, typeset


@pytest.mark.parametrize(("source", "expected"), [
    (r"Take \\(A(1,-1)^{\mathrm{T}}\\).", r"Take \(A(1,-1)^{\mathrm{T}}\)."),
    (r"\\[x=1\\]", r"\[x=1\]"),
    (r"\\[\begin{bmatrix}1&2\\(3)&4\end{bmatrix}\\]",
     r"\[\begin{bmatrix}1&2\\(3)&4\end{bmatrix}\]"),
    (r"$$\begin{align}x&=1\\(y)&=2\end{align}$$",
     r"$$\begin{align}x&=1\\(y)&=2\end{align}$$"),
    (r"$\begin{cases}1\\(2)\end{cases}$", r"$\begin{cases}1\\(2)\end{cases}$"),
    (r"\\(x\\]", r"\\(x\\]"),
    (r"\\(x", r"\\(x"),
    (r"`\\(code\\)`", r"`\\(code\\)`"),
])
def test_double_delimiter_normalization_before_typography(source, expected):
    assert typeset(source).text == expected
    assert typeset(expected).text == expected


@pytest.mark.parametrize(("source", "expected", "rule"), [
    (r"$$x=1，$$。", r"$$x=1$$", "display_end"),
    ("\\[\nx=1;\n\\]：", "\\[\nx=1\n\\]", "display_end"),
    (r"$x,\tag{2}$ $$y.\tag*{A}$$", r"$x,$ $$y$$", "writer_tag"),
    (r"$$x\tag{\text{A}}$$", r"$$x$$", "writer_tag"),
    (r"于是 $x$,再看 $y$;可知 $z$:对吗?是的!", r"于是 $x$，再看 $y$；可知 $z$：对吗？是的！", "cjk_punctuation"),
    ("这是 Latin,再看 text;可得 name:结果(含中文)可以!",
     "这是 Latin，再看 text；可得 name：结果（含中文）可以！", "cjk_punctuation"),
    ("这是结果 $x$.\n这是 Latin.", "这是结果 $x$。\n这是 Latin.", "cjk_punctuation"),
    (r"$sin x+cos(x)+arcsin x+ln x+rank A+tr A+sgn x+div F+grad f+rot F$",
     (r"$\sin x+\cos(x)+\arcsin x+\ln x+\operatorname{rank} A+\operatorname{tr} A"
      r"+\operatorname{sgn} x+\operatorname{div} F+\operatorname{grad} f+\operatorname{rot} F$"),
     "function_name"),
    (r"$.46+2*3+2\cdot3+12500+1234567.5$",
     r"$0.46+2 \times 3+2 \times 3+12\,500+1\,234\,567.5$", "math_number"),
    (r"$2*3*4+e^{12500}$", r"$2 \times 3 \times 4+e^{12\,500}$", "math_number"),
    ("中文*强调*文字_斜体_。", "中文强调文字斜体。", "prose_emphasis"),
    ("中文 *a _b_* <u><u>文字</u></u>。", "中文 a b 文字。", "prose_emphasis"),
    (r"$$\begin{aligned}x=1。\end{aligned}$$", r"$$\begin{aligned}x=1\end{aligned}$$", "display_end"),
    ("这是 *斜体* 和 _说明_，**加粗**与<u>下划线</u>。",
     "这是 斜体 和 说明，**加粗**与下划线。", "prose_emphasis"),
])
def test_each_rule(source, expected, rule):
    result = typeset(source)
    assert result.text == expected
    assert result.counts[rule] > 0
    assert set(result.counts) == set(RULES)
    assert typeset(result.text).text == result.text
    assert not any(typeset(result.text).counts.values())


@pytest.mark.parametrize("source", [
    r"$\frac{a}{b}+\dfrac{12}{3}+\tfrac{\pi}{2}$",
    r"$2\text{m}+3 \mathrm{s}+4~\text{kg}+5\,\mathrm{m}$",
    r"$20^\circ\mathrm{C}+30\,^\circ\mathrm{F}+45\,^\circ+5 \%$",
    r"$d+d_1+2d+\delta+\partial+\mathrm{d}$",
    # d, e and i follow the writer and the course notation: never rewritten.
    r"$\int x dx+\frac{dy}{dx}+dy/dx+e^{-x}+e^{i\theta}+\mathrm{e}^x$",
    r"$e^2+e^{2}+e_1+e+\mathrm{e}^{-x}+\degree$",
    r"$2 m+2x+3.14+1,234,567.5+12\,500$",
    r"$x2*3+2*3x+d x+dx+\mathrm{sin} x+\text{e^x}$",
    r"$dx+\int f$",
    "顶点横坐标 −b/(2a)=−1，纵坐标 f(−1)=0，结果(test)不变。",
    r"$sine+cosine+logarithm+arcsinh+expansion+\sin x+\operatorname{rank}A$",
    r"$\frac{a+b}{c}+\frac{\frac{a}{b}}{c}+x^{\frac{a}{b}}+y_\frac{a}{b}$",
    r"$$\frac{a}{b}+\dfrac{1}{2}$$",
    "1. 中文列表。\n2. 小数 3.14 和省略号...保持。\n* 列表项目。\n**粗体**",
    "1) 中文列表。\n2) 第二项。\n中文 \\*字面星号\\*。",
    "English, prose; question? Yes! (text). $e^2$",
    "中文。\n\nEnglish, prose; question? Yes! (text).",
    "中文中的 e.g. 和 i.e. 缩写不变。",
    r"`中文, $e^x$ *italic*` <!--step:1,中文?--> [c:1, p.2] [eq:a] [fig:F1] [tab:T1] [[中文,标记]]",
    "```python\n中文, $e^x$ *italic*\n```\n~~~text\n中文, $sin x$\n~~~",
    "```python\n中文, $e^x$ *italic*\n",
    "``中文,\n$sin x$``",
    "中文 https://example.com/a?x=1,y=2 与 [链接](https://example.com/a?q=1) 不变。",
    "| 中文 | 数值 |\n|:---|---:|\n| 内容 | 1.2 |",
    "| 中文 | 数值 |\n|:-|-:|\n| 内容 | 1.2 |",
    ":cite[1,2]{loc=\"第 3 页\"} ::figure[图]{n=1}",
])
def test_negative_and_masked_cases(source):
    assert typeset(source).text == source


def test_all_function_tokens_without_splitting_identifiers():
    from tm.services.typesetter import _FUNCTIONS, _OPERATORS

    for word in _FUNCTIONS + _OPERATORS:
        result = typeset(f"${word} x + {word}ish + a{word}$").text
        command = "\\" + word if word in _FUNCTIONS else r"\operatorname{" + word + "}"
        assert result == f"${command} x + {word}ish + a{word}$"


def test_realistic_answer_is_idempotent_and_preserves_structural_bytes():
    source = r"""<!--step:1-->
# 指数函数
取 $f(x)=e^{-x}$,这是 *变化率*，参考 [c:1, p.3]。

$$
\int_0^1 e^{-x} dx，\tag{99}
$$。
[[eq:area]]

| 项目 | 数值 |
|:---|---:|
| 系数 | $.46*12500$ |

<!--step:2-->
1. 求 $\frac{a}{b}$.
2. 测量 $2 \text{m}$,保留 **单位**。

`保持, $e^x$`
"""
    once = typeset(source)
    assert once.text != source
    assert typeset(once.text).text == once.text
    assert not any(typeset(once.text).counts.values())
    for protected in ("<!--step:1-->", "<!--step:2-->", "[c:1, p.3]",
                      "[[eq:area]]", "|:---|---:|", "`保持, $e^x$`"):
        assert protected in once.text


# Every failure input from the review is retained here, including drafts passed
# directly to citation repair and the multi-paragraph delimiter corruption cases.
REVIEW_UNCHANGED = [
    r"\begin{equation}x=1.\end{equation};",
    r"$$\left\{\begin{aligned}x&=1\\y&=2\end{aligned}\right.$$",
    r"$$x = 1\,$$",
    r"$$x = 1\;$$",
    r"$$x=1\,$$",
    "$$x = 1\\,$$\n\n中文 12500 和 sin。\n\n$$y = 2$$",
    r"$$1, 2, 3, ...$$",
    r"$\sin\frac{x}{2}$",
    r"$\ln\frac{a}{b}$",
    r"$\sqrt\frac{a}{b}$",
    r"$\frac{1}{\pi}x$",
    r"$\frac{a}{b}^2$",
    r"$\frac{a}{b}_0$",
    r"$a/\frac{b}{c}$",
    r"$\frac{1}{2}\frac{3}{4}$",
    r"$2\frac{1}{2}$",
    r"$-\frac{1}{2}x$",
    r"$10 \text{m s}^{-1}$",
    r"$x = 1 \text{ and } y = 0$",
    r"$2 \text{ 次}$",
    r"$2\mathrm{i}$",
    r"$20 \, ^\circ \mathrm{C}$",
    r"$20 ^\circ\text{C}$",
    "$$x = 1\\$$\n\n中文正文包含 12500 和 sin 函数。\n\n$$y = 2$$",
    r"$$x = 1\\$$" + "\n\n中文正文包含 12500 和 sin 函数。\n\n$$y = 2$$",
    r"$a \$ 和中文 12500 以及 $b$",
    r"$a \\$ 和中文 12500 以及 $b$",
    r" $a \\$ 和中文 12500 以及 $b$",
    "\\begin{itemize}\n\\item min 和 max 的值。\n\\end{itemize}",
    r"$$\left.2x\right|_0^1$$",
    r"$$\begin{equation}x=1\label{eq:min}\end{equation}$$",
    r"由 $\eqref{eq:sin-cos}$ 可知",
    r"$$\label{eq.1} x=1$$",
    r"$$\label{eq:12500} x=1$$",
    r"$$x = \text{the \textbf{min} value}$$",
    r"$\frac{1}{2}\text{m}$",
    r"$\frac{1}{2} \%$",
    "### 英文例句\nForce is mass times acceleration.",
    "### 英文例句\nHello, world!",
    "英文原定理：\nIf $x > 0$, then $x^2 > 0$.",
    "命名空间 std::vector 和 C++",
    "在 A:B 比例中",
    "中文中的 etc. 都是常见的。",
    "请教 Dr. 王一个问题。",
    "商品原价 $12500, max 折扣后 $5000。",
    "矩阵 $\\begin{pmatrix}\n1 & 2 \\\\\n3 & 4\n\\end{pmatrix}$ 的 min 值为 $sin x$。",
    "根据定理 [c:1](见上文, 其中 $sin x$ 为奇函数), 结论成立。",
    "定义[c:1](例如（中文）说明)成立。",
]
REVIEW_CHANGED = [
    (r"$\frac{.5}{2}$", r"$\frac{0.5}{2}$"),
    ("定义(例如(中文)说明)", "定义（例如（中文）说明）"),
    ("定义(例如（中文）说明)成立。", "定义（例如（中文）说明）成立。"),
    ("结果(含中文)", "结果（含中文）"),
]
REREVIEW_UNCHANGED = [
    # Findings 1 and 3: never guess dollar pairing or rewrite prose as math.
    "某商品数量 $12500$ 且 max 价格为 $5。",
    r"某商品数量 $12\,500$ 且 max 价格为 $5。",
    "已知 $2x$ 的 max 值和 12500 价格为 $5。",
    r"优惠 $100\%$ 后 max 为 12500 元，即 $50 折。",
    "取 $1, 2, 3$ 时 max 为 12500，售价 $5。",
    "费用 $12500/month, min $5000。",
    "售价 $12500 - $5000，其中 min 折扣。",
    r"价格是 $x = 100\$$ 的 max 与 12500 在 $y = 200\$$ 中。",
    r"价格是 $x = 100\$$ 的 max 为 12500，售价 $5。",
    r"价格是 $x = 100\$$，求 $sin y$。",
    r"公式 $$x = 100\$$$ 和 $sin y$。",
    # Finding 2: the entire paragraph, not only the destination, is opaque.
    "参考 [`$sin x$` 说明](docs/page.md) 即可。",
    "参考 [`*foo*` 与 `_bar_`](docs/page.md) 即可。",
    "参考 [`中文, 说明`](https://example.com) 即可。",
    "参考 [见 https://a.com/x,y 说明](https://b.com) 即可。",
    "参考 [说明 <!-- 中文, 注释 -->](https://example.com) 即可。",
    "参考 [变量 `$x` 说明](https://example.com)，求 $sin x$。",
    "区间 [0, 1](1/2 处取 $sin x$, 结论成立) 上讨论。",
    "详见 [注](1.5 节, 其中 $sin x$ 为奇函数) 即可。",
    # Finding 5: uncertain brackets and mixed inline punctuation are accepted.
    "前缀 ::std::vector 表示全局作用域",
    "作用域符号 :: 用于限定命名空间",
    "牛顿第二定律(参见公式 (1) 即可)",
    "函数定义(例如 f(x) 的图像)",
    "当 $x > 0$， $y > 0$, $z > 0$ 时。",
    "定义（含中文）.",
    "定义（含中文）, $x = 1$.",
    # Finding 6: protected arguments and invisible size delimiters.
    r"$$\Big.2x\Big|_0^1$$",
    r"$$\mathbf{div}\,\mathbf{F} = 0$$",
    r"$$\textrm{the min value}$$",
    r"$$x = 1 \tag{1} \text{unclosed$$",
]
REREVIEW_CHANGED = [
    ("令 $2x$ 为偶数，求 $sin x$ 的值。", "令 $2x$ 为偶数，求 $\\sin x$ 的值。"),
    ("令 $2(x)$ 与 $sin x$ 相等。", "令 $2(x)$ 与 $\\sin x$ 相等。"),
    ("计算 $5!$ 和 $sin x$。", "计算 $5!$ 和 $\\sin x$。"),
    ("$$x = 1$$*，其中 $x > 0$。*", "$$x = 1$$其中 $x > 0$。"),
    ("$$x = 1$$<u>.</u>", "$$x = 1$$"),
    ("当 $x > 0$, $y > 0$, $z > 0$ 时.", "当 $x > 0$， $y > 0$, $z > 0$ 时。"),
    ("定义(含中文).", "定义（含中文）."),
    ("定义(含中文), $x = 1$.", "定义（含中文）, $x = 1$."),
    (r"$$\mbox{min value is } 12500$$", r"$$\mbox{min value is } 12\,500$$"),
]


@pytest.mark.parametrize("source", REVIEW_UNCHANGED + REREVIEW_UNCHANGED)
def test_review_uncertain_or_removed_rules_leave_text_unchanged(source):
    assert typeset(source).text == source


@pytest.mark.parametrize(("source", "expected"), REVIEW_CHANGED + REREVIEW_CHANGED)
def test_review_certain_layout_fixes(source, expected):
    assert typeset(source).text == expected


@pytest.mark.parametrize("source", REVIEW_UNCHANGED + REREVIEW_UNCHANGED
                         + [s for s, _ in REVIEW_CHANGED + REREVIEW_CHANGED] + [
    "计算 $sin x + cos x$,再代入 $x=0$.",
    "取 $12500+2*3$ 为总量，参考 [c:2]。",
    "For $x>0$, use $ln x$; 中文说明另起一行。\nEnglish only.",
    "中文(外层(中层(内层))解释)结束.",
    r"中文 $0.5+\mathrm{min}+\operatorname{rank} A$.",
    r"$$x=1.$$...",
    r"$$x=1\ldots$$",
    r"$$x=1\cdots$$",
    r"$$x=1\.$$",
    r"$$\ref{eq:sin.12500}+\textbf{the {min} value}$$",
    "参见 [链接](docs/math.md) 和 [eq:x](见公式, 说明)。",
])
def test_mixed_corpus_is_idempotent_and_preserves_command_names(source):
    once = typeset(source)
    twice = typeset(once.text)
    assert twice.text == once.text
    assert not any(count for rule, count in twice.counts.items() if rule != "skipped_ambiguous")

    def commands(text):
        return Counter(re.findall(r"\\[A-Za-z]+", text))

    assert commands(source) <= commands(once.text)


@pytest.mark.parametrize("punctuation", [r"\,", r"\;", r"\.", r"\right.", r"\left.", "...",
                                        r"\ldots", r"\cdots", r"\\,", r"\\;", r"\\."])
def test_display_end_protects_latex_and_ellipsis_inside_and_after(punctuation):
    for source in (f"$$x{punctuation}$$", f"$$x$${punctuation}"):
        assert typeset(source).text == source


@pytest.mark.parametrize("slashes", range(5))
@pytest.mark.parametrize("delimiter", ["$", "$$"])
def test_dollar_escape_parity(slashes, delimiter):
    source = delimiter + "sin x" + "\\" * slashes + delimiter
    expected = source if slashes % 2 else delimiter + r"\sin x" + "\\" * slashes + delimiter
    assert typeset(source).text == expected


@pytest.mark.parametrize("source", [
    r"中文 $sin x$ 和 $未闭合, 12500",
    r"中文 $$sin x\) 和 $cos x$",
    r"中文 \[sin x\) 和 $cos x$",
    r"中文 \begin{align}sin x\end{gather} 和 $cos x$",
    r"中文 $sin x$$cos x$",
    "中文 $12500, max 折扣后 $5000。\n未配对 $sin",
])
def test_any_unpaired_math_skips_the_entire_paragraph(source):
    assert typeset(source).text == source


@pytest.mark.parametrize("environment", [
    "equation", "align", "aligned", "alignat", "alignedat", "gather", "gathered", "cases",
    "matrix", "pmatrix", "bmatrix", "Bmatrix", "vmatrix", "Vmatrix", "smallmatrix",
    "array", "split", "multline",
])
@pytest.mark.parametrize("star", ["", "*"])
def test_begin_outside_math_is_unchanged(environment, star):
    env = environment + star
    source = rf"\begin{{{env}}}sin x.\end{{{env}}}"
    result = typeset(source)
    assert result.text == source
    assert result.counts["skipped_ambiguous"] == 1


@pytest.mark.parametrize("command", [
    "label", "ref", "eqref", "text", "text*", "textnormal", "textsf", "texttt", "textup",
    "textmd", "textsc", "mathrm", "mathbf", "mathit", "mathsf", "mathtt", "mathcal",
    "mathbb", "mathfrak", "mbox", "operatorname", "operatorname*", "boldsymbol",
    "textrm", "textit", "textbf",
])
def test_math_groups_are_masked_with_nested_braces_before_all_rules(command):
    group = rf"\{command}{{sin {{min}} eq.1 12500}}"
    assert typeset(f"$${group}+sin x$$").text == f"$${group}+\\sin x$$"


@pytest.mark.parametrize("marker", ["[c:1]", "[eq:x]", "[fig:F1]", "[tab:T1]", "[[x]]"])
def test_link_like_markers_are_unchanged(marker):
    source = f"中文{marker}(见上文, $sin x$)"
    assert typeset(source).text == source


@pytest.mark.parametrize("destination", [
    "https://example.com/a?q=1,b=2", "/docs/page.md", "./page.md", "../page.md",
    "docs/page.md", "page.md", "#section", "mailto:a@example.com",
])
def test_real_link_paragraphs_are_unchanged(destination):
    source = f"中文 [公式 $sin x$]({destination})。"
    assert typeset(source).text == source


@pytest.mark.parametrize(("source", "expected"), [
    ("中文.\nEnglish, really? Yes!", "中文。\nEnglish, really? Yes!"),
    ("中文\nA:B at 10:30; std::vector.", "中文\nA:B at 10:30; std::vector."),
    ("中文 $x$.", "中文 $x$。"),
    ("中文 If $x>0$, then $y>0$.", "中文 If $x>0$, then $y>0$."),
    ("中文 etc. 说明\n请教 Dr. 王.", "中文 etc. 说明\n请教 Dr. 王。"),
    ("中文. 后面继续", "中文. 后面继续"),
    ("中文 time 10:30,结束.", "中文 time 10:30，结束。"),
])
def test_prose_uses_only_certain_context_on_the_same_line(source, expected):
    assert typeset(source).text == expected


def test_each_converted_bracket_pair_is_counted_once():
    result = typeset("结果(含中文)")
    assert result.text == "结果（含中文）"
    assert result.counts["cjk_punctuation"] == 1
    nested = typeset("定义(例如(中文)说明)")
    assert nested.text == "定义（例如（中文）说明）"
    assert nested.counts["cjk_punctuation"] == 2


@pytest.mark.parametrize("source", [
    r"中文, *强调* 和 \$5；$sin x$。",
    "中文, *强调* 和 $12500 含中文$ 与 $sin x$。",
    "中文, *强调* 和 $12500 $ 与 $sin x$。",
    "中文, *强调* 和 $12500\nx$ 与 $sin x$。",
    "中文, *强调* 和 $sin x。",
    "中文, *强调* 和 $$sin x。",
    r"中文, *强调* 和 \begin{itemize}\item min\end{itemize} $sin x$。",
    r"中文, *强调* 和 \begin{equation}sin x\end{equation}。",
    "中文, *强调* ![图 $sin x$](image.png)。",
    "中文, *强调* [说明](page.md) $sin x$。",
    r"中文, *强调* `\begin{itemize}` 与 $sin x$。",
    "中文, *强调* `$$` 与 $sin x$。",
])
def test_ambiguity_skips_all_rules_and_reports_one_paragraph(source):
    result = typeset(source)
    assert result.text == source
    assert result.counts == dict.fromkeys(RULES, 0) | {"skipped_ambiguous": 1}


def test_ambiguous_paragraph_does_not_block_other_paragraphs():
    source = "中文, *保留* $5。\n \n计算 $sin x$。"
    result = typeset(source)
    assert result.text == "中文, *保留* $5。\n \n计算 $\\sin x$。"
    assert result.counts["function_name"] == 1
    assert result.counts["skipped_ambiguous"] == 2  # One skip on each pass.


def test_opaque_blocks_preserve_blank_line_paragraph_boundaries():
    source = "中文, $sin x$。\n```\n代码\n\n$5\n```\n中文, *保留*。"
    result = typeset(source)
    assert result.text == "中文， $\\sin x$。\n```\n代码\n\n$5\n```\n中文, *保留*。"
    assert result.counts["skipped_ambiguous"] == 2


@pytest.mark.parametrize("source", [
    "$2x$", "$2(x)$", "$5!$", "$1, 2, 3$", r"$100\%$", r"$12\,500$",
])
def test_clean_digit_starting_inline_pairs_do_not_skip_paragraph(source):
    result = typeset(f"取 {source}，求 $sin x$。")
    assert result.text == f"取 {source}，求 $\\sin x$。"
    assert result.counts["skipped_ambiguous"] == 0


@pytest.mark.parametrize("delimiter", ["left", "right", "big", "Big", "bigg", "Bigg", "middle"])
def test_every_invisible_size_delimiter_is_unchanged(delimiter):
    source = rf"$$\{delimiter}.2x$$"
    result = typeset(source)
    assert result.text == source
    assert not any(result.counts.values())


def test_malformed_protected_group_does_not_count_discarded_tag_rewrite():
    result = typeset(r"$$x = 1 \tag{1} \text{unclosed$$")
    assert result.text == r"$$x = 1 \tag{1} \text{unclosed$$"
    assert not any(result.counts.values())


@pytest.mark.parametrize(("source", "expected"), [
    ("中文:说明", "中文：说明"),
    ("中文: text", "中文： text"),
    ("text:中文", "text：中文"),
    ("中文 : text", "中文 : text"),
    ("text: 中文", "text: 中文"),
    ("中文 $x$: next", "中文 $x$: next"),
    ("中文::说明", "中文::说明"),
    ("中文 :: text", "中文 :: text"),
    ("中文 ::::说明", "中文 ::::说明"),
])
def test_colon_requires_direct_cjk_neighbour_and_never_changes_scope(source, expected):
    assert typeset(source).text == expected


def test_repeated_passes_sum_only_applied_rewrites():
    result = typeset("$$x = 1$$<u>.</u>")
    assert result.text == "$$x = 1$$"
    assert result.counts["prose_emphasis"] == 1
    assert result.counts["display_end"] == 1


def test_typeset_stops_after_at_most_four_passes(monkeypatch):
    import tm.services.typesetter as module

    calls = []

    def changing_pass(text):
        calls.append(text)
        return module.TypesetResult(text + "x", dict.fromkeys(RULES, 1))

    monkeypatch.setattr(module, "_single_pass", changing_pass)
    result = module.typeset("")
    assert result.text == "xxxx"
    assert len(calls) == 4
    assert result.counts == dict.fromkeys(RULES, 4)


@pytest.mark.parametrize("source", [
    "原价 $ 12500, min 折扣后 $ 5000。",
    "亏损 $-12500, min 亏损 $-5000。",
    "成本 $.50, min 12500, 利润 $.25。",
    "变量 $PATH 中 min 为 12500，而 $HOME 不变。",
    "费用 $12500/min ($USD)。",
    "[第一行\n第二行](docs/中文,说明.md)",
    "![图片\n说明](images/_fig_.png)",
])
def test_padded_word_adjacent_or_chinese_dollar_pairs_and_wrapped_links_are_skipped(source):
    result = typeset(source)
    assert result.text == source
    assert result.counts["skipped_ambiguous"] == 1


def test_math_glued_to_chinese_is_still_typeset():
    assert typeset("设$sin x$为函数,则$x>0$时成立.").text == r"设$\sin x$为函数，则$x>0$时成立。"


@pytest.mark.parametrize("source", [
    r"$$\Bigl.2x\Bigr|_0^1$$", r"$$\bigl.2x\bigr|_0^1$$", r"$$\biggm.2x$$", r"$$\left .2x\right|_0^1$$",
])
def test_ams_and_spaced_invisible_delimiters_are_unchanged(source):
    assert typeset(source).text == source


@pytest.mark.parametrize("source", ["$$x = 1, , , , ,$$", "$$x = 1. . . . .$$"])
def test_spaced_display_end_runs_reach_the_fixed_point_in_one_call(source):
    once = typeset(source).text
    assert once == "$$x = 1$$"
    assert typeset(once).text == once
