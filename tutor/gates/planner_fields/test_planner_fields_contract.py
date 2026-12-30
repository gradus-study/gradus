"""FROZEN acceptance gate: the fields the dialogue planner fills in, and the request and snapshot it reads.

README.md says what is protected and who may change this file. Synthetic short payloads only; no
network, no paid calls.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT.parent / "contracts"
BLUEPRINT = CONTRACTS / "tm.blueprint.v2.json"
TURN_V9 = CONTRACTS / "tm.turn_request.v10.json"
TURN_V1 = CONTRACTS / "tm.turn_request.v1.json"
SNAP_V3 = CONTRACTS / "deeptutor.mastery_snapshot.v4.json"
SNAP_EXAMPLE = CONTRACTS / "examples" / "deeptutor.mastery_snapshot.v4" / "snapshot.mid_course.json"

KINDS_COMMON = [
    "motivation",
    "definition",
    "example",
    "example_pos",
    "example_neg",
    "application",
    "review",
    "misconception_fix",
    "check",
    "summary",
    "worked_example",
    "structure_recap",
    "other",
]
KINDS_M = ["map", "proof_idea", "proof", "look_back", "compute", "conjecture", "prove"]
KINDS_E = [
    "problem",
    "assumptions",
    "solve",
    "verify",
    "revise",
    "overview",
    "detail",
    "data_def",
    "signature",
    "examples",
    "implementation",
    "complexity",
    "picture",
    "equation",
    "assess",
]
KINDS_D = [
    "orient",
    "form",
    "relations",
    "structure",
    "neurovascular",
    "clinical_link",
    "normal",
    "perturbation",
    "chain",
    "pico",
    "appraise",
    "apply",
]
ALL_KINDS = KINDS_COMMON + KINDS_M + KINDS_E + KINDS_D

# kind -> the sub-object key a step of that kind must carry
REQUIRED_SUB = {
    "summary": "closes",
    "verify": "verify",
    "revise": "revise",
    "assess": "assess",
    "chain": "chain",
    "pico": "pico",
    "appraise": "appraise",
    "equation": "picture_refs",
}
SUB_VALUE = {
    "summary": {"closes": None},
    "verify": {"verify": {"method": "data"}},
    "revise": {"revise": {"target": "a1"}},
    "assess": {"assess": {"checks": ["unit"]}},
    "chain": {
        "chain": [
            {"cause": "c1", "effect": "e1"},
            {"cause": "c2", "effect": "e2"},
            {"cause": "c3", "effect": "e3"},
        ]
    },
    "pico": {"pico": {"p": "合成人群", "i": "合成干预", "c": "合成对照", "o": "合成结局"}},
    "appraise": {"appraise": {"validity": "合成", "importance": "合成", "applicability": "合成"}},
    "equation": {"picture_refs": ["p1"]},
}
EXTRA_VALUE = dict(
    SUB_VALUE,
    disease_script={
        "predisposition": "合成",
        "mechanism": "合成",
        "presentation": "合成",
        "diagnosis_clues": "合成",
    },
)

EMPTY_CARD = {"description": "", "example": ""}

# ---- helpers ----------------------------------------------------------------------------------------------


def schema_errors(path: Path, role: str, instance: Any) -> list:
    """jsonschema errors of ``instance`` against ``x-roles[role]`` of a contract schema file (for example ``request``)."""
    document = json.loads(path.read_text(encoding="utf-8"))
    root = {key: value for key, value in document.items() if key != "x-roles"}
    root["$ref"] = f"#/$defs/{document['x-roles'][role]}"
    Draft202012Validator.check_schema(root)
    return list(Draft202012Validator(root).iter_errors(instance))


def kind_errors(errors: list) -> list:
    return [e for e in errors if list(e.absolute_path)[-1:] == ["kind"]]


def step(step_id: str, kind: str, text: str = "合成正文", refs: Any = None, **extra: Any) -> dict:
    return {
        "id": step_id,
        "kind": kind,
        "text": text,
        "refs": [] if refs is None else refs,
        **extra,
    }


def base_blueprint(steps: Any = None, **over: Any) -> dict:
    bp = {
        "motivation": "合成动机",
        "no_motivation_reason": "none",
        "mode": "standard",
        # ``check`` is ``{type, goal}`` or ``null``, never a string.
        "must_say": "合成必说",
        "can_say": "合成可说",
        "forbidden": "合成禁说",
        "check": {"type": "recall", "goal": "合成检查"},
        "assumptions": [],
        "metrics": [],
        "table": None,
        "steps": steps
        if steps is not None
        else [step("s1", "definition", "合成定义"), step("s2", "example", "合成例子")],
    }
    bp.update(over)
    return bp


def snapshot_turn(n: int) -> dict:
    return {
        "turn_id": f"t{n}",
        "session_id": "s1",
        "at": 2000000000 + n,
        "relation": "teach",
        "coverage": "partial",
        "learner_said": "合成：学生的话。",
        "taught": "合成：讲了什么。",
    }


def snapshot_v4(*, recent: int = 1, prerequisites: Any = None) -> dict:
    """The published v3 mid-course example with a chosen number of recent turns / prerequisites."""
    snap = json.loads(SNAP_EXAMPLE.read_text(encoding="utf-8"))
    snap["current"]["recent_turns"] = [snapshot_turn(n) for n in range(recent)]
    if prerequisites is not None:
        snap["prerequisites"] = list(prerequisites)
    return snap


def v9_body(case: Any, *, deeptutor: Any = None, style_card: Any = None) -> dict:
    body = case._request(deeptutor=deeptutor)
    body["schema_version"] = "tm.turn_request.v10"
    body["style_card"] = copy.deepcopy(EMPTY_CARD if style_card is None else style_card)
    return body


def post(case: Any, body: dict) -> Any:
    import test_tm_service as svc

    from service.tm_service.app import create_app

    app = create_app(case._config(), retrieval=case._retrieval())
    with TestClient(app) as client:
        return client.post("/v1/turns", json=body, headers={"Authorization": f"Bearer {svc.TOKEN}"})


def events(response: Any) -> list:
    import test_tm_service as svc

    return svc.TmServiceTests._parse_ndjson(response.text)


# ---- cases --------------------------------------------------------------------------------------------

PLAN_FIELDS = ["student", "points", "question", "shape", "point_closed", "handoff"]


def plan_item(id_: str, **cells: Any) -> dict:
    return {"id": id_, "gist": "合成骨架", "from": [], "notes": [note("合成要点")], **cells}


def note(text: str, basis: str = "own knowledge", run: Any = ()) -> dict:
    return {"note": text, "basis": basis, "run": list(run)}


def assumption(id_: str, **cells: Any) -> dict:
    return {"id": id_, "gist": "合成猜测", "basis": "", **cells}


def outline(plan: dict) -> dict:
    """What the first tool takes of a whole plan."""

    def bare(row: dict) -> dict:
        return {name: row[name] for name in ("id", "gist", "from")}

    return {
        **plan,
        "points": [bare(row) for row in plan["points"]],
        "question": bare(plan["question"]) if plan["question"] else None,
    }


def raw_plan(**fields: Any) -> dict:
    return {
        "student": [],
        "points": [plan_item("1")],
        "question": None,
        "shape": None,
        "point_closed": None,
        "handoff": "none",
        **fields,
    }


def test_teaching_plan_has_these_fields_and_an_item_these_cells_in_outline_and_filled():
    from dataclasses import fields

    from tm.services.teaching_plan import (
        FILL_SCHEMA,
        OUTLINE_SCHEMA,
        TurnPlan,
        format_problems,
        read_plan,
    )

    assert OUTLINE_SCHEMA["required"] == PLAN_FIELDS
    assert list(OUTLINE_SCHEMA["properties"]) == [*PLAN_FIELDS, "handoff_request"]
    assert [field.name for field in fields(TurnPlan)] == [*PLAN_FIELDS, "handoff_request"]
    assert OUTLINE_SCHEMA["properties"]["handoff"]["enum"] == ["none", "academic_affairs"]
    assert OUTLINE_SCHEMA["additionalProperties"] is FILL_SCHEMA["additionalProperties"] is False
    properties = OUTLINE_SCHEMA["properties"]
    # The outline has no cell for what a point says in full, for a calculation or for a source.
    for item, cells in (
        (properties["student"]["items"], ["id", "gist", "basis"]),
        (properties["points"]["items"], ["id", "gist", "from"]),
        (properties["question"]["anyOf"][1], ["id", "gist", "from"]),
    ):
        assert (
            item["required"] == list(item["properties"]) == cells
            and item["additionalProperties"] is False
        )
    entry = FILL_SCHEMA["properties"]["items"]["items"]
    assert list(entry["properties"])[:2] == ["id", "notes"] and entry["required"] == ["id"]
    # One thing to a line, each with what it rests on and what code can check of it.
    line = entry["properties"]["notes"]["items"]
    assert line["required"] == ["note", "basis", "run"] and list(line["properties"]) == [
        "note",
        "basis",
        "run",
        "line",
    ]
    claim = line["properties"]["run"]["items"]
    assert claim["required"] == list(claim["properties"]) == ["lhs", "op", "rhs", "vars"]
    assert (
        entry["additionalProperties"]
        is line["additionalProperties"]
        is claim["additionalProperties"]
        is False
    )
    # Absence is null, so that no code has to recognise a word for it.
    for name in ("shape", "point_closed", "handoff_request"):
        assert properties[name]["type"] == ["string", "null"]
    whole = raw_plan(student=[assumption("s1")], question=plan_item("q1"))
    Draft202012Validator(OUTLINE_SCHEMA).validate(outline(whole))
    plan = read_plan(whole)
    assert isinstance(plan, TurnPlan) and format_problems(plan) == []


def test_teaching_plan_is_refused_only_for_what_code_can_know():
    from tm.services.teaching_plan import Given, citation_problems, format_problems, read_plan

    def found(*points: dict) -> list:
        plan = read_plan(raw_plan(points=list(points)))
        return [
            (p.code, p.where) for p in (*format_problems(plan), *citation_problems(plan, Given()))
        ]

    assert found(plan_item("1", notes=[])) == [("not_filled", "1")]
    assert found(plan_item("1", **{"from": ["9"]})) == [("missing_citation", "1")]
    assert found(plan_item("1"), plan_item("1")) == [("repeated_id", "1")]
    assert found(plan_item("1", notes=[note("合成", "[material 1]")])) == [
        ("missing_citation", "1")
    ]
    assert (
        found(plan_item("1", notes=[note("合成", "[wiki T7]，[point 9]，[line 1]")]))
        == [("missing_citation", "1")] * 3
    )
    # A basis is made of fixed labels, because code cannot tell from other words what they rest on.
    assert found(plan_item("1", notes=[note("合成", "《合成教材》第 3 章")])) == [
        ("wrong_label", "1")
    ]
    # The words themselves are not read: neither a book named in passing nor a guess not marked as one.
    assert found(plan_item("1", notes=[note("根据教材"), note("合成", "[line 1]")])) == []


def test_teaching_plan_is_refused_until_it_is_filled_and_no_claim_in_it_fails():
    from tm.services.plan_claims import ClaimRunner
    from tm.services.plan_drafting import FILL, OUTLINE, SUBMIT, PlanDrafting
    from tm.services.teaching_plan import Given

    def filled(rhs: str) -> dict:
        return {
            "items": [
                {
                    "id": "1",
                    "notes": [
                        note("合成要点", run=[{"lhs": "2+2", "op": "=", "rhs": rhs, "vars": {}}])
                    ],
                }
            ]
        }

    async def drafts() -> list:
        drafting, submitted = PlanDrafting(ClaimRunner(), may_hand_off=True), []
        for name, args in (
            (OUTLINE, outline(raw_plan())),
            (SUBMIT, {}),
            (FILL, filled("5")),
            (SUBMIT, {}),
            (FILL, filled("4")),
            (SUBMIT, {}),
        ):
            submitted.append((await drafting.handle(name, args, Given(), None))[1])
        return submitted

    assert asyncio.run(drafts()) == [False] * 5 + [True]


def test_a_point_changed_only_in_the_outline_is_not_submitted_before_the_planner_was_told():
    from tm.services.plan_claims import ClaimRunner
    from tm.services.plan_drafting import FILL, OUTLINE, SUBMIT, PlanDrafting
    from tm.services.teaching_plan import Given

    async def drafts() -> list:
        drafting, answers = PlanDrafting(ClaimRunner(), may_hand_off=True), []
        # The writer reads only the notes, so the change would be lost without a word.
        for reply in (
            ((OUTLINE, raw_plan()),),
            ((FILL, {"items": [{"id": "1", "gist": "合成改动"}]}), (SUBMIT, {})),
            ((SUBMIT, {}),),
        ):
            drafting.begin_reply()
            answers += [await drafting.handle(name, args, Given(), None) for name, args in reply]
        return answers

    _written, (changed, _), (_held, first), (_submitted, second) = asyncio.run(drafts())
    assert "No problem found" not in changed and (first, second) == (False, True)


def test_teaching_plan_drops_retired_fields():
    from tm.services.teaching_plan import read_plan

    for field in (
        "reading",
        "content_notes",
        "question_goal",
        "point",
        "student_state",
        "move",
        "answer",
        "why_this_move",
        "verdict",
        "ahead",
        "device",
        "wrap_up",
        "student_can_answer",
        "answer_evidence",
        "case",
    ):
        assert read_plan(raw_plan(**{field: "合成"})) == read_plan(raw_plan())


def test_teaching_plan_does_not_enforce_teaching_choices():
    from tm.services.teaching_plan import format_problems, read_plan

    # Point closure and a further question can coexist; teaching guidance is not a gate.
    plan = read_plan(
        raw_plan(question=plan_item("q1"), point_closed="The student explained the difference.")
    )
    assert format_problems(plan) == []


def test_the_writer_gets_the_notes_and_where_the_student_is_and_nothing_of_how_it_is_known():
    from tm.services.dialogue_writer import plan_text
    from tm.services.teaching_plan import read_plan

    hidden = {"gist": "HIDDEN"}

    def said(text: str) -> dict:
        return note(text, "HIDDEN", [{"lhs": "HIDDEN", "op": "=", "rhs": "HIDDEN", "vars": {}}])

    text = plan_text(
        read_plan(
            raw_plan(
                student=[assumption("s1", gist="READING", basis="HIDDEN")],
                points=[plan_item("1", notes=[said("SAID ONE"), said("SAID TWO")], **hidden)],
                question=plan_item("q1", notes=[said("ASKED")], **hidden),
                shape="SHAPE",
                point_closed="CLOSED",
            )
        )
    )
    assert text.split("\n") == ["SAID ONE", "SAID TWO", "ASKED", "SHAPE", "CLOSED", "READING"]


def test_blueprint_schema_exported():
    assert BLUEPRINT.is_file(), "contracts/tm.blueprint.v2.json is missing"
    from service.tm_service import contracts

    assert "tm.blueprint.v2.json" in contracts.build_schema_documents()
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "export_contracts.py"), "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_blueprint_string_steps_rejected():
    bp = base_blueprint(steps=["合成步骤一", "合成步骤二"])
    assert schema_errors(BLUEPRINT, "blueprint", bp)


def test_blueprint_required_fields():
    for key in [
        "motivation",
        "no_motivation_reason",
        "mode",
        "assumptions",
        "metrics",
        "table",
        "steps",
    ]:
        bp = base_blueprint()
        del bp[key]
        assert schema_errors(BLUEPRINT, "blueprint", bp), f"root field {key} is not required"
    for key in ["id", "kind", "text", "refs"]:
        bp = base_blueprint()
        del bp["steps"][0][key]
        assert schema_errors(BLUEPRINT, "blueprint", bp), f"step field {key} is not required"


def test_step_kind_closed_set():
    for kind in ALL_KINDS:
        extra = SUB_VALUE.get(kind, {})
        bp = base_blueprint(steps=[step("s1", kind, **extra)])
        assert not kind_errors(schema_errors(BLUEPRINT, "blueprint", bp)), (
            f"kind {kind} must be accepted"
        )
    bogus = base_blueprint(steps=[step("s1", "bogus_kind")])
    assert kind_errors(schema_errors(BLUEPRINT, "blueprint", bogus)), (
        "a value outside the closed set must fail"
    )


def test_step_id_pattern():
    assert not schema_errors(BLUEPRINT, "blueprint", base_blueprint()), (
        "the base blueprint must be valid"
    )
    assert not schema_errors(
        BLUEPRINT, "blueprint", base_blueprint(steps=[step("a" * 24, "definition")])
    )
    for bad in ["S1", "a-b", "a b", "中文", "a" * 25, ""]:
        bp = base_blueprint(steps=[step(bad, "definition")])
        assert schema_errors(BLUEPRINT, "blueprint", bp), (
            f"step id {bad!r} must fail the schema pattern"
        )


def test_step_subobject_matches_kind():
    for kind, key in REQUIRED_SUB.items():
        missing = base_blueprint(steps=[step("s1", kind)])
        assert schema_errors(BLUEPRINT, "blueprint", missing), f"{kind} without {key} must fail"
        present = base_blueprint(steps=[step("s1", kind, **SUB_VALUE[kind])])
        assert not schema_errors(BLUEPRINT, "blueprint", present), (
            f"{kind} with {key} must pass the schema"
        )
    for key, value in EXTRA_VALUE.items():
        for kind in ["definition", "example", "application"]:
            bp = base_blueprint(steps=[step("s1", kind, **value)])
            assert schema_errors(BLUEPRINT, "blueprint", bp), f"{kind} must not carry {key}"


def test_subobject_constraints():
    def with_verify(method: str) -> dict:
        return base_blueprint(steps=[step("s1", "verify", verify={"method": method})])

    assert schema_errors(BLUEPRINT, "blueprint", with_verify("bogus"))
    for method in ["common_sense", "data", "dimension", "limit_case", "sensitivity"]:
        assert not schema_errors(BLUEPRINT, "blueprint", with_verify(method))

    def with_chain(n: int, cause: str = "c") -> dict:
        items = [{"cause": cause, "effect": "e"} for _ in range(n)]
        return base_blueprint(steps=[step("s1", "chain", chain=items)])

    assert schema_errors(BLUEPRINT, "blueprint", with_chain(2))
    assert schema_errors(BLUEPRINT, "blueprint", with_chain(13))
    assert schema_errors(BLUEPRINT, "blueprint", with_chain(3, cause=""))
    assert not schema_errors(BLUEPRINT, "blueprint", with_chain(3))
    assert not schema_errors(BLUEPRINT, "blueprint", with_chain(12))

    pico_short = base_blueprint(steps=[step("s1", "pico", pico={"p": "a", "i": "b", "c": "c"})])
    assert schema_errors(BLUEPRINT, "blueprint", pico_short), "pico without o must fail"

    empty_checks = base_blueprint(steps=[step("s1", "assess", assess={"checks": []})])
    assert schema_errors(BLUEPRINT, "blueprint", empty_checks), "assess.checks must be non-empty"
    bad_check = base_blueprint(steps=[step("s1", "assess", assess={"checks": ["bogus"]})])
    assert schema_errors(BLUEPRINT, "blueprint", bad_check), (
        "assess.checks outside the enum must fail"
    )

    # Snapshot bounds: at most five recent turns on the current point
    assert not schema_errors(SNAP_V3, "snapshot", snapshot_v4(recent=5))
    assert schema_errors(SNAP_V3, "snapshot", snapshot_v4(recent=6)), "six recent turns must fail"


def test_turn_request_v10_required(http):
    body = v9_body(http)
    assert not schema_errors(TURN_V9, "request", body), "a complete v9 request must pass the schema"
    assert post(http, body).status_code == 200

    no_card = {k: v for k, v in body.items() if k != "style_card"}
    assert schema_errors(TURN_V9, "request", no_card)
    assert post(http, no_card).status_code == 422

    no_earlier = {k: v for k, v in body.items() if k != "earlier_turns"}
    assert schema_errors(TURN_V9, "request", no_earlier)
    assert post(http, no_earlier).status_code == 422

    v1_label = dict(body, schema_version="tm.turn_request.v1")
    assert schema_errors(TURN_V9, "request", v1_label)
    assert post(http, v1_label).status_code == 422

    v5_label = dict(body, schema_version="tm.turn_request.v5")
    assert schema_errors(TURN_V9, "request", v5_label)
    v7_label = dict(body, schema_version="tm.turn_request.v7")
    assert schema_errors(TURN_V9, "request", v7_label)
    assert post(http, v7_label).status_code == 422
    assert post(http, v5_label).status_code == 422


def test_style_card_length_caps(http):
    rejects = [
        {"description": "Q" * 401, "example": ""},
        {"description": "", "example": "Q" * 801},
    ]
    for card in rejects:
        body = v9_body(http, style_card=card)
        assert schema_errors(TURN_V9, "request", body), (
            f"over-length card must fail the schema: {card}"
        )
        response = post(http, body)
        assert response.status_code == 422, card
        assert "Q" * 50 not in response.text, "the error must not echo card content"
    boundary = {"description": "Q" * 400, "example": "Q" * 800}
    assert post(http, v9_body(http, style_card=boundary)).status_code == 200


def test_address_is_read_from_about_me(pipe, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tm.services.about_me import read_about_me, student_information

    query = AsyncMock(
        return_value={
            "schema_version": "dt.about_me.v1",
            "address": "合成称呼QZ",
            "free_text": "",
        }
    )
    monkeypatch.setattr(pipe, "_bridge_port", lambda: SimpleNamespace(about_me=query))
    contract = {"_about_me": asyncio.run(read_about_me(pipe))}
    query.assert_awaited_once_with()
    assert "<address>合成称呼QZ</address>" in student_information(contract, pipe.valves.runtime_dir)


def test_snapshot_v4_required(http):
    """Only deeptutor.mastery_snapshot.v4 is read; no other version is accepted."""
    snap = snapshot_v4()
    assert not schema_errors(SNAP_V3, "snapshot", snap)
    assert post(http, v9_body(http, deeptutor={"mastery_snapshot": snap})).status_code == 200
    for field in ["learning_objective", "explanation_state", "mastery", "recent_turns"]:
        bad = snapshot_v4()
        del bad["current"][field]
        assert schema_errors(SNAP_V3, "snapshot", bad), f"{field} must be required"
    current = snapshot_v4()["current"]
    cases = {
        "v2": {**snapshot_v4(), "schema": "deeptutor.mastery_snapshot.v2"},
        "tier": {**snapshot_v4(), "tier": "high"},
        "current_as_prerequisite": snapshot_v4(
            prerequisites=[
                {
                    key: current[key]
                    for key in (
                        "kp_id",
                        "name",
                        "learning_objective",
                        "explanation_state",
                        "mastery",
                    )
                }
            ]
        ),
    }
    for label, bad in cases.items():
        lines = events(post(http, v9_body(http, deeptutor={"mastery_snapshot": bad})))
        assert any(e.get("type") == "error" for e in lines), f"{label} must fail the turn"


def test_snapshot_invalid_fails_turn(http):
    bad = snapshot_v4()
    del bad["current"]["mastery"]
    lines = events(post(http, v9_body(http, deeptutor={"mastery_snapshot": bad})))
    assert any(e.get("type") == "error" for e in lines), (
        "an invalid v3 snapshot must take the error path"
    )
    assert not any(e.get("type") == "content" for e in lines), (
        "the turn must not continue with an empty value"
    )


def test_v1_schemas_removed():
    assert not TURN_V1.exists(), "tm.turn_request.v1 must be removed"
    assert not (CONTRACTS / "examples" / "tm.turn_request.v1").exists(), (
        "v1 examples must be removed"
    )
    assert not (CONTRACTS / "tm.turn_request.v3.json").exists(), (
        "tm.turn_request.v3 must be removed"
    )
    assert not list((CONTRACTS / "examples" / "tm.turn_request.v3").glob("*.json")), (
        "v3 examples must be removed"
    )
    assert not (CONTRACTS / "tm.turn_request.v4.json").exists(), (
        "tm.turn_request.v4 must be removed"
    )
    assert not (CONTRACTS / "examples" / "tm.turn_request.v4").exists(), (
        "v4 examples must be removed"
    )
    assert not (CONTRACTS / "tm.turn_request.v5.json").exists(), (
        "tm.turn_request.v5 must be removed"
    )
    assert not (CONTRACTS / "examples" / "tm.turn_request.v5").exists(), (
        "v5 examples must be removed"
    )
    assert TURN_V9.is_file(), "tm.turn_request.v10 must exist"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "export_contracts.py"), "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_contract_examples_validate():
    blueprint_dir = CONTRACTS / "examples" / "tm.blueprint.v2"
    blueprints = sorted(blueprint_dir.glob("*.json"))
    assert blueprints, "at least one tm.blueprint.v2 example is required"
    for path in blueprints:
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert not schema_errors(BLUEPRINT, "blueprint", doc), path.name

    turn_dir = CONTRACTS / "examples" / "tm.turn_request.v10"
    turns = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(turn_dir.glob("*.json"))]
    for doc in turns:
        assert not schema_errors(TURN_V9, "request", doc), doc.get("turn_id")
    empty_card = [t for t in turns if t["style_card"] == EMPTY_CARD]
    filled = [t for t in turns if all(t["style_card"].values())]
    assert empty_card, "an example with an empty style card is required"
    assert filled, "an example with a filled style card is required"
