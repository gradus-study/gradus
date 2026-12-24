# MIT-licensed project file (not derived from DeepTutor sources).
"""The blueprint schema's move tags ."""

from __future__ import annotations

from plugin.tm.services.blueprint import Blueprint


def _blueprint(steps):
    return {
        "motivation": "因为它回应了这个问题",
        "no_motivation_reason": "none",
        "mode": "standard",
        "must_say": "定义",
        "can_say": "",
        "forbidden": "",
        "check": {"type": "recall", "goal": "复述"},
        "assumptions": [],
        "metrics": [],
        "table": None,
        "steps": steps,
    }


def _step(identifier: str, move=None, subtype=None, text="讲清这一步"):
    step = {"id": identifier, "kind": "other", "text": text, "refs": []}
    if move is not None:
        step["move"] = move
    if subtype is not None:
        step["move_subtype"] = subtype
    return step


def test_blueprint_schema_accepts_optional_move_fields() -> None:
    valid = Blueprint.model_validate(_blueprint([
        _step("s1", "explain_concept", "definition_breakdown"),
        _step("s2"),
    ]))
    assert valid.steps[0].move == "explain_concept"
    assert valid.steps[0].move_subtype == "definition_breakdown"
    assert valid.steps[1].move is None


def test_a_non_string_or_overlong_move_tag_is_coerced_before_validation() -> None:
    valid = Blueprint.model_validate(_blueprint([
        {**_step("s1"), "move": 123, "move_subtype": ["steps"]},
        {**_step("s2"), "move": "x" * 200},
        _step("s3", "explain_concept", "mechanism"),
    ]))
    assert valid.steps[0].move is None and valid.steps[0].move_subtype is None
    assert valid.steps[1].move is None
    assert valid.steps[2].move == "explain_concept"


def test_the_blueprint_schema_caps_the_move_tags() -> None:
    import json
    from pathlib import Path

    schema = json.loads((Path(__file__).resolve().parents[3] / "contracts"
                         / "tm.blueprint.v2.json").read_text(encoding="utf-8"))
    step = schema["$defs"]["BlueprintStep"]["properties"]
    for key in ("move", "move_subtype"):
        string_branch = next(b for b in step[key]["anyOf"] if b.get("type") == "string")
        assert string_branch["maxLength"] == 64
