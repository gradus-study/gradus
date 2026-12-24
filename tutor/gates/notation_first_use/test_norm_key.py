# MIT-licensed project file (not derived from DeepTutor sources).
"""FROZEN acceptance gate, §1 and §6: the shared ``norm_key`` normalisation.

The backend normalises with its own code, so the rows below and those of
``tests/acceptance/notation_first_use/test_notation_norm_key.py`` must stay the same, in the same order.
Section and rule numbers (§1, L1) are those of README.md.
"""

from __future__ import annotations

import importlib

import pytest

# §6, the shared table (input -> expected norm_key).
SECTION6_EXAMPLES = [
    ("symbol", r"A^{\mathrm H}", "", "", r"sym:A^{\mathrmH}"),
    ("symbol", r"$A^{\mathrm H}$", "", "", r"sym:A^{\mathrmH}"),
    ("symbol", " x[n] ", "", "", "sym:x[n]"),
    ("symbol", r"\lg x", "", "", r"sym:\lgx"),
    ("symbol", r"a\,b", "", "", "sym:ab"),
    ("symbol", "ｘ", "", "", "sym:x"),
    ("term", "", "特征值", "Eigenvalue", "term:eigenvalue"),
    ("term", "", "特征值", "  Eigen   Value ", "term:eigen value"),
    ("term", "", "特征值", "", "term:特征值"),
    ("term", "", "卷积", "Convolution.", "term:convolution"),
    ("term", "", "", "Fourier Transform", "term:fourier transform"),
    ("symbol", "$$", "", "", ""),
]


def _nf():
    """Import inside the test so a missing implementation fails per case, not at collection."""
    return importlib.import_module("tm.services.notation_first_use")


@pytest.mark.parametrize(
    "kind,symbol,term_zh,term_en,expected",
    SECTION6_EXAMPLES,
    ids=[f"section6-row-{i:02d}" for i in range(1, len(SECTION6_EXAMPLES) + 1)],
)
def test_section6_shared_example(kind, symbol, term_zh, term_en, expected):
    """Every §6 row, verbatim: same input on both sides must give the same key."""
    got = _nf().norm_key(kind, symbol=symbol, term_zh=term_zh, term_en=term_en)
    assert got == expected


def test_term_uses_casefold_not_lower():
    """§1 step 2: casefold, so German ß becomes ss."""
    assert _nf().norm_key("term", term_en="Straße") == "term:strasse"


def test_term_prefers_english_name_when_both_are_present():
    """§1: term_en wins over term_zh whenever it is non-empty."""
    assert _nf().norm_key("term", term_zh="特征值", term_en="Eigenvalue") == "term:eigenvalue"


def test_symbol_normalisation_deletes_all_whitespace():
    """§1 step 3: every whitespace code point is removed, not collapsed."""
    assert _nf().norm_key("symbol", symbol="x \u2003 y") == "sym:xy"


def test_braces_are_never_removed():
    """L1: braces are never removed; ``\\left``/``\\right`` braces stay in the key."""
    assert _nf().norm_key("symbol", symbol=r"\left\{ x \right\}") == r"sym:\left\{x\right\}"
    assert _nf().norm_key("symbol", symbol=r"A^{\mathrm H}") == r"sym:A^{\mathrmH}"


def test_norm_key_caps_the_final_key_at_200_code_points():
    """§1 / L2: the 200-code-point cap applies to the whole key, including the ``sym:`` prefix."""
    key = _nf().norm_key("symbol", symbol="a" * 260)
    assert len(key) == 200
    assert key == "sym:" + "a" * 196


def test_empty_normalised_symbol_is_invalid():
    """§1: an empty result is invalid; callers drop the item."""
    assert _nf().norm_key("symbol", symbol="$$") == ""


def test_empty_term_is_invalid():
    """§1: a term with neither name is invalid."""
    assert _nf().norm_key("term", term_zh="", term_en="") == ""


# §6b (L13), the second shared table (input -> expected norm_key).
SECTION6B_EXAMPLES = [
    ("symbol", r"$$A$$", "", "", "sym:A"),
    ("symbol", " $x$ ", "", "", "sym:x"),
    ("symbol", "$", "", "", ""),
    ("symbol", r"x\qquad y", "", "", "sym:xy"),
    ("term", "", "导数（瞬时变化率）", "", "term:导数(瞬时变化率)"),
    ("term", "", "", '"Eigenvalue"', 'term:"eigenvalue"'),
    ("term", "", "", "Convolution·", "term:convolution·"),
    ("term", "", "特征值", "   ", "term:特征值"),
    ("term", "", "", "eigenvalue…", "term:eigenvalue"),
    ("term", "", "", "Eigenvalue)", "term:eigenvalue)"),
]


@pytest.mark.parametrize(
    "kind,symbol,term_zh,term_en,expected",
    SECTION6B_EXAMPLES,
    ids=[f"section6b-row-{i:02d}" for i in range(1, len(SECTION6B_EXAMPLES) + 1)],
)
def test_section6b_shared_example(kind, symbol, term_zh, term_en, expected):
    """Every §6b row, verbatim: same input on both sides must give the same key (L13)."""
    got = _nf().norm_key(kind, symbol=symbol, term_zh=term_zh, term_en=term_en)
    assert got == expected
