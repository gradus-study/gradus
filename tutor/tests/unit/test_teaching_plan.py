"""Reading, checking, editing and showing a teaching plan."""

import json
import pathlib

import pytest
from plans import claim, handed_over, item, teaching_plan

from tm.services.teaching_plan import (EDIT_SCHEMA, PLAN_SCHEMA, Given, TurnPlan, citation_problems, citations,
                                       cited_materials, edit_plan, format_problems, plan_listing, read_plan,
                                       salvage)

SAMPLE = json.loads((pathlib.Path(__file__).parents[1] / "fixtures/teaching_plans/laplace-sigma.json")
                    .read_text(encoding="utf-8"))
TRUE = claim("1", "1")


def three(**fields):
    return read_plan(teaching_plan(points=[item("1", "one"), item("2", "two", "from [point 1]"),
                                           item("3", "three", "from [point 1, 2]")], **fields))


def codes(problems):
    return [(problem.code, problem.where) for problem in problems]


def test_a_worked_plan_is_read_whole_and_stored_as_it_was_written():
    plan = read_plan(SAMPLE)
    assert format_problems(plan) == [] and citation_problems(plan, Given()) == []
    assert plan.stored_points() == {name: SAMPLE[name] for name in ("student", "points", "question")}
    assert plan.said().split("\n") == [p["say"] for p in SAMPLE["points"]] + (
        [SAMPLE["question"]["say"]] if SAMPLE["question"] else [])


def test_what_is_missing_or_unknown_costs_nothing():
    plan = read_plan({"points": [{"say": "one", "check": "ask"}, "two"], "reading": "old", "shape": 3})
    assert [(p.id, p.say, p.judge) for p in plan.points] == [("1", "one", "ask"), ("2", "two", "")]
    assert (plan.shape, plan.point_closed, plan.handoff, plan.question) == (None, None, "none", None)


@pytest.mark.parametrize("raw, where", [([], "(root)"), ({"points": "one"}, "points"),
                                        ({"student": {"id": "s1"}}, "student")])
def test_what_is_no_plan_is_said_to_be_none(raw, where):
    (problem,) = read_plan(raw)
    assert problem.where == where


@pytest.mark.parametrize("raw, found", [
    (teaching_plan([]), [("empty", "points")]),
    (teaching_plan(points=[item("1", "  ")]), [("empty_say", "1")]),
    (teaching_plan(points=[item("1", "a", judge=" ")]), [("empty_check", "1")]),
    (teaching_plan(points=[item("1", "a"), item("1", "b")]), [("repeated_id", "1")]),
    (teaching_plan(points=[item("1", "a")], student=[item("1", "b")]), [("repeated_id", "1")]),
    (teaching_plan(points=[item("1", "a", run=[TRUE], judge="")]), []),
    (teaching_plan([], asks="why?"), []),
    (handed_over(), []),
])
def test_the_form_is_unusable_only_without_words_without_a_check_or_with_an_id_twice(raw, found):
    assert codes(format_problems(read_plan(raw))) == found


def test_citations_are_read_only_in_their_own_form():
    text = "据教材第 3 章 [1]；[material 1, 2]、[Wiki t7]，[point estimate]，[student s1]"
    assert citations(text) == [("material", "1"), ("material", "2"), ("wiki", "t7"), ("student", "s1")]


@pytest.mark.parametrize("basis, missing", [
    ("[material 2]", 0), ("[material 3]", 1), ("[material 2, 3]", 1), ("[wiki T7]", 0), ("[wiki t7]", 0),
    ("[wiki D2]", 1), ("[point 1]", 0), ("[point 9]", 1), ("[student s1]", 0), ("[student s2]", 1),
    ("根据教材《信号与系统》", 0), ("", 0),
])
def test_a_citation_has_to_be_of_something_that_is_there(basis, missing):
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("2", "b", basis)], student=[item("s1", "c")]))
    problems = citation_problems(plan, Given(frozenset({2}), frozenset({"T7"})))
    assert codes(problems) == [("missing_citation", "2")] * missing


def test_a_turn_that_is_handed_over_is_not_checked():
    plan = read_plan({**handed_over("看看进度"), "points": [item("1", "a", "[material 9]")]})
    assert citation_problems(plan, Given()) == [] and plan.handoff_request == "看看进度"


def test_sources_cited_as_a_basis_are_listed_for_the_writers_budget():
    plan = read_plan(teaching_plan(points=[item("1", "a", "[material 4]"), item("2", "b", "[material 2, 4]")]))
    assert cited_materials(plan) == (4, 2)


def test_only_the_filling_of_judge_counts_never_its_words():
    for words in ("无", "none", "this could be calculated: 1+1=2"):
        assert format_problems(read_plan(teaching_plan(points=[item("1", "x = x", judge=words)]))) == []


# ── editing ──


def test_one_cell_changes_and_the_rest_stays():
    before = read_plan(teaching_plan(points=[item("1", "a", "b", [TRUE], "c"), item("2", "d")]))
    edited = edit_plan(before, {"edits": [{"action": "set", "id": "1", "check": {"judge": "new"}}]})
    first = edited.plan.points[0]
    assert (first.say, first.basis, first.run, first.judge) == ("a", "b", (TRUE,), "new")
    assert edited.plan.points[1] is before.points[1] and (edited.changed, edited.refused) == (("1",), ())


def test_several_places_change_in_one_call():
    edited = edit_plan(three(), {"shape": "a table", "edits": [
        {"action": "set", "id": "1", "say": "ONE"},
        {"action": "add", "id": "", "say": "new", "check": {"run": [], "judge": "j"}, "after": "1"},
        {"action": "move", "id": "3", "after": ""},
        {"action": "add", "id": "q", "list": "question", "say": "why?", "check": {"run": [], "judge": "j"}},
        {"action": "add", "id": "", "list": "student", "say": "knows it", "check": {"run": [], "judge": "j"}},
        {"action": "delete", "id": "2"}]})
    plan = edited.plan
    assert [(p.id, p.say) for p in plan.points] == [("3", "three"), ("1", "ONE"), ("4", "new")]
    assert plan.question.id == "q" and plan.student[0].id == "s1" and plan.shape == "a table"
    assert edited.changed == ("1", "4", "3", "q", "s1", "2", "shape") and edited.refused == ()


def test_null_takes_the_shape_and_the_closed_point_away():
    edited = edit_plan(three(shape="a table", point_closed="words"), {"edits": [], "shape": None,
                                                                      "point_closed": None})
    assert (edited.plan.shape, edited.plan.point_closed) == (None, None)
    assert edited.changed == ("shape", "point_closed") and edited.refused == ()


def test_null_in_an_edit_is_a_cell_that_was_not_given():
    before = read_plan(teaching_plan(points=[item("1", "a", "b", [TRUE], "c")]))
    nulls = {"action": "set", "id": "1", "basis": None, "check": {"run": None, "judge": None}, "list": None, "after": None}
    edited = edit_plan(before, {"edits": [{**nulls, "say": "ONE"}], "handoff": None})
    [point] = edited.plan.points
    assert (point.say, point.basis, point.run, point.judge) == ("ONE", "b", (TRUE,), "c")
    assert (edited.changed, edited.refused, edited.plan.handoff) == (("1",), (), "none")
    assert "gives no say, basis or check" in edit_plan(before, {"edits": [nulls]}).refused[0]
    [point] = edit_plan(before, {"edits": [{"action": "set", "id": "1", "basis": "", "check": {"run": []}}]}).plan.points
    assert (point.basis, point.run, point.judge) == ("", (), "c")


def test_deleting_an_item_says_who_still_cites_it():
    plan = edit_plan(three(), {"edits": [{"action": "delete", "id": "1"}]}).plan
    problems = citation_problems(plan, Given())
    assert codes(problems) == [("missing_citation", "2"), ("missing_citation", "3")]
    assert all("[point 1] is not in this plan" in problem.message for problem in problems)


@pytest.mark.parametrize("edit, reason", [
    ({"action": "set", "id": "9", "say": "x"}, "no item has the id 9"),
    ({"action": "set", "id": "1"}, "gives no say, basis or check"),
    ({"action": "rename", "id": "1"}, "action must be"),
    ({"action": "add", "id": "2", "say": "x"}, "2 is in use"),
    ({"action": "add", "id": "7", "say": "x", "list": "notes"}, "list must be"),
    ({"action": "add", "id": "7", "say": "x", "list": "question"}, "there is a question already"),
    ({"action": "move", "id": "1", "after": "q1"}, "not in the same list"),
    ({"action": "move", "id": "1", "after": "1"}, "after itself"),
    ("delete 1", "must be an object"),
])
def test_an_edit_that_cannot_be_made_is_named_and_the_others_stand(edit, reason):
    before = three(asks="why?")
    edited = edit_plan(before, {"edits": [edit, {"action": "set", "id": "3", "say": "THREE"}]})
    (refused,) = edited.refused
    assert refused.startswith("edit 1: ") and reason in refused
    assert [p.say for p in edited.plan.points] == ["one", "two", "THREE"]


@pytest.mark.parametrize("raw", [{}, {"edits": []}, [], {"edits": "1"}])
def test_an_edit_of_nothing_says_so(raw):
    edited = edit_plan(three(), raw)
    assert edited.plan == three() and edited.refused == ("edits: nothing to change was given",)


def test_an_id_that_is_there_twice_cannot_be_edited():
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("1", "b")]))
    assert "2 items" in edit_plan(plan, {"edits": [{"action": "delete", "id": "1"}]}).refused[0]


# ── using and showing ──


def test_what_can_be_used_of_a_badly_formed_plan_is_kept():
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("1", "b"), item("2", "")]))
    whole = salvage(plan)
    assert [(p.id, p.say) for p in whole.points] == [("1", "a"), ("3", "b")] and whole.question is None
    assert salvage(read_plan(teaching_plan([]))) is None


def test_the_listing_shows_every_item_once_with_its_results_beside_it():
    plan = read_plan(teaching_plan(points=[item("1", "a", "[material 9]", [claim("x", "x", x="real")], "j")],
                                   asks="why?", shape="a table"))
    problems = citation_problems(plan, Given())
    assert plan_listing(plan, {"1": ["holds"]}, problems).split("\n") == [
        "points:", "1. a", "   basis: [material 9]", "   run 1: x = x  (x: real) -> holds", "   judge: j",
        "   PROBLEM: [material 9] is not a source you were given this turn",
        "question:", "q1. why?", "   judge: Compare with the definition.", "shape: a table"]


def test_the_schemas_say_what_the_reader_accepts():
    assert set(PLAN_SCHEMA["properties"]) == set(TurnPlan.__dataclass_fields__)
    cells = PLAN_SCHEMA["properties"]["points"]["items"]["properties"]
    assert set(cells) == {"id", "say", "basis", "check"}
    assert set(cells) <= set(EDIT_SCHEMA["properties"]["edits"]["items"]["properties"])
    assert PLAN_SCHEMA["properties"]["points"]["items"]["properties"]["check"]["required"] == ["run", "judge"]
