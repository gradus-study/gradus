"""``norm_key`` itself rejects any control character (ord < 32).

The differential test against DT showed the tutor must invalidate the key at the ``norm_key``
entry, not only when parsing an item. These cases live outside the frozen gate on purpose.
"""

from __future__ import annotations

import pytest

from plugin.tm.services.notation_first_use import (
    NormKey,
    PlannerNotationItem,
    SnapshotNotationItem,
    norm_key,
    select_emissions,
)


@pytest.mark.parametrize("symbol", ["λ\n", "x\n", "x\ty", "a\rb", "x\x00y", "λ\x1f"])
def test_symbol_with_control_character_is_invalid(symbol):
    assert norm_key("symbol", symbol=symbol) == ""


@pytest.mark.parametrize("term_en", ["x\n", "Eigenvalue\t", "a\rb"])
def test_term_en_with_control_character_is_invalid(term_en):
    assert norm_key("term", term_en=term_en) == ""


@pytest.mark.parametrize("term_zh", ["特征值\n", "卷积\t"])
def test_term_zh_with_control_character_is_invalid(term_zh):
    assert norm_key("term", term_zh=term_zh) == ""


def test_control_in_any_field_invalidates_even_when_unused():
    # Symbol / term_zh / term_en are all checked, regardless of which one the kind reads.
    assert norm_key("symbol", symbol="A", term_en="x\n") == ""
    assert norm_key("term", term_zh="特征值", term_en="eigenvalue", symbol="A\n") == ""


def test_clean_inputs_still_normalise():
    assert norm_key("symbol", symbol="λ") == "sym:λ"
    assert norm_key("term", term_en="x") == "term:x"
    assert norm_key("symbol", symbol="$$A$$") == "sym:A"
    assert norm_key("term", term_en="Eigenvalue)") == "term:eigenvalue)"


def test_whitespace_without_control_characters_is_still_deleted():
    # Em-space (U+2003) is whitespace but ord >= 32, so it is deleted, not rejected.
    assert norm_key("symbol", symbol="x\u2003y") == "sym:xy"


def test_parse_and_emission_drop_control_items():
    assert PlannerNotationItem.parse({"notation_kind": "symbol", "symbol": "λ\n"}) is None
    assert SnapshotNotationItem.parse({"kind": "symbol", "norm_key": "sym:λ", "symbol": "λ\n"}) is None
    assert select_emissions([{"notation_kind": "symbol", "symbol": "λ\n"}], "λ") == []


def test_norm_key_class_entry_matches_the_wrapper():
    assert NormKey.of("symbol", symbol="λ\n") == ""
    assert NormKey.of("term", term_en="x\n") == ""
