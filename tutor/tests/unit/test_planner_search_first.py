"""Every turn that can search begins with a search, and a search that runs out of time is sent once more."""

import asyncio

from plans import item
import pytest
from test_dialogue_planner import (
    GOOD,
    HISTORY,
    PROMPTS,
    FakeGateway,
    arm,
    chat_call,
    plan,
    responses_call,
    search_call,
)
from virtual_time import run_virtual

from tm.services import dialogue_planner as dp

SOURCES = '<sources><source id="1">[学生课程用的] Nyquist rate: twice the highest frequency</source></sources>'
NAMED = {"responses": {"type": "function", "name": dp.SEARCH_TOOL_NAME},
         "chat": {"type": "function", "function": {"name": dp.SEARCH_TOOL_NAME}}}
REFUSED = 'HTTP 400: {"error": {"message": "Thinking mode does not support this tool_choice"}}'


@pytest.fixture(autouse=True)
def no_refusals_yet(monkeypatch):
    """What a model refused is kept for the process; each test starts from none."""
    monkeypatch.setattr(dp, "_NAMED_CHOICE_REFUSED", set())


async def finds(request):
    return {"sources": SOURCES}


def model_of(protocol):
    return "chat" if protocol == "chat" else "resp"


def submit(protocol, plan_args=GOOD):
    return chat_call(plan_args) if protocol == "chat" else responses_call(plan_args)


def planned(gateway, model="resp", words="简述奈奎斯特采样定理", runner=asyncio.run, **context):
    context.setdefault("search", finds)
    ctx = dp.PlannerContext(gateway=gateway, prompts=PROMPTS, **context)
    return runner(dp.run_planner(arm(model), HISTORY, words, ctx))


def tool_names(request):
    return [tool.get("function", tool)["name"] for tool in request[2]["tools"]]


def choice(request):
    return request[2]["tool_choice"]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_the_first_reply_is_asked_for_by_naming_the_search(protocol):
    cited = plan(points=[item("1", "Nyquist rate [1]", "[material 1]")])
    gateway = FakeGateway([search_call(protocol=protocol), submit(protocol, cited)])
    result = planned(gateway, model_of(protocol))
    assert isinstance(result, dp.PlannerResult) and result.plan.said() == "Nyquist rate [1]"
    first, then = gateway.calls
    assert choice(first) == NAMED[protocol]
    # The plan tools stay on offer, so the request is the usual one but for its choice.
    assert dp.SEARCH_TOOL_NAME in tool_names(first) and "submit_plan" in tool_names(first)
    assert choice(then) == "required"


@pytest.mark.parametrize("words", ["对", "继续"])
def test_a_turn_of_one_word_begins_with_a_search_too(words):
    seen = []

    async def search(request):
        seen.append(request)
        return {"sources": SOURCES}

    gateway = FakeGateway([submit("responses")])
    assert isinstance(planned(gateway, words=words, search=search), dp.PlannerResult)
    assert choice(gateway.calls[0]) == NAMED["responses"]
    assert len(seen) == 1


def test_a_turn_that_cannot_search_names_no_tool():
    gateway = FakeGateway([submit("responses")])
    assert isinstance(planned(gateway, search=None), dp.PlannerResult)
    assert [choice(request) for request in gateway.calls] == ["required"]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_a_model_that_refuses_the_named_search_is_offered_the_search_alone_from_then_on(protocol):
    gateway = FakeGateway([({}, REFUSED), search_call(protocol=protocol), submit(protocol)])
    assert isinstance(planned(gateway, model_of(protocol)), dp.PlannerResult)
    refused, alone, plan_request = gateway.calls
    assert choice(refused) == NAMED[protocol]
    assert (tool_names(alone), choice(alone)) == ([dp.SEARCH_TOOL_NAME], "required")
    assert choice(plan_request) == "required" and "submit_plan" in tool_names(plan_request)

    later = FakeGateway([search_call(protocol=protocol), submit(protocol)])
    assert isinstance(planned(later, model_of(protocol)), dp.PlannerResult)
    assert (tool_names(later.calls[0]), choice(later.calls[0])) == ([dp.SEARCH_TOOL_NAME], "required")


def test_another_model_still_gets_the_named_search_after_one_refused():
    assert isinstance(planned(FakeGateway([({}, REFUSED), search_call(), submit("responses")])), dp.PlannerResult)
    other = FakeGateway([search_call(protocol="chat"), submit("chat")])
    assert isinstance(planned(other, "chat"), dp.PlannerResult)
    assert choice(other.calls[0]) == NAMED["chat"]


@pytest.mark.parametrize("error", ["HTTP 400: bad", "HTTP 400: tool_choice: failed to deserialize the JSON body",
                                   "HTTP 500: tool_choice not supported"])
def test_an_error_that_is_not_a_refusal_of_the_named_search_is_not_taken_as_one(error):
    gateway = FakeGateway([({}, error)] * (dp.MAX_CALL_RETRIES + 1))
    assert isinstance(planned(gateway, runner=run_virtual), dp.PlannerFailure)
    assert dp._NAMED_CHOICE_REFUSED == set()
    assert all(choice(request) == NAMED["responses"] for request in gateway.calls)


def test_a_first_reply_without_a_search_is_dropped_and_asked_for_again():
    early, late = plan("Planned before any search"), plan(points=[item("1", "Nyquist rate [1]", "[material 1]")])
    gateway = FakeGateway([submit("responses", early), search_call(), submit("responses", late)], obeys_choice=False)
    result = planned(gateway)
    assert isinstance(result, dp.PlannerResult) and result.plan.said() == "Nyquist rate [1]"
    dropped, again, _plan = gateway.calls
    # Asked again as it was asked first: nothing of the dropped reply is in the conversation.
    assert again[1][3] == dropped[1][3] and choice(again) == NAMED["responses"]


def test_a_second_reply_without_a_search_is_used_as_it_is():
    seen = []

    async def search(request):
        seen.append(request)
        return {"sources": SOURCES}

    gateway = FakeGateway([submit("responses", plan("First")), submit("responses", plan("Second"))],
                          obeys_choice=False)
    result = planned(gateway, search=search)
    assert isinstance(result, dp.PlannerResult) and result.plan.said() == "Second"
    assert len(gateway.calls) == 2 and seen == []


def test_a_dropped_reply_does_not_count_as_one_that_got_no_nearer_to_a_plan():
    silent = ({"output": [{"type": "message", "content": [{"type": "output_text", "text": "Let me think."}]}],
               "tool_calls": []}, None)
    gateway = FakeGateway([silent, silent, submit("responses")], obeys_choice=False)
    assert isinstance(planned(gateway), dp.PlannerResult)
    assert len(gateway.calls) == dp.MAX_IDLE_REPLIES + 1


@pytest.mark.parametrize("request_args", [
    {"material": "reference", "content": "Nyquist rate definition"},
    {"material": "nowhere", "content": "Nyquist rate definition"},
], ids=["answered_without_search", "unusable"])
def test_a_search_asked_for_counts_even_when_none_ran(request_args):
    async def search(request):
        raise AssertionError("not searched")

    gateway = FakeGateway([search_call(request_args), submit("responses")])
    result = planned(gateway, search=search,
                     known_answer=lambda request: ("all_given", {"sources": "Everything was given."}))
    assert isinstance(result, dp.PlannerResult)
    assert choice(gateway.calls[1]) == "required"


def test_a_search_that_runs_out_of_time_is_sent_once_more():
    attempts = []

    async def search(request):
        attempts.append(request)
        if len(attempts) == 1:
            await asyncio.Event().wait()
        return {"sources": SOURCES}

    gateway = FakeGateway([search_call(), submit("responses")])
    result = planned(gateway, search=search, runner=run_virtual)
    assert isinstance(result, dp.PlannerResult)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert "Nyquist rate" in str(gateway.calls[-1]) and dp.SEARCH_FAILED not in str(gateway.calls[-1])
    assert {"outcome": "retried", "material": "reference", "reasons": ["timeout"]} in result.search_notes


def test_a_search_that_runs_out_of_time_twice_is_reported_as_not_finished():
    attempts = []

    async def search(request):
        attempts.append(request)
        await asyncio.Event().wait()

    gateway = FakeGateway([search_call(), submit("responses")])
    result = planned(gateway, search=search, runner=run_virtual)
    assert isinstance(result, dp.PlannerResult)
    assert len(attempts) == 2 and dp.SEARCH_FAILED in str(gateway.calls[-1])


def test_a_search_that_fails_otherwise_is_not_sent_again():
    attempts = []

    async def search(request):
        attempts.append(request)
        raise RuntimeError("synthetic")

    gateway = FakeGateway([search_call(), submit("responses")])
    assert isinstance(planned(gateway, search=search), dp.PlannerResult)
    assert len(attempts) == 1 and dp.SEARCH_FAILED in str(gateway.calls[-1])


@pytest.mark.parametrize(("budget", "tries", "note"), [
    (10.05, 1, None), (10.0, 0, {"outcome": "refused", "material": "reference", "reasons": ["no_time_left"]}),
], ids=["no_time_for_another", "no_time_for_one"])
def test_a_search_is_sent_again_only_in_the_time_that_is_left(monkeypatch, budget, tries, note):
    # Without time for waiting on tools, the run's limit is its budget, less what is kept for submitting.
    monkeypatch.setattr(dp, "TOOL_WAIT_SECONDS", 0.0)
    attempts = []

    async def search(request):
        attempts.append(request)
        await asyncio.Event().wait()

    gateway = FakeGateway([search_call(), submit("responses")])
    result = planned(gateway, search=search, budget_seconds=budget, runner=run_virtual)
    assert isinstance(result, dp.PlannerResult)
    assert len(attempts) == tries and dp.SEARCH_FAILED in str(gateway.calls[-1])
    assert note is None or note in result.search_notes
