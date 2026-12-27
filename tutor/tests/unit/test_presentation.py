"""Presentation serialization at the delivery boundary, with synthetic sources only."""

import re
from types import SimpleNamespace

import pytest

from tm.services import citation_sources, presentation
from tm.services.citation_sources import render_citations


@pytest.mark.parametrize(("source", "expected"), [
    ("中$x$，", "中$x$，"),  # remark-math recognizes adjacent CJK without padding.
    (r"值\(x+y\)。", "值$x+y$。"),
    (r"$a$\(b\)", "$a$ $b$"),
    (r"\(a\)$b$\(c\)", "$a$ $b$ $c$"),
    (r"\(a\)\(b\)", "$a$ $b$"),
    (r"\[x+y\]", "$$\nx+y\n$$"),
    ("$$x+y$$", "$$\nx+y\n$$"),
    ("before $$x+y$$ after", "before\n\n$$\nx+y\n$$\n\n after"),
    ("###标题\n\n#####子标题", "# 标题\n\n## 子标题"),
    ("#### A\n##### B\n###### C", "# A\n## B\n## C"),
    ("### C#\n#### Detail ###", "# C#\n## Detail"),
    ("| a | b |\n|---|", "| a | b |\n|---|---|"),
    ("| a | b |\n|:---|---:|---|", "| a | b |\n|:---|---:|"),
    (r"| $P(A|B)$ | $|x|$ |", r"| $P(A\vert B)$ | $\vert x\vert$ |"),
    (r"| $\|x\|$ | b |", r"| $\|x\|$ | b |"),
    ("$x，y$，", "$x,y$，"),
    ("$$x，y$$", "$$\nx,y\n$$"),
    ("a  \n\n\n\nb\t\n", "a\n\nb"),
])
def test_normalization_rows_and_idempotence(source, expected):
    assert presentation.normalize(source) == expected
    assert presentation.normalize(expected) == expected


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("with_loc", [False, True])
@pytest.mark.parametrize("separator", ["", " ", "\t", "\n"])
def test_adjacent_duplicate_citations_merge(language, with_loc, separator):
    prefix, suffix, loc = (("教材的例 4", "。", "第 23 页") if language == "zh"
                           else ("Example 4", ".", "p. 23"))
    marker = presentation.directive("cite", "3", **({"loc": loc} if with_loc else {}))
    source = f"{prefix}{marker}{separator}{marker}{separator}{marker}{suffix}"
    expected = f"{prefix}{marker}{suffix}"
    assert presentation.normalize(source) == expected
    assert presentation.normalize(expected) == expected


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("separator", ["", "\n"])
def test_adjacent_citations_keep_distinct_locators_once(language, separator):
    locs = ("第 23 页", "图 2-1") if language == "zh" else ("p. 23", "Figure 2-1")
    first, second = (f':cite[3]{{loc="{loc}"}}' for loc in locs)
    source = f"Claim{first}{separator}{second}{separator}{first}{separator}{second}."
    expected = f"Claim{first}{separator}{second}."
    assert presentation.normalize(source) == expected
    assert presentation.normalize(expected) == expected


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("with_loc", [False, True])
def test_non_adjacent_repeated_citations_remain_unchanged(language, with_loc):
    prose, loc = ("另一条结论", "第 23 页") if language == "zh" else ("another claim", "p. 23")
    marker = presentation.directive("cite", "3", **({"loc": loc} if with_loc else {}))
    source = f"{prose}{marker}, {prose}{marker}."
    assert presentation.normalize(source) == source


def test_adjacent_citation_run_keeps_sources_and_missing_locator_distinct():
    source = ':cite[3] :cite[4] :cite[3]{loc="p. 23"} :cite[3] :cite[4] :cite[3]{loc="p. 23"}'
    assert presentation.normalize(source) == ':cite[3] :cite[4] :cite[3]{loc="p. 23"}'
    grouped = ':cite[1,3]:cite[3]:cite[1,3]'
    assert presentation.normalize(grouped) == ':cite[1,3]:cite[3]'


def test_citation_merge_preserves_code_and_other_directive_metadata():
    repeated = ":cite[3]:cite[3]"
    figure = presentation.directive("figure", repeated, level=2, n=1,
                                    label="Figure 1", src="/a", note=repeated)
    source = f"```text\n{repeated}\n```\n\n`{repeated}`\n\n{figure}"
    assert presentation.normalize(source) == source
    separated = ":cite[3] `code` :cite[3] :eqref[Eq. (1)]{n=1} :cite[3]"
    assert presentation.normalize(separated) == separated


def test_normalization_preserves_code_and_directive_metadata():
    code = '```python\n###No heading  \nprint("$x，y$ |")\n\n\n```'
    inline = r'`\(x，y\) #Heading`'
    directive = '::figure[图注]{n=1 label="图 1" src="/a?x=1|2" note="$x，y$"}'
    text = f"{code}\n\n{inline}\n\n{directive}\n\n:::table[标题]\n| $x|y$ | b |\n|---|---|\n:::"
    out = presentation.normalize(text)
    assert code in out and inline in out and directive in out
    assert r"$x\vert y$" in out
    assert presentation.normalize(out) == out


@pytest.mark.parametrize("code", [
    "`example\n" + r"\(x，y\)" + "`",
    "``example `\n" + r"\(x，y\)" + "``",
    "`example ``\n" + r"\(x，y\)" + "`",
    "- `example\n  " + r"\(x，y\)" + "`",
    "> `example\n> " + r"\(x，y\)" + "`",
    "> `example\n" + r"\(x，y\)" + "`",
    "`example\n2. " + r"\(x，y\)" + "`",
    "- `example\n  2. " + r"\(x，y\)" + "`",
    "`example\n<em>" + r"\(x，y\)" + "`",
])
def test_normalization_preserves_multiline_code_spans(code):
    assert presentation.normalize(code) == code


@pytest.mark.parametrize("body", [
    "- `literal\n  2. \\(x\\)`",
    "- `literal\n  2) \\(x\\)`",
    "1. `literal\n   42. \\(x\\)`",
    "  - `literal\n    2. \\(x\\)`",
])
def test_indented_ordered_marker_keeps_code_span_in_list_paragraph(body):
    assert presentation.normalize(body) == body


@pytest.mark.parametrize("body", [
    "- `literal\n- CITES`",
    "1. `literal\n2. CITES`",
    "  1. `literal\n  2. CITES`",
    "  1. `literal\n2. CITES`",
    "- `literal\n  1. CITES`",
    "`literal\n\nCITES`",
    "`literal\n# CITES`",
    "# `literal\nCITES`",
    "`literal\n> CITES`",
    "`literal\n---\nCITES`",
])
def test_code_span_masking_does_not_cross_markdown_blocks(body):
    """The two backticks sit in different blocks, so the citations between them are prose and merge."""
    cite = ':cite[1]{loc="p. 2"}'
    assert presentation.normalize(body.replace("CITES", cite + " " + cite)).count(cite) == 1


@pytest.mark.parametrize(("text", "label"), [
    (r"$[0,1)$ 与 $(a,b]$", r"$\lbrack0,1)$ 与 $(a,b\rbrack$"), (r"$x[n]$，$a \\[6pt] b$", r"$x[n]$，$a \\[6pt] b$"),
    ("北京:科学出版社，A:B，https://a.test", r"北京\:科学出版社，A\:B，https://a.test"), ("$f:A$", "$f:A$"),
    ("见 https://a.test/b_c:d[1] x_y", r"见 https://a.test/b_c:d\[1\] x\_y")])
def test_a_label_is_not_cut_at_a_bracket_or_a_colon(text, label):
    assert presentation.label_text(text) == label


def test_label_math_and_code_are_not_rewritten():
    assert presentation.directive("table", r"$\alpha_1$ and [text]", level=3) == (
        r":::table[$\alpha_1$ and \[text\]]")
    code = '```text\n::figure[X]{note="（资料来源：文献[1]）"}\n```'
    inline = '`note="（资料来源：文献[1]）"`'
    assert presentation.localize_notes(code + "\n" + inline, True) == code + "\n" + inline


def _owner(language):
    return SimpleNamespace(
        _bundle_meta={3: {"src": "Synthetic textbook", "book_title": "Synthetic textbook",
                          "document_key": "book", "page": 23, "chunk_id": "chunk"}},
        _turn_language=language,
        CIT_MARK_RE=re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]"),
        _loc_cleanup=lambda loc: loc.strip(), _log=lambda *a, **kw: None,
    )


@pytest.mark.parametrize(("raw", "expected"), [
    (r"任意常数 \(\alpha \neq 0\\) [c:3]。",
     r"任意常数 $\alpha \neq 0$ :cite[1]。"),
    (r"取\\(\boldsymbol{u} = (1, 0)^{\mathrm{T}}\)，再看 \(x\\)。",
     r"取$\boldsymbol{u} = (1, 0)^{\mathrm{T}}$，再看 $x$。"),
    (r"方程 \(x''' - 3x'' + 3x' - x = 0\\)，根为 \(\lambda=1\)。",
     r"方程 $x''' - 3x'' + 3x' - x = 0$，根为 $\lambda=1$。"),
    (r"\(\begin{bmatrix}3&5\\-5&3\end{bmatrix}\\)",
     r"$\begin{bmatrix}3&5\\-5&3\end{bmatrix}$"),
    (r"任意常数 \alpha \neq 0\\) [c:3]。",
     r"任意常数 \alpha \neq 0\\) :cite[1]。"),
    (r"\boldsymbol{u} = (1, 0)^{\mathrm{T}}\\)",
     r"\boldsymbol{u} = (1, 0)^{\mathrm{T}}\\)"),
    (r"\$x''' - 3x'' + 3x' - x = 0\\)",
     r"\$x''' - 3x'' + 3x' - x = 0\\)"),
    # The old presentation regex consumed an inner closer, then a later pass
    # consumed the last backslash of the outer closer and escaped its dollar.
    (r"\(a \(b\) x\\)", r"\(a \(b\) x\\)"),
    (r"\(x\\] y\\)", r"\(x\\] y\\)"),
    (r"\(x$\\)", r"\(x$\\)"),
    (r"\(x$y$\) \(z\\)", r"\(x$y$\) $z$"),
    (r"`\(x\\)` then \(y\\)", r"`\(x\\)` then $y$"),
    (r"\(x `code` y\\)", r"\(x `code` y\\)"),
    (r"\(x <!-- comment --> y\\)", r"\(x <!-- comment --> y\\)"),
])
def test_staging_math_shapes_through_real_delivery_passes(raw, expected):
    from tm.services.math_delimiters import normalize_double_delimiters
    from tm.services.typesetter import typeset

    owner = _owner("zh")
    typed = typeset(raw).text
    repaired, _ = normalize_double_delimiters(typed)
    cited = render_citations(owner, repaired, "math")
    localized = presentation.localize_notes(cited, False)
    delivered = presentation.normalize(localized)
    assert delivered.split("\n\n:::references")[0] == expected
    assert presentation.normalize(delivered) == delivered


@pytest.mark.parametrize("language", ["zh", "en"])
def test_citations_and_references_preserve_sources_and_escape_metadata(language):
    owner = _owner(language)
    text = render_citations(owner, 'Text[c:3, 第 23 页]。', "math")
    loc = "p. 23" if language == "en" else "第 23 页"
    assert f':cite[1]{{loc="{loc}"}}' in text
    title = "References" if language == "en" else "参考与引用"
    assert f":::references[{title}]\n::ref[" in text
    assert text.endswith('{n="1"}\n:::')
    assert [row["n"] for row in citation_sources.rows(owner)] == [1]
    assert render_citations(owner, text, "math") == text
