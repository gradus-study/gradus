"""Reading, checking, filling, changing and showing a teaching plan."""

import json
import pathlib

import pytest
from plans import assumption, claim, filling, handed_over, item, outline, teaching_plan

from tm.services.teaching_plan import (FILL_SCHEMA, OUTLINE_SCHEMA, STAND_IN_BASIS, Given, TurnPlan,
                                       citation_problems, citations, cited_materials, fill_plan, format_problems,
                                       plan_listing, read_plan, salvage)

SAMPLE = json.loads((pathlib.Path(__file__).parents[1] / "fixtures/teaching_plans/laplace-sigma.json")
                    .read_text(encoding="utf-8"))
TRUE = claim("1", "1")


def three(**fields):
    return read_plan(teaching_plan(points=[item("1", "one"), item("2", "two", rests_on=["1"]),
                                           item("3", "three", rests_on=["1", "2"])], **fields))


def codes(problems):
    return [(problem.code, problem.where) for problem in problems]


def test_a_worked_plan_outlined_and_then_filled_is_the_plan_written_whole():
    plan = read_plan(SAMPLE)
    assert format_problems(plan) == [] and citation_problems(plan, Given()) == []
    bare = read_plan(outline(SAMPLE))
    assert bare.unfilled == tuple(p["id"] for p in SAMPLE["points"])
    filled = fill_plan(bare, filling(SAMPLE))
    assert filled.plan == plan and filled.filled == bare.unfilled and filled.refused == ()
    assert plan.said().split("\n") == [p["notes"] for p in SAMPLE["points"]]


def test_what_is_stored_keeps_the_contract_and_says_what_a_point_rests_on():
    plan = read_plan(teaching_plan(
        points=[item("1", "a", "[material 2]", [TRUE], ["s1"]), item("2", "b", "[point 1], made up", rests_on=["1", "s1"])],
        student=[assumption("s1", "knows it")]))
    assert plan.stored_points() == {
        "student": [{"id": "s1", "say": "knows it", "basis": "guess", "check": {"run": [], "judge": ""}}],
        "points": [{"id": "1", "say": "a", "basis": "[student s1] [material 2]", "check": {"run": [TRUE], "judge": ""}},
                   {"id": "2", "say": "b", "basis": "[student s1] [point 1], made up", "check": {"run": [], "judge": ""}}],
        "question": None}


def test_what_is_missing_or_unknown_costs_nothing():
    plan = read_plan({"points": [{"notes": "one", "run": TRUE, "from": "s1, 4"}, "two"], "reading": "old", "shape": 3})
    assert [(p.id, p.notes, p.run, p.rests_on) for p in plan.points] == [
        ("1", "one", (TRUE,), ("s1", "4")), ("2", "", (), ())]
    assert plan.points[1].gist == "two"
    assert (plan.shape, plan.point_closed, plan.handoff, plan.question) == (None, None, "none", None)


@pytest.mark.parametrize("raw, where", [([], "(root)"), ({"points": "one"}, "points"),
                                        ({"student": {"id": "s1"}}, "student")])
def test_what_is_no_plan_is_said_to_be_none(raw, where):
    (problem,) = read_plan(raw)
    assert problem.where == where


@pytest.mark.parametrize("raw, found", [
    (teaching_plan([]), [("empty", "points")]),
    (teaching_plan(points=[item("1", "  ")]), [("not_filled", "1")]),
    (teaching_plan("a", student=[assumption("s1", " ")]), [("empty", "s1")]),
    (outline(teaching_plan("a", asks="why?")), [("not_filled", "1"), ("not_filled", "q1")]),
    (teaching_plan(points=[item("1", "a"), item("1", "b")]), [("repeated_id", "1")]),
    (teaching_plan(points=[item("1", "a")], student=[assumption("1", "b")]), [("repeated_id", "1")]),
    (teaching_plan([], asks="why?"), []),
    (handed_over(), []),
])
def test_the_form_is_unusable_only_when_unfilled_or_empty_or_with_an_id_twice(raw, found):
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
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("2", "b", basis)], student=[assumption("s1", "c")]))
    problems = citation_problems(plan, Given(frozenset({2}), frozenset({"T7"})))
    assert codes(problems) == [("missing_citation", "2")] * missing


def test_a_turn_that_is_handed_over_is_not_checked():
    plan = read_plan({**handed_over("看看进度"), "points": [item("1", "a", "[material 9]")]})
    assert citation_problems(plan, Given()) == [] and plan.handoff_request == "看看进度"


def test_sources_cited_as_a_basis_are_listed_for_the_writers_budget():
    plan = read_plan(teaching_plan(points=[item("1", "a", "[material 4]"), item("2", "b", "[material 2, 4]")]))
    assert cited_materials(plan) == (4, 2)


def test_what_a_point_follows_from_has_to_be_in_the_plan():
    plan = read_plan(teaching_plan(points=[item("1", "a", rests_on=["2", "s1"]), item("2", "b", rests_on=["7"])],
                                   student=[assumption("s1", "c")]))
    (problem,) = citation_problems(plan, Given())
    assert (problem.code, problem.where) == ("missing_citation", "2") and "from: 7 is not in this plan" in problem.message
    # An item named before it comes is pointed out and refuses nothing.
    assert "1. OUTLINED  <- 2, s1\n   notes: a\n   note: from names 2, which does not come before it" in plan_listing(plan, {}, [])


# ── filling and changing ──


def test_one_cell_changes_and_the_rest_stays():
    before = read_plan(teaching_plan(points=[item("1", "a", "b", [TRUE], ["2"]), item("2", "d")]))
    edited = fill_plan(before, {"items": [{"id": "1", "gist": "new"}]})
    first = edited.plan.points[0]
    assert (first.notes, first.basis, first.run, first.gist, first.rests_on) == ("a", "b", (TRUE,), "new", ("2",))
    assert edited.plan.points[1] is before.points[1] and (edited.changed, edited.filled, edited.refused) == (("1",), (), ())


def test_several_places_change_in_one_call():
    edited = fill_plan(three(), {"shape": "a table", "items": [
        {"action": "set", "id": "1", "notes": "ONE"},
        {"action": "add", "id": "", "notes": "new", "after": "1"},
        {"action": "move", "id": "3", "after": ""},
        {"action": "add", "id": "q", "list": "question", "notes": "why?"},
        {"action": "add", "id": "", "list": "student", "notes": "knows it"},
        {"action": "delete", "id": "2"}]})
    plan = edited.plan
    assert [(p.id, p.notes) for p in plan.points] == [("3", "three"), ("1", "ONE"), ("4", "new")]
    assert plan.question.id == "q" and (plan.student[0].id, plan.student[0].gist) == ("s1", "knows it") and plan.shape == "a table"
    assert edited.changed == ("1", "4", "3", "q", "s1", "2", "shape") and edited.refused == ()


def test_null_takes_the_shape_and_the_closed_point_away():
    edited = fill_plan(three(shape="a table", point_closed="words"), {"items": [], "shape": None,
                                                                      "point_closed": None})
    assert (edited.plan.shape, edited.plan.point_closed) == (None, None)
    assert edited.changed == ("shape", "point_closed") and edited.refused == ()


def test_null_in_an_edit_is_a_cell_that_was_not_given():
    before = read_plan(teaching_plan(points=[item("1", "a", "b", [TRUE], ["1"])]))
    nulls = {"action": "set", "id": "1", "basis": None, "run": None, "gist": None, "from": None,
             "list": None, "after": None}
    edited = fill_plan(before, {"items": [{**nulls, "notes": "ONE"}], "handoff": None})
    [point] = edited.plan.points
    assert (point.notes, point.basis, point.run, point.rests_on) == ("ONE", "b", (TRUE,), ("1",))
    assert (edited.changed, edited.refused, edited.plan.handoff) == (("1",), (), "none")
    assert "is given nothing to fill or change" in fill_plan(before, {"items": [nulls]}).refused[0]
    [point] = fill_plan(before, {"items": [{"action": "set", "id": "1", "basis": "", "run": [], "from": []}]}).plan.points
    assert (point.basis, point.run, point.rests_on) == ("", (), ())


def test_deleting_an_item_says_who_still_follows_from_it():
    plan = fill_plan(three(), {"items": [{"action": "delete", "id": "1"}]}).plan
    problems = citation_problems(plan, Given())
    assert codes(problems) == [("missing_citation", "2"), ("missing_citation", "3")]
    assert all("from: 1 is not in this plan" in problem.message for problem in problems)


@pytest.mark.parametrize("edit, reason", [
    ({"action": "set", "id": "9", "notes": "x"}, "no item has the id 9"),
    ({"action": "set", "id": "1"}, "is given nothing to fill or change"),
    ({"action": "rename", "id": "1"}, "action must be"),
    ({"action": "add", "id": "2", "notes": "x"}, "2 is in use"),
    ({"action": "add", "id": "7", "notes": "x", "list": "notes"}, "list must be"),
    ({"action": "add", "id": "7", "notes": "x", "list": "question"}, "there is a question already"),
    ({"action": "move", "id": "1", "after": "q1"}, "not in the same list"),
    ({"action": "move", "id": "1", "after": "1"}, "after itself"),
    ("delete 1", "must be an object"),
])
def test_an_edit_that_cannot_be_made_is_named_and_the_others_stand(edit, reason):
    before = three(asks="why?")
    edited = fill_plan(before, {"items": [edit, {"action": "set", "id": "3", "notes": "THREE"}]})
    (refused,) = edited.refused
    assert refused.startswith("entry 1: ") and reason in refused
    assert [p.notes for p in edited.plan.points] == ["one", "two", "THREE"]


@pytest.mark.parametrize("raw", [{}, {"items": []}, [], {"items": {}}])
def test_an_edit_of_nothing_says_so(raw):
    edited = fill_plan(three(), raw)
    assert edited.plan == three() and edited.refused == ("items: nothing to change was given",)


def test_an_id_that_is_there_twice_cannot_be_edited():
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("1", "b")]))
    assert "2 items" in fill_plan(plan, {"items": [{"action": "delete", "id": "1"}]}).refused[0]


# ── using and showing ──


def test_what_can_be_used_of_a_badly_formed_plan_is_kept():
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("1", "b"), item("2", "", gist="", run=[TRUE])]))
    whole = salvage(plan)
    assert [(p.id, p.notes) for p in whole.points] == [("1", "a"), ("3", "b")] and whole.question is None
    assert salvage(read_plan(teaching_plan([]))) is None


def test_a_point_that_was_not_filled_says_its_gist_and_is_marked():
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("2", "", "[material 1]", [TRUE], ["1"], "so b")]))
    whole = salvage(plan)
    assert whole.said() == "a\nso b" and [p.stand_in for p in whole.points] == [False, True]
    assert whole.stored_points()["points"][1] == {
        "id": "2", "say": "so b", "basis": f"[point 1] [material 1] {STAND_IN_BASIS}", "check": {"run": [], "judge": ""}}


def test_the_points_resting_on_a_changed_one_are_found_through_others():
    plan = read_plan(teaching_plan(points=[item("1", "a", rests_on=["3"]), item("2", "b", rests_on=["1"]),
                                           item("3", "c", rests_on=["2"]), item("4", "d")], asks="why?"))
    assert plan.resting_on("1") == {"2": "", "3": "2"} and plan.resting_on("4") == {}


def test_the_listing_shows_every_item_once_with_its_results_beside_it():
    plan = read_plan(teaching_plan(points=[item("1", "a", "[material 9]", [claim("x", "x", x="real")], ["s1"], "g")],
                                   student=[assumption("s1", "knows it")], asks="why?", shape="a table"))
    problems = citation_problems(plan, Given())
    assert plan_listing(plan, {"1": ["holds"]}, problems).split("\n") == [
        "student:", "s1. knows it", "   basis: guess",
        "points:", "1. g  <- s1", "   notes: a", "   basis: [material 9]", "   run 1: x = x  (x: real) -> holds",
        "   PROBLEM: [material 9] is not a source you were given this turn",
        "question:", "q1. OUTLINED", "   notes: why?", "shape: a table"]


def test_the_schemas_say_what_the_reader_accepts():
    assert set(OUTLINE_SCHEMA["properties"]) == set(TurnPlan.__dataclass_fields__)
    point = OUTLINE_SCHEMA["properties"]["points"]["items"]
    assert point["required"] == list(point["properties"]) == ["id", "gist", "from"]
    cells = FILL_SCHEMA["properties"]["items"]["items"]["properties"]
    assert set(cells) == {"id", "notes", "basis", "run", "gist", "from", "action", "list", "after"}


def test_more_claims_are_run_than_are_kept_for_later_turns():
    claims = [{"lhs": str(n), "op": "=", "rhs": str(n), "vars": {}} for n in range(8)]
    plan = read_plan({"points": [{"id": "1", "notes": "a", "run": claims}]})
    assert list(plan.points[0].run) == claims
    assert plan.stored_points()["points"][0]["check"]["run"] == claims[:4]
