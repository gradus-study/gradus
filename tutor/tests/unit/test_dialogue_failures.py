"""A dialogue turn survives a passing model failure. Real gateway, scripted HTTP."""

import asyncio
import json
import time

import httpx2
import pytest
from tm.infra.model_gateway import ModelGateway
from tm.infra.prompt_registry import PromptRegistry
from tm.infra.registry import ModelRegistry
from tm.services import dialogue_planner as dp
from tm.services import dialogue_writer as dw
from tm.services.dialogue_arms import EffectiveArm
from virtual_time import run_virtual

PROMPTS = PromptRegistry()
PLAN = {
    "reading": "Asks why sampling aliases.", "point": "混叠", "shape": "Short explanation",
    "content_notes": "采样后 $f$ 与 $f+f_s$ 的样本相同", "question_goal": "none", "point_closed": "",
    "handoff": "none",
}
HISTORY = [{"role": "user", "content": "为什么采样前要先滤波？"},
           {"role": "assistant", "content": "先看采样之后有哪些频率分不开。"}]
#: Over 200 characters without an end: the check that asks for a second draft.
OPEN = "采样之后，" + "频率为 f 和 f+fs 的两个正弦在每个采样时刻取到的值完全一样，" * 8 + "所以滤波器"
WHOLE = "采样之后两个频率的样本完全一样，所以事后滤波分不开它们。"


class Upstream:
    """One scripted answer per request: a response, an exception to raise, or a delay in seconds."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.bodies = []

    async def __call__(self, request):
        self.bodies.append(json.loads(request.content))
        answer = self.answers.pop(0)
        if isinstance(answer, (int, float)):
            await asyncio.sleep(answer)
            answer = httpx2.ReadTimeout("silent")
        if isinstance(answer, Exception):
            raise answer
        return answer


def gateway(upstream):
    registry = ModelRegistry({
        "providers": {"p": {"base_url": "http://stub/v1", "api_key_fallback": "k"}},
        "models": [{"id": "resp", "provider": "p", "model": "r"},
                   {"id": "chat", "provider": "p", "model": "c", "protocol": "chat"}]})
    return ModelGateway(registry, transport=httpx2.MockTransport(upstream))


def sse(*events):
    body = "".join("data: " + json.dumps(event, ensure_ascii=False) + "\n\n" for event in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                          content=(body + "data: [DONE]\n\n").encode())


def tool(name, arguments, protocol, number=1):
    arguments = json.dumps(arguments, ensure_ascii=False)
    if protocol == "chat":
        return httpx2.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [{
                "id": f"c{number}", "type": "function",
                "function": {"name": name, "arguments": arguments}}]}}]})
    item = {"type": "function_call", "id": f"f{number}", "call_id": f"c{number}", "name": name,
            "arguments": arguments}
    return sse({"type": "response.output_item.done", "output_index": 0, "item": item},
               {"type": "response.completed", "response": {"status": "completed", "output": [item]}})


def planned(number=1):
    return tool("submit_plan", PLAN, "responses", number)


def streamed(text, finish="stop"):
    return sse({"choices": [{"index": 0, "delta": {"content": text}}]},
               *([{"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}] if finish else []))


def whole(text, finish="stop"):
    return httpx2.Response(200, json={"choices": [{
        "finish_reason": finish, "message": {"role": "assistant", "content": text}}]})


def busy():
    return httpx2.Response(503, text="busy")


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    for module in (dp, dw):
        monkeypatch.setattr(module, "TRANSIENT_RETRY_DELAY_SECONDS", 0)


def run_planner(upstream, protocol="responses", *, run=asyncio.run, **context):
    context = dp.PlannerContext(gateway=gateway(upstream), prompts=PROMPTS, **context)
    arm = EffectiveArm(arm="a", planner_model="chat" if protocol == "chat" else "resp")
    return run(dp.run_planner(arm, HISTORY, "那事后再滤呢", context))


def writer_call(upstream, **context):
    plan = dp.validate_plan(PLAN)
    arm = EffectiveArm(arm="a", writer_model="chat")
    request = dw.build_writer_messages(plan, HISTORY, "那事后再滤呢", (), dw.CourseNotation(), arm,
                                       prompts=PROMPTS)
    return dw.write_turn(arm, request, dw.WriterContext(gateway=gateway(upstream), **context))


def write(upstream, **context):
    return asyncio.run(writer_call(upstream, **context))


# ── planner ──


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("failure", [
    lambda: httpx2.ConnectError("reset"), lambda: httpx2.ReadTimeout("silent"),
    lambda: httpx2.RemoteProtocolError("closed"), busy,
])
def test_planner_asks_again_after_a_passing_failure(protocol, failure):
    upstream = Upstream(tool("open_page", {"id": "A1"}, protocol), failure(),
                        tool("submit_plan", PLAN, protocol, 2))
    result = run_planner(upstream, protocol, budget_seconds=90)
    assert isinstance(result, dp.PlannerResult), result
    assert result.attempts == 3 and result.wiki_opened == ("A1",)
    # The repeated request is the same one: the page is neither lost nor opened twice.
    assert upstream.bodies[1] == upstream.bodies[2]


def test_planner_asks_again_after_a_stream_that_breaks_or_a_cut_off_answer():
    broken = sse({"type": "response.output_item.added", "output_index": 0, "item": {
        "type": "function_call", "id": "f1", "call_id": "c1", "name": "submit_plan"}})
    cut = sse({"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}})
    result = run_planner(Upstream(broken, cut, tool("submit_plan", PLAN, "responses")))
    assert isinstance(result, dp.PlannerResult) and result.attempts == 3


def test_planner_retries_are_bounded_and_a_refused_request_is_not_repeated():
    upstream = Upstream(*[busy() for _ in range(9)])
    result = run_planner(upstream)
    assert result.reason == "call_failed" and len(upstream.bodies) == 1 + dp.MAX_CALL_RETRIES
    upstream = Upstream(httpx2.Response(400, text="bad"), busy())
    assert run_planner(upstream).reason == "call_failed" and len(upstream.bodies) == 1


@pytest.mark.parametrize("protocol, reason, calls, error", [
    ("chat", "content_filter", 1, "content_filtered"), ("chat", "length", 2, None),
    ("responses", "content_filter", 1, "content_filtered"), ("responses", "max_output_tokens", 2, None),
])
def test_a_filtered_plan_is_not_asked_for_again_a_cut_off_one_is(protocol, reason, calls, error):
    first = whole("", reason) if protocol == "chat" else sse({
        "type": "response.incomplete", "response": {
            "status": "incomplete", "incomplete_details": {"reason": reason}}})
    upstream = Upstream(first, tool("submit_plan", PLAN, protocol))
    result = run_planner(upstream, protocol)
    assert len(upstream.bodies) == calls
    assert (result.detail if error else result.plan.point) == (error or PLAN["point"])


def test_one_silent_call_leaves_time_to_ask_again(monkeypatch):
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 0.1)
    upstream = Upstream(30, tool("submit_plan", PLAN, "chat"))

    async def timed(planner):
        started = time.monotonic()
        return await planner, time.monotonic() - started

    result, seconds = run_planner(upstream, "chat", budget_seconds=1.5,
                                  run=lambda planner: run_virtual(timed(planner)))
    # The silent call gets two thirds of the budget: slow answers are common, a second try is short.
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(1.0)


def test_a_call_that_hangs_after_others_took_time_is_asked_again(monkeypatch):
    assert dp.UNSTREAMED_CALL_SECONDS == 45.0
    monkeypatch.setattr(dp, "UNSTREAMED_CALL_SECONDS", 0.4)
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 0.1)
    upstream = Upstream(30, 30, tool("submit_plan", PLAN, "chat"))
    result = run_planner(upstream, "chat", budget_seconds=1.5, run=run_virtual)
    assert isinstance(result, dp.PlannerResult) and len(upstream.bodies) == 3


def test_a_call_that_hangs_with_too_little_time_left_fails_the_plan(monkeypatch):
    monkeypatch.setattr(dp, "UNSTREAMED_CALL_SECONDS", 0.4)
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 1.2)
    upstream = Upstream(30, tool("submit_plan", PLAN, "chat"))
    result = run_planner(upstream, "chat", budget_seconds=1.5)
    assert isinstance(result, dp.PlannerFailure) and result.reason == "timeout"
    assert len(upstream.bodies) == 1


class Timed(httpx2.AsyncByteStream):
    """A stream that sends each event after its pause; a bare number is a pause with nothing after it."""

    def __init__(self, *rows):
        self.rows, self.closed = rows, False

    async def __aiter__(self):
        for row in self.rows:
            pause, event = row if isinstance(row, tuple) else (row, None)
            await asyncio.sleep(pause)
            if event is not None:
                yield (event if isinstance(event, str) else "data: " + json.dumps(event, ensure_ascii=False)
                       + "\n\n").encode()

    async def aclose(self):
        self.closed = True


def timed(*rows):
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Timed(*rows))


def writing(seconds, *, before=1.0, step=5.0, name="submit_plan", arguments=PLAN):
    """The events of a reply that writes one call for ``seconds``, a piece every ``step``."""
    text = json.dumps(arguments, ensure_ascii=False)
    pieces = int(seconds / step)
    size = len(text) // pieces + 1
    call = {"type": "function_call", "id": "f1", "call_id": "c1", "name": name}
    return [(before, {"type": "response.output_item.added", "output_index": 0, "item": {**call, "arguments": ""}}),
            *((step, {"type": "response.function_call_arguments.delta", "output_index": 0,
                      "delta": text[place * size:(place + 1) * size] or " "}) for place in range(pieces)),
            (0, {"type": "response.completed", "response": {"status": "completed", "output": [{**call, "arguments": text}]}})]


def planner_seconds(upstream, **context):
    """The result, and the virtual seconds it took."""
    async def clocked(planner):
        started = time.monotonic()
        return await planner, time.monotonic() - started

    return run_planner(upstream, run=lambda planner: run_virtual(clocked(planner)), **context)


def test_a_call_that_brings_nothing_is_asked_again():
    result, seconds = planner_seconds(Upstream(timed(300), planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(dp.FIRST_OUTPUT_SECONDS)


@pytest.mark.parametrize("empty", [
    ": keepalive\n\n", {"type": "response.in_progress", "response": {}}, {"type": "response.queued"},
    {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": ""},
], ids=["comment", "in progress", "queued", "empty piece"])
def test_events_without_output_do_not_hold_a_call_open(empty):
    result, seconds = planner_seconds(Upstream(timed(*[(4, empty)] * 50), planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(dp.FIRST_OUTPUT_SECONDS)


def test_a_plan_that_stops_in_the_middle_is_asked_for_again():
    half = writing(30)[:4]
    upstream = Upstream(timed(*half, *[(4, ": keepalive\n\n")] * 50), planned())
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(16 + dp.STALL_SECONDS)


def test_a_model_that_thinks_visibly_has_its_first_wait_again():
    thought = {"type": "response.output_item.done", "output_index": 5, "item": {"type": "reasoning", "id": "r"}}
    result, seconds = planner_seconds(Upstream(timed((20, thought), (20, thought), *planned_rows())), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1 and seconds == pytest.approx(40)


def planned_rows():
    return [(0, row) for _pause, row in writing(5)]


def test_a_plan_is_written_to_its_end_however_long_it_takes():
    result, seconds = planner_seconds(Upstream(timed(*writing(80))), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1 and result.completed_after == ""
    assert seconds == pytest.approx(81)


def test_a_plan_being_written_when_the_budget_ends_is_finished_and_used():
    # The first call uses up 60 of the 120 seconds.
    page = writing(60, before=0, name="open_page", arguments={"id": "A1"})
    upstream = Upstream(timed(*page), timed(*writing(75, before=0)))
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == ""
    assert len(upstream.bodies) == 2 and seconds == pytest.approx(135)


def test_a_plan_still_being_written_after_its_grace_is_given_up():
    stream = Timed(*writing(300, before=0))
    upstream = Upstream(httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert (result.reason, result.detail) == ("timeout", "out_of_time") and stream.closed
    assert seconds == pytest.approx(120 + dp.PLAN_GRACE_SECONDS)


def test_only_a_plan_is_waited_for_after_the_budget():
    search = writing(300, before=0, name="open_page", arguments={"id": "A1"})
    result, seconds = planner_seconds(Upstream(timed(*search)), budget_seconds=120)
    assert result.reason == "timeout" and seconds == pytest.approx(120)


@pytest.mark.parametrize("error", [
    {"type": "error", "code": "stream_incomplete", "message": "provider stream ended before completion"},
    {"type": "response.failed", "response": {"error": {"code": "stream_incomplete"}}},
    {"error": {"code": "stream_incomplete", "message": "provider stream ended before completion"}},
], ids=["error event", "failed response", "error object"])
def test_a_stream_the_provider_broke_off_is_asked_for_again_at_once_and_then_after_the_pause(monkeypatch, error):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 2.0)
    assert dp.is_transient("stream_incomplete")
    result, seconds = planner_seconds(Upstream(sse(error), planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(0, abs=0.01)
    result, seconds = planner_seconds(Upstream(sse(error), sse(error), planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(2)


@pytest.mark.parametrize("failure", [
    lambda: timed(300), lambda: timed(*writing(30)[:4], 300), lambda: timed(*writing(500)), busy,
    lambda: httpx2.Response(400, text="bad"), lambda: httpx2.ConnectError("reset"),
    lambda: sse({"type": "error", "code": "stream_incomplete"}), lambda: sse({"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "content_filter"}}}),
], ids=["silent", "stalled", "endless", "busy", "refused", "no connection", "broken off", "filtered"])
def test_whatever_fails_after_a_usable_plan_that_plan_is_used(failure):
    # Its teaching part is whole, so it stands in when the repair does not come.
    draft = tool("submit_plan", {**PLAN, "extra": "x"}, "responses")
    result, seconds = planner_seconds(Upstream(draft, *[failure() for _ in range(5)]), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.completed_after
    assert result.plan.point == PLAN["point"]
    assert seconds < 120.1 + dp.PLAN_GRACE_SECONDS


THOUGHT = {"type": "reasoning", "id": "rs1", "summary": [], "encrypted_content": "whole"}
BROKEN = "event: error\ndata: " + json.dumps({"type": "error", "code": "stream_incomplete"}) + "\n\n"


def finished_call(place, name, arguments, *, item_done=True):
    """The events of a call that arrives whole; the finished item may be missing after its arguments."""
    text = json.dumps(arguments, ensure_ascii=False)
    item = {"type": "function_call", "id": f"fc{place}", "call_id": f"c{place}", "name": name}
    rows = [{"type": "response.output_item.added", "output_index": place, "item": {
                **item, "arguments": "", "status": "in_progress"}},
            {"type": "response.function_call_arguments.delta", "output_index": place, "delta": text},
            {"type": "response.function_call_arguments.done", "output_index": place, "arguments": text}]
    if item_done:
        rows.append({"type": "response.output_item.done", "output_index": place, "item": {
            **item, "arguments": text, "status": "completed"}})
    return rows


def thinking(*, done=True, place=0):
    rows = [{"type": "response.output_item.added", "output_index": place, "item": {**THOUGHT, "encrypted_content": "part"}}]
    return rows + [{"type": "response.output_item.done", "output_index": place, "item": THOUGHT}] * done


def cut(*rows, end=BROKEN):
    """A stream of whole events that then breaks off: with text, or with the error the connection raises."""
    class Cut(httpx2.AsyncByteStream):
        async def __aiter__(self):
            for row in rows:
                yield ("data: " + json.dumps(row, ensure_ascii=False) + "\n\n").encode()
            if isinstance(end, Exception):
                raise end
            yield end.encode() if isinstance(end, str) else end

    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Cut())


def after(body):
    """What the next request adds to the first message."""
    return body["input"][1:]


ENDS = {
    "error event": BROKEN, "no more events": "",
    "completed cut": 'event: response.completed\ndata: {"type":"response.completed","response":{"instr\n' + BROKEN,
    "cut inside a character": 'data: {"type":"response.completed","response":{"output":[{"arguments":"采'.encode()[:-1]
                              + b"\n" + BROKEN.encode(),
    "closed": httpx2.RemoteProtocolError("closed"), "reset": httpx2.ReadError("reset"),
}


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS)
@pytest.mark.parametrize("item_done", [True, False])
def test_a_plan_that_arrived_whole_is_kept_when_the_stream_breaks_off(end, item_done):
    upstream = Upstream(cut(*thinking(), *finished_call(1, "submit_plan", PLAN, item_done=item_done), end=end))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.plan.point == PLAN["point"], result
    assert result.attempts == len(upstream.bodies) == 1 and result.completed_after == ""
    # The provider sent no usage for the broken stream, and none is made up.
    assert result.usage == {}


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS)
@pytest.mark.parametrize("item_done", [True, False])
def test_a_page_that_was_asked_for_is_opened_when_the_stream_breaks_off(end, item_done):
    upstream = Upstream(cut(*thinking(), *finished_call(1, "open_page", {"id": "A1"}, item_done=item_done), end=end),
                        planned(2))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.attempts == 2 and result.wiki_opened == ("A1",)
    thought, call, answer = after(upstream.bodies[1])
    assert thought == THOUGHT
    assert (call["id"], call["call_id"], call["status"]) == ("fc1", "c1", "completed")
    assert json.loads(call["arguments"]) == {"id": "A1"}
    assert (answer["type"], answer["call_id"]) == ("function_call_output", "c1") and "error" not in answer["output"]


@pytest.mark.parametrize("arrived", [1, 2])
def test_only_the_call_that_did_not_arrive_whole_is_dropped(arrived):
    upstream = Upstream(cut(*thinking(), *finished_call(1, "open_page", {"id": "A1"}),
                            *finished_call(2, "open_page", {"id": "B1"})[:arrived]), planned(2))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ("A1",)
    assert [row.get("call_id") for row in after(upstream.bodies[1])] == [None, "c1", "c1"]


def test_a_call_after_one_that_did_not_arrive_is_not_carried_out():
    # It may rely on the lost one, or a call may be missing between them.
    later = finished_call(2, "open_page", {"id": "B1"})
    for rows in ([*finished_call(1, "open_page", {"id": "A1"})[:2], *later], later):
        upstream = Upstream(cut(*thinking(), *rows), planned(2))
        result = run_planner(upstream)
        assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ()
        assert upstream.bodies[0] == upstream.bodies[1]


def test_a_reply_without_a_whole_call_is_asked_for_again():
    unusable = [finished_call(1, "submit_plan", PLAN)[:2], finished_call(1, "submit_plan", {"point": "x"}),
                finished_call(1, "no_such_tool", {}), finished_call(1, "submit_plan", ["a list"]), []]
    for rows in unusable:
        upstream = Upstream(cut(*thinking(), *rows), planned(2))
        result = run_planner(upstream)
        assert isinstance(result, dp.PlannerResult) and result.attempts == 2 and result.violations == ()
        assert upstream.bodies[0] == upstream.bodies[1]


@pytest.mark.parametrize("name", ["completed cut", "cut inside a character"])
def test_a_stream_that_ends_inside_an_event_is_asked_for_again_at_once(monkeypatch, name):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 2.0)
    broken = [cut(*thinking(), end=ENDS[name]) for _ in range(3)]
    result, seconds = planner_seconds(Upstream(broken[0], planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(0, abs=0.01)
    result, seconds = planner_seconds(Upstream(*broken[1:], planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(2)


def test_what_is_sent_back_never_points_to_reasoning_that_did_not_arrive():
    call = finished_call(1, "open_page", {"id": "A1"})
    # Without its reasoning item the call goes back without its id, which would point to nothing.
    upstream = Upstream(cut(*thinking(done=False), *call), planned(2))
    assert isinstance(run_planner(upstream), dp.PlannerResult)
    sent = after(upstream.bodies[1])
    assert [row["type"] for row in sent] == ["function_call", "function_call_output"] and "id" not in sent[0]
    # Reasoning after the last whole call has nothing following it, whether it arrived whole or not.
    for done in (True, False):
        upstream = Upstream(cut(*thinking(), *call, *thinking(done=done, place=2)), planned(2))
        assert isinstance(run_planner(upstream), dp.PlannerResult)
        sent = after(upstream.bodies[1])
        assert [row["type"] for row in sent] == ["reasoning", "function_call", "function_call_output"]
        assert sent[1]["id"] == "fc1"


def test_a_stream_that_was_stopped_did_not_break_off():
    call = [*thinking(), *finished_call(1, "submit_plan", PLAN)]
    filtered = {"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "content_filter"}}}
    result = run_planner(Upstream(cut(*call, filtered)))
    assert (result.reason, result.detail) == ("call_failed", "content_filtered")
    ends = ['data: {"type":"response.incomplete","response":{"incomplete_det\n' + BROKEN,
            'data: {"type":"error","code":"server_error"}\n\n',
            'data: {"error":{"code":"server_error","message":"HTTP 503"}}\n\n']
    for end in ends:
        upstream = Upstream(cut(*call, end=end), planned(2), planned(3))
        result = run_planner(upstream)
        # Asked again as before, or given up; what had arrived is used in neither case.
        assert all(body == upstream.bodies[0] for body in upstream.bodies)
        assert len(upstream.bodies) == 2 or isinstance(result, dp.PlannerFailure)


def test_a_stream_that_fell_silent_leaves_the_calls_that_arrived():
    rows = [*thinking(), *finished_call(1, "submit_plan", PLAN)]
    upstream = Upstream(timed(*[(0, row) for row in rows], 300))
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == "" and result.plan.point == PLAN["point"]
    assert len(upstream.bodies) == 1 and seconds == pytest.approx(dp.STALL_SECONDS)
    # The same when the connection finds it out, and for a page, which is opened and answered.
    assert run_planner(Upstream(cut(*rows, end=httpx2.ReadTimeout("silent")))).attempts == 1
    page = [*thinking(), *finished_call(1, "open_page", {"id": "A1"}), *finished_call(2, "open_page", {"id": "B1"})[:2]]
    result, seconds = planner_seconds(Upstream(timed(*[(0, row) for row in page], 300), planned(2)), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ("A1",)
    assert seconds == pytest.approx(dp.STALL_SECONDS)


def test_a_turn_that_is_cancelled_keeps_nothing_and_goes_on_with_nothing():
    stream = Timed(*[(0, row) for row in [*thinking(), *finished_call(1, "submit_plan", PLAN)]], 300)
    upstream = Upstream(httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))

    async def cancelled(planner):
        task = asyncio.create_task(planner)
        await asyncio.sleep(1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run_planner(upstream, run=lambda planner: run_virtual(cancelled(planner)), budget_seconds=120)
    assert len(upstream.bodies) == 1 and stream.closed


def test_the_last_try_waits_longer_for_a_slow_answer():
    slow = dp.LAST_FIRST_OUTPUT_SECONDS - 2, dp.LAST_STALL_SECONDS - 2
    first, *others = [(0, row) for row in [*thinking(done=False), *finished_call(1, "submit_plan", PLAN)]]
    # Shown as text of the answer, so that the pause after it is one between two pieces of output.
    text = {"type": "response.output_text.delta", "output_index": 0, "delta": "x"}
    answer = timed((slow[0], first[1]), (0, text), (slow[1], others[0][1]), *others[1:],
                   (0, {"type": "response.completed", "response": {"status": "completed", "output": []}}))
    result, seconds = planner_seconds(Upstream(timed(300), timed(300), answer), budget_seconds=200)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(2 * dp.FIRST_OUTPUT_SECONDS + sum(slow))
    # It is still bound by the time of the whole run, and it is the last.
    result, seconds = planner_seconds(Upstream(*[timed(300) for _ in range(3)]), budget_seconds=200)
    assert result.reason == "timeout" and seconds == pytest.approx(
        2 * dp.FIRST_OUTPUT_SECONDS + dp.LAST_FIRST_OUTPUT_SECONDS)
    result, seconds = planner_seconds(Upstream(*[timed(300) for _ in range(3)]), budget_seconds=70)
    assert result.reason == "timeout" and seconds == pytest.approx(70)


def test_a_call_that_says_it_is_incomplete_did_not_arrive_whole():
    rows = finished_call(1, "open_page", {"id": "A1"})
    rows[-1]["item"]["status"] = "incomplete"
    upstream = Upstream(cut(*thinking(), *rows), planned(2))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ()
    assert upstream.bodies[0] == upstream.bodies[1]
    # Reasoning cut short does not go back either, and the call after it goes without its id.
    thought = thinking()
    thought[-1] = {**thought[-1], "item": {**THOUGHT, "status": "incomplete"}}
    upstream = Upstream(cut(*thought, *finished_call(1, "open_page", {"id": "A1"})), planned(2))
    assert run_planner(upstream).wiki_opened == ("A1",)
    assert [row["type"] for row in after(upstream.bodies[1])] == ["function_call", "function_call_output"]


def with_arguments(rows, text):
    """The events of a call whose arguments are ``text``, whatever it is."""
    for row in rows:
        holder = row.get("item", row)
        for name in ("arguments", "delta"):
            if holder.get(name):
                holder[name] = text
    return rows


def test_single_backslashes_in_a_call_that_arrived_are_read_as_in_a_whole_reply():
    rows = finished_call(1, "submit_plan", PLAN)
    text = json.dumps(PLAN, ensure_ascii=False).replace("$f$", "$\\sigma$")
    upstream = Upstream(cut(*thinking(), *with_arguments(rows, text)))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and "$\\sigma$" in result.plan.content_notes
    assert len(upstream.bodies) == 1
    # What cannot be read even so is dropped as before.
    upstream = Upstream(cut(*thinking(), *with_arguments(finished_call(1, "submit_plan", PLAN), text[:-9])), planned(2))
    assert isinstance(run_planner(upstream), dp.PlannerResult) and upstream.bodies[0] == upstream.bodies[1]


def test_no_retry_is_started_without_time_for_an_answer():
    upstream = Upstream(busy(), tool("submit_plan", PLAN, "responses"))
    assert run_planner(upstream, budget_seconds=5).reason == "call_failed"
    assert len(upstream.bodies) == 1


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_a_spent_tool_budget_leaves_only_submission(protocol):
    def names(body):
        return [(row.get("function") or row)["name"] for row in body["tools"]]

    pages = [tool("open_page", {"id": "A1"}, protocol, n) for n in range(17)]
    upstream = Upstream(*pages, tool("submit_plan", PLAN, protocol, 99))
    result = run_planner(upstream, protocol)
    assert isinstance(result, dp.PlannerResult), result
    assert len(names(upstream.bodies[16])) > 1 and names(upstream.bodies[17]) == ["submit_plan"]
    # A model that still asks for a page gets the two submission attempts, no more.
    upstream = Upstream(*[tool("open_page", {"id": "A1"}, protocol, n) for n in range(40)])
    result = run_planner(upstream, protocol)
    assert (result.reason, result.detail) == ("invalid_plan", "submission_limit")
    assert len(upstream.bodies) == 19 and result.wiki_opened == ("A1", "A1")


def test_short_time_leaves_only_submission(monkeypatch):
    upstream = Upstream(tool("open_page", {"id": "A1"}, "chat"), tool("submit_plan", PLAN, "chat", 2))
    clock = iter([0.0] * 6 + [75.0] * 100)
    monkeypatch.setattr(dp.time, "monotonic", lambda: next(clock))
    result = run_planner(upstream, "chat", budget_seconds=90)
    assert isinstance(result, dp.PlannerResult)
    assert len(upstream.bodies[-1]["tools"]) == 1


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("last", [
    {"extra": "x"}, {"handoff": "teach"}, {"question_goal": None}, {"point_closed": 3}])
def test_a_plan_whose_teaching_part_is_whole_is_used_after_the_repair(protocol, last):
    raw = {**PLAN, **last}
    raw = {name: value for name, value in raw.items() if value is not None}
    upstream = Upstream(*[tool("submit_plan", raw, protocol, n) for n in (1, 2)])
    result = run_planner(upstream, protocol)
    assert isinstance(result, dp.PlannerResult), result
    assert result.attempts == 2 and result.violations_last  # the repair was asked for and failed
    assert (result.plan.point, result.plan.content_notes) == (PLAN["point"], PLAN["content_notes"])
    assert result.plan.handoff == "none"


@pytest.mark.parametrize("name", ["reading", "content_notes", "shape", "point"])
def test_a_plan_without_its_teaching_part_is_not_filled_in(name):
    raw = {key: value for key, value in PLAN.items() if key != name}
    result = run_planner(Upstream(*[tool("submit_plan", raw, "chat", n) for n in (1, 2)]), "chat")
    assert (result.reason, result.detail) == ("invalid_plan", "submission_limit")


@pytest.mark.parametrize(("written", "meant"), [
    ("Academic_affairs。", "academic_affairs"), (" ACADEMIC AFFAIRS ", "academic_affairs"),
    ("academic-affairs .", "academic_affairs"),
    ("`academic_affairs`", "academic_affairs"), ("\"Academic Affairs\"", "academic_affairs"),
    ("“academic_affairs”。", "academic_affairs"), ("'none'", "none"), ("None.", "none")])
def test_a_loosely_written_handoff_keeps_its_meaning_without_another_call(written, meant):
    upstream = Upstream(tool("submit_plan", {**PLAN, "handoff": written}, "chat", 1))
    result = run_planner(upstream, "chat")
    assert isinstance(result, dp.PlannerResult), result
    assert result.plan.handoff == meant and len(upstream.bodies) == 1


def test_a_field_that_says_nothing_counts_as_none():
    raw = {**PLAN, "shape": "None.", "question_goal": "None.", "point_closed": "N/A", "handoff_request": "无。"}
    result = run_planner(Upstream(tool("submit_plan", raw, "chat", 1)), "chat")
    plan = result.plan
    assert (plan.shape, plan.question_goal, plan.point_closed) == ("none", "none", "none")
    assert plan.handoff_request == ""


@pytest.mark.parametrize("last", [
    {"handoff": "Academic affairs.", "point": "none", "content_notes": "none"},
    {"handoff": "academic_affairs", "point": None, "content_notes": None, "shape": None, "reading": None}])
def test_a_handoff_needs_no_teaching_content(last):
    raw = {name: value for name, value in {**PLAN, **last}.items() if value is not None}
    result = run_planner(Upstream(*[tool("submit_plan", raw, "chat", n) for n in (1, 2)]), "chat")
    assert isinstance(result, dp.PlannerResult) and result.plan.handoff == "academic_affairs"


@pytest.mark.parametrize("written", ["quiz", "practice", "outline", "none, academic_affairs", "Teach", "", 3])
def test_an_unknown_handoff_is_taught(written):
    raw = {**PLAN, "handoff": written}
    result = run_planner(Upstream(*[tool("submit_plan", raw, "chat", n) for n in (1, 2)]), "chat")
    assert isinstance(result, dp.PlannerResult) and result.plan.handoff == "none"
    assert result.plan.point == PLAN["point"]


@pytest.mark.parametrize("last", [
    {"extra": "x", "point": "", "content_notes": "none"},
    {"handoff": "quiz", "point": "None", "content_notes": ""}])
def test_an_empty_plan_is_not_taught(last):
    raw = {**PLAN, **last}
    result = run_planner(Upstream(*[tool("submit_plan", raw, "chat", n) for n in (1, 2)]), "chat")
    assert (result.reason, result.detail) == ("invalid_plan", "submission_limit")


# ── writer ──


@pytest.mark.parametrize("failure", [
    lambda: httpx2.ConnectError("reset"), lambda: httpx2.ReadTimeout("silent"),
    lambda: httpx2.RemoteProtocolError("closed"), busy,
])
def test_writer_tries_once_more_after_a_passing_failure(failure):
    upstream = Upstream(failure(), whole(WHOLE))
    result = write(upstream)
    assert isinstance(result, dw.WriterResult) and result.text == WHOLE and result.attempts == 2
    upstream = Upstream(failure(), failure(), whole(WHOLE))
    assert write(upstream).reason == "call_failed" and len(upstream.bodies) == 2


@pytest.mark.parametrize(("second", "problem"), [
    (lambda: httpx2.ConnectError("reset"), "call_failed: ConnectError"),
    (busy, "call_failed: HTTP 503"), (lambda: whole(""), "empty_reply"),
    (lambda: httpx2.Response(400, text="bad"), "call_failed: HTTP 400"),
    (lambda: whole(OPEN + "的截止", "length"), "call_failed: output_too_long"),
])
def test_a_usable_first_draft_survives_a_failed_second_one(second, problem):
    upstream = Upstream(streamed(OPEN), second())
    result = write(upstream)
    assert isinstance(result, dw.WriterResult), result
    assert result.text == OPEN and result.open_ending_delivered and result.attempts == 2
    assert result.retry_problem.startswith(problem)
    # A finished second draft still replaces it.
    assert write(Upstream(streamed(OPEN), whole(WHOLE))).text == WHOLE


def test_an_answer_that_ran_out_of_output_is_asked_for_once_more():
    upstream = Upstream(streamed(OPEN, "length"), whole(WHOLE))
    result = write(upstream)
    assert isinstance(result, dw.WriterResult) and result.text == WHOLE and result.attempts == 2
    assert upstream.bodies[0]["messages"] == upstream.bodies[1]["messages"]
    assert upstream.bodies[0]["max_tokens"] == upstream.bodies[1]["max_tokens"]
    upstream = Upstream(streamed(OPEN, "length"), whole(OPEN, "length"), whole(WHOLE))
    result = write(upstream)
    assert (result.reason, result.detail) == ("call_failed", "output_too_long")
    assert len(upstream.bodies) == 2
    # A refusal would only be repeated.
    upstream = Upstream(streamed(OPEN, "content_filter"), whole(WHOLE))
    assert isinstance(write(upstream), dw.WriterFailure) and len(upstream.bodies) == 1


BODY = OPEN.removesuffix("所以滤波器")
CUT_IN_MATH = BODY + "所以 $$\\int_0^1 x"


@pytest.mark.parametrize("first", [
    streamed(CUT_IN_MATH), streamed(BODY + "\n\n所以 $x + y"),
    streamed(BODY + "\n\n$$\na = b\n\n所以滤波器"),
    streamed(BODY + "\n\n```python\nfs = 8000\nprint(fs"), streamed(OPEN, finish=None),
])
def test_a_draft_that_visibly_stops_midway_is_not_delivered(first):
    result = write(Upstream(first, busy()))
    assert isinstance(result, dw.WriterFailure), result
    assert result.detail.startswith("HTTP 503") and result.attempts == 2


@pytest.mark.parametrize("ending", ["这台仪器要 $5 左右", "其中 `$HOME` 是目录", "把 $x$ 代入 $y=2x$ 就行"])
def test_an_amount_or_a_closed_formula_does_not_count_as_stopping_midway(ending):
    result = write(Upstream(streamed(BODY + "\n\n" + ending), busy()))
    assert isinstance(result, dw.WriterResult) and result.text.endswith(ending)


def test_of_two_open_drafts_the_longer_one_that_does_not_stop_midway_is_delivered():
    cut = CUT_IN_MATH + "^2" * 40
    assert write(Upstream(streamed(OPEN), whole(cut))).text == OPEN
    assert write(Upstream(streamed(cut), whole(OPEN))).text == OPEN
    assert write(Upstream(streamed(OPEN + "的截止频率", finish=None), whole(OPEN))).text == OPEN
    result = write(Upstream(streamed(cut), whole(CUT_IN_MATH)))
    assert (result.reason, result.detail) == ("truncated", "open_ending")


def test_a_usable_first_draft_survives_the_end_of_the_budget(monkeypatch):
    upstream = Upstream(streamed(OPEN), 30)
    monkeypatch.setattr(dw, "MIN_RETRY_SECONDS", 0.1)
    result = write(upstream, budget_seconds=3)
    assert isinstance(result, dw.WriterResult) and result.text == OPEN and len(upstream.bodies) == 2
    # With too little time for a second draft none is started.
    monkeypatch.setattr(dw, "MIN_RETRY_SECONDS", 10.0)
    upstream = Upstream(streamed(OPEN), whole(WHOLE))
    result = write(upstream, budget_seconds=5)
    assert result.text == OPEN and len(upstream.bodies) == result.attempts == 1


def test_a_stream_cut_off_midway_is_never_the_draft():
    upstream = Upstream(sse({"choices": [{"index": 0, "delta": {"content": OPEN}}]},
                            {"error": {"message": "relay", "type": "x"}}), busy())
    assert isinstance(write(upstream), dw.WriterFailure)


@pytest.mark.parametrize("stage", ["planner", "writer"])
def test_cancelling_stops_the_retry(monkeypatch, stage):
    for module in (dp, dw):
        monkeypatch.setattr(module, "TRANSIENT_RETRY_DELAY_SECONDS", 30)
    upstream = Upstream(busy(), busy())

    async def cancel():
        if stage == "writer":
            call = writer_call(upstream)
        else:
            call = dp.run_planner(EffectiveArm(arm="a", planner_model="resp"), HISTORY,
                                  "那事后再滤呢", dp.PlannerContext(gateway=gateway(upstream), prompts=PROMPTS))
        task = asyncio.ensure_future(call)
        while not upstream.bodies:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert time.monotonic() - started < 1

    asyncio.run(cancel())
    assert len(upstream.bodies) == 1


# ── cut-off answers at the gateway ──


def call(answer, protocol="chat", stream=False):
    models = gateway(Upstream(answer))

    async def run():
        send = models.chat if protocol == "chat" else models.responses
        result = await send("http://stub/v1", "k", "m", [{"role": "user", "content": "q"}], 16, 0.3,
                            5.0, stream=stream)
        return result, models.usage_log_fields()

    return asyncio.run(run())


@pytest.mark.parametrize(("finish", "error"), [
    ("length", "output_too_long"), ("content_filter", "content_filtered"), ("stop", None)])
def test_a_whole_chat_answer_reports_why_it_stopped(finish, error):
    assert call(whole("前半句", finish))[0] == ("" if error else "前半句", error)


def test_a_whole_responses_answer_that_ran_out_is_not_delivered():
    answer = httpx2.Response(200, json={
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "前半句"}]}]})
    assert call(answer, "responses")[0] == ("", "output_too_long")


def test_a_stream_without_a_finish_mark_is_delivered_and_counted():
    result, fields = call(streamed(WHOLE, finish=None), stream=True)
    assert result == (WHOLE, None) and fields["terminal_event"] == "none"
    assert "terminal_event" not in call(streamed(WHOLE), stream=True)[1]
    written = write(Upstream(streamed(WHOLE, finish=None)))
    assert written.text == WHOLE and written.finish_missing == 1 and written.attempts == 1
    assert write(Upstream(streamed(WHOLE))).finish_missing == 0
