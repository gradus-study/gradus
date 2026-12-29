"""The planner writes, edits and submits its plan: every way the loop goes on and ends."""

import asyncio
import json
from pathlib import Path
import threading

from plans import (
    as_written,
    assumption,
    cells,
    claim,
    filling,
    handed_over,
    item,
    line,
    outline,
    plan_calls,
    teaching_plan,
)
import pytest
from test_dialogue_planner import FakeGateway, run

from tm.services import dialogue_planner as dp
from tm.services import plan_drafting as pd
from tm.services.calculation.types import Evidence, Result
from tm.services.plan_claims import ClaimRunner
from tm.services.plan_drafting import FILL, OUTLINE, SUBMIT
from tm.services.teaching_plan import ENTRIES_FORM, Given

WRONG, RIGHT = claim("x", "x+1", x="real"), claim("x", "x", x="real")
FOUND = {"sources": '<sources><source id="1">fact</source><source id="2" status="omitted"/></sources>'}
SEARCH = (dp.SEARCH_TOOL_NAME, {"content": "The statement of the theorem.", "material": "reference",
                                "criteria": {"content_types": ["定理"], "discipline": None}})


class Engine:
    def __init__(self):
        self.seen = []

    def __call__(self, problem, **_limits):
        encoded = json.dumps(problem)
        self.seen.append(encoded)
        verdict = "不成立" if "x+1" in encoded else "成立"
        return Result(verdict, [Evidence("engine", verdict, "counterexample x=1")])


def reply(*calls, model="resp"):
    rows = [(name, f"c{place}", args if isinstance(args, str) else json.dumps(args))
            for place, (name, args) in enumerate(calls)]
    tool_calls = [{"id": ident, "type": "function", "function": {"name": name, "arguments": args}}
                  for name, ident, args in rows]
    if model == "chat":
        return {"role": "assistant", "content": None, "tool_calls": tool_calls}, None
    return {"output": [{"type": "function_call", "id": "f" + ident, "call_id": ident, "name": name,
                        "arguments": args} for name, ident, args in rows], "tool_calls": tool_calls}, None


def told(gateway, call=-1):
    """What the tools answered in the conversation of one model call, in order."""
    return [row.get("output") or row.get("content") for row in gateway.calls[call][1][3]
            if row.get("type") == "function_call_output" or row.get("role") == "tool"]


def loop(replies, *, model="resp", engine=None, **context):
    gateway = FakeGateway(list(replies))
    checker = dp.CalculationChecker(verify_fn=engine or Engine())
    return run(gateway, model=model, calculation=checker, **context), gateway


def plan(*points, **fields):
    return teaching_plan(points=list(points) or [item("1", "one"), item("2", "two", rests_on=["1"])], **fields)


def set_(id_, **given):
    return FILL, {"items": [{"action": "set", "id": id_, **cells(**given)}]}


def outcomes(result):
    return [(row["action"], row["outcome"]) for row in result.revisions]


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_a_plan_written_and_submitted_together_takes_one_call(model):
    result, gateway = loop([reply((OUTLINE, plan()), (SUBMIT, {}), model=model)], model=model)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == ""
    assert len(gateway.calls) == 1 and gateway.calls[0][2]["parallel_tool_calls"] is True
    assert outcomes(result) == [("outline", "changed"), ("submit", "submitted")]


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_a_wrong_claim_is_named_and_correcting_it_runs_that_claim_alone(model):
    engine = Engine()
    draft = plan(item("1", "one", run=[RIGHT]), item("2", "two", run=[WRONG]))
    fixed = claim("2*x", "x+x", x="real")
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {}), model=model),
                            reply(set_("2", run=[fixed]), (SUBMIT, {}), model=model)],
                           model=model, engine=engine)
    written, refused = told(gateway)
    assert written.startswith("Draft 1. Cannot be submitted yet: 2 line 1.\n")
    assert "x = x+1  (x: real) -> fails (counterexample x=1)" in written
    assert refused == "Not submitted: 2 line 1, as shown with the draft."
    assert result.completed_after == "" and result.plan.points[1].notes[0].run == (fixed,)
    assert len(engine.seen) == 3 and [row["started"] for row in result.claim_runs] == [2, 1]


def test_changing_the_words_of_a_point_runs_no_claim():
    engine = Engine()
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", run=[RIGHT])))), reply(set_("1", notes="ONE"), (SUBMIT, {}))],
                     engine=engine)
    assert result.plan.said() == "ONE" and len(engine.seen) == 1


def test_a_plan_may_be_submitted_in_a_later_reply():
    result, gateway = loop([reply((OUTLINE, plan())), reply((SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 2
    assert told(gateway)[0].startswith("Draft 1. No problem found.")


def test_the_full_text_comes_back_once_for_each_change():
    result, gateway = loop([reply((OUTLINE, plan())),
                            reply(set_("1", notes="CHANGED WORDS")), reply((SUBMIT, {}))])
    assert result.completed_after == "" and "".join(told(gateway)).count("line 1: CHANGED WORDS") == 1


def test_a_citation_of_a_source_that_was_not_given_is_refused_until_it_is_right():
    async def search(_request):
        return FOUND

    # Source 2 was only named, never shown.
    draft = plan(item("1", "one", "[material 1]"), item("2", "two", "[material 2]"), item("3", "three", "[wiki A3]"))
    fix = FILL, {"items": [{"action": "set", "id": "2", **cells(basis="[material 1]")},
                           {"action": "set", "id": "3", **cells(basis="[point 1]"), "from": ["1"]}]}
    result, gateway = loop([reply(SEARCH), reply((OUTLINE, draft), (SUBMIT, {})), reply(fix, (SUBMIT, {})),
                            reply((SUBMIT, {}))],
                           search=search)
    assert "Cannot be submitted yet: 2 line 1, 3 line 1." in told(gateway)[1]
    assert "[material 2] is not a source you were given this turn" in told(gateway)[1]
    assert result.completed_after == "" and result.plan.points[1].notes[0].basis == "[material 1]"


def test_a_source_searched_for_in_the_same_reply_was_not_yet_read():
    async def search(_request):
        return FOUND

    result, gateway = loop([reply(SEARCH, (OUTLINE, plan(item("1", "one", "[material 1]"))), (SUBMIT, {})),
                            reply((SUBMIT, {}))], search=search)
    assert "Not submitted: 1" in told(gateway)[2]
    # Having the result now, the planner may submit the same plan.
    assert result.completed_after == "" and result.plan.points[0].notes[0].basis == "[material 1]"


def test_a_page_that_was_opened_may_be_cited():
    result, _ = loop([reply((dp.PAGE_TOOL_NAME, {"id": "T7"})),
                      reply((OUTLINE, plan(item("1", "one", "[wiki T7]"))), (SUBMIT, {}))])
    assert result.completed_after == ""


def test_deleting_a_point_names_the_one_that_still_cites_it():
    result, gateway = loop([reply((OUTLINE, plan())), reply((FILL, {"items": [{"action": "delete", "id": "1"}]}),
                                                          (SUBMIT, {})), reply(set_("2", **{"from": []}, notes="TWO"), (SUBMIT, {}))])
    assert "Cannot be submitted yet: 2." in told(gateway)[1] and "from: 1 is not in this plan" in told(gateway)[1]
    assert [p.id for p in result.plan.points] == ["2"] and result.completed_after == ""


def test_what_cannot_be_decided_never_refuses_a_plan():
    def unsure(_problem, **_limits):
        return Result("无法判断", [])

    draft = plan(item("1", "one, as chapter 3 of the textbook has it", run=[RIGHT, {"lhs": "x"}]))
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {}))], engine=unsure)
    assert result.completed_after == "" and len(gateway.calls) == 1
    assert result.claim_runs[0]["results"] == {"cannot tell": 1, "not read": 1}


def test_a_change_that_was_not_made_is_not_submitted():
    result, gateway = loop([reply((OUTLINE, plan())), reply(set_("7", notes="x"), (SUBMIT, {})), reply((SUBMIT, {}))])
    edited, submitted = told(gateway)[1:3]
    assert "Not done, entry 1: no item has the id 7;" in edited and submitted.startswith("Not submitted: a change")
    assert result.completed_after == ""


@pytest.mark.parametrize("calls, answer", [
    ([(SUBMIT, {})], "there is no plan yet"), ([set_("1", notes="x")], "no plan to fill"),
    ([(OUTLINE, "{broken")], "Expecting property name enclosed in double quotes"), ([(OUTLINE, {"points": "x"})], "points: must be a list")])
def test_a_call_that_makes_no_plan_says_why_and_the_next_can(calls, answer):
    result, gateway = loop([reply(*calls), reply((OUTLINE, plan()), (SUBMIT, {}))])
    assert answer in told(gateway)[0] and result.completed_after == ""


def test_one_line_is_named_and_put_right_alone():
    engine = Engine()
    draft = plan(item("1", [line("a", run=[RIGHT]), line("b", "from the book"), line("c", "[line 2]", [WRONG])]))
    fixed = FILL, {"items": [{"id": "1", "notes": [{"line": 2, "basis": "[line 1]"}, {"line": 3, "run": [RIGHT]}]}]}
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {})), reply(fixed, (SUBMIT, {}))], engine=engine)
    listed, refused = told(gateway)
    assert "Cannot be submitted yet: 1 line 2, 1 line 3." in listed and refused.startswith("Not submitted: 1 line 2, 1 line 3,")
    assert "   line 2: b  (basis: from the book)\n      PROBLEM: write its basis as labels" in listed
    assert "   line 3: c  (basis: [line 2])\n      run 1: x = x+1  (x: real) -> fails (counterexample x=1)" in listed
    assert result.completed_after == "" and result.plan.said() == "a\nb\nc" and len(engine.seen) == 2
    assert result.revisions[0]["problems"] == {"wrong_label": 1, "claim_fails": 1} and result.revisions[0]["lines"] == 3


BESIDE = ("1 has line beside its notes: give line in each line of notes to change these lines, or in none to write "
          "all the notes again")


def test_lines_numbered_beside_the_id_are_sent_back_and_the_plan_keeps_all_its_lines_until_written_as_told():
    async def search(_request):
        return FOUND

    # Three of six lines cite a source that was not given; the planner then numbers each line it corrects
    # beside the id instead of in the line.
    draft = plan(item("1", [line("a", "[material 9]"), line("b", "[line 1]"), line("c", "[material 9]")]),
                 item("2", [line("d", "[material 9]"), line("e", "[line 1]"), line("f", "[line 2]")]))
    beside = FILL, as_written({"items": [{"id": "1", "line": 1, "notes": [line("A", "[material 1]")]},
                              {"id": "1", "line": 3, "notes": [line("C", "[material 1]")]},
                              {"id": "2", "line": 1, "notes": [line("D", "[material 1]")]}], "submit": True})
    as_told = FILL, as_written({"items": [{"id": "1", "notes": [{**line("A", "[material 1]"), "line": 1},
                                                               {**line("C", "[material 1]"), "line": 3}]},
                                          {"id": "2", "notes": [{**line("D", "[material 1]"), "line": 1}]}],
                                "submit": True})
    result, gateway = loop([reply(SEARCH), reply((OUTLINE, draft), (SUBMIT, {})), reply(beside), reply(as_told)],
                           search=search)
    assert "Cannot be submitted yet: 1 line 1, 1 line 3, 2 line 1." in told(gateway)[1]
    sent_back = told(gateway)[-1]
    assert all(f"Not done, entry {n}: {BESIDE.replace('1', id_, 1)}." in sent_back
               for n, id_ in ((1, "1"), (2, "1"), (3, "2")))
    assert all(f"   line {n}: {note}  (basis: {basis})" in sent_back for n, note, basis in (
        (1, "a", "[material 9]"), (2, "b", "[line 1]"), (3, "c", "[material 9]"),
        (1, "d", "[material 9]"), (2, "e", "[line 1]"), (3, "f", "[line 2]")))
    assert sent_back.endswith("\nNot submitted: a change before it in this reply was not made, or not all of it.")
    assert result.completed_after == "" and len(gateway.calls) == 4
    assert [(row.note, row.basis) for point in result.plan.points for row in point.notes] == [
        ("A", "[material 1]"), ("b", "[line 1]"), ("C", "[material 1]"),
        ("D", "[material 1]"), ("e", "[line 1]"), ("f", "[line 2]")]


def test_a_checked_line_given_new_words_without_run_loses_its_claims_and_holds_the_plan_back_whichever_way_written():
    new_words = {"note": "new", "basis": "own knowledge"}
    beside = FILL, {"items": [{"id": "1", "line": 1, "notes": [new_words]}], "submit": True}
    as_told = FILL, {"items": [{"id": "1", "notes": [{**new_words, "line": 1}]}], "submit": True}
    result, gateway = loop([reply((OUTLINE, plan(item("1", "one", run=[RIGHT])))), reply(beside), reply(as_told),
                            reply((SUBMIT, {}))])
    refused, held = told(gateway, 2)[-1], told(gateway, 3)[-1]
    assert f"Not done, entry 1: {BESIDE}." in refused and "      run 1: x = x  (x: real)" in refused
    assert held.endswith("\nNot submitted yet. New words without the claims of the old ones: 1 line 1. Give run for "
                         "what can be checked; when nothing is left to check, call submit_plan again.")
    assert [row["outcome"] for row in result.revisions if row["action"] == "submit"] == ["refused", "held", "submitted"]
    assert result.completed_after == "" and len(gateway.calls) == 4 and result.plan.said() == "new" and result.plan.points[0].notes[0].run == ()


def test_a_better_draft_with_only_a_label_wrong_is_taken_before_an_earlier_one():
    result, _ = loop([reply((OUTLINE, plan(item("1", "one")))), reply(set_("1", notes="better", basis="somewhere")),
                      ({}, "content_filtered")])
    assert result.completed_after and result.plan.said() == "better"
    result, _ = loop([reply((OUTLINE, plan(item("1", "one")))), reply(set_("1", notes="worse", basis="[material 9]")),
                      ({}, "content_filtered")])
    assert result.plan.said() == "one"


def test_claims_that_went_with_the_old_words_hold_the_plan_back_once():
    change = FILL, {"items": [{"id": "1", "notes": [{"line": 1, "note": "new"}]}], "submit": True}
    first = reply((OUTLINE, plan(item("1", "one", run=[RIGHT]))))
    result, gateway = loop([first, reply(change), reply((SUBMIT, {}))])
    assert "Not submitted yet. New words without the claims of the old ones: 1 line 1." in told(gateway)[1]
    assert result.completed_after == "" and len(gateway.calls) == 3 and result.plan.points[0].notes[0].run == ()
    assert [row["outcome"] for row in result.revisions if row["action"] == "submit"] == ["held", "submitted"]
    # Given with the new words or in the next call of the reply, or for a turn that is handed over, nothing is held.
    later = FILL, {"items": [{"id": "1", "notes": [{"line": 1, "run": [RIGHT]}]}]}
    for calls in ([(FILL, {**change[1], "submit": False}), later, (SUBMIT, {})], [(FILL, {**change[1], "handoff": "academic_affairs"})],
                  [(FILL, {"items": [{"id": "1", "notes": [{"line": 1, "note": "new", "run": []}]}], "submit": True})]):
        result, gateway = loop([first, reply(*calls)], may_hand_off=True)
        assert result.completed_after == "" and len(gateway.calls) == 2
    # When nothing more can come, the plan is taken as it is.
    result, _ = loop([first, reply(change), ({}, "content_filtered")])
    assert result.plan.said() == "new"
    result, gateway = loop([first, reply((FILL, {**change[1], "submit": False})), reply((SUBMIT, {}))])
    assert len(gateway.calls) == 3
    assert "The claims of 1 line 1 were about its old words and are gone" in told(gateway)[1]


def test_an_id_of_an_earlier_reply_is_not_given_again():
    drop = FILL, {"items": [{"id": "2", "action": "delete"}]}
    add = FILL, {"items": [{"action": "add", "gist": "new", "notes": [line("three")]}]}
    result, _ = loop([reply((OUTLINE, plan(item("1", "one"), item("2", "two")))), reply(drop), reply(add, (SUBMIT, {}))])
    assert [p.id for p in result.plan.points] == ["1", "3"]


def test_a_stray_formula_mark_in_two_lines_hides_no_chinese_between_them():
    draft = plan(item("1", [line("price $$ one"), line("先说明分母为零时式子没有意义，再约分，然后看剩下的分母"), line("price $$ two")]))
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {})), reply(handing_in(set_("1", notes="ONE")))])
    assert "Sent back: the notes of 1 are not in English." in told(gateway)[0] and result.plan.said() == "ONE"


def test_a_draft_whose_labels_were_never_put_right_is_still_taken():
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", "somewhere")))), ({}, "content_filtered")])
    assert result.completed_after and result.plan.said() == "one"


# ── the outline first ──

CHAIN = plan(item("1", "one", gist="first", rests_on=["s1"]), item("2", "two", gist="second", rests_on=["1"]),
             item("3", "three", gist="third", rests_on=["2"]), item("4", "four", gist="apart"),
             student=[assumption("s1", "knows sums")], question=item("q1", "why?", gist="whether", rests_on=["3"]))
OUTLINED, FILLED = (OUTLINE, outline(CHAIN)), (FILL, filling(CHAIN))


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_the_outline_is_listed_back_and_then_filled(model):
    result, gateway = loop([reply(OUTLINED, model=model), reply(FILLED, (SUBMIT, {}), model=model)], model=model)
    assert told(gateway) == ["Outline. To fill, in English: 1, 2, 3, 4, q1.\nstudent:\ns1. knows sums\n   basis: guess\npoints:\n"
                             "1. first  <- s1\n2. second  <- 1\n"
                             "3. third  <- 2\n4. apart\nquestion:\nq1. whether  <- 3"]
    assert result.completed_after == "" and result.gist_used == 0 and result.plan.said() == "one\ntwo\nthree\nfour\nwhy?"
    assert outcomes(result) == [("outline", "changed"), ("fill", "changed"), ("submit", "submitted")]
    assert result.revisions[0]["unfilled"] == 5 and "with_outline" not in result.revisions[1]


@pytest.mark.parametrize("whole", [plan(item("1", "one")), CHAIN])
def test_an_outline_filled_and_submitted_in_one_reply_takes_one_call(whole):
    result, gateway = loop([reply(*plan_calls(whole))])
    assert result.completed_after == "" and len(gateway.calls) == 1
    assert result.revisions[1]["with_outline"] == len(whole["points"])


def test_what_is_not_filled_is_named_and_holds_the_plan_back():
    result, gateway = loop([reply(OUTLINED, (FILL, {"items": filling(CHAIN)["items"][:3]}), (SUBMIT, {})),
                            reply((FILL, {"items": filling(CHAIN)["items"][3:]}), (SUBMIT, {}))])
    _outline, filled, refused = told(gateway)
    assert filled.startswith("Draft 2. To fill, in English: 4, q1.\n") and "PROBLEM" not in filled
    assert refused.startswith("Not submitted. Not filled: 4, q1. Fill them now with fill_plan")
    assert result.completed_after == "" and result.plan.unfilled == ()


def test_an_outline_can_change_while_it_is_filled():
    fill = {"items": [{"action": "delete", "id": "2"}, {"id": "3", "from": ["1"], "gist": "now third"},
                      {"action": "add", "id": "5", "gist": "new", "from": ["4"], "notes": [line("five")]},
                      *[row for row in filling(CHAIN)["items"] if row["id"] != "2"]]}
    result, _ = loop([reply(OUTLINED), reply((FILL, fill), (SUBMIT, {}))])
    assert result.completed_after == "" and [p.id for p in result.plan.points] == ["1", "3", "4", "5"]


def test_a_submission_that_could_not_know_what_rests_on_a_changed_gist_is_held_back_once():
    change = set_("1", gist="other", notes="ONE")
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(change, (SUBMIT, {})), reply((SUBMIT, {}))])
    changed, held = told(gateway)[2:4]
    assert "The gist of 1 changed. Already filled and resting on it: 2, 3 (through 2), q1 (through 3)." in changed
    assert held.startswith("Not submitted yet.") and "rest on: 2, 3, q1." in held
    # Told of it, the planner may leave them as they are.
    assert result.completed_after == "" and result.plan.points[1].text == "two"
    assert [row["outcome"] for row in result.revisions[-2:]] == ["held", "submitted"]
    assert result.revisions[-2]["dependents"] == 3


def test_a_change_holds_the_plan_back_once_and_the_next_change_once_more():
    again = OUTLINED, FILLED, set_("3", gist="other", notes="NEW")
    # Told, the planner fills what rests on it; then the gist changes again.
    result, gateway = loop([reply(again[0]), reply(again[1]), reply(again[2], (SUBMIT, {})), reply(set_("q1", notes="WHY")),
                            reply(set_("3", gist="another", notes="NEWER"), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert [row["outcome"] for row in result.revisions if row["action"] == "submit"] == ["held", "held", "submitted"]
    # A reminder that was read before the submission counts as given, and so does one of a change before that.
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("3", gist="other")),
                            reply(set_("4", notes="new"), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 4


def test_a_point_whose_own_gist_changed_does_not_go_out_with_its_old_words_unseen():
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("4", gist="the opposite"), (SUBMIT, {})),
                            reply(set_("4", notes="FOUR"), (SUBMIT, {}))])
    changed, held = told(gateway)[2:4]
    assert "No problem found" not in changed and "The gist or from of 4 changed and the notes did not." in changed
    assert held.startswith("Not submitted yet.") and "rest on: 4." in held
    assert result.completed_after == "" and result.plan.points[3].text == "FOUR"
    # Seen and submitted as it is, it is what the planner wants.
    result, _ = loop([reply(OUTLINED), reply(FILLED), reply(set_("4", gist="the same"), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert result.completed_after == "" and result.plan.points[3].text == "four"


@pytest.mark.parametrize("items", [
    [{"id": "3", "from": ["4"]}],
    [{"action": "delete", "id": "2"}, {"action": "add", "id": "5", "gist": "instead", "notes": [line("five")], "from": ["1"]},
     {"id": "3", "from": ["5"]}]])
def test_a_filled_point_that_now_follows_from_something_else_is_named(items):
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply((FILL, {"items": items}), (SUBMIT, {})),
                            reply((SUBMIT, {}))])
    changed, held = told(gateway)[2:4]
    assert "The gist or from of 3 changed" in changed and "rest on: 3." in held and result.completed_after == ""
    # The same items in another order are no change.
    order = plan(item("1", "a"), item("2", "b"), item("3", "c", rests_on=["1", "2"]))
    result, gateway = loop([reply((OUTLINE, order)), reply(set_("3", **{"from": ["2", "1"]}), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 2


def test_a_turn_handed_over_is_not_held_back_for_its_points():
    over = FILL, {"items": [{"id": "1", "gist": "other"}], "handoff": "academic_affairs"}
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(over, (SUBMIT, {}))], may_hand_off=True)
    assert result.plan.handoff == "academic_affairs" and len(gateway.calls) == 3


def test_filling_point_by_point_is_not_cut_short():
    long = plan(*[item(str(n), f"say {n}") for n in range(1, 10)])
    one_by_one = [reply((FILL, {"items": [row]})) for row in filling(long)["items"]]
    result, gateway = loop([reply((OUTLINE, outline(long))), *one_by_one, reply((SUBMIT, {}))])
    assert result.completed_after == "" and result.gist_used == 0 and len(result.plan.points) == 9
    assert told(gateway)[-1].startswith("Draft 10. No problem found.")


def test_calls_that_leave_as_much_to_fill_are_still_counted():
    # Changing what is filled, or adding as much as is filled, could go on for ever.
    same = [reply(set_("1", notes=f"version {n}")) for n in range(9)]
    result, gateway = loop([reply(OUTLINED), *same])
    assert result.completed_after == "revision_limit" and len(gateway.calls) == pd.MAX_REVISIONS + 1
    grows = [reply((FILL, {"items": [{"id": str(n), "notes": [line("x")]}, {"action": "add", "id": str(n + 1), "gist": "more"}]}))
             for n in range(1, 12)]
    result, gateway = loop([reply((OUTLINE, outline(plan(item("1", "one"))))), *grows])
    assert result.completed_after == "revision_limit" and len(gateway.calls) == pd.MAX_REVISIONS


def test_an_outline_submitted_unfilled_is_asked_to_be_filled_and_not_taken_for_the_plan():
    result, gateway = loop([reply(OUTLINED, (SUBMIT, {})), reply((SUBMIT, {})), reply(FILLED, (SUBMIT, {}))])
    assert told(gateway)[-1].startswith("Not submitted. Not filled: 1, 2, 3, 4, q1. Fill them now with fill_plan")
    assert result.completed_after == "" and result.gist_used == 0
    # It uses up the idle replies, and only then the outline stands in.
    result, gateway = loop([reply(OUTLINED), *[reply((SUBMIT, {}))] * 5])
    assert result.completed_after == "not_filled" and len(gateway.calls) == 1 + dp.MAX_IDLE_REPLIES
    assert result.gist_used == 5


def test_filling_without_an_outline_uses_up_the_idle_replies():
    result, gateway = loop([reply(FILLED, (SUBMIT, {}))] * 5)
    assert isinstance(result, dp.PlannerFailure) and result.detail == "no_plan_call"
    assert len(gateway.calls) == dp.MAX_IDLE_REPLIES and "its outline is missing" in told(gateway)[0]


def test_a_point_written_as_one_sentence_is_outlined_and_not_filled():
    result, gateway = loop([reply((OUTLINE, {"points": ["first", "second"], "question": "whether"}), (SUBMIT, {})),
                            reply((FILL, {"items": [{"id": i, "notes": [line(f"say {i}")]} for i in ("1", "2", "q1")]}), (SUBMIT, {}))])
    listed = told(gateway)[0]
    assert listed.startswith("Outline. To fill, in English: 1, 2, q1.\n")
    assert "1. first\n2. second" in listed
    assert result.completed_after == "" and result.plan.said() == "say 1\nsay 2\nsay q1"


@pytest.mark.parametrize("calls", [
    [(FILL, {"items": [{"id": "3", "gist": "other", "notes": [line("THREE")]}, {"id": "q1", "notes": [line("WHY")]}]})],
    [set_("3", gist="other", notes="THREE"), set_("q1", notes="WHY")],
    [set_("4", gist="other", notes="FOUR")],
    [(FILL, {"items": [{"id": "3", "gist": "other", "notes": [line("THREE")]}, {"action": "delete", "id": "q1"}]})],
])
def test_a_changed_gist_holds_nothing_back_when_all_that_rests_on_it_was_filled_again(calls):
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(*calls, (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 3


def test_of_two_changed_points_the_one_resting_on_the_other_is_named_too():
    change = FILL, {"items": [{"id": "1", "gist": "other"}, {"id": "2", "gist": "other too"}]}
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(change, (SUBMIT, {})), reply((SUBMIT, {}))])
    assert "The gist of 1, 2 changed. Already filled and resting on it: 2, 3, q1 (through 3)." in told(gateway)[2]
    assert result.completed_after == "" and len(gateway.calls) == 4


def test_what_is_known_of_the_student_counts_among_what_points_rest_on():
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("s1", gist="has not met sums"), (SUBMIT, {})),
                            reply((SUBMIT, {}))])
    assert "resting on it: 1, 2 (through 1)" in told(gateway)[2] and result.completed_after == ""


def test_without_time_for_another_reply_nothing_is_held_back(monkeypatch):
    monkeypatch.setattr(pd, "MAX_REVISIONS", 2)
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("1", gist="other"), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 3
    assert result.revisions[-1]["outcome"] == "submitted" and result.revisions[-1]["dependents"] == 4

    async def submitted():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()), may_hand_off=True)
        await drafting.handle(OUTLINE, CHAIN, Given(), None)
        drafting.begin_reply()
        await drafting.handle(*set_("3", gist="other"), Given(), None)
        return await drafting.handle(SUBMIT, {}, Given(), None, may_wait=False)

    assert asyncio.run(submitted()) == ("Submitted.", True)


@pytest.mark.parametrize("fill, said", [([], "first\nsecond\nthird\napart\nwhether"),
                                        ([(FILL, {"items": filling(CHAIN)["items"][:1]})], "one\nsecond\nthird\napart\nwhether")])
def test_when_the_run_ends_before_all_is_filled_the_outline_stands_in(fill, said, caplog):
    result, _ = loop([reply(OUTLINED, *fill), ({}, "content_filtered")])
    assert result.completed_after and result.plan.said() == said
    assert result.gist_used == len(CHAIN["points"]) + 1 - len(fill) and f"gist_used={result.gist_used}" in caplog.text


def test_a_whole_draft_is_taken_before_one_with_a_point_not_filled():
    more = FILL, {"items": [{"action": "add", "id": "5", "gist": "new"}]}
    result, _ = loop([reply(OUTLINED), reply(FILLED), reply(more), ({}, "content_filtered")])
    assert result.gist_used == 0 and len(result.plan.points) == 4


def test_the_time_for_improving_begins_when_all_is_filled():
    async def seconds():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()), may_hand_off=True)
        await drafting.handle(*OUTLINED, Given(), None)
        assert drafting.seconds_left() == float("inf") and drafting.has_draft() and not drafting.usable()
        await drafting.handle(*FILLED, Given(), None)
        assert drafting.seconds_left() <= pd.REVISION_SECONDS and drafting.usable()

    asyncio.run(seconds())


def as_text(value):
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}],
            "tool_calls": []}, None


def as_json(value):
    return json.dumps(value), None


def test_an_outline_and_its_filling_written_out_as_text_are_a_plan():
    whole = {"outline": outline(CHAIN), "fill": filling(CHAIN)}
    result, gateway = loop([as_text(whole)])
    assert result.completed_after == "" and result.plan.said().startswith("one\ntwo") and len(gateway.calls) == 1
    result, gateway = loop([as_text({**whole, "fill": filling(CHAIN)["items"]})])
    assert result.completed_after == ""
    handover = {"outline": handed_over("看看进度"), "fill": {"items": []}}
    result, _ = loop([as_text(handover)], may_hand_off=True)
    assert result.plan.handoff == "academic_affairs" and result.completed_after == ""
    result, gateway = loop([as_text({"outline": outline(CHAIN)}), as_text(whole)])
    assert "Not filled: 1, 2, 3, 4, q1." in json.dumps(gateway.calls[1][1][3]) and result.completed_after == ""


@pytest.mark.parametrize("fill", [
    filling(CHAIN)["items"], {"items": filling(CHAIN)["items"]},
    {row["id"]: {"notes": row["notes"]} for row in filling(CHAIN)["items"]},
    {"items": {row["id"]: row for row in filling(CHAIN)["items"]}},
    {"points": filling(CHAIN)["items"][:4], "question": filling(CHAIN)["items"][4]},
], ids=["list", "items", "by id", "items by id", "as the outline"])
def test_a_filling_is_read_in_any_shape_that_is_clear(fill):
    result, gateway = loop([as_json({"outline": outline(CHAIN), "fill": fill})], model="json-resp")
    assert result.completed_after == "" and result.plan.said() == "one\ntwo\nthree\nfour\nwhy?"


def test_one_entry_alone_is_a_filling():
    whole = {"outline": {"points": [{"gist": "first"}]}, "fill": {"id": "1", "notes": [line("one")]}}
    result, _ = loop([as_json(whole)], model="json-resp")
    assert result.completed_after == "" and result.plan.said() == "one"


def last_words(gateway):
    return gateway.calls[-1][1][3][-1]["content"]


@pytest.mark.parametrize("fill", ["say one", {"1": "one", "2": "two"}, {"notes": [line("one")]}, {"1": {"id": "2", "notes": [line("x")]}}])
def test_a_filling_that_is_not_clear_is_answered_with_its_form(fill):
    bare = {"outline": outline(CHAIN)}
    result, gateway = loop([as_json({**bare, "fill": fill}), as_json({**bare, "fill": filling(CHAIN)})], model="json-resp")
    assert ENTRIES_FORM in last_words(gateway) and result.completed_after == ""


def test_what_stands_beside_the_outline_belongs_to_it():
    whole = outline(CHAIN)
    beside = {"question": whole.pop("question"), "shape": "a table", "point_closed": "I see", "handoff_request": None}
    result, _ = loop([as_json({"outline": {**whole, "shape": None, "point_closed": None}, **beside,
                               "fill": filling(CHAIN)})], model="json-resp")
    assert result.completed_after == "" and result.plan.question.text == "why?"
    assert (result.plan.shape, result.plan.point_closed) == ("a table", "I see")
    handed = {"outline": {"student": [], "points": []}, "handoff": "academic_affairs", "handoff_request": "看看进度"}
    result, _ = loop([as_json(handed)], model="json-resp", may_hand_off=True)
    assert (result.plan.handoff, result.plan.handoff_request) == ("academic_affairs", "看看进度")


def test_what_the_outline_says_itself_counts_before_what_stands_beside_it():
    calls = dp._calls_of_text({"outline": {"points": ["a"], "shape": "inside"}, "shape": "beside", "turn_focus": {"x": 1}})
    assert calls == [("", OUTLINE, {"points": ["a"], "shape": "inside", "turn_focus": {"x": 1}}), ("", SUBMIT, {})]


def test_a_filling_alone_is_told_that_the_outline_is_missing_or_fills_the_one_there_is():
    result, gateway = loop([as_json({"fill": filling(CHAIN)}), as_json({"outline": outline(CHAIN), "fill": filling(CHAIN)})],
                           model="json-resp")
    assert "its outline is missing" in last_words(gateway) and result.completed_after == ""
    result, gateway = loop([as_json({"outline": outline(CHAIN)}), as_json({"fill": filling(CHAIN)})], model="json-resp")
    assert result.completed_after == "" and len(gateway.calls) == 2


def test_without_tools_an_outline_sent_twice_is_asked_for_its_filling():
    bare = {"outline": outline(CHAIN)}
    result, gateway = loop([as_json(bare), as_json(bare), as_json({**bare, "fill": filling(CHAIN)})], model="json-resp")
    assert "Not filled: 1, 2, 3, 4, q1." in last_words(gateway) and '"fill": {"items"' in last_words(gateway)
    assert result.completed_after == "" and result.gist_used == 0


# ── filled and submitted in one call ──


def handing_in(call, value=True):
    name, args = call
    return name, {**args, "submit": value}


@pytest.mark.parametrize("model", ["resp", "chat"])
@pytest.mark.parametrize("value", [True, "true"])
def test_the_call_that_fills_the_plan_can_submit_it(model, value):
    result, gateway = loop([reply(OUTLINED, model=model), reply(handing_in(FILLED, value), model=model)], model=model)
    assert result.completed_after == "" and result.gist_used == 0 and len(gateway.calls) == 2
    assert outcomes(result) == [("outline", "changed"), ("fill", "changed"), ("submit", "submitted")]
    assert result.revisions[-1]["with_fill"] is True


@pytest.mark.parametrize("value", [False, None])
def test_without_submit_the_filled_plan_is_only_shown(value):
    result, gateway = loop([reply(OUTLINED), reply(handing_in(FILLED, value)), reply((SUBMIT, {}))])
    assert told(gateway)[-1].startswith("Draft 2. No problem found.") and len(gateway.calls) == 3
    assert result.completed_after == "" and "with_fill" not in result.revisions[-1]


@pytest.mark.parametrize("given, answer", [
    ({"notes": "x", "run": [WRONG]}, "Not submitted: 1 line 1, as shown with the draft."),
    ({"notes": "x", "basis": "[material 9]"}, "Not submitted: 1 line 1, as shown with the draft."),
    ({"notes": ""}, "Not submitted. Not filled: 1. Fill them now with fill_plan"),
    ({"gist": "the opposite"}, "Not submitted yet. Filled before a change this reply made"),
])
def test_filled_and_submitted_with_a_problem_it_comes_back_as_from_a_submission(given, answer):
    draft = plan(item("1", "one", gist="first"))
    ends = [reply(handing_in(set_("1", notes="right")))]
    together, gateway = loop([reply((OUTLINE, draft)), reply(handing_in(set_("1", **given))), *ends])
    apart, other = loop([reply((OUTLINE, draft)), reply(set_("1", **given), (SUBMIT, {})), *ends])
    said = told(gateway)[1]
    assert answer in said and said == "\n".join(told(other)[1:3])
    assert outcomes(together) == outcomes(apart) and together.completed_after == apart.completed_after == ""


def test_a_submission_beside_the_one_of_the_filling_is_not_a_second_one():
    draft = plan(item("1", "one"))
    result, gateway = loop([reply((OUTLINE, draft)), reply(handing_in(set_("1", run=[WRONG])), (SUBMIT, {})),
                            reply(handing_in(set_("1", run=[RIGHT])), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 3
    assert [row["outcome"] for row in result.revisions if row["action"] == "submit"] == ["refused", "submitted"]
    assert told(gateway)[2] == "Not submitted: 1 line 1, as shown with the draft."
    # After another change it is a new one.
    result, gateway = loop([reply((OUTLINE, draft)), reply(handing_in(set_("1", run=[WRONG])), set_("1", run=[RIGHT]),
                                                           (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 2


def test_submit_alone_hands_in_the_draft_that_is_there():
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply((FILL, {"submit": True}))])
    assert result.completed_after == "" and len(gateway.calls) == 3 and result.plan.said().startswith("one")
    result, gateway = loop([reply((FILL, {"submit": True})), reply(OUTLINED), reply(handing_in(FILLED))])
    assert told(gateway)[0].count("outline is missing") == 1 and result.completed_after == ""


def test_a_change_not_made_whole_is_not_submitted_with_it():
    half = FILL, {"items": [{"id": "1", "notes": [line("new")]}, {"id": "9", "notes": [line("x")]}]}
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(handing_in(half)), reply((SUBMIT, {}))])
    assert "Not done, entry 2" in told(gateway)[-1] and "Not submitted: a change before it" in told(gateway)[-1]
    assert result.completed_after == "" and result.plan.points[0].text == "new"


@pytest.mark.parametrize("failed", [(FILL, '{"items": [{"id": "2", "notes": "a "new" one"}]}'), set_("9", notes="NEW")])
@pytest.mark.parametrize("together", [True, False])
def test_a_later_change_does_not_hide_one_that_failed_in_the_same_reply(failed, together):
    later = set_("3", notes="THREE")
    calls = [handing_in(later)] if together else [later, (SUBMIT, {})]
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(failed, *calls),
                            reply(handing_in(set_("2", notes="TWO")))])
    assert "Not submitted: a change before it in this reply was not made" in "\n".join(told(gateway))
    assert result.completed_after == "" and [p.text for p in result.plan.points] == ["one", "TWO", "THREE", "four"]
    # Nor is the draft in between one to fall back on.
    result, _ = loop([reply(OUTLINED), reply(FILLED), reply(failed, *calls), ({}, "content_filtered")])
    assert result.completed_after and result.plan.points[2].text == "three"


def test_what_failed_is_made_good_by_the_same_item_or_a_new_outline():
    result, gateway = loop([reply(OUTLINED), reply(FILLED),
                            reply((FILL, {"items": [{"id": "2", "action": "swap"}]}), handing_in(set_("2", notes="TWO")))])
    assert result.completed_after == "" and len(gateway.calls) == 3 and result.plan.points[1].text == "TWO"
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply((FILL, "{broken"), OUTLINED, handing_in(FILLED))])
    assert result.completed_after == "" and len(gateway.calls) == 3


def test_after_a_new_outline_filling_point_by_point_is_not_cut_short_either():
    first = plan(item("1", "old"))
    long = plan(*[item(str(n), f"say {n}") for n in range(1, 10)])
    one_by_one = [reply((FILL, {"items": [row]})) for row in filling(long)["items"]]
    result, gateway = loop([reply((OUTLINE, outline(first))), reply((FILL, filling(first))),
                            reply((OUTLINE, outline(long))), *one_by_one, reply((SUBMIT, {}))])
    assert result.completed_after == "" and len(result.plan.points) == 9
    # Outlines themselves are counted, so this too comes to an end.
    again = [reply((OUTLINE, outline(first))), reply((FILL, filling(first)))] * 9
    result, gateway = loop(again)
    assert result.completed_after == "revision_limit" and len(gateway.calls) == 2 * pd.MAX_REVISIONS - 1


def test_a_handoff_is_not_lost_with_a_missing_bracket():
    whole = json.dumps({"student": [], "question": None, "shape": None, "point_closed": None,
                        "points": [{"id": "1", "gist": "a", "from": []}], "handoff": "academic_affairs",
                        "handoff_request": "x"})
    result, gateway = loop([reply((OUTLINE, whole.replace('"from": []}]', '"from": []') + "]")),
                            reply((OUTLINE, whole), (SUBMIT, {}))], may_hand_off=True)
    assert '>>>"handoff' in told(gateway)[0] or "valid JSON" in told(gateway)[0]
    assert result.plan.handoff == "academic_affairs"


def test_without_tools_submit_changes_nothing():
    whole = {"outline": outline(CHAIN), "fill": filling(CHAIN)}
    plain, _ = loop([as_json(whole)], model="json-resp")
    marked, _ = loop([as_json({**whole, "fill": {**whole["fill"], "submit": False}})], model="json-resp")
    assert outcomes(plain) == outcomes(marked) and "with_fill" not in marked.revisions[-1]


# ── arguments that cannot be read ──

BROKEN = json.loads((Path(__file__).parents[1] / "fixtures/teaching_plans/fill-arguments.json").read_text("utf-8"))["interval_closed_by_a_parenthesis"]


def test_an_unreadable_call_is_told_the_place_and_costs_no_revision(monkeypatch):
    monkeypatch.setattr(pd, "MAX_REVISIONS", 2)
    result, gateway = loop([reply(OUTLINED), *[reply((FILL, BROKEN), (SUBMIT, {}))] * 3, reply(FILLED, (SUBMIT, {}))])
    assert told(gateway)[-2].startswith("Nothing was changed. The arguments are not valid JSON.")
    assert '["interval", 0, 1>>>), "n"' in told(gateway)[-2] and "Expected there: , or ]." in told(gateway)[-2]
    assert result.completed_after == "" and result.gist_used == 0 and len(gateway.calls) == 5


def test_calls_that_stay_unreadable_end_the_run():
    result, gateway = loop([reply(OUTLINED), *[reply((FILL, BROKEN))] * 9])
    assert result.completed_after == "unreadable" and len(gateway.calls) == 1 + dp.MAX_UNREAD_REPLIES
    # An entry that points to nothing changes nothing either.
    result, gateway = loop([reply(OUTLINED), reply(FILLED), *[reply(set_("9", notes="x"))] * 9])
    assert result.completed_after == "unreadable" and len(gateway.calls) == 2 + dp.MAX_UNREAD_REPLIES
    result, gateway = loop([reply((OUTLINE, "{broken"))] * 9)
    assert result.detail == "unreadable" and len(gateway.calls) == dp.MAX_UNREAD_REPLIES


def test_a_call_that_changed_something_is_counted_as_before():
    half = FILL, {"items": [{"id": "1", "notes": [line("new")]}, {"id": "9", "notes": [line("x")]}]}
    result, gateway = loop([reply(OUTLINED), reply(FILLED), *[reply(half)] * 9])
    assert result.completed_after == "revision_limit" and len(gateway.calls) == pd.MAX_REVISIONS + 1


def test_without_tools_a_broken_plan_is_told_the_place():
    whole = {"outline": outline(CHAIN), "fill": filling(CHAIN)}
    broken = json.dumps(whole).replace('"note": "one"', '"note": "the "one" here"'), None
    result, gateway = loop([broken] * 3 + [as_json(whole)], model="json-resp")
    assert '"note": "the ">>>one" here"' in last_words(gateway) and '{"outline": {"student"' in last_words(gateway)
    assert result.completed_after == ""


# ── ends without a submission ──


def test_text_without_a_call_is_answered_once_and_then_ends_the_run():
    words = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Here is my plan"}]}],
             "tool_calls": []}, None
    result, gateway = loop([words, words])
    assert isinstance(result, dp.PlannerFailure) and result.detail == "no_plan_call"
    result, _ = loop([reply((OUTLINE, plan())), words, words])
    assert result.completed_after == "no_plan_call" and result.plan.said() == "one\ntwo"


def test_a_plan_written_out_as_text_is_still_a_plan():
    text = {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(plan())}]}],
            "tool_calls": []}, None
    result, gateway = loop([text])
    assert result.completed_after == "" and result.plan.said() == "one\ntwo" and len(gateway.calls) == 1


def test_a_planner_that_keeps_editing_is_stopped_at_the_limit_with_its_last_draft():
    edits = [reply(set_("1", notes=f"version {n}")) for n in range(2, pd.MAX_REVISIONS + 1)]
    result, gateway = loop([reply((OUTLINE, plan())), *edits])
    assert result.completed_after == "revision_limit" and len(gateway.calls) == pd.MAX_REVISIONS
    assert result.plan.points[0].text == f"version {pd.MAX_REVISIONS}"


def test_at_the_limit_a_draft_of_unusable_form_gives_way_to_the_last_usable_one():
    edits = [reply(set_("1", notes="")) for _ in range(pd.MAX_REVISIONS - 1)]
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", "[material 9]")))), *edits])
    assert result.completed_after == "revision_limit" and result.plan.said() == "one"


def test_a_plan_that_never_had_a_usable_form_is_used_as_far_as_it_can_be():
    broken = plan(item("1", "one"), item("1", "two"), item("3", "", gist=""))
    result, _ = loop([reply((OUTLINE, broken), (SUBMIT, {}))] * 3)
    assert result.completed_after == "not_filled" and result.plan.said() == "one\ntwo"
    result, _ = loop([reply((OUTLINE, teaching_plan([])), (SUBMIT, {}))] * 2)
    assert isinstance(result, dp.PlannerFailure) and result.detail == "same_draft"


def test_submitting_the_same_wrong_draft_again_ends_the_run():
    draft = plan(item("1", "one", run=[WRONG]))
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert result.completed_after == "same_draft" and result.plan.said() == "one" and len(gateway.calls) == 2


def test_submitting_without_a_plan_uses_up_the_idle_replies():
    result, gateway = loop([reply((SUBMIT, {}))] * 5)
    assert isinstance(result, dp.PlannerFailure) and result.detail == "no_plan_call"
    assert len(gateway.calls) == dp.MAX_IDLE_REPLIES


def test_at_the_limit_a_draft_without_problems_is_taken_before_a_later_one_with_some():
    result, _ = loop([reply((OUTLINE, plan(item("1", "right", run=[RIGHT])))),
                      reply(set_("1", notes="wrong", run=[WRONG]), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert result.completed_after == "same_draft" and result.plan.said() == "right"


def test_an_edit_made_in_part_is_not_the_plan_that_is_taken():
    half = FILL, {"items": [{"action": "delete", "id": "1"}, {"action": "add", "id": "3", "notes": [line("new")], "after": "9"}]}
    draft = plan(item("1", "one"), item("2", "two"))
    result, _ = loop([reply((OUTLINE, draft)), reply(half), ({}, "content_filtered")])
    assert result.completed_after and result.plan.said() == "one\ntwo"
    # Shown to the planner and submitted by it, the same draft is what it wants.
    result, _ = loop([reply((OUTLINE, draft)), reply(half), reply((SUBMIT, {}))])
    assert result.completed_after == "" and result.plan.said() == "two"


def test_starting_again_gives_the_new_draft_its_own_time_and_the_first_word():
    async def drafts():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()), may_hand_off=True)
        await drafting.handle(OUTLINE, plan(item("1", "old")), Given(), None)
        drafting._usable_since -= pd.REVISION_SECONDS
        assert drafting.over() == "revision_time"
        drafting.forget()
        assert drafting.over() == "" and drafting.best()[0].said() == "old"
        await drafting.handle(OUTLINE, plan(item("1", "new", run=[WRONG])), Given(), None)
        assert drafting.seconds_left() > pd.REVISION_SECONDS - 5 and drafting.best()[0].said() == "new"

    asyncio.run(drafts())


def test_a_draft_that_was_good_enough_is_not_improved_forever(monkeypatch):
    monkeypatch.setattr(pd, "REVISION_SECONDS", pd.LEAST_CALL_SECONDS - 1)
    result, gateway = loop([reply((OUTLINE, plan(item("1", "one", "[material 9]"))), (SUBMIT, {}))])
    assert result.completed_after == "revision_time" and len(gateway.calls) == 1


def test_a_call_that_fails_after_a_draft_leaves_the_draft():
    result, _ = loop([reply((OUTLINE, plan())), ({}, "content_filtered")])
    assert result.plan.said() == "one\ntwo" and result.completed_after


def test_a_model_that_stops_answering_after_a_draft_costs_no_more_than_the_revision_time(monkeypatch):
    monkeypatch.setattr(pd, "REVISION_SECONDS", 0.3)
    monkeypatch.setattr(pd, "LEAST_CALL_SECONDS", 0.05)

    class Silent(FakeGateway):
        async def responses_tools(self, *args, **kwargs):
            if self.calls:
                await asyncio.Event().wait()
            return await super().responses_tools(*args, **kwargs)

    result = run(Silent([reply((OUTLINE, plan()))]))
    assert result.completed_after == "timeout" and result.latency_seconds < 5


# ── handing the turn over ──


def test_a_turn_handed_over_needs_no_points_and_runs_no_claim():
    engine = Engine()
    raw = {**handed_over("看看进度"), "points": [item("1", "one", "[material 9]", [WRONG])]}
    result, gateway = loop([reply((OUTLINE, raw), (SUBMIT, {}))], engine=engine, may_hand_off=True)
    assert result.plan.handoff == "academic_affairs" and result.plan.handoff_request == "看看进度"
    assert engine.seen == [] and len(gateway.calls) == 1 and result.completed_after == ""


def test_a_plan_may_turn_into_a_handoff():
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", "[material 9]")))),
                      reply((FILL, {"items": [], "handoff": "academic_affairs"}), (SUBMIT, {}))],
                     may_hand_off=True)
    assert result.plan.handoff == "academic_affairs" and result.completed_after == ""


def test_a_refused_handoff_is_forced_to_none_in_the_best_draft():
    result, gateway = loop([reply((OUTLINE, {**plan(), "handoff": "academic_affairs",
                                              "handoff_request": "keep this"})),
                            reply((SUBMIT, {}))])
    assert result.plan.handoff == "none" and result.plan.handoff_request is None
    assert "Not done, handoff: this turn is taught here, so handoff stays none." in told(gateway)[0]
    assert result.revisions[0]["handoff_refused"] is True


def test_an_allowed_handoff_keeps_the_existing_plan():
    result, _ = loop([reply((OUTLINE, {**plan(), "handoff": "academic_affairs",
                                       "handoff_request": "keep this"}), (SUBMIT, {}))],
                     may_hand_off=True)
    assert result.plan.handoff == "academic_affairs"


# ── what is kept of it ──


def test_the_record_says_what_happened_and_nothing_that_was_said(caplog):
    caplog.set_level("INFO")
    secret = claim("SECRET_X", "SECRET_X+1", SECRET_X="real")
    draft = plan(item("1", "SECRET words", "SECRET basis", [secret]), item("SECRET id", "SECRET too"))
    result, _ = loop([reply((OUTLINE, draft), (SUBMIT, {})),
                      reply((FILL, {"items": [{"action": "set", "id": "SECRET id", "notes": [line("SECRET")]},
                                              {"action": "delete", "id": "1"}]}), (SUBMIT, {}))])
    first = result.revisions[0]
    assert first["items"] == ["1", "(other)"] and first["problems"] == {"wrong_label": 1}
    assert result.revisions[1]["problems"] == {"wrong_label": 1}
    assert all(row["seconds"] >= 0 for row in result.revisions)
    logged = json.dumps([result.revisions, result.claim_runs]) + caplog.text
    assert "SECRET" not in logged and "planner_plan_revision" in caplog.text and "planner_claims" in caplog.text
    # The words themselves are in the archive of the model's calls.
    assert "SECRET words" in json.dumps(result.raw, ensure_ascii=False)


RECORDED = json.loads((Path(__file__).parents[1] / "fixtures/teaching_plans/note-language.json").read_text("utf-8"))
OTHER = {field: [row["text"] for row in RECORDED["other"] if row["field"] == field] for field in ("gist", "notes")}


def in_chinese(plan_):
    """The outline of a plan with recorded sentences that are not in English."""
    bare = outline(plan_)
    return {**bare, "points": [{**row, "gist": text} for row, text in zip(bare["points"], OTHER["gist"])]}


def sent_back(result):
    return [row.get("sent_back", 0) for row in result.revisions]


def test_an_outline_that_is_not_in_english_is_sent_back_at_once_and_only_once():
    draft = plan(student=[assumption("s1", OTHER["gist"][1])])
    first, again = in_chinese(draft), in_chinese(draft)
    first["points"][1]["gist"] = "an English sentence"
    result, gateway = loop([reply((OUTLINE, first)), reply((OUTLINE, again)), reply(handing_in((FILL, filling(draft))))])
    answer, accepted = "".join(told(gateway, 1)), told(gateway)[-1]
    assert answer.startswith("Sent back: the gist of s1, 1 is not in English.") and OTHER["gist"][0] not in answer
    assert accepted.startswith("Outline. To fill, in English: 1, 2.")
    assert result.completed_after == "" and result.plan.said() == "one\ntwo" and len(gateway.calls) == 3
    assert sent_back(result) == [2, 0, 0, 0] and result.revisions[1]["not_english"] == 3


def test_an_outline_sent_back_may_still_be_filled_as_it_stands():
    result, gateway = loop([reply((OUTLINE, in_chinese(plan()))), reply(handing_in((FILL, filling(plan()))))])
    assert result.completed_after == "" and result.plan.said() == "one\ntwo" and len(gateway.calls) == 2


def test_only_the_notes_that_are_not_in_english_are_sent_back():
    fill = filling(plan())
    fill["items"][1]["notes"] = [line(OTHER["notes"][0])]
    result, gateway = loop([reply((OUTLINE, outline(plan()))), reply(handing_in((FILL, fill))),
                            reply(handing_in(set_("2", notes="TWO")))])
    answer = told(gateway)[-1]
    assert "Sent back: the notes of 2 are not in English." in answer and "the notes of 1" not in answer
    assert "No problem found" not in answer and "Not submitted" in answer
    assert result.completed_after == "" and result.plan.said() == "one\nTWO" and len(gateway.calls) == 3
    assert sent_back(result) == [0, 1, 0, 0, 0]


def test_notes_that_come_again_as_they_were_are_taken():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    result, gateway = loop([reply((OUTLINE, outline(plan()))), reply(handing_in((FILL, fill))),
                            reply(handing_in((FILL, fill)))])
    assert result.completed_after == "" and len(gateway.calls) == 3
    assert [p.text for p in result.plan.points] == OTHER["notes"][:2] and sent_back(result).count(0) == 4


def test_the_outline_and_the_notes_are_each_sent_back_once():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    result, gateway = loop([reply((OUTLINE, in_chinese(plan()))), reply((OUTLINE, in_chinese(plan()))),
                            reply(handing_in((FILL, fill))), reply(handing_in((FILL, fill)))])
    assert result.completed_after == "" and len(gateway.calls) == 4
    assert sent_back(result) == [2, 0, 2, 0, 0, 0]


def test_a_gist_about_the_student_changed_while_filling_is_looked_at():
    draft = plan(student=[assumption("s1", "knows it")])
    fill = {"items": [*filling(draft)["items"], {"id": "s1", "gist": OTHER["gist"][0]}]}
    result, gateway = loop([reply((OUTLINE, outline(draft))), reply(handing_in((FILL, fill))),
                            reply(handing_in(set_("s1", gist="is new to it")))])
    answer = told(gateway)[-1]
    assert "Sent back: the gist of s1 is not in English. Change it with fill_plan" in answer
    assert "sent back (s1)" in answer
    assert result.completed_after == "" and result.plan.reading() == "is new to it" and result.plan.said() == "one\ntwo"


def test_notes_that_come_with_the_outline_are_looked_at():
    draft = plan(item("1", OTHER["notes"][0]), item("2", "two"))
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {})), reply(handing_in(set_("1", notes="ONE")))])
    assert "Sent back: the notes of 1 are not in English." in told(gateway)[0]
    assert result.completed_after == "" and result.plan.said() == "ONE\ntwo" and len(gateway.calls) == 2


def test_a_few_gists_are_changed_without_a_new_outline():
    draft = plan(student=[assumption("s1", OTHER["gist"][0])])
    result, gateway = loop([reply((OUTLINE, outline(draft))),
                            reply(handing_in((FILL, {"items": [*filling(draft)["items"], {"id": "s1", "gist": "new to it"}]})))])
    answer = told(gateway)[0]
    assert answer.startswith("Outline. To fill, in English: 1, 2.") and "Change it with fill_plan" in answer
    assert "outline again" not in answer
    assert result.completed_after == "" and result.plan.reading() == "new to it" and len(gateway.calls) == 2


def test_notes_already_filled_are_not_lost_for_the_language_of_the_outline():
    draft = plan(student=[assumption("s1", OTHER["gist"][1])])
    result, gateway = loop([reply((OUTLINE, in_chinese(draft)), (FILL, filling(draft)), (SUBMIT, {})),
                            reply(handing_in(set_("s1", gist="new to it")))])
    answers = "".join(told(gateway))
    assert "the gist of s1 is" in answers and "outline again" not in answers and "1, 2 is" not in answers
    assert result.completed_after == "" and result.plan.said() == "one\ntwo" and result.plan.reading() == "new to it"


def test_a_whole_plan_in_one_reply_is_sent_back_once():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    whole = reply((OUTLINE, in_chinese(plan())), (FILL, fill), (SUBMIT, {}))
    result, gateway = loop([whole, whole])
    assert len(gateway.calls) == 2 and result.completed_after == ""
    assert "Sent back" not in told(gateway)[0] and "the notes of 1, 2" in told(gateway)[1]
    assert told(gateway)[2].startswith("Not submitted yet: write again in English what was sent back (1, 2)")


def test_a_correction_in_the_same_reply_counts():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    first = reply((OUTLINE, outline(plan())), (FILL, fill), (FILL, filling(plan())), (SUBMIT, {}))
    result, gateway = loop([first])
    assert result.completed_after == "" and result.plan.said() == "one\ntwo"


def test_an_item_sent_back_and_then_deleted_holds_nothing_back():
    fill = {"items": [{"id": "1", "notes": [line("one")]}, {"id": "2", "notes": [line(OTHER["notes"][0])]}]}
    drop = FILL, {"items": [{"id": "2", "action": "delete"}]}
    result, gateway = loop([reply((OUTLINE, outline(plan())), (FILL, fill), drop, (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 1


def test_a_plan_written_as_json_is_sent_back_once_too():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    draft = plan(student=[assumption("s1", OTHER["gist"][1])])
    whole = as_json({"outline": in_chinese(draft), "fill": fill})
    result, gateway = loop([whole, whole], model="json-resp")
    assert result.completed_after == "" and len(gateway.calls) == 2
    asked = json.dumps(gateway.calls[1][1][3])
    # Everything comes again in this mode, so nothing may be asked for first, alone or with a tool.
    assert "the gist of s1 is not in English. Write it in English" in asked and "the notes of 1, 2 are" in asked
    assert "Return the whole plan again as one JSON object" in asked
    assert "with fill_plan" not in asked and "outline again" not in asked and "before you" not in asked


RESTING = plan(item("1", "one", rests_on=["s1"]), item("2", "two", rests_on=["1"]),
               student=[assumption("s1", OTHER["gist"][1])])


def test_putting_a_gist_into_english_is_no_change_of_what_the_points_rest_on():
    whole = reply((OUTLINE, outline(RESTING)), (FILL, filling(RESTING)), (SUBMIT, {}))
    result, gateway = loop([whole, reply(handing_in(set_("s1", gist="new to it")))])
    assert result.completed_after == "" and len(gateway.calls) == 2 and result.plan.reading() == "new to it"
    # Any other change of it is one, also in a later reply.
    result, gateway = loop([whole, reply(set_("s1", gist="new to it")), reply(handing_in(set_("s1", gist="knows it"))),
                            reply((SUBMIT, {}))])
    assert result.completed_after == "" and "Filled before a change" in told(gateway)[-1]
    # So is a change of from that comes with it.
    moved = FILL, {"items": [{"id": "s1", "gist": "new to it"}, {"id": "2", "from": ["s1"]}]}
    result, gateway = loop([whole, reply(handing_in(moved)), reply((SUBMIT, {}))])
    assert "made to them or to what they rest on: 2." in told(gateway)[-1]


def test_a_gist_put_into_english_as_json_holds_nothing_back():
    fixed = {**outline(RESTING), "student": [assumption("s1", "new to it")]}
    result, gateway = loop([as_json({"outline": outline(RESTING), "fill": filling(RESTING)}),
                            as_json({"outline": fixed, "fill": filling(RESTING)})], model="json-resp")
    assert result.completed_after == "" and len(gateway.calls) == 2 and result.plan.reading() == "new to it"


def test_an_outline_alone_as_json_is_asked_for_again_without_an_order_of_steps():
    result, gateway = loop([as_json({"outline": in_chinese(plan())}),
                            as_json({"outline": outline(plan()), "fill": filling(plan())})], model="json-resp")
    asked = json.dumps(gateway.calls[1][1][3])
    assert result.completed_after == "" and "Write the outline again with every gist in English" in asked
    assert "Return the whole plan again as one JSON object" in asked and "before you" not in asked


def test_a_gist_in_chinese_does_not_hold_back_a_point_whose_notes_came_in_english_with_it():
    # The writer reads the notes of a point and not its gist, but it reads the gists about the student.
    whole = (OUTLINE, in_chinese(plan())), (FILL, filling(plan())), (SUBMIT, {})
    result, gateway = loop([reply(*whole)])
    assert result.completed_after == "" and len(gateway.calls) == 1
    about = (OUTLINE, outline(plan(student=[assumption("s1", OTHER["gist"][0])]))), *whole[1:]
    result, gateway = loop([reply(*about), reply((SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 2 and "sent back (s1)" in told(gateway)[-1]


def test_a_plan_sent_back_is_taken_when_nothing_else_comes():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    result, _ = loop([reply((OUTLINE, outline(plan()))), reply(handing_in((FILL, fill))), (None, "HTTP 400 bad")])
    assert result.completed_after and [p.text for p in result.plan.points] == OTHER["notes"][:2]
    result, _ = loop([reply((OUTLINE, in_chinese(plan()))), (None, "HTTP 400 bad")])
    assert result.completed_after and result.gist_used == 2


def test_nothing_is_sent_back_without_time_for_another_reply():
    async def drafted():
        drafting = pd.PlanDrafting(ClaimRunner(), may_hand_off=True)
        drafting.begin_reply()
        return [(await drafting.handle(name, args, Given(), None, may_wait=False))[1]
                for name, args in ((OUTLINE, in_chinese(plan())), handing_in((FILL, filling(plan()))))], drafting

    done, drafting = asyncio.run(drafted())
    assert done == [False, True] and not any("sent_back" in row for row in drafting.revisions)


def test_what_is_sent_back_for_its_language_uses_up_no_change():
    fill = {"items": [{**row, "notes": [line(text)]} for row, text in zip(filling(plan())["items"], OTHER["notes"])]}
    edits = [reply(set_("1", notes=f"version {n}")) for n in range(pd.MAX_REVISIONS - 1)]
    for start in ([reply((OUTLINE, outline(plan()))), reply((FILL, fill)), reply((FILL, filling(plan())))],
                  [reply((OUTLINE, in_chinese(plan()))), reply((OUTLINE, outline(plan()))),
                   reply((FILL, filling(plan())))]):
        result, gateway = loop([*start, *edits, reply((SUBMIT, {}))])
        assert result.completed_after == "revision_limit" and len(gateway.calls) == len(start) + len(edits)


def test_a_turn_that_is_handed_over_is_not_sent_back():
    result, gateway = loop([reply((OUTLINE, {**in_chinese(plan()), "handoff": "academic_affairs"}), (SUBMIT, {}))],
                           may_hand_off=True)
    assert result.completed_after == "" and len(gateway.calls) == 1


def test_a_cancelled_turn_leaves_the_check_at_once():
    entered, release = threading.Event(), threading.Event()

    def verify(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        return Result("成立", [])

    async def cancelled():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=verify), may_hand_off=True)
        task = asyncio.create_task(drafting.handle(OUTLINE, plan(item("1", "one", run=[RIGHT])), Given(), None))
        assert await asyncio.to_thread(entered.wait, 5)
        try:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        assert drafting.revisions == [] and not drafting.usable()

    asyncio.run(cancelled())


def test_every_tool_says_what_it_is_for():
    result, gateway = loop([reply((OUTLINE, plan()), (SUBMIT, {}))])
    tools = {tool["name"]: tool for tool in gateway.calls[0][2]["tools"]}
    assert list(tools)[:3] == [OUTLINE, FILL, SUBMIT] and all(tool["description"] for tool in tools.values())
    assert tools[SUBMIT]["parameters"]["properties"] == {}
    assert "turn_focus" not in json.dumps(tools)
    # Every reason for which a submission is turned down.
    for reason in ("a claim fails", "points to nothing", "used twice", "empty gist", "not filled", "Held back once", "nothing to teach or ask",
                   "not all of it"):
        assert reason in tools[SUBMIT]["description"]
    assert result.attempts == 1


def test_a_label_named_after_the_tag_of_a_source_is_not_sent_back():
    async def search(_request):
        return FOUND

    named = plan(item("1", "Iron stores are low [source 1].", "[source 1]"))
    result, gateway = loop([reply(SEARCH), reply((OUTLINE, named), (SUBMIT, {}))], search=search)
    assert result.completed_after == "" and len(gateway.calls) == 2
    [row] = result.plan.points[0].notes
    assert (row.note, row.basis) == ("Iron stores are low [1].", "[material 1]")


def test_both_tools_say_first_what_language_the_plan_is_in():
    for definition in (dp.outline_tool_definition, dp.fill_tool_definition):
        assert "in English" in definition("responses", may_hand_off=False)["description"].split(":")[0]
