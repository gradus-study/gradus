"""The planner writes who the student is first, then what is left to them, then the points, also when the names of
the schema are sorted on the way to it."""

import json

from jsonschema import Draft202012Validator
from plans import as_written, assumption, claim, filling, item, outline, teaching_plan
import pytest
from test_dialogue_focus import course
from test_plan_loop import loop, reply, told

from tm.infra.model_json import read_arguments
from tm.services import dialogue_planner as dp
from tm.services.plan_drafting import FILL, OUTLINE, SUBMIT
from tm.services.teaching_plan import FILL_SCHEMA, NAMES_WRITTEN, OUTLINE_SCHEMA, schema_to_write

PLAN = teaching_plan(points=[item("1", "one", run=[claim("x", "x", x="real")], rests_on=["s1"]), item("2", "two")],
                     student=[assumption("s1", "asks why")], question=item("q1", "what"))


def parameters(definition, protocol, points=None):
    tool = definition(protocol, points, may_hand_off=True)
    return (tool["function"] if protocol == "chat" else tool)["parameters"]


@pytest.mark.parametrize("sort", [False, True])
@pytest.mark.parametrize("points", [None, course()], ids=["no course", "course"])
@pytest.mark.parametrize("protocol", ["chat", "responses"])
def test_the_order_to_write_in_holds_whether_or_not_the_schema_is_sorted(protocol, points, sort):
    outlined, filled = (json.loads(json.dumps(parameters(definition, protocol, points), sort_keys=sort))
                        for definition in (dp.outline_tool_definition, dp.fill_tool_definition))
    names = [NAMES_WRITTEN.get(name, name) for name in outlined["properties"]]
    assert names[:3] == ["student", "question", "points"]
    assert set(names) == {*OUTLINE_SCHEMA["properties"], *(["turn_focus"] if points else [])}
    line = filled["properties"]["items"]["items"]["properties"]["notes"]["items"]
    assert [NAMES_WRITTEN.get(name, name) for name in line["properties"]] == ["note", "basis", "run", "line"]
    for schema in (outlined, line):
        assert set(schema["required"]) <= set(schema["properties"])


def test_what_the_planner_is_shown_as_an_example_fits_its_schema():
    schema = schema_to_write(FILL_SCHEMA)
    notes = schema["properties"]["items"]["items"]["properties"]["notes"]
    text = notes["description"][notes["description"].index('{"'):].removesuffix(".")
    example = json.loads(f"[{text}]")
    assert len(example) == 3 and not list(Draft202012Validator(notes).iter_errors(example))
    Draft202012Validator(schema).validate(as_written(filling(PLAN)))
    Draft202012Validator(schema_to_write(OUTLINE_SCHEMA)).validate(as_written(outline(PLAN)))


@pytest.mark.parametrize("schema, plain", [(OUTLINE_SCHEMA, outline(PLAN)), (FILL_SCHEMA, filling(PLAN))])
def test_both_names_are_read_as_the_plan_has_them(schema, plain):
    written = json.dumps(as_written(plain))
    assert written != json.dumps(plain)
    for raw in (written, json.dumps(plain), json.dumps({"arguments": written})):
        assert read_arguments(raw, schema, NAMES_WRITTEN).value == plain


def test_brackets_missing_at_the_end_are_added_under_these_names_too():
    for schema, plain in ((OUTLINE_SCHEMA, {**outline(PLAN), "question": None}), (FILL_SCHEMA, filling(PLAN))):
        whole = as_written(plain)
        last = "c_points" if schema is OUTLINE_SCHEMA else "items"
        raw = json.dumps({**{name: cell for name, cell in whole.items() if name != last}, last: whole[last]})
        assert read_arguments(raw[:-1], schema, NAMES_WRITTEN).value == plain


def test_a_misplaced_field_is_shown_as_it_was_written():
    raw = '{"items": [{"id": "1", "notes": [{"a_note": "a", "c_run": [{"lhs": "1", "op": "=", "rhs": "1", "vars": {}, "b_basis": ""}]}]}'
    assert '>>>"b_basis"' in read_arguments(raw, FILL_SCHEMA, NAMES_WRITTEN).problem


def test_an_empty_field_beside_the_same_one_does_not_replace_it():
    assert read_arguments('{"a_student": ["x"], "student": []}', None, NAMES_WRITTEN).value == {"student": ["x"]}
    assert read_arguments('{"student": null, "a_student": ["x"]}', None, NAMES_WRITTEN).value == {"student": ["x"]}


def test_a_variable_of_a_claim_keeps_its_name():
    fill = {"items": [{"id": "1", "notes": [{"note": "n", "basis": "made up", "run": [claim("a_note", "a_note", a_note="real")]}]}]}
    assert read_arguments(json.dumps(fill), FILL_SCHEMA, NAMES_WRITTEN).value == fill


@pytest.mark.parametrize("rename", [as_written, lambda plain: plain], ids=["as given", "plain"])
@pytest.mark.parametrize("model", ["resp", "chat"])
def test_the_loop_reads_them_and_sends_its_calls_back_unchanged(model, rename):
    first = reply((OUTLINE, rename(outline(PLAN))), model=model)
    result, gateway = loop([first, reply((FILL, rename(filling(PLAN))), (SUBMIT, {}), model=model)], model=model)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == ""
    assert result.plan.stored_points() == loop([reply((OUTLINE, PLAN), (SUBMIT, {}))])[0].plan.stored_points()
    assert list(result.raw) == [[outline(PLAN)], [filling(PLAN), {}]]
    sent = first[0]["output"] if model == "resp" else [first[0]]
    conversation = gateway.calls[1][1][3]
    assert all(row in conversation for row in sent)
    assert told(gateway)[0].startswith("Outline. To fill, in English: 1, 2, q1.")
