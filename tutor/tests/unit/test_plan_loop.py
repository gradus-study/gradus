"""The planner writes, edits and submits its plan: every way the loop goes on and ends."""

import asyncio
import json
import time

import pytest
from plans import assumption, claim, filling, handed_over, item, outline, plan_calls, teaching_plan
from test_dialogue_planner import FakeGateway, run

from tm.services import dialogue_planner as dp
from tm.services import plan_drafting as pd
from tm.services.calculation.types import Evidence, Result
from tm.services.plan_claims import ClaimRunner
from tm.services.plan_drafting import FILL, SUBMIT, OUTLINE
from tm.services.teaching_plan import Given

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


def set_(id_, **cells):
    return FILL, {"items": [{"action": "set", "id": id_, **cells}]}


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
    assert written.startswith("Draft 1. Cannot be submitted yet: 2.\n")
    assert "x = x+1  (x: real) -> fails (counterexample x=1)" in written
    assert refused == "Not submitted: 2, as shown with the draft."
    assert result.completed_after == "" and result.plan.points[1].run == (fixed,)
    assert len(engine.seen) == 3 and [row["started"] for row in result.claim_runs] == [2, 1]


def test_changing_the_words_of_a_point_runs_no_claim():
    engine = Engine()
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", run=[RIGHT])))), reply(set_("1", say="ONE"), (SUBMIT, {}))],
                     engine=engine)
    assert result.plan.said() == "ONE" and len(engine.seen) == 1


def test_a_plan_may_be_submitted_in_a_later_reply():
    result, gateway = loop([reply((OUTLINE, plan())), reply((SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 2
    assert told(gateway)[0].startswith("Draft 1. No problem found.")


def test_the_full_text_comes_back_once_for_each_change():
    result, gateway = loop([reply((OUTLINE, plan())),
                            reply(set_("1", say="CHANGED WORDS")), reply((SUBMIT, {}))])
    assert result.completed_after == "" and "".join(told(gateway)).count("say: CHANGED WORDS") == 1


def test_a_citation_of_a_source_that_was_not_given_is_refused_until_it_is_right():
    async def search(_request):
        return FOUND

    # Source 2 was only named, never shown.
    draft = plan(item("1", "one", "[material 1]"), item("2", "two", "[material 2]"), item("3", "three", "[wiki A3]"))
    fix = FILL, {"items": [{"action": "set", "id": "2", "basis": "[material 1]"},
                           {"action": "set", "id": "3", "basis": "", "from": ["1"]}]}
    result, gateway = loop([reply(SEARCH), reply((OUTLINE, draft), (SUBMIT, {})), reply(fix, (SUBMIT, {}))],
                           search=search)
    assert "Cannot be submitted yet: 2, 3." in told(gateway)[1]
    assert "[material 2] is not a source you were given this turn" in told(gateway)[1]
    assert result.completed_after == "" and result.plan.points[1].basis == "[material 1]"


def test_a_source_searched_for_in_the_same_reply_was_not_yet_read():
    async def search(_request):
        return FOUND

    result, gateway = loop([reply(SEARCH, (OUTLINE, plan(item("1", "one", "[material 1]"))), (SUBMIT, {})),
                            reply((SUBMIT, {}))], search=search)
    assert "Not submitted: 1" in told(gateway)[2]
    # Having the result now, the planner may submit the same plan.
    assert result.completed_after == "" and result.plan.points[0].basis == "[material 1]"


def test_a_page_that_was_opened_may_be_cited():
    result, _ = loop([reply((dp.PAGE_TOOL_NAME, {"id": "T7"})),
                      reply((OUTLINE, plan(item("1", "one", "[wiki T7]"))), (SUBMIT, {}))])
    assert result.completed_after == ""


def test_deleting_a_point_names_the_one_that_still_cites_it():
    result, gateway = loop([reply((OUTLINE, plan())), reply((FILL, {"items": [{"action": "delete", "id": "1"}]}),
                                                          (SUBMIT, {})), reply(set_("2", **{"from": []}), (SUBMIT, {}))])
    assert "Cannot be submitted yet: 2." in told(gateway)[1] and "from: 1 is not in this plan" in told(gateway)[1]
    assert [p.id for p in result.plan.points] == ["2"] and result.completed_after == ""


def test_what_cannot_be_decided_never_refuses_a_plan():
    def unsure(_problem, **_limits):
        return Result("无法判断", [])

    draft = plan(item("1", "one", "根据教材第三章", run=[RIGHT, {"lhs": "x"}]))
    result, gateway = loop([reply((OUTLINE, draft), (SUBMIT, {}))], engine=unsure)
    assert result.completed_after == "" and len(gateway.calls) == 1
    assert result.claim_runs[0]["results"] == {"cannot tell": 1, "not read": 1}


def test_a_change_that_was_not_made_is_not_submitted():
    result, gateway = loop([reply((OUTLINE, plan())), reply(set_("7", say="x"), (SUBMIT, {})), reply((SUBMIT, {}))])
    edited, submitted = told(gateway)[1:3]
    assert "Not done, entry 1: no item has the id 7;" in edited and submitted.startswith("Not submitted: the change")
    assert result.completed_after == ""


@pytest.mark.parametrize("calls, answer", [
    ([(SUBMIT, {})], "there is no plan yet"), ([set_("1", say="x")], "no plan to fill"),
    ([(OUTLINE, "{broken")], "must be one JSON object"), ([(OUTLINE, {"points": "x"})], "points: must be a list")])
def test_a_call_that_makes_no_plan_says_why_and_the_next_can(calls, answer):
    result, gateway = loop([reply(*calls), reply((OUTLINE, plan()), (SUBMIT, {}))])
    assert answer in told(gateway)[0] and result.completed_after == ""


# ── the outline first ──

CHAIN = plan(item("1", "one", gist="first", rests_on=["s1"]), item("2", "two", gist="second", rests_on=["1"]),
             item("3", "three", gist="third", rests_on=["2"]), item("4", "four", gist="apart"),
             student=[assumption("s1", "knows sums")], question=item("q1", "why?", gist="whether", rests_on=["3"]))
OUTLINED, FILLED = (OUTLINE, outline(CHAIN)), (FILL, filling(CHAIN))


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_the_outline_is_listed_back_and_then_filled(model):
    result, gateway = loop([reply(OUTLINED, model=model), reply(FILLED, (SUBMIT, {}), model=model)], model=model)
    assert told(gateway) == ["Outline. To fill: 1, 2, 3, 4, q1.\nstudent:\ns1. knows sums\n   basis: guess\npoints:\n"
                             "1. first  <- s1\n2. second  <- 1\n3. third  <- 2\n4. apart\nquestion:\nq1. whether  <- 3"]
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
    assert filled.startswith("Draft 2. To fill: 4, q1.\n") and "PROBLEM" not in filled
    assert refused == "Not submitted. Not filled: 4, q1."
    assert result.completed_after == "" and result.plan.unfilled == ()


def test_an_outline_can_change_while_it_is_filled():
    fill = {"items": [{"action": "delete", "id": "2"}, {"id": "3", "from": ["1"], "gist": "now third"},
                      {"action": "add", "id": "5", "gist": "new", "from": ["4"], "say": "five"},
                      *[row for row in filling(CHAIN)["items"] if row["id"] != "2"]]}
    result, _ = loop([reply(OUTLINED), reply((FILL, fill), (SUBMIT, {}))])
    assert result.completed_after == "" and [p.id for p in result.plan.points] == ["1", "3", "4", "5"]


def test_a_submission_that_could_not_know_what_rests_on_a_changed_gist_is_held_back_once():
    change = set_("1", gist="other", say="ONE")
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(change, (SUBMIT, {})), reply((SUBMIT, {}))])
    changed, held = told(gateway)[2:4]
    assert "The gist of 1 changed. Already filled and resting on it: 2, 3 (through 2), q1 (through 3)." in changed
    assert held.startswith("Not submitted yet.") and "they rest on: 2, 3, q1." in held
    # Told of it, the planner may leave them as they are.
    assert result.completed_after == "" and result.plan.points[1].say == "two"
    assert [row["outcome"] for row in result.revisions[-2:]] == ["held", "submitted"]
    assert result.revisions[-2]["dependents"] == 3


def test_the_same_place_is_not_held_back_again():
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("3", gist="other"), (SUBMIT, {})),
                            reply(set_("3", gist="another"), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 4
    # A reminder that was read before the submission counts as given.
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("3", gist="other")),
                            reply(set_("3", say="new"), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 4


@pytest.mark.parametrize("calls", [
    [(FILL, {"items": [{"id": "3", "gist": "other"}, {"id": "q1", "say": "WHY"}]})],
    [set_("3", gist="other"), set_("q1", say="WHY")],
    [set_("4", gist="other")],
    [(FILL, {"items": [{"id": "3", "gist": "other"}, {"action": "delete", "id": "q1"}]})],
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
    monkeypatch.setattr(pd, "MAX_REVISIONS", 3)
    result, gateway = loop([reply(OUTLINED), reply(FILLED), reply(set_("1", gist="other"), (SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 3
    assert result.revisions[-1]["outcome"] == "submitted" and result.revisions[-1]["dependents"] == 3

    async def submitted():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()))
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
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()))
        await drafting.handle(*OUTLINED, Given(), None)
        assert drafting.seconds_left() == float("inf") and drafting.has_draft() and not drafting.usable()
        await drafting.handle(*FILLED, Given(), None)
        assert drafting.seconds_left() <= pd.REVISION_SECONDS and drafting.usable()

    asyncio.run(seconds())


def as_text(value):
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}],
            "tool_calls": []}, None


def test_an_outline_and_its_filling_written_out_as_text_are_a_plan():
    whole = {"outline": outline(CHAIN), "fill": filling(CHAIN)}
    result, gateway = loop([as_text(whole)])
    assert result.completed_after == "" and result.plan.said().startswith("one\ntwo") and len(gateway.calls) == 1
    result, gateway = loop([as_text({**whole, "fill": filling(CHAIN)["items"]})])
    assert result.completed_after == ""
    handover = {"outline": handed_over("看看进度"), "fill": {"items": []}}
    result, _ = loop([as_text(handover)])
    assert result.plan.handoff == "academic_affairs" and result.completed_after == ""
    result, gateway = loop([as_text({"outline": outline(CHAIN)}), as_text(whole)])
    assert "Not filled: 1, 2, 3, 4, q1." in json.dumps(gateway.calls[1][1][3]) and result.completed_after == ""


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
    edits = [reply(set_("1", say=f"version {n}")) for n in range(2, pd.MAX_REVISIONS + 1)]
    result, gateway = loop([reply((OUTLINE, plan())), *edits])
    assert result.completed_after == "revision_limit" and len(gateway.calls) == pd.MAX_REVISIONS
    assert result.plan.points[0].say == f"version {pd.MAX_REVISIONS}"


def test_at_the_limit_a_draft_of_unusable_form_gives_way_to_the_last_usable_one():
    edits = [reply(set_("1", say="")) for _ in range(pd.MAX_REVISIONS - 1)]
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", "[material 9]")))), *edits])
    assert result.completed_after == "revision_limit" and result.plan.said() == "one"


def test_a_plan_that_never_had_a_usable_form_is_used_as_far_as_it_can_be():
    broken = plan(item("1", "one"), item("1", "two"), item("3", "", gist=""))
    result, _ = loop([reply((OUTLINE, broken), (SUBMIT, {}))] * 2)
    assert result.completed_after == "same_draft" and result.plan.said() == "one\ntwo"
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
                      reply(set_("1", say="wrong", run=[WRONG]), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert result.completed_after == "same_draft" and result.plan.said() == "right"


def test_an_edit_made_in_part_is_not_the_plan_that_is_taken():
    half = FILL, {"items": [{"action": "delete", "id": "1"}, {"action": "add", "id": "3", "say": "new", "after": "9"}]}
    draft = plan(item("1", "one"), item("2", "two"))
    result, _ = loop([reply((OUTLINE, draft)), reply(half), ({}, "content_filtered")])
    assert result.completed_after and result.plan.said() == "one\ntwo"
    # Shown to the planner and submitted by it, the same draft is what it wants.
    result, _ = loop([reply((OUTLINE, draft)), reply(half), reply((SUBMIT, {}))])
    assert result.completed_after == "" and result.plan.said() == "two"


def test_starting_again_gives_the_new_draft_its_own_time_and_the_first_word():
    async def drafts():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()))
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
                await asyncio.sleep(30)
            return await super().responses_tools(*args, **kwargs)

    result = run(Silent([reply((OUTLINE, plan()))]))
    assert result.completed_after == "timeout" and result.latency_seconds < 5


# ── handing the turn over ──


def test_a_turn_handed_over_needs_no_points_and_runs_no_claim():
    engine = Engine()
    raw = {**handed_over("看看进度"), "points": [item("1", "one", "[material 9]", [WRONG])]}
    result, gateway = loop([reply((OUTLINE, raw), (SUBMIT, {}))], engine=engine)
    assert result.plan.handoff == "academic_affairs" and result.plan.handoff_request == "看看进度"
    assert engine.seen == [] and len(gateway.calls) == 1 and result.completed_after == ""


def test_a_plan_may_turn_into_a_handoff():
    result, _ = loop([reply((OUTLINE, plan(item("1", "one", "[material 9]")))),
                      reply((FILL, {"items": [], "handoff": "academic_affairs"}), (SUBMIT, {}))])
    assert result.plan.handoff == "academic_affairs" and result.completed_after == ""


# ── what is kept of it ──


def test_the_record_says_what_happened_and_nothing_that_was_said(caplog):
    caplog.set_level("INFO")
    secret = claim("SECRET_X", "SECRET_X+1", SECRET_X="real")
    draft = plan(item("1", "SECRET words", "SECRET basis [material 9]", [secret]), item("SECRET id", "SECRET too"))
    result, _ = loop([reply((OUTLINE, draft), (SUBMIT, {})),
                      reply((FILL, {"items": [{"action": "set", "id": "SECRET id", "say": "SECRET"},
                                              {"action": "delete", "id": "1"}]}), (SUBMIT, {}))])
    first = result.revisions[0]
    assert first["items"] == ["1", "(other)"] and first["problems"] == {"missing_citation": 1}
    assert result.revisions[1]["problems"] == {"missing_citation": 1}
    assert all(row["seconds"] >= 0 for row in result.revisions)
    logged = json.dumps([result.revisions, result.claim_runs]) + caplog.text
    assert "SECRET" not in logged and "planner_plan_revision" in caplog.text and "planner_claims" in caplog.text
    # The words themselves are in the archive of the model's calls.
    assert "SECRET words" in json.dumps(result.raw, ensure_ascii=False)


def test_a_cancelled_turn_leaves_the_check_at_once():
    async def cancelled():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=lambda *_a, **_k: time.sleep(0.3)))
        task = asyncio.create_task(drafting.handle(OUTLINE, plan(item("1", "one", run=[RIGHT])), Given(), None))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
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
