"""The planner writes, edits and submits its plan: every way the loop goes on and ends."""

import asyncio
import json
import time

import pytest
from plans import claim, handed_over, item, teaching_plan
from test_dialogue_planner import FakeGateway, run

from tm.services import dialogue_planner as dp
from tm.services import plan_drafting as pd
from tm.services.calculation.types import Evidence, Result
from tm.services.plan_claims import ClaimRunner
from tm.services.plan_drafting import EDIT, SUBMIT, WRITE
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
    return teaching_plan(points=list(points) or [item("1", "one"), item("2", "two", "[point 1]")], **fields)


def set_(id_, **cells):
    return EDIT, {"edits": [{"action": "set", "id": id_, **cells}]}


def outcomes(result):
    return [(row["action"], row["outcome"]) for row in result.revisions]


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_a_plan_written_and_submitted_together_takes_one_call(model):
    result, gateway = loop([reply((WRITE, plan()), (SUBMIT, {}), model=model)], model=model)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == ""
    assert len(gateway.calls) == 1 and gateway.calls[0][2]["parallel_tool_calls"] is True
    assert outcomes(result) == [("write", "changed"), ("submit", "submitted")]


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_a_wrong_claim_is_named_and_correcting_it_runs_that_claim_alone(model):
    engine = Engine()
    draft = plan(item("1", "one", run=[RIGHT]), item("2", "two", run=[WRONG]))
    fixed = claim("2*x", "x+x", x="real")
    result, gateway = loop([reply((WRITE, draft), (SUBMIT, {}), model=model),
                            reply(set_("2", check={"run": [fixed]}), (SUBMIT, {}), model=model)],
                           model=model, engine=engine)
    written, refused = told(gateway)
    assert written.startswith("Draft 1. Cannot be submitted yet: 2.\n")
    assert "x = x+1  (x: real) -> fails (counterexample x=1)" in written
    assert refused == "Not submitted: 2, as shown with the draft."
    assert result.completed_after == "" and result.plan.points[1].run == (fixed,)
    assert len(engine.seen) == 3 and [row["started"] for row in result.claim_runs] == [2, 1]


def test_changing_the_words_of_a_point_runs_no_claim():
    engine = Engine()
    result, _ = loop([reply((WRITE, plan(item("1", "one", run=[RIGHT])))), reply(set_("1", say="ONE"), (SUBMIT, {}))],
                     engine=engine)
    assert result.plan.said() == "ONE" and len(engine.seen) == 1


def test_a_plan_may_be_submitted_in_a_later_reply():
    result, gateway = loop([reply((WRITE, plan())), reply((SUBMIT, {}))])
    assert result.completed_after == "" and len(gateway.calls) == 2
    assert told(gateway)[0].startswith("Draft 1. No problem found.")


def test_the_full_text_comes_back_once_for_each_change():
    result, gateway = loop([reply((WRITE, plan())),
                            reply(set_("1", say="CHANGED WORDS")), reply((SUBMIT, {}))])
    assert result.completed_after == "" and "".join(told(gateway)).count("1. CHANGED WORDS") == 1


def test_a_citation_of_a_source_that_was_not_given_is_refused_until_it_is_right():
    async def search(_request):
        return FOUND

    # Source 2 was only named, never shown.
    draft = plan(item("1", "one", "[material 1]"), item("2", "two", "[material 2]"), item("3", "three", "[wiki A3]"))
    fix = EDIT, {"edits": [{"action": "set", "id": "2", "basis": "[material 1]"},
                           {"action": "set", "id": "3", "basis": "from [point 1]"}]}
    result, gateway = loop([reply(SEARCH), reply((WRITE, draft), (SUBMIT, {})), reply(fix, (SUBMIT, {}))],
                           search=search)
    assert "Cannot be submitted yet: 2, 3." in told(gateway)[1]
    assert "[material 2] is not a source you were given this turn" in told(gateway)[1]
    assert result.completed_after == "" and result.plan.points[1].basis == "[material 1]"


def test_a_source_searched_for_in_the_same_reply_was_not_yet_read():
    async def search(_request):
        return FOUND

    result, gateway = loop([reply(SEARCH, (WRITE, plan(item("1", "one", "[material 1]"))), (SUBMIT, {})),
                            reply((SUBMIT, {}))], search=search)
    assert "Not submitted: 1" in told(gateway)[2]
    # Having the result now, the planner may submit the same plan.
    assert result.completed_after == "" and result.plan.points[0].basis == "[material 1]"


def test_a_page_that_was_opened_may_be_cited():
    result, _ = loop([reply((dp.PAGE_TOOL_NAME, {"id": "T7"})),
                      reply((WRITE, plan(item("1", "one", "[wiki T7]"))), (SUBMIT, {}))])
    assert result.completed_after == ""


def test_deleting_a_point_names_the_one_that_still_cites_it():
    result, gateway = loop([reply((WRITE, plan())), reply((EDIT, {"edits": [{"action": "delete", "id": "1"}]}),
                                                          (SUBMIT, {})), reply(set_("2", basis=""), (SUBMIT, {}))])
    assert "Cannot be submitted yet: 2." in told(gateway)[1] and "[point 1] is not in this plan" in told(gateway)[1]
    assert [p.id for p in result.plan.points] == ["2"] and result.completed_after == ""


def test_what_cannot_be_decided_never_refuses_a_plan():
    def unsure(_problem, **_limits):
        return Result("无法判断", [])

    draft = plan(item("1", "one", "根据教材第三章", run=[RIGHT, {"lhs": "x"}]))
    result, gateway = loop([reply((WRITE, draft), (SUBMIT, {}))], engine=unsure)
    assert result.completed_after == "" and len(gateway.calls) == 1
    assert result.claim_runs[0]["results"] == {"cannot tell": 1, "not read": 1}


def test_a_change_that_was_not_made_is_not_submitted():
    result, gateway = loop([reply((WRITE, plan())), reply(set_("7", say="x"), (SUBMIT, {})), reply((SUBMIT, {}))])
    edited, submitted = told(gateway)[1:3]
    assert "Not done, edit 1: no item has the id 7." in edited and submitted.startswith("Not submitted: the change")
    assert result.completed_after == ""


@pytest.mark.parametrize("calls, answer", [
    ([(SUBMIT, {})], "there is no plan yet"), ([set_("1", say="x")], "no plan to edit"),
    ([(WRITE, "{broken")], "must be one JSON object"), ([(WRITE, {"points": "x"})], "points: must be a list")])
def test_a_call_that_makes_no_plan_says_why_and_the_next_can(calls, answer):
    result, gateway = loop([reply(*calls), reply((WRITE, plan()), (SUBMIT, {}))])
    assert answer in told(gateway)[0] and result.completed_after == ""


# ── ends without a submission ──


def test_text_without_a_call_is_answered_once_and_then_ends_the_run():
    words = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Here is my plan"}]}],
             "tool_calls": []}, None
    result, gateway = loop([words, words])
    assert isinstance(result, dp.PlannerFailure) and result.detail == "no_plan_call"
    result, _ = loop([reply((WRITE, plan())), words, words])
    assert result.completed_after == "no_plan_call" and result.plan.said() == "one\ntwo"


def test_a_plan_written_out_as_text_is_still_a_plan():
    text = {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(plan())}]}],
            "tool_calls": []}, None
    result, gateway = loop([text])
    assert result.completed_after == "" and result.plan.said() == "one\ntwo" and len(gateway.calls) == 1


def test_a_planner_that_keeps_editing_is_stopped_at_the_limit_with_its_last_draft():
    edits = [reply(set_("1", say=f"version {n}")) for n in range(2, pd.MAX_REVISIONS + 1)]
    result, gateway = loop([reply((WRITE, plan())), *edits])
    assert result.completed_after == "revision_limit" and len(gateway.calls) == pd.MAX_REVISIONS
    assert result.plan.points[0].say == f"version {pd.MAX_REVISIONS}"


def test_at_the_limit_a_draft_of_unusable_form_gives_way_to_the_last_usable_one():
    edits = [reply(set_("1", say="")) for _ in range(pd.MAX_REVISIONS - 1)]
    result, _ = loop([reply((WRITE, plan(item("1", "one", "[material 9]")))), *edits])
    assert result.completed_after == "revision_limit" and result.plan.said() == "one"


def test_a_plan_that_never_had_a_usable_form_is_used_as_far_as_it_can_be():
    broken = plan(item("1", "one"), item("1", "two"), item("3", ""))
    result, _ = loop([reply((WRITE, broken), (SUBMIT, {}))] * 2)
    assert result.completed_after == "same_draft" and result.plan.said() == "one\ntwo"
    result, _ = loop([reply((WRITE, teaching_plan([])), (SUBMIT, {}))] * 2)
    assert isinstance(result, dp.PlannerFailure) and result.detail == "same_draft"


def test_submitting_the_same_wrong_draft_again_ends_the_run():
    draft = plan(item("1", "one", run=[WRONG]))
    result, gateway = loop([reply((WRITE, draft), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert result.completed_after == "same_draft" and result.plan.said() == "one" and len(gateway.calls) == 2


def test_submitting_without_a_plan_uses_up_the_idle_replies():
    result, gateway = loop([reply((SUBMIT, {}))] * 5)
    assert isinstance(result, dp.PlannerFailure) and result.detail == "no_plan_call"
    assert len(gateway.calls) == dp.MAX_IDLE_REPLIES


def test_at_the_limit_a_draft_without_problems_is_taken_before_a_later_one_with_some():
    result, _ = loop([reply((WRITE, plan(item("1", "right", run=[RIGHT])))),
                      reply(set_("1", say="wrong", check={"run": [WRONG]}), (SUBMIT, {})), reply((SUBMIT, {}))])
    assert result.completed_after == "same_draft" and result.plan.said() == "right"


def test_an_edit_made_in_part_is_not_the_plan_that_is_taken():
    half = EDIT, {"edits": [{"action": "delete", "id": "1"}, {"action": "add", "id": "3", "say": "new", "after": "9"}]}
    draft = plan(item("1", "one"), item("2", "two"))
    result, _ = loop([reply((WRITE, draft)), reply(half), ({}, "content_filtered")])
    assert result.completed_after and result.plan.said() == "one\ntwo"
    # Shown to the planner and submitted by it, the same draft is what it wants.
    result, _ = loop([reply((WRITE, draft)), reply(half), reply((SUBMIT, {}))])
    assert result.completed_after == "" and result.plan.said() == "two"


def test_starting_again_gives_the_new_draft_its_own_time_and_the_first_word():
    async def drafts():
        drafting = pd.PlanDrafting(ClaimRunner(verify_fn=Engine()))
        await drafting.handle(WRITE, plan(item("1", "old")), Given(), None)
        drafting._usable_since -= pd.REVISION_SECONDS
        assert drafting.over() == "revision_time"
        drafting.forget()
        assert drafting.over() == "" and drafting.best()[0].said() == "old"
        await drafting.handle(WRITE, plan(item("1", "new", run=[WRONG])), Given(), None)
        assert drafting.seconds_left() > pd.REVISION_SECONDS - 5 and drafting.best()[0].said() == "new"

    asyncio.run(drafts())


def test_a_draft_that_was_good_enough_is_not_improved_forever(monkeypatch):
    monkeypatch.setattr(pd, "REVISION_SECONDS", pd.LEAST_CALL_SECONDS - 1)
    result, gateway = loop([reply((WRITE, plan(item("1", "one", "[material 9]"))), (SUBMIT, {}))])
    assert result.completed_after == "revision_time" and len(gateway.calls) == 1


def test_a_call_that_fails_after_a_draft_leaves_the_draft():
    result, _ = loop([reply((WRITE, plan())), ({}, "content_filtered")])
    assert result.plan.said() == "one\ntwo" and result.completed_after


def test_a_model_that_stops_answering_after_a_draft_costs_no_more_than_the_revision_time(monkeypatch):
    monkeypatch.setattr(pd, "REVISION_SECONDS", 0.3)
    monkeypatch.setattr(pd, "LEAST_CALL_SECONDS", 0.05)

    class Silent(FakeGateway):
        async def responses_tools(self, *args, **kwargs):
            if self.calls:
                await asyncio.sleep(30)
            return await super().responses_tools(*args, **kwargs)

    result = run(Silent([reply((WRITE, plan()))]))
    assert result.completed_after == "timeout" and result.latency_seconds < 5


# ── handing the turn over ──


def test_a_turn_handed_over_needs_no_points_and_runs_no_claim():
    engine = Engine()
    raw = {**handed_over("看看进度"), "points": [item("1", "one", "[material 9]", [WRONG])]}
    result, gateway = loop([reply((WRITE, raw), (SUBMIT, {}))], engine=engine)
    assert result.plan.handoff == "academic_affairs" and result.plan.handoff_request == "看看进度"
    assert engine.seen == [] and len(gateway.calls) == 1 and result.completed_after == ""


def test_a_plan_may_turn_into_a_handoff():
    result, _ = loop([reply((WRITE, plan(item("1", "one", "[material 9]")))),
                      reply((EDIT, {"edits": [], "handoff": "academic_affairs"}), (SUBMIT, {}))])
    assert result.plan.handoff == "academic_affairs" and result.completed_after == ""


# ── what is kept of it ──


def test_the_record_says_what_happened_and_nothing_that_was_said(caplog):
    caplog.set_level("INFO")
    secret = claim("SECRET_X", "SECRET_X+1", SECRET_X="real")
    draft = plan(item("1", "SECRET words", "SECRET basis [material 9]", [secret]), item("SECRET id", "SECRET too"))
    result, _ = loop([reply((WRITE, draft), (SUBMIT, {})),
                      reply((EDIT, {"edits": [{"action": "set", "id": "SECRET id", "say": "SECRET"},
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
        task = asyncio.create_task(drafting.handle(WRITE, plan(item("1", "one", run=[RIGHT])), Given(), None))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert drafting.revisions == [] and not drafting.usable()

    asyncio.run(cancelled())


def test_every_tool_says_what_it_is_for():
    result, gateway = loop([reply((WRITE, plan()), (SUBMIT, {}))])
    tools = {tool["name"]: tool for tool in gateway.calls[0][2]["tools"]}
    assert list(tools)[:3] == [WRITE, EDIT, SUBMIT] and all(tool["description"] for tool in tools.values())
    assert tools[SUBMIT]["parameters"]["properties"] == {}
    assert "turn_focus" not in json.dumps(tools)
    # Every reason for which a submission is turned down.
    for reason in ("a claim fails", "points to nothing", "used twice", "empty say", "empty check", "nothing to teach or ask",
                   "not all of it"):
        assert reason in tools[SUBMIT]["description"]
    assert result.attempts == 1
