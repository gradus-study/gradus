# MIT-licensed project file (not derived from DeepTutor sources).
"""FROZEN acceptance gate, §5: blueprint list, first-use prompt segments, valve and fallbacks.

Section and rule numbers (§5, L7) are those of README.md.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
SERVICE_VALVES = ROOT / "service" / "tm_service" / "valves.json"


from tm.services.blueprint import Blueprint  # noqa: E402
from tm.services.teaching_plan import NoteLine, PlanItem, TurnPlan  # noqa: E402
from tm.services.dialogue_turn import _Turn  # noqa: E402


def _nf():
    return importlib.import_module("tm.services.notation_first_use")


_OMIT = object()


def _blueprint(new_notation=_OMIT):
    blueprint = {
        "motivation": "合成动机",
        "no_motivation_reason": "none",
        "mode": "standard",
        "must_say": "合成必说",
        "can_say": "合成可说",
        "forbidden": "合成禁说",
        # ``check`` is ``{type, goal}`` or ``null``, never a string.
        "check": {"type": "recall", "goal": "合成检查"},
        "assumptions": [],
        "metrics": [],
        "table": None,
        "steps": [{"id": "s1", "kind": "definition", "text": "合成定义", "refs": []}],
    }
    if new_notation is not _OMIT:
        blueprint["new_notation"] = list(new_notation)
    return blueprint


def _dialogue_segments(pipe, notation, planned, logged=None):
    """The first-use text the dialogue chain adds to the writer's prompt for this snapshot and plan."""
    turn = SimpleNamespace(
        valves=pipe.valves, inputs=SimpleNamespace(contract={"notation": notation}),
        owner=SimpleNamespace(_log=lambda level, event, **_kw: (
            logged.append((level, event)) if logged is not None else None)))
    return _Turn._first_use(turn, TurnPlan(points=(PlanItem("1", (NoteLine(planned),)),)))


SYMBOL_ITEM = {"notation_kind": "symbol", "symbol": r"$A^{\mathrm H}$", "meaning": "共轭转置"}
TERM_ITEM = {"notation_kind": "term", "term_zh": "特征值", "term_en": "eigenvalue",
             "meaning": "保持方向时的伸缩倍数"}
KNOWN_SYMBOL = {"kind": "symbol", "norm_key": "sym:A", "symbol": "A", "meaning": "",
                "term_zh": "", "term_en": "", "introduced_in_session": False, "last_used_at": 1.0}


# ---- blueprint shape --------------------------------------------------------------------------------------

def test_blueprint_accepts_new_notation_items():
    assert Blueprint.model_validate(_blueprint([SYMBOL_ITEM, TERM_ITEM]))


def test_blueprint_rejects_more_than_five_items():
    items = [{"notation_kind": "symbol", "symbol": f"x{i}"} for i in range(6)]
    with pytest.raises(ValidationError):
        Blueprint.model_validate(_blueprint(items))


def test_blueprint_rejects_norm_key_in_the_planner_list():
    item = {**SYMBOL_ITEM, "norm_key": "sym:A"}
    with pytest.raises(ValidationError):
        Blueprint.model_validate(_blueprint([item]))


@pytest.mark.parametrize("item", [
    {"notation_kind": "symbol", "symbol": ""},
    {"notation_kind": "term"},
    {"notation_kind": "concept", "symbol": "x"},
    {"notation_kind": "symbol", "symbol": "y", "meaning": "长" * 201},
])
def test_blueprint_rejects_invalid_notation_items(item):
    with pytest.raises(ValidationError):
        Blueprint.model_validate(_blueprint([item]))


def test_blueprint_accepts_200_character_text_fields():
    item = {"notation_kind": "symbol", "symbol": "a" * 200, "meaning": "合" * 200}
    assert Blueprint.model_validate(_blueprint([item]))


def test_blueprint_without_new_notation_is_valid():
    """L6: ``new_notation`` is optional; a blueprint that omits it still validates."""
    assert "new_notation" not in _blueprint()
    assert Blueprint.model_validate(_blueprint())


# ---- filter against the snapshot --------------------------------------------------------------------------

def test_filter_drops_items_already_in_the_snapshot():
    items = [{"notation_kind": "symbol", "symbol": "A"},
             {"notation_kind": "symbol", "symbol": "$B$"}]
    kept = _nf().filter_new_notation(items, [{"kind": "symbol", "norm_key": "sym:A"}])
    assert kept == [items[1]]


def test_filter_treats_every_item_as_new_without_snapshot_notation():
    items = [{"notation_kind": "symbol", "symbol": "A"},
             {"notation_kind": "term", "term_zh": "特征值"}]
    assert _nf().filter_new_notation(items, None) == items
    assert _nf().filter_new_notation(items, []) == items


def test_filter_caps_the_planner_list_at_five():
    items = [{"notation_kind": "symbol", "symbol": f"x{i}"} for i in range(7)]
    assert len(_nf().filter_new_notation(items, [])) == 5


def test_filter_drops_invalid_items():
    items = [{"notation_kind": "symbol", "symbol": ""},
             {"notation_kind": "symbol", "symbol": "$$"},
             {"notation_kind": "symbol", "symbol": "x"}]
    assert _nf().filter_new_notation(items, []) == [items[2]]




# ---- writer prompt segments -------------------------------------------------------------------------------

def test_recap_segment_covers_an_earlier_symbol_used_by_the_plan(pipe):
    blueprint = r"设 $A$ 是实矩阵，随后讨论它的谱。"
    segment = _nf().recap_segment([KNOWN_SYMBOL], blueprint)
    assert segment
    assert "A" in segment
    assert _dialogue_segments(pipe, [KNOWN_SYMBOL], blueprint) == segment


def test_recap_segment_skips_items_introduced_in_this_session():
    blueprint = r"设 $A$ 是实矩阵。"
    current = {**KNOWN_SYMBOL, "introduced_in_session": True}
    assert _nf().recap_segment([current], blueprint) == ""


def test_recap_segment_skips_items_not_in_the_planned_text():
    assert _nf().recap_segment([KNOWN_SYMBOL], r"设 $B$ 是实矩阵。") == ""
    assert _nf().recap_segment(None, r"设 $A$ 是实矩阵。") == ""


def test_recap_segment_handles_terms():
    term = {"kind": "term", "norm_key": "term:eigenvalue", "symbol": "",
            "meaning": "", "term_zh": "特征值", "term_en": "eigenvalue",
            "introduced_in_session": False, "last_used_at": None}
    assert _nf().recap_segment([term], "本轮继续使用特征值这一概念。")


def test_recap_segment_term_match_is_case_insensitive():
    """L7 + L3: the recap term match against the blueprint text is case-insensitive."""
    term = {"kind": "term", "norm_key": "term:eigenvalue", "symbol": "",
            "meaning": "", "term_zh": "特征值", "term_en": "Eigenvalue",
            "introduced_in_session": False, "last_used_at": None}
    assert _nf().recap_segment([term], "the eigenvalue is reused in this section.")


def test_no_recap_segment_without_data(pipe):
    assert _nf().recap_segment([], "任意正文") == ""
    assert _dialogue_segments(pipe, [], "任意正文") == ""


def test_dialogue_adds_no_segment_when_the_valve_is_off(pipe):
    pipe.valves.notation_first_use = False
    assert _dialogue_segments(pipe, [KNOWN_SYMBOL], r"设 $A$ 是实矩阵。") == ""


def test_valve_is_on_by_default(pipe):
    assert pipe.valves.notation_first_use is True
    assert json.loads(SERVICE_VALVES.read_text(encoding="utf-8"))["notation_first_use"] is True


# ---- fallback ---------------------------------------------------------------------------------------------

def test_a_broken_notation_step_is_logged_and_skipped(pipe):
    class ExplodingList(list):
        def __iter__(self):
            raise RuntimeError("synthetic notation failure")

    logged = []
    assert _dialogue_segments(pipe, ExplodingList([KNOWN_SYMBOL]), r"设 $A$ 是实矩阵。", logged) == ""
    assert logged == [("warning", "dialogue_first_use_skipped")]


def test_missing_snapshot_notation_never_errors(pipe):
    """§5 fallback: no snapshot notation means every listed item is new."""
    assert _dialogue_segments(pipe, None, r"设 $A$ 是实矩阵。") == ""
    assert _nf().filter_new_notation([SYMBOL_ITEM], None) == [SYMBOL_ITEM]
