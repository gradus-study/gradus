# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import pytest

from deeptutor.services.rag.tm_blocks import SearchViewBuilder


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("ＡＢＣ１２３", "ABC123"),
        (r"$\mathcal{L}(V)$", "L V"),
        (r"$\alpha + \beta$", "alpha + beta"),
        (r"$\frac{a}{b}$", "a b"),
        (r"$\sqrt{x}$", "x"),
        (r"$x^{2}$ and $y_{i}$", "x 2 and y i"),
        (r"$\left( x \right)$", "( x )"),
        (r"$\leq$", "leq"),
        (r"\mathcal{L}(V)", "L V"),
        (r"x^{2}", "x 2"),
        ("x^2", "x 2"),
    ],
)
def test_search_view_simplifies_math(source: str, expected: str) -> None:
    assert SearchViewBuilder().build(source) == expected


def test_search_view_extracts_table_text_and_drops_truncated_tags() -> None:
    builder = SearchViewBuilder()

    assert builder.build(
        "<table><tr><td>A&amp;B</td><td><br>C</td></tr></table>"
    ) == "A&B C"
    assert builder.build("cell <td cl") == "cell"
    assert builder.build("<td>one</td><td>two</td") == "one two"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Let $a<b$ and $c>d$ hold", "Let a b and c d hold"),
        ("if a<b then c>d", "if a b then c d"),
        ("x<i and y>0", "x i and y 0"),
        ("<b then c>", "b then c"),
        ("<i and y>", "i and y"),
        ("x<b then", "x b then"),
    ],
)
def test_search_view_keeps_comparison_text_that_resembles_tags(
    source: str,
    expected: str,
) -> None:
    assert SearchViewBuilder().build(source) == expected


def test_search_view_removes_only_strict_html_tags() -> None:
    builder = SearchViewBuilder()

    assert builder.build("<b>粗体</b>") == "粗体"
    assert builder.build('<p class="x">段</p>') == "段"
    assert builder.build("a<br/>b") == "a b"
    assert builder.build("a<br />b") == "a b"
    assert builder.build("<td colspan=2>x</td>") == "x"


def test_search_view_does_not_extract_html_inside_math() -> None:
    assert SearchViewBuilder().build("$x<y>z$") == "x y z"


def test_search_view_removes_image_paths_but_keeps_alt_text() -> None:
    builder = SearchViewBuilder()

    assert builder.build("before images/ab12.jpg after") == "before after"
    assert builder.build("![diagram](images/ab12.jpg)") == "diagram"


def test_search_view_tolerates_truncated_math_and_preserves_literal_dollar() -> None:
    builder = SearchViewBuilder()

    assert builder.build(r"unclosed $\alpha") == "unclosed alpha"
    assert builder.build(r"price \$5") == "price $5"
    assert builder.build(builder.build(r"price \$5")) == "price $5"


def test_search_view_keeps_plain_chinese_and_is_idempotent() -> None:
    builder = SearchViewBuilder()
    source = r"纯中文不变 $\frac{速度}{时间}$"
    first = builder.build(source)

    assert "纯中文不变" in first
    assert "速度 时间" in first
    assert builder.build(first) == first
