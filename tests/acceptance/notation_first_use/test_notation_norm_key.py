"""Section 1 and section 6: the shared ``norm_key`` normaliser (both sides must agree).

The tutor normalises with its own code and carries the same tables in
``tutor/gates/notation_first_use/test_norm_key.py``; both must stay the same. The last row of the
section 6 table is the invalid item (``$$``), whose expected result is "invalid; dropped"; here that is the
empty string ``""`` (interface G1), which the caller must not emit.

Rules locked here: braces are never removed (L1), and the 200-code-point cap applies to the whole
key including the ``sym:``/``term:`` prefix (L2). No assertion in this file deletes a brace.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from tests.acceptance.notation_first_use.harness import MAX_NORM_KEY_LENGTH, notation_norm_key

#: Section 6, row by row; the tutor's gate has the same order.
SPEC_SHARED_EXAMPLES = (
    ("symbol", "A^{\\mathrm H}", "", "", "sym:A^{\\mathrmH}"),
    ("symbol", "$A^{\\mathrm H}$", "", "", "sym:A^{\\mathrmH}"),
    ("symbol", " x[n] ", "", "", "sym:x[n]"),
    ("symbol", "\\lg x", "", "", "sym:\\lgx"),
    ("symbol", "a\\,b", "", "", "sym:ab"),
    ("symbol", "\uff58", "", "", "sym:x"),  # U+FF58 (full-width x) -> NFKC -> x
    ("term", "", "特征值", "Eigenvalue", "term:eigenvalue"),
    ("term", "", "特征值", "  Eigen   Value ", "term:eigen value"),
    ("term", "", "特征值", "", "term:特征值"),
    ("term", "", "卷积", "Convolution.", "term:convolution"),
    ("term", "", "", "Fourier Transform", "term:fourier transform"),
    ("symbol", "$$", "", "", ""),  # invalid; dropped
)


@pytest.mark.parametrize(
    ("kind", "symbol", "term_zh", "term_en", "expected"),
    SPEC_SHARED_EXAMPLES,
    ids=[f"row{index:02d}-{row[0]}-{row[4] or 'invalid'}" for index, row in enumerate(SPEC_SHARED_EXAMPLES, 1)],
)
def test_section_6_example(
    kind: str, symbol: str, term_zh: str, term_en: str, expected: str
) -> None:
    """The section 6 table, one case per row (the full list must be present in both gates)."""
    got = notation_norm_key(kind=kind, symbol=symbol, term_zh=term_zh, term_en=term_en)
    if expected == "":
        assert got == "", f"an invalid item must normalise to '' (dropped), got {got!r}"
    else:
        assert got == expected, f"spec section 6 expects {expected!r}, got {got!r}"


def test_section_6_table_has_the_twelve_shared_rows() -> None:
    """The gate must carry the whole list: 12 rows, 7 symbols and 5 terms, one invalid."""
    assert len(SPEC_SHARED_EXAMPLES) == 12
    assert [row[0] for row in SPEC_SHARED_EXAMPLES].count("symbol") == 7
    assert [row[0] for row in SPEC_SHARED_EXAMPLES].count("term") == 5
    assert [row for row in SPEC_SHARED_EXAMPLES if row[4] == ""] == [("symbol", "$$", "", "", "")]


#: Section 6b (L13), row by row; the tutor's gate has the same order. The invalid row is the empty string.
SPEC_SHARED_EXAMPLES_6B = (
    ("symbol", "$$A$$", "", "", "sym:A"),
    ("symbol", " $x$ ", "", "", "sym:x"),
    ("symbol", "$", "", "", ""),  # invalid; dropped
    ("symbol", "x\\qquad y", "", "", "sym:xy"),
    ("term", "", "导数（瞬时变化率）", "", "term:导数(瞬时变化率)"),
    ("term", "", "", '"Eigenvalue"', 'term:"eigenvalue"'),
    ("term", "", "", "Convolution·", "term:convolution·"),
    ("term", "", "特征值", "   ", "term:特征值"),
    ("term", "", "", "eigenvalue…", "term:eigenvalue"),
    ("term", "", "", "Eigenvalue)", "term:eigenvalue)"),
)


@pytest.mark.parametrize(
    ("kind", "symbol", "term_zh", "term_en", "expected"),
    SPEC_SHARED_EXAMPLES_6B,
    ids=[
        f"row6b{index:02d}-{row[0]}-{row[4] or 'invalid'}"
        for index, row in enumerate(SPEC_SHARED_EXAMPLES_6B, 1)
    ],
)
def test_section_6b_example(
    kind: str, symbol: str, term_zh: str, term_en: str, expected: str
) -> None:
    """The section 6b table (L13), one case per row; both gates carry exactly these ten rows."""
    got = notation_norm_key(kind=kind, symbol=symbol, term_zh=term_zh, term_en=term_en)
    assert got == expected, f"spec section 6b expects {expected!r}, got {got!r}"


def test_the_key_is_capped_at_two_hundred_code_points() -> None:
    """A symbol longer than the cap yields a key of exactly 200 code points, prefix included (L2)."""
    key = notation_norm_key(kind="symbol", symbol="x" * 300)
    assert key.startswith("sym:")
    assert len(key) == MAX_NORM_KEY_LENGTH, f"expected 200 code points, got {len(key)}"


def test_the_cap_counts_code_points_not_bytes() -> None:
    """Chinese characters count one each: a 300-character term still yields 200 code points (L2)."""
    key = notation_norm_key(kind="term", term_zh="符" * 300)
    assert key.startswith("term:")
    assert len(key) == MAX_NORM_KEY_LENGTH


def test_braces_are_never_removed() -> None:
    """L1: even a ``\\left``/``\\right`` brace group keeps its braces; only whitespace is deleted."""
    assert notation_norm_key(kind="symbol", symbol="{\\left( x \\right)}") == "sym:{\\left(x\\right)}"
    assert notation_norm_key(kind="symbol", symbol="A^{\\mathrm H}") == "sym:A^{\\mathrmH}"


def test_the_english_name_wins_over_the_chinese_one() -> None:
    """``term_en`` is used whenever it is non-empty, and its own normalisation applies."""
    assert notation_norm_key(kind="term", term_zh="卷积", term_en=" Convolution ") == "term:convolution"


def test_unknown_kinds_are_invalid() -> None:
    assert notation_norm_key(kind="concept", symbol="x", term_zh="特征值") == ""


def test_a_symbol_that_normalises_to_nothing_is_invalid() -> None:
    """Whitespace and ``$`` alone leave an empty symbol: the item is dropped."""
    assert notation_norm_key(kind="symbol", symbol="  ") == ""
    assert notation_norm_key(kind="symbol", symbol="$$") == ""
    assert notation_norm_key(kind="symbol", symbol="") == ""


def test_a_term_without_a_name_is_invalid() -> None:
    assert notation_norm_key(kind="term") == ""
    assert notation_norm_key(kind="term", term_zh="   ", term_en="  ") == ""
