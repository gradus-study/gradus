"""Reading, checking, filling, changing and showing a teaching plan."""

import json
import pathlib

from plans import assumption, claim, filling, handed_over, item, line, outline, teaching_plan
import pytest

from tm.services.teaching_plan import (
    FILL_SCHEMA,
    OUTLINE_SCHEMA,
    Given,
    NoteLine,
    TurnPlan,
    citation_problems,
    citations,
    cited_materials,
    fill_plan,
    format_problems,
    plan_listing,
    read_plan,
    salvage,
)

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
    assert plan.said().split("\n") == [row["note"] for p in SAMPLE["points"] for row in p["notes"]]


def test_what_is_stored_keeps_the_sentence_and_the_lines_without_their_claims():
    plan = read_plan(teaching_plan(points=[item("1", [line("a", "[material 2]", [TRUE]), line("b", "[line 1]")],
                                                rests_on=["s1"], gist="A")],
                                   student=[assumption("s1", "knows it")], asks="why?"))
    assert plan.stored_points() == {
        "student": [{"id": "s1", "gist": "knows it", "basis": "guess"}],
        "points": [{"id": "1", "gist": "A", "from": ["s1"],
                    "notes": [{"note": "a", "basis": "[material 2]"}, {"note": "b", "basis": "[line 1]"}]}],
        "question": {"id": "q1", "gist": "OUTLINED", "from": [], "notes": [{"note": "why?", "basis": "own knowledge"}]}}


def test_what_is_missing_or_unknown_costs_nothing():
    plan = read_plan({"points": [{"notes": {"note": "one", "run": TRUE}, "from": "s1, 4"}, "two", {"notes": ["a", {"basis": "x"}]}], "reading": "old", "shape": 3})
    assert [(p.id, p.notes, p.rests_on) for p in plan.points] == [
        ("1", (NoteLine("one", "", (TRUE,)),), ("s1", "4")), ("2", (), ()), ("3", (NoteLine("a"), NoteLine("", "x")), ())]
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
    ("[line 1]", 1), ("[material 2]; made up", 0),
])
def test_a_citation_has_to_be_of_something_that_is_there(basis, missing):
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("2", "b", basis)], student=[assumption("s1", "c")]))
    problems = citation_problems(plan, Given(frozenset({2}), frozenset({"T7"})))
    assert codes(problems) == [("missing_citation", "2")] * missing


@pytest.mark.parametrize("basis, right", [
    ("own knowledge", True), ("Made up.", True), ("made up, [point 1]", True), ("[wiki T7]、[material 2]", True),
    ("“每次多加两块”", True), ('"don\'t know"', True), ("", False), ("guess", False), ("the textbook, chapter 3", False), ("[material two]", False), ("don't rely on 'x", False),
    ("[material 2] says so", True), ("own-knowledge and made-up", True), ("(made up), [line1]", True), ("'I don't know'", True),
    ("[material 2, p. 12]", True), ("[material 2 (p. 12)]; own knowledge", True), ("[material 2] page 12", True),
    # What stands after the number of a label, and brackets that are no label, are not read.
    ("[material two]; own knowledge", True), ("[point estimate], made up", True), ("[point estimate]", False), ("own knowledge [9]", True),
    ("own knowledge, on [0, 1]", True), ("[line 1], n in [1, 5]", True), ("[line 1], x[3] = 1", True), ("[line 1, x[3] = 1]", True),
    ("made up, [3,1,1]", True), ("[line 1 with x=100]", True), ("[material 2, Theorem 3.2]", True), ("[material 2, 图3]", True),
    ("[material 2: " + "a long remark " * 9 + "3]", True), ('own knowledge, "[material 1.9]"', True),
    ("own knowledge [material 1.9]", False), ("own knowledge [material 2nd]", False)])
def test_the_basis_of_a_line_has_a_label(basis, right):
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("2", [line("b"), line("c", basis)])]))
    problems = citation_problems(plan, Given(frozenset({2}), frozenset({"T7"})))
    assert [(p.code, p.place) for p in problems] == ([] if right else [("wrong_label", "2 line 2")])


@pytest.mark.parametrize("basis, read", [
    ("[line 1-3]", [("line", "1"), ("line", "2"), ("line", "3")]),
    ("[material 2]–[material 4]", [("material", "2"), ("material", "3"), ("material", "4")]),
    ("[material 2] to [material 3], [line1]", [("material", "2"), ("material", "3"), ("line", "1")]),
    ("[point s1–s2]", [("point", "s1"), ("point", "s2")]),
    ("[material 2 and 5]", [("material", "2"), ("material", "5")]),
    *((f"[material {text}]", [("material", "1"), ("material", "9")]) for text in (
        "1 9", "1, 9", "1、9", "1; 9", "1 or 9", "1 and 9", "1 plus 9", "1 + 9", "1/9", "1 & 9", "1和9", "1 或 9", "1与9", "1及9",
        "1, material 9", "1 and materials 9", "1, 9, p. 5", "1和9，第5页")),
    ("[materials 9]", [("material", "9")]), ("[Material: 9]", [("material", "9")]), ("[material-9]", [("material", "9")]),
    *((f"[material 2{text}]", [("material", "2")]) for text in (
        ", Theorem 3.2", ", 图3", ", Table 1", ", eq. (3)", ", 定理 3.2", ", example 1", ", p. 12, 13", " (p. 5)", " 第 5 页", ", section 3.2, p5",
        ", 3.2", ", point 1", " - p. 5", ": 3 terms")),
    ("[line 2 with n=3]", [("line", "2")]), ("[line 2, point 1]", [("line", "2")]), ("[line 1 with x=100]", [("line", "1")]),
    ("[line 2, x[3] = 1]", [("line", "2")]), ("[wiki D1 section 3]", [("wiki", "D1")]),
    ('[student s1: "2、2、4"]', [("student", "s1")]), ("[student s1]: “[line 3] 不对”", [("student", "s1")]),
    ("[materials 1]-[materials 3]", [("material", str(n)) for n in (1, 2, 3)]),
    ("[points 1 or p2]", [("point", "1"), ("point", "p2")]), ("[point a-1, 1.2, 3b]", [("point", "a-1"), ("point", "1.2"), ("point", "3b")]),
    ("[material 3-1]", [("material", "3"), ("material", "1")]),
    ("[material 1-999999999]", [("material", "1"), ("material", "999999999")]),
    ("[pointless 3]", []), ("[point estimate, 2]", []), ("x[3] = 1, [3,1,1], [0, 1]", []), ("[material 1.9]", []),
])
def test_the_fixed_forms_of_a_citation_are_read(basis, read):
    assert citations(basis) == read


def test_a_citation_is_of_its_own_kind_and_not_of_the_point_itself():
    plan = read_plan(teaching_plan(points=[item("1", [line("a", "[student 1]"), line("b", "[point s1]"), line("c", "[point 1]")]),
                                           item("2", "d", "[student s1], [point 1]", rests_on=["2"]),
                                           item("3", "e", "[point q1]")],
                                   student=[assumption("s1", "f")], asks="why?"))
    assert [(p.code, p.place) for p in citation_problems(plan, Given())] == [
        ("missing_citation", place) for place in ("1 line 1", "1 line 2", "1 line 3", "2", "3 line 1")]


def test_a_point_may_cite_a_later_one_and_is_told_of_it():
    plan = read_plan(teaching_plan(points=[item("1", "a", "[point 2]"), item("2", "b")]))
    assert citation_problems(plan, Given()) == []
    assert "      note: [point 2] does not come before it" in plan_listing(plan, {}, []).split("\n")


def test_an_empty_line_keeps_its_number_and_is_pointed_out():
    plan = read_plan(teaching_plan(points=[item("1", [line("a"), line(" ", ""), line("c", "[line 1]"), line("", ""), None])]))
    [point] = plan.points
    assert [row.note for row in point.notes] == ["a", "", "c"] and plan.said() == "a\nc"
    [problem] = citation_problems(plan, Given())
    assert (problem.code, problem.place) == ("empty", "1 line 2") and format_problems(plan) == []
    assert [row["note"] for row in plan.stored_points()["points"][0]["notes"]] == ["a", "c"]
    # Lines that say nothing at all fill nothing.
    assert read_plan(teaching_plan(points=[item("1", [line(""), line("")])])).unfilled == ("1",)


def test_an_id_given_by_the_program_was_never_used_before():
    edited = fill_plan(three(), {"items": [{"id": "3", "action": "delete"}, {"action": "add", "notes": [line("new")]}]})
    assert [p.id for p in edited.plan.points] == ["1", "2", "4"]
    again = fill_plan(edited.plan, {"items": [{"action": "add", "notes": [line("newer")]}]}, used=["9"])
    assert again.plan.points[-1].id == "10"


def test_new_words_of_a_line_take_its_old_claims_away():
    before = read_plan(teaching_plan(points=[item("1", [line("a", "made up", [TRUE]), line("b", run=[TRUE]), line("c", run=[TRUE])])]))
    edited = fill_plan(before, {"items": [{"id": "1", "notes": [
        {"line": 1, "note": "A"}, {"line": 2, "note": "B", "run": [TRUE]}, {"line": 3, "note": "c"}]}]})
    assert lines_of(edited.plan) == [("A", "made up", 0), ("B", "own knowledge", 1), ("c", "own knowledge", 1)]
    assert edited.unchecked == ("1 line 1",)
    # Given again in the same call, they are there.
    whole = fill_plan(before, {"items": [{"id": "1", "notes": [{"line": 1, "note": "A"}]}, {"id": "1", "notes": [{"line": 1, "run": [TRUE]}]}]})
    assert whole.unchecked == ()


@pytest.mark.parametrize("written, stored", [
    ("[source 9]", "[material 9]"), ("[Sources 2, 5]", "[material 2, 5]"), ("[source 2, source 5]; made up", "[material 2, material 5]; made up"),
    ("[source 2]–[source 4]", "[material 2]–[material 4]"), ("[source9]", "[material9]"), ("[source: 9, p. 3]", "[material: 9, p. 3]"),
    ("own knowledge of the [source term]", "own knowledge of the [source term]"),
    ("“见 [source 9]”", "“见 [source 9]”"), ("own knowledge, source 9", "own knowledge, source 9"),
])
def test_a_source_is_kept_as_a_material(written, stored):
    plan = read_plan(teaching_plan(points=[item("1", "a", written)], student=[assumption("s1", "b", written)]))
    assert plan.points[0].notes[0].basis == plan.student[0].basis == stored
    edited = fill_plan(plan, {"items": [{"id": "1", "notes": [{"line": 1, "basis": written}]}, {"id": "s1", "basis": written}]}).plan
    assert edited.points[0].notes[0].basis == edited.student[0].basis == stored


def test_a_source_that_is_not_there_is_missing_whatever_it_is_called():
    plan = read_plan(teaching_plan(points=[item("1", "a", "[source 2, source 9]")]))
    [problem] = citation_problems(plan, Given(frozenset({2})))
    assert problem.code == "missing_citation" and problem.message.startswith("[material 9] ")


@pytest.mark.parametrize("written, stored", [
    ("low [source 9]", "low [9]"), ("low [source 6] [Sources 2, 5]", "low [6] [2, 5]"), ("low [material 9]", "low [9]"),
    ("the [source term], a[3]", "the [source term], a[3]"), ("[point 1]", "[point 1]"),
    ("they wrote “见 [source 9]” of it [source 2]", "they wrote “见 [source 9]” of it [2]")])
def test_a_note_cites_a_source_by_its_number(written, stored):
    plan = read_plan(teaching_plan(points=[item("1", written, run=[TRUE])]))
    assert plan.points[0].notes[0].note == stored
    # The same words again are no new words.
    again = fill_plan(plan, {"items": [{"id": "1", "notes": [{"line": 1, "note": written}]}]})
    assert again.plan.points[0].notes[0] == plan.points[0].notes[0]


def test_a_line_may_rest_only_on_one_before_it():
    plan = read_plan(teaching_plan(points=[item("1", [line("a", "[line 1]"), line("b", "[line 1]"), line("c", "[line 1, 9]")])]))
    assert [(p.code, p.place) for p in citation_problems(plan, Given())] == [
        ("missing_citation", "1 line 1"), ("missing_citation", "1 line 3")]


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
    assert "1. OUTLINED  <- 2, s1\n   line 1: a  (basis: own knowledge)\n   note: from names 2, which does not come before it" in plan_listing(plan, {}, [])


# ── filling and changing ──


def test_one_cell_changes_and_the_rest_stays():
    before = read_plan(teaching_plan(points=[item("1", "a", "made up", [TRUE], ["2"]), item("2", "d")]))
    edited = fill_plan(before, {"items": [{"id": "1", "gist": "new"}]})
    first = edited.plan.points[0]
    assert (first.notes, first.gist, first.rests_on) == ((NoteLine("a", "made up", (TRUE,)),), "new", ("2",))
    assert edited.plan.points[1] is before.points[1] and (edited.changed, edited.filled, edited.refused) == (("1",), (), ())


def test_several_places_change_in_one_call():
    edited = fill_plan(three(), {"shape": "a table", "items": [
        {"action": "set", "id": "1", "notes": [line("ONE")]},
        {"action": "add", "id": "", "notes": [line("new")], "after": "1"},
        {"action": "move", "id": "3", "after": ""},
        {"action": "add", "id": "q", "list": "question", "notes": [line("why?")]},
        {"action": "add", "id": "", "list": "student", "notes": [line("knows it")]},
        {"action": "delete", "id": "2"}]})
    plan = edited.plan
    assert [(p.id, p.text) for p in plan.points] == [("3", "three"), ("1", "ONE"), ("4", "new")]
    assert plan.question.id == "q" and (plan.student[0].id, plan.student[0].gist) == ("s1", "knows it") and plan.shape == "a table"
    assert edited.changed == ("1", "4", "3", "q", "s1", "2", "shape") and edited.refused == ()


def test_null_takes_the_shape_and_the_closed_point_away():
    edited = fill_plan(three(shape="a table", point_closed="words"), {"items": [], "shape": None,
                                                                      "point_closed": None})
    assert (edited.plan.shape, edited.plan.point_closed) == (None, None)
    assert edited.changed == ("shape", "point_closed") and edited.refused == ()


def test_null_in_an_edit_is_a_cell_that_was_not_given():
    before = read_plan(teaching_plan(points=[item("1", "a", "made up", [TRUE], ["1"])]))
    nulls = {"action": "set", "id": "1", "gist": None, "basis": None, "from": None, "list": None, "after": None}
    edited = fill_plan(before, {"items": [{**nulls, "notes": [{"line": None, "note": "ONE", "basis": None, "run": None}]}],
                                "handoff": None})
    [point] = edited.plan.points
    assert (point.notes, point.rests_on) == ((NoteLine("ONE"),), ("1",))
    assert (edited.changed, edited.refused, edited.plan.handoff) == (("1",), (), "none")
    assert "is given nothing to fill or change" in fill_plan(before, {"items": [{**nulls, "notes": None}]}).refused[0]
    [point] = fill_plan(before, {"items": [{"action": "set", "id": "1", "notes": [], "from": []}]}).plan.points
    assert (point.notes, point.rests_on) == ((), ())


def lines_of(plan):
    return [(row.note, row.basis, len(row.run)) for row in plan.points[0].notes]


def test_a_line_with_its_number_changes_alone_and_keeps_what_it_was_not_given():
    before = read_plan(teaching_plan(points=[item("1", [line("a", "made up", [TRUE]), line("b", "[line 1]", [TRUE])])]))
    edited = fill_plan(before, {"items": [{"id": "1", "notes": [
        {"line": 2, "note": "B", "run": [TRUE]}, {"line": "1", "run": []}, {"line": 3, "note": "c", "basis": "[line 2]", "run": [TRUE]}]}]})
    assert lines_of(edited.plan) == [("a", "made up", 0), ("B", "[line 1]", 1), ("c", "[line 2]", 1)]
    assert (edited.changed, edited.filled, edited.refused) == (("1",), ("1",), ())
    # Only a changed basis or claim is no new filling.
    assert fill_plan(before, {"items": [{"id": "1", "notes": [{"line": 1, "basis": "[point 1]"}]}]}).filled == ()


@pytest.mark.parametrize("rows, reason", [
    ([{"line": 4, "note": "x"}], "1 has 2 lines: line 4 is not one of them"),
    ([{"line": 0, "note": "x"}], "line 0 is not one of them"),
    ([{"line": 3, "basis": "made up"}], "line 3 is new and has no note"),
    ([{"line": 1, "note": "x"}, {"note": "y"}], "notes with line and notes without"),
])
def test_a_line_that_cannot_be_changed_leaves_the_item_as_it_was(rows, reason):
    before = read_plan(teaching_plan(points=[item("1", [line("a"), line("b")])]))
    edited = fill_plan(before, {"items": [{"id": "1", "gist": "new", "notes": rows}]})
    assert edited.plan == before and reason in edited.refused[0] and edited.refused_ids == ("1",)


@pytest.mark.parametrize("edit", [
    {"notes": [line("B")]},
    {"notes": [{"line": 2, "note": "B"}]},
    {"notes": [line("A"), line("B")]},
    {"notes": [{"line": 1, "note": "A"}, line("B")]},
    {"gist": "new"},
])
def test_a_line_number_beside_the_id_refuses_the_entry_and_the_item_stays_as_it_was(edit):
    before = read_plan(teaching_plan(points=[item("1", [line("a", run=[TRUE]), line("b"), line("c")])]))
    edited = fill_plan(before, {"items": [{"id": "1", "line": 2, **edit}]})
    assert edited.plan == before and edited.refused_ids == ("1",)
    assert edited.refused == ("entry 1: 1 has line beside its notes: give line in each line of notes to change these "
                              "lines, or in none to write all the notes again",)


@pytest.mark.parametrize("edit, reason", [
    ({"notes": [line("B")], "lines": 2},
     "entry 1: 1 has lines, which an item does not have. An item has only id, notes, gist, basis, from, action, list, "
     "after"),
    ({"note": "B", "run": []},
     "entry 1: 1 has note, run, which an item does not have; note, basis and run stand in a line of its notes. An item has "
     "only id, notes, gist, basis, from, action, list, after"),
    ({"notes": [{"line": 2, "note": "B", "source": "[material 1]"}]},
     "entry 1: 1 has source in a line of its notes, which a line does not have. A line has only note, basis, run, "
     "line"),
])
def test_a_field_the_entry_does_not_have_refuses_it_and_names_the_field_and_those_it_may_have(edit, reason):
    before = read_plan(teaching_plan(points=[item("1", [line("a"), line("b")])]))
    edited = fill_plan(before, {"items": [{"id": "1", **edit}]})
    assert edited.plan == before and edited.refused == (reason,) and edited.refused_ids == ("1",)


def test_a_field_that_is_null_counts_as_not_given():
    before = read_plan(teaching_plan(points=[item("1", [line("a"), line("b")])]))
    edited = fill_plan(before, {"items": [{"id": "1", "line": None, "lines": None,
                                           "notes": [{"line": 2, "note": "B", "source": None}]}]})
    assert edited.refused == () and [row.note for row in edited.plan.points[0].notes] == ["a", "B"]


def test_deleting_an_item_says_who_still_follows_from_it():
    plan = fill_plan(three(), {"items": [{"action": "delete", "id": "1"}]}).plan
    problems = citation_problems(plan, Given())
    assert codes(problems) == [("missing_citation", "2"), ("missing_citation", "3")]
    assert all("from: 1 is not in this plan" in problem.message for problem in problems)


@pytest.mark.parametrize("edit, reason", [
    ({"action": "set", "id": "9", "notes": [line("x")]}, "no item has the id 9"),
    ({"action": "set", "id": "1"}, "is given nothing to fill or change"),
    ({"id": "1", "basis": "made up", "run": [TRUE]}, "basis and run stand in a line of its notes"),
    ({"action": "rename", "id": "1"}, "action must be"),
    ({"action": "add", "id": "2", "notes": [line("x")]}, "2 is in use"),
    ({"action": "add", "id": "7", "notes": [line("x")], "list": "notes"}, "list must be"),
    ({"action": "add", "id": "7", "notes": [line("x")], "list": "question"}, "there is a question already"),
    ({"action": "move", "id": "1", "after": "q1"}, "not in the same list"),
    ({"action": "move", "id": "1", "after": "1"}, "after itself"),
    ("delete 1", "must be an object"),
])
def test_an_edit_that_cannot_be_made_is_named_and_the_others_stand(edit, reason):
    before = three(asks="why?")
    edited = fill_plan(before, {"items": [edit, {"action": "set", "id": "3", "notes": [line("THREE")]}]})
    (refused,) = edited.refused
    assert refused.startswith("entry 1: ") and reason in refused
    assert [p.text for p in edited.plan.points] == ["one", "two", "THREE"]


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
    assert [(p.id, p.text) for p in whole.points] == [("1", "a"), ("3", "b")] and whole.question is None
    assert salvage(read_plan(teaching_plan([]))) is None


def test_a_point_that_was_not_filled_says_its_gist_and_is_stored_without_notes():
    plan = read_plan(teaching_plan(points=[item("1", "a"), item("2", "", rests_on=["1"], gist="so b")]))
    whole = salvage(plan)
    assert whole.said() == "a\nso b" and [p.stand_in for p in whole.points] == [False, True]
    assert whole.stored_points()["points"][1] == {
        "id": "2", "gist": "so b", "from": ["1"], "notes": []}


def test_the_points_resting_on_a_changed_one_are_found_through_others():
    plan = read_plan(teaching_plan(points=[item("1", "a", rests_on=["3"]), item("2", "b", rests_on=["1"]),
                                           item("3", "c", rests_on=["2"]), item("4", "d")], asks="why?"))
    assert plan.resting_on("1") == {"2": "", "3": "2"} and plan.resting_on("4") == {}


def test_the_listing_shows_every_item_once_with_its_results_beside_the_line():
    plan = read_plan(teaching_plan(points=[item("1", [line("a", "[material 9]", [claim("x", "x", x="real")]),
                                                      line("|b|\n|c|", "made up", [TRUE])], rests_on=["s1"], gist="g")],
                                   student=[assumption("s1", "knows it")], asks="why?", shape="a table"))
    problems = citation_problems(plan, Given())
    assert plan_listing(plan, {"1": ["holds", "cannot tell"]}, problems).split("\n") == [
        "student:", "s1. knows it", "   basis: guess",
        "points:", "1. g  <- s1", "   line 1: a  (basis: [material 9])",
        "      run 1: x = x  (x: real) -> holds", "      PROBLEM: [material 9] is not a source you were given this turn",
        "   line 2: |b|", "      |c|  (basis: made up)", "      run 1: 1 = 1 -> cannot tell",
        "question:", "q1. OUTLINED", "   line 1: why?  (basis: own knowledge)", "shape: a table"]


def test_the_schemas_say_what_the_reader_accepts():
    assert set(OUTLINE_SCHEMA["properties"]) == set(TurnPlan.__dataclass_fields__)
    point = OUTLINE_SCHEMA["properties"]["points"]["items"]
    assert point["required"] == list(point["properties"]) == ["id", "gist", "from"]
    question = OUTLINE_SCHEMA["properties"]["question"]["anyOf"][1]
    assert question["required"] == list(question["properties"]) == ["id", "gist", "from"]
    cells = FILL_SCHEMA["properties"]["items"]["items"]["properties"]
    assert set(cells) == {"id", "notes", "gist", "basis", "from", "action", "list", "after"}
    row = cells["notes"]["items"]
    assert row["required"] == ["note", "basis", "run"] and set(row["properties"]) == {"note", "basis", "run", "line"}
