# MIT-licensed project file (not derived from DeepTutor sources).
"""FROZEN acceptance gate, §3 consumer side: how the tutor reads snapshot ``notation``.

The backend, which produces the snapshot, owns ordering and the 60-item cap; this file freezes the
tutor's read and its fallbacks for missing fields.
"""

from __future__ import annotations

import importlib


def _nf():
    return importlib.import_module("tm.services.notation_first_use")


def _metadata(notation_marker="__absent__", *, snapshot=True):
    deeptutor = {"course_id": "c-notation"}
    if snapshot:
        block = {"schema": "deeptutor.mastery_snapshot.v2", "status": "ready", "path_id": "p-1"}
        if notation_marker != "__absent__":
            block["notation"] = notation_marker
        deeptutor["mastery_snapshot"] = block
    return {"deeptutor": deeptutor}


FULL_ITEM = {
    "kind": "term",
    "norm_key": "term:eigenvalue",
    "symbol": "",
    "meaning": "线性变换保持方向时的伸缩倍数",
    "term_zh": "特征值",
    "term_en": "eigenvalue",
    "introduced_in_session": False,
    "last_used_at": 12.5,
}


def test_reads_a_complete_notation_item():
    assert _nf().read_notation_snapshot(_metadata([FULL_ITEM])) == [FULL_ITEM]


def test_missing_notation_field_falls_back_to_an_empty_list():
    assert _nf().read_notation_snapshot(_metadata()) == []


def test_missing_snapshot_falls_back_to_an_empty_list():
    assert _nf().read_notation_snapshot(_metadata(snapshot=False)) == []
    assert _nf().read_notation_snapshot({}) == []
    assert _nf().read_notation_snapshot(None) == []


def test_empty_notation_array_is_an_empty_list():
    assert _nf().read_notation_snapshot(_metadata([])) == []


def test_bad_notation_container_falls_back_to_an_empty_list():
    """A malformed container must not break the turn or raise."""
    assert _nf().read_notation_snapshot(_metadata("not-a-list")) == []
    assert _nf().read_notation_snapshot(_metadata({"kind": "symbol"})) == []


def test_missing_item_fields_fall_back_to_spec_defaults():
    raw = {"kind": "symbol", "norm_key": "sym:x"}
    out = _nf().read_notation_snapshot(_metadata([raw]))
    assert len(out) == 1
    item = out[0]
    assert item["symbol"] == ""
    assert item["meaning"] == ""
    assert item["term_zh"] == ""
    assert item["term_en"] == ""
    assert item["introduced_in_session"] is False
    assert item["last_used_at"] is None


def test_missing_norm_key_or_unknown_kind_items_are_skipped():
    notation = [
        {"kind": "symbol", "symbol": "x"},                       # no norm_key
        {"kind": "concept", "norm_key": "concept:x"},             # unknown kind
        {"kind": "symbol", "norm_key": "sym:y", "symbol": "y"},   # valid
        "not-an-object",
    ]
    out = _nf().read_notation_snapshot(_metadata(notation))
    assert [item["norm_key"] for item in out] == ["sym:y"]


def test_introduced_in_session_true_is_preserved():
    item = {"kind": "symbol", "norm_key": "sym:z", "symbol": "z",
            "introduced_in_session": True, "last_used_at": None}
    out = _nf().read_notation_snapshot(_metadata([item]))
    assert out[0]["introduced_in_session"] is True
    assert out[0]["last_used_at"] is None


def test_contract_builder_attaches_notation_to_the_contract():
    from tm.services.contract import ContractBuilder

    contract = {"course": "合成课程"}
    ContractBuilder.attach_notation(contract, _metadata([FULL_ITEM]))
    assert contract["notation"] == [FULL_ITEM]
    assert contract["course"] == "合成课程"


def test_contract_builder_attaches_empty_when_no_notation_is_present():
    from tm.services.contract import ContractBuilder

    contract = {"course": "合成课程"}
    ContractBuilder.attach_notation(contract, _metadata())
    assert contract.get("notation", []) == []
