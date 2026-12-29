"""A dialogue turn survives a passing model failure. Real gateway, scripted HTTP."""

import asyncio
import json

import httpx2
from plans import as_written, teaching_plan
import pytest
from virtual_time import run_virtual

from tm.infra.model_gateway import ModelGateway
from tm.infra.prompt_registry import PromptRegistry
from tm.infra.registry import ModelRegistry
from tm.services import dialogue_planner as dp
from tm.services import dialogue_writer as dw
from tm.services.dialogue_arms import EffectiveArm
from tm.services.teaching_plan import read_plan

PROMPTS = PromptRegistry()
PLAN = teaching_plan("采样后 $f$ 与 $f+f_s$ 的样本相同")
PLAN_TOOLS = ["write_outline", "fill_plan", "submit_plan"]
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
            await asyncio.sleep(answer)  # noqa: TID251 -- scripted model latency runs under run_virtual.
            answer = httpx2.ReadTimeout("silent")
        if isinstance(answer, Exception):
            raise answer
        return answer


def gateway(upstream):
    registry = ModelRegistry({
        "providers": {"p": {"base_url": "http://stub/v1", "api_key_fallback": "k"}},
        "models": [{"id": "resp", "provider": "p", "model": "r"},
                   {"id": "other", "provider": "p", "model": "o"},
                   {"id": "chat", "provider": "p", "model": "c", "protocol": "chat"}]})
    return ModelGateway(registry, transport=httpx2.MockTransport(upstream))


def sse(*events):
    body = "".join("data: " + json.dumps(event, ensure_ascii=False) + "\n\n" for event in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                          content=(body + "data: [DONE]\n\n").encode())


def tool(name, arguments, protocol, number=1):
    return tools((name, arguments), protocol=protocol, number=number)


def planned(plan=PLAN, protocol="responses", number=1):
    """A reply that writes ``plan`` and submits it."""
    return tools(("write_outline", plan), ("submit_plan", {}), protocol=protocol, number=number)


def tools(*calls, protocol="responses", number=1):
    rows = [(name, f"c{number}_{place}", json.dumps(arguments, ensure_ascii=False))
            for place, (name, arguments) in enumerate(calls)]
    if protocol == "chat":
        return httpx2.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [{
                "id": ident, "type": "function", "function": {"name": name, "arguments": arguments}}
                for name, ident, arguments in rows]}}]})
    items = [{"type": "function_call", "id": "f" + ident, "call_id": ident, "name": name,
              "arguments": arguments} for name, ident, arguments in rows]
    return sse(*({"type": "response.output_item.done", "output_index": place, "item": item}
                 for place, item in enumerate(items)),
               {"type": "response.completed", "response": {"status": "completed", "output": items}})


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


def run_planner(upstream, protocol="responses", *, run=run_virtual, **context):
    context = dp.PlannerContext(gateway=gateway(upstream), prompts=PROMPTS, **context)
    arm = EffectiveArm(arm="a", planner_model="chat" if protocol == "chat" else "resp")
    return run(dp.run_planner(arm, HISTORY, "那事后再滤呢", context))


def writer_call(upstream, **context):
    plan = read_plan(PLAN)
    arm = EffectiveArm(arm="a", writer_model="chat")
    request = dw.build_writer_messages(plan, HISTORY, "那事后再滤呢", (), dw.CourseNotation(), arm,
                                       prompts=PROMPTS)
    return dw.write_turn(arm, request, dw.WriterContext(gateway=gateway(upstream), **context))


def write(upstream, **context):
    return run_virtual(writer_call(upstream, **context))


# ── planner ──


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("failure", [
    lambda: httpx2.ConnectError("reset"), lambda: httpx2.ReadTimeout("silent"),
    lambda: httpx2.RemoteProtocolError("closed"), busy,
])
def test_planner_asks_again_after_a_passing_failure(protocol, failure):
    upstream = Upstream(tool("open_page", {"id": "A1"}, protocol), failure(),
                        planned(PLAN, protocol, 2))
    result = run_planner(upstream, protocol, budget_seconds=90)
    assert isinstance(result, dp.PlannerResult), result
    assert result.attempts == 3 and result.wiki_opened == ("A1",)
    # The repeated request is the same one: the page is neither lost nor opened twice.
    assert upstream.bodies[1] == upstream.bodies[2]


def test_planner_asks_again_after_a_stream_that_breaks_or_a_cut_off_answer():
    broken = sse({"type": "response.output_item.added", "output_index": 0, "item": {
        "type": "function_call", "id": "f1", "call_id": "c1", "name": "write_outline"}})
    cut = sse({"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}})
    result = run_planner(Upstream(broken, cut, planned(PLAN, "responses")))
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
    upstream = Upstream(first, planned(PLAN, protocol))
    result = run_planner(upstream, protocol)
    assert len(upstream.bodies) == calls
    assert (result.detail if error else result.plan.said()) == (error or PLAN["points"][0]["notes"][0]["note"])


def test_one_silent_call_leaves_time_to_ask_again(monkeypatch):
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 0.1)
    upstream = Upstream(30, planned(PLAN, "chat"))

    async def timed(planner):
        started = asyncio.get_running_loop().time()
        return await planner, asyncio.get_running_loop().time() - started

    result, seconds = run_planner(upstream, "chat", budget_seconds=1.5,
                                  run=lambda planner: run_virtual(timed(planner)))
    # The silent call gets two thirds of the budget: slow answers are common, a second try is short.
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(1.0)


def test_a_call_that_hangs_after_others_took_time_is_asked_again(monkeypatch):
    assert dp.UNSTREAMED_CALL_SECONDS == 45.0
    monkeypatch.setattr(dp, "UNSTREAMED_CALL_SECONDS", 0.4)
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 0.1)
    upstream = Upstream(30, 30, planned(PLAN, "chat"))
    result = run_planner(upstream, "chat", budget_seconds=1.5, run=run_virtual)
    assert isinstance(result, dp.PlannerResult) and len(upstream.bodies) == 3


def test_a_call_that_hangs_with_too_little_time_left_fails_the_plan(monkeypatch):
    monkeypatch.setattr(dp, "UNSTREAMED_CALL_SECONDS", 0.4)
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 1.2)
    upstream = Upstream(30, planned(PLAN, "chat"))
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
            await asyncio.sleep(pause)  # noqa: TID251 -- run_virtual schedules scripted stream events without real waits.
            if event is not None:
                yield (event if isinstance(event, str) else "data: " + json.dumps(event, ensure_ascii=False)
                       + "\n\n").encode()

    async def aclose(self):
        self.closed = True


def timed(*rows):
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Timed(*rows))


def writing(seconds, *, before=1.0, step=5.0, submitted=True, name="write_outline", arguments=PLAN):
    """The events of a reply that writes one call for ``seconds``, a piece every ``step``."""
    text = json.dumps(arguments, ensure_ascii=False)
    pieces = int(seconds / step)
    size = len(text) // pieces + 1
    call = {"type": "function_call", "id": "f1", "call_id": "c1", "name": name}
    done = [{**call, "arguments": text}]
    if submitted:
        done.append({"type": "function_call", "id": "f2", "call_id": "c2", "name": "submit_plan", "arguments": "{}"})
    return [(before, {"type": "response.output_item.added", "output_index": 0, "item": {**call, "arguments": ""}}),
            *((step, {"type": "response.function_call_arguments.delta", "output_index": 0,
                      "delta": text[place * size:(place + 1) * size] or " "}) for place in range(pieces)),
            (0, {"type": "response.completed", "response": {"status": "completed", "output": done}})]


def planner_seconds(upstream, **context):
    """The result, and the virtual seconds it took."""
    async def clocked(planner):
        started = asyncio.get_running_loop().time()
        return await planner, asyncio.get_running_loop().time() - started

    return run_planner(upstream, run=lambda planner: run_virtual(clocked(planner)), **context)


def test_a_call_that_brings_nothing_is_asked_again():
    result, seconds = planner_seconds(Upstream(timed(300), timed(300), planned()), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(dp.FIRST_OUTPUT_SECONDS)


@pytest.mark.parametrize("empty", [
    ": keepalive\n\n", {"type": "response.in_progress", "response": {}}, {"type": "response.queued"},
    {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": ""},
], ids=["comment", "in progress", "queued", "empty piece"])
def test_events_without_output_do_not_hold_a_call_open(empty):
    result, seconds = planner_seconds(Upstream(*(timed(*[(4, empty)] * 50) for _ in range(2)), planned()), budget_seconds=120)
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


@pytest.mark.parametrize("submitted, after", [(True, ""), (False, "short_of_time")])
def test_a_plan_being_written_when_the_budget_ends_is_finished_and_used(submitted, after):
    # The first call uses up 60 of the 120 seconds.
    page = writing(60, before=0, name="open_page", arguments={"id": "A1"}, submitted=False)
    upstream = Upstream(timed(*page), timed(*writing(75, before=0, submitted=submitted)))
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == after
    assert len(upstream.bodies) == 2 and seconds == pytest.approx(135)


def test_a_plan_still_being_written_after_its_grace_is_given_up():
    stream = Timed(*writing(300, before=0))
    upstream = Upstream(httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert (result.reason, result.detail) == ("timeout", "out_of_time") and stream.closed
    assert seconds == pytest.approx(120 + dp.PLAN_GRACE_SECONDS - dp.CLAIM_SECONDS)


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
def test_whatever_fails_after_a_usable_draft_the_draft_is_used(failure):
    draft = tool("write_outline", PLAN, "responses")
    result, seconds = planner_seconds(Upstream(draft, *[failure() for _ in range(5)]), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.completed_after
    assert result.plan.said() == PLAN["points"][0]["notes"][0]["note"]
    assert seconds < 120 + dp.PLAN_GRACE_SECONDS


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


@pytest.mark.parametrize("end", [
    BROKEN, "", 'event: response.completed\ndata: {"type":"response.completed","response":{"instr\n' + BROKEN,
    'data: {"type":"response.completed","response":{"output":[{"arguments":"采'.encode()[:-1] + b"\n" + BROKEN.encode(),
    httpx2.RemoteProtocolError("closed"), httpx2.ReadError("reset"),
], ids=["error event", "no more events", "completed cut", "cut inside a character", "closed", "reset"])
@pytest.mark.parametrize("item_done", [True, False])
def test_a_plan_that_arrived_whole_is_kept_when_the_stream_breaks_off(end, item_done):
    upstream = Upstream(cut(*thinking(), *finished_call(1, "write_outline", PLAN, item_done=item_done), end=end),
                        tool("submit_plan", {}, "responses", 2))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == "", result
    assert result.attempts == 2 and [row["action"] for row in result.revisions] == ["outline", "submit"]
    thought, call, answer = after(upstream.bodies[1])
    assert thought == THOUGHT
    assert (call["id"], call["call_id"], call["status"]) == ("fc1", "c1", "completed")
    assert json.loads(call["arguments"]) == PLAN
    assert (answer["type"], answer["call_id"]) == ("function_call_output", "c1")
    # The provider sent no usage for the broken stream, and none is made up.
    assert result.usage == {}


@pytest.mark.parametrize("plan", [PLAN, as_written(PLAN)], ids=["plain names", "names as given"])
def test_a_plan_and_its_submission_that_arrived_need_no_other_call(plan):
    upstream = Upstream(cut(*thinking(), *finished_call(1, "write_outline", plan), *finished_call(2, "submit_plan", {})))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == "" and len(upstream.bodies) == 1


@pytest.mark.parametrize("arrived", [1, 2])
def test_only_the_call_that_did_not_arrive_whole_is_dropped(arrived):
    upstream = Upstream(cut(*thinking(), *finished_call(1, "open_page", {"id": "A1"}),
                            *finished_call(2, "open_page", {"id": "B1"})[:arrived]), planned(number=2))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ("A1",)
    assert [row.get("call_id") for row in after(upstream.bodies[1])] == [None, "c1", "c1"]


def test_a_call_after_one_that_did_not_arrive_is_not_carried_out():
    # Handed in now, the older draft would go out in place of the one that was lost.
    lost = finished_call(1, "write_outline", PLAN)[:2]
    older = teaching_plan("older draft")
    for rows in ([*lost, *finished_call(2, "submit_plan", {})], finished_call(2, "submit_plan", {})):
        upstream = Upstream(tool("write_outline", older, "responses", 9), cut(*thinking(), *rows), planned(number=2))
        result = run_planner(upstream)
        assert isinstance(result, dp.PlannerResult) and result.plan.said() == PLAN["points"][0]["notes"][0]["note"]
        assert upstream.bodies[1] == upstream.bodies[2]


def test_a_reply_without_a_whole_call_is_asked_for_again():
    whole_call = finished_call(1, "write_outline", PLAN)
    unusable = [whole_call[:2], finished_call(1, "write_outline", {"points": []}), finished_call(1, "no_such_tool", {}),
                finished_call(1, "write_outline", ["a list"]), []]
    for rows in unusable:
        upstream = Upstream(cut(*thinking(), *rows), planned(number=2))
        result = run_planner(upstream)
        assert isinstance(result, dp.PlannerResult) and result.attempts == 2
        assert upstream.bodies[0] == upstream.bodies[1]


@pytest.mark.parametrize("end", [
    'event: response.completed\ndata: {"type":"response.completed","response":{"instr\n' + BROKEN,
    'data: {"type":"response.completed","response":{"output":[{"arguments":"采'.encode()[:-1] + b"\n" + BROKEN.encode(),
], ids=["completed cut", "cut inside a character"])
def test_a_stream_that_ends_inside_an_event_is_asked_for_again_at_once(monkeypatch, end):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 2.0)
    broken = [cut(*thinking(), end=end) for _ in range(3)]
    result, seconds = planner_seconds(Upstream(broken[0], planned(number=2)), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(0, abs=0.01)
    result, seconds = planner_seconds(Upstream(*broken[1:], planned(number=2)), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(2)


def test_what_is_sent_back_never_points_to_reasoning_that_did_not_arrive():
    call = finished_call(1, "open_page", {"id": "A1"})
    # Without its reasoning item the call goes back without its id, which would point to nothing.
    upstream = Upstream(cut(*thinking(done=False), *call), planned(number=2))
    assert isinstance(run_planner(upstream), dp.PlannerResult)
    sent = after(upstream.bodies[1])
    assert [row["type"] for row in sent] == ["function_call", "function_call_output"] and "id" not in sent[0]
    # Reasoning after the last whole call has nothing following it, whether it arrived whole or not.
    for done in (True, False):
        upstream = Upstream(cut(*thinking(), *call, *thinking(done=done, place=2)), planned(number=2))
        assert isinstance(run_planner(upstream), dp.PlannerResult)
        sent = after(upstream.bodies[1])
        assert [row["type"] for row in sent] == ["reasoning", "function_call", "function_call_output"]
        assert sent[1]["id"] == "fc1"


def test_a_stream_that_was_stopped_did_not_break_off():
    call = [*thinking(), *finished_call(1, "write_outline", PLAN)]
    filtered = {"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "content_filter"}}}
    result = run_planner(Upstream(cut(*call, filtered)))
    assert (result.reason, result.detail) == ("call_failed", "content_filtered")
    ends = ['data: {"type":"response.incomplete","response":{"incomplete_det\n' + BROKEN,
            'data: {"type":"error","code":"server_error"}\n\n',
            'data: {"error":{"code":"server_error","message":"HTTP 503"}}\n\n']
    for end in ends:
        upstream = Upstream(cut(*call, end=end), planned(number=2), planned(number=3))
        result = run_planner(upstream)
        # Asked again as before, or given up; what had arrived is used in neither case.
        assert all(body == upstream.bodies[0] for body in upstream.bodies)
        assert len(upstream.bodies) == 2 or isinstance(result, dp.PlannerFailure)


def test_a_stream_that_fell_silent_leaves_the_calls_that_arrived():
    rows = [*thinking(), *finished_call(1, "write_outline", PLAN), *finished_call(2, "submit_plan", {})]
    upstream = Upstream(timed(*[(0, row) for row in rows], 300))
    result, seconds = planner_seconds(upstream, budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == "" and result.plan.said() == PLAN["points"][0]["notes"][0]["note"]
    assert len(upstream.bodies) == 1 and seconds == pytest.approx(dp.STALL_SECONDS)
    # The same when the connection finds it out, and for a page, which is opened and answered.
    assert run_planner(Upstream(cut(*rows, end=httpx2.ReadTimeout("silent")))).attempts == 1
    page = [*thinking(), *finished_call(1, "open_page", {"id": "A1"}), *finished_call(2, "open_page", {"id": "B1"})[:2]]
    result, seconds = planner_seconds(Upstream(timed(*[(0, row) for row in page], 300), planned(number=2)), budget_seconds=120)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ("A1",)
    assert seconds == pytest.approx(dp.STALL_SECONDS)


def test_a_turn_that_is_cancelled_keeps_nothing_and_goes_on_with_nothing():
    stream = Timed(*[(0, row) for row in [*thinking(), *finished_call(1, "write_outline", PLAN), *finished_call(2, "submit_plan", {})]], 300)
    upstream = Upstream(httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=stream))

    async def cancelled(planner):
        task = asyncio.create_task(planner)
        await asyncio.sleep(1)  # noqa: TID251 -- cancel at a fixed virtual point while the stream is stalled.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run_planner(upstream, run=lambda planner: run_virtual(cancelled(planner)), budget_seconds=120)
    assert len(upstream.bodies) == 1 and stream.closed


def test_the_last_try_waits_longer_for_a_slow_answer():
    slow = dp.LAST_FIRST_OUTPUT_SECONDS - 2, dp.LAST_STALL_SECONDS - 2
    first, *others = [(0, row) for row in [*thinking(done=False), *finished_call(1, "write_outline", PLAN), *finished_call(2, "submit_plan", {})]]
    # Shown as text of the answer, so that the pause after it is one between two pieces of output.
    text = {"type": "response.output_text.delta", "output_index": 0, "delta": "x"}
    answer = timed((slow[0], first[1]), (0, text), (slow[1], others[0][1]), *others[1:],
                   (0, {"type": "response.completed", "response": {"status": "completed", "output": []}}))
    result, seconds = planner_seconds(Upstream(*(timed(300) for _ in range(4)), answer, timed(300)), budget_seconds=200)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(2 * dp.FIRST_OUTPUT_SECONDS + sum(slow))
    # It is still bound by the time of the whole run, and it is the last.
    result, seconds = planner_seconds(Upstream(*[timed(300) for _ in range(6)]), budget_seconds=200)
    assert result.reason == "timeout" and seconds == pytest.approx(
        2 * dp.FIRST_OUTPUT_SECONDS + dp.LAST_FIRST_OUTPUT_SECONDS)
    result, seconds = planner_seconds(Upstream(*[timed(300) for _ in range(6)]), budget_seconds=70)
    assert result.reason == "timeout" and seconds == pytest.approx(70)


def test_a_call_that_says_it_is_incomplete_did_not_arrive_whole():
    rows = finished_call(1, "open_page", {"id": "A1"})
    rows[-1]["item"]["status"] = "incomplete"
    upstream = Upstream(cut(*thinking(), *rows), planned(number=2))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ()
    assert upstream.bodies[0] == upstream.bodies[1]
    # Reasoning cut short does not go back either, and the call after it goes without its id.
    thought = thinking()
    thought[-1] = {**thought[-1], "item": {**THOUGHT, "status": "incomplete"}}
    upstream = Upstream(cut(*thought, *finished_call(1, "open_page", {"id": "A1"})), planned(number=2))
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
    rows = finished_call(1, "write_outline", PLAN)
    text = json.dumps(PLAN, ensure_ascii=False).replace("$f$", "$\\sigma$")
    upstream = Upstream(cut(*thinking(), *with_arguments(rows, text), *finished_call(2, "submit_plan", {})))
    result = run_planner(upstream)
    assert isinstance(result, dp.PlannerResult) and "$\\sigma$" in result.plan.said()
    assert len(upstream.bodies) == 1
    # What cannot be read even so is dropped as before.
    upstream = Upstream(cut(*thinking(), *with_arguments(finished_call(1, "write_outline", PLAN), text[:-9])), planned(number=2))
    assert isinstance(run_planner(upstream), dp.PlannerResult) and upstream.bodies[0] == upstream.bodies[1]


def test_no_retry_is_started_without_time_for_an_answer():
    upstream = Upstream(busy(), planned(PLAN, "responses"))
    assert run_planner(upstream, budget_seconds=5).reason == "call_failed"
    assert len(upstream.bodies) == 1


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_a_spent_tool_budget_leaves_only_the_plan_tools(protocol):
    def names(body):
        return [(row.get("function") or row)["name"] for row in body["tools"]]

    pages = [tool("open_page", {"id": "A1"}, protocol, n) for n in range(17)]
    upstream = Upstream(*pages, planned(PLAN, protocol, 99))
    result = run_planner(upstream, protocol)
    assert isinstance(result, dp.PlannerResult), result
    assert len(names(upstream.bodies[16])) > 1 and names(upstream.bodies[17]) == PLAN_TOOLS
    # A model that still asks for a page gets two calls with the plan tools only, no more.
    upstream = Upstream(*[tool("open_page", {"id": "A1"}, protocol, n) for n in range(40)])
    result = run_planner(upstream, protocol)
    assert (result.reason, result.detail) == ("invalid_plan", "no_plan_call")
    assert len(upstream.bodies) == 19 and result.wiki_opened == ("A1", "A1")


def test_short_time_leaves_only_the_plan_tools(monkeypatch):
    upstream = Upstream(tool("open_page", {"id": "A1"}, "chat"), planned(PLAN, "chat", 2))
    clock = iter([0.0] * 6 + [75.0] * 100)
    monkeypatch.setattr(dp.time, "monotonic", lambda: next(clock))
    result = run_planner(upstream, "chat", budget_seconds=90, run=asyncio.run)
    assert isinstance(result, dp.PlannerResult)
    assert len(upstream.bodies[-1]["tools"]) == len(PLAN_TOOLS)


@pytest.mark.parametrize(("written", "meant"), [
    ("Academic_affairs。", "academic_affairs"), (" ACADEMIC AFFAIRS ", "academic_affairs"),
    ("academic-affairs .", "academic_affairs"),
    ("`academic_affairs`", "academic_affairs"), ("\"Academic Affairs\"", "academic_affairs"),
    ("“academic_affairs”。", "academic_affairs"), ("'none'", "none"), ("None.", "none"),
    # When it is unclear whose a turn is, the tutor keeps it.
    ("quiz", "none"), ("none, academic_affairs", "none"), ("", "none"), (3, "none"), (None, "none")])
def test_a_loosely_written_handoff_keeps_its_meaning_without_another_call(written, meant):
    upstream = Upstream(planned({**PLAN, "handoff": written}, "chat"))
    result = run_planner(upstream, "chat", may_hand_off=True)
    assert isinstance(result, dp.PlannerResult), result
    assert result.plan.handoff == meant and len(upstream.bodies) == 1


def test_absence_is_null_and_no_word_is_read_as_absence():
    absent = {**PLAN, "shape": None, "point_closed": " ", "handoff_request": None, "question": None}
    plan = run_planner(Upstream(planned(absent, "chat")), "chat").plan
    assert (plan.shape, plan.point_closed, plan.handoff_request, plan.question) == (None,) * 4
    plan = run_planner(Upstream(planned({**PLAN, "shape": "None.", "point_closed": "无"}, "chat")), "chat").plan
    assert (plan.shape, plan.point_closed) == ("None.", "无")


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
            await asyncio.sleep(0)
        await asyncio.sleep(0.05)  # noqa: TID251 -- enter the retry delay at a fixed virtual instant before cancellation.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run_virtual(cancel())
    assert len(upstream.bodies) == 1


# ── a second request when the first brings nothing ──

SECOND = dp.SECOND_REQUEST_SECONDS
USAGE = {"input_tokens": 100, "output_tokens": 10}


def answering(after, plan=PLAN, usage=USAGE):
    """A stream that brings nothing for ``after`` seconds and then writes ``plan`` and hands it in."""
    rows = [(0, row) for _pause, row in writing(5, arguments=plan)]
    rows[-1][1]["response"]["usage"] = usage
    return Timed((after, {"type": "response.in_progress", "response": {}}), *rows)


def served(*streams):
    return Upstream(*(httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)
                      if isinstance(stream, Timed) else stream for stream in streams))


async def left_running(planner):
    """The planner's result, its virtual seconds, and the tasks it left behind."""
    started = asyncio.get_running_loop().time()
    result = await planner
    seconds = asyncio.get_running_loop().time() - started
    # Closed stream generators finalize in tasks scheduled by the event loop.
    pending = asyncio.all_tasks() - {asyncio.current_task()}
    if pending:
        await asyncio.wait(pending, timeout=0.001)
    return result, seconds, asyncio.all_tasks() - {asyncio.current_task()}


def raced(*streams, **context):
    upstream = served(*streams)
    result, seconds, tasks = run_planner(upstream, run=lambda planner: run_virtual(left_running(planner)),
                                         budget_seconds=120, **context)
    assert not tasks and all(stream.closed for stream in streams[:len(upstream.bodies)] if isinstance(stream, Timed))
    return result, seconds, upstream


def test_a_call_that_answers_in_time_is_not_asked_twice(caplog):
    caplog.set_level("INFO")
    result, _seconds, upstream = raced(answering(SECOND - 1))
    assert len(upstream.bodies) == 1 and result.second_requests == () and "planner_second_request" not in caplog.text


def test_status_events_do_not_keep_the_second_request_away():
    waiting = Timed(*[(1, {"type": kind, "response": {}}) for kind in (
        "response.created", "response.queued", "response.in_progress")], (1, ": keepalive\n\n"), 300)
    result, seconds, upstream = raced(waiting, answering(2))
    assert isinstance(result, dp.PlannerResult) and len(upstream.bodies) == 2 and seconds == pytest.approx(SECOND + 2)


def test_the_second_request_answers_while_the_first_is_silent(caplog):
    caplog.set_level("INFO")
    result, seconds, upstream = raced(answering(300), answering(3))
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1 and seconds == pytest.approx(SECOND + 3)
    assert upstream.bodies[0] == upstream.bodies[1]
    # What a request that was cut off has used is not known, and is not counted as nothing.
    row = {"won": 2, "requests": [{"model": "resp", "first_output_seconds": None, "usage": "unknown"},
                                  {"model": "resp", "first_output_seconds": 3.0, "usage": {
                                      "prompt_tokens": 100, "completion_tokens": 10, "reasoning_tokens": 0}}]}
    assert result.second_requests == (row,) and result.usage["prompt_tokens"] == 100
    [line] = [record.getMessage() for record in caplog.records if "planner_second_request" in record.getMessage()]
    assert json.loads(line.split(" ", 1)[1]) == row


def test_the_first_request_answers_after_the_second_was_sent():
    result, seconds, upstream = raced(answering(SECOND + 2), answering(5))
    assert isinstance(result, dp.PlannerResult) and len(upstream.bodies) == 2 and seconds == pytest.approx(SECOND + 2)
    [row] = result.second_requests
    assert row["won"] == 1 and [one["first_output_seconds"] for one in row["requests"]] == [SECOND + 2, None]
    assert row["requests"][1]["usage"] == "unknown"


def test_the_tools_run_once_and_for_the_reply_that_won():
    late = answering(SECOND + 1, teaching_plan("loser"))
    result, _seconds, _upstream = raced(answering(300, teaching_plan("loser")), answering(1, teaching_plan("winner")), late)
    assert result.plan.said() == "winner" and [row["action"] for row in result.revisions] == ["outline", "submit"]


def test_neither_request_answers():
    # Both end together, 25 seconds after the first; the next try has a second request of its own.
    result, seconds, upstream = raced(answering(300), answering(300), answering(300), answering(1))
    assert isinstance(result, dp.PlannerResult) and result.attempts == 2 and len(upstream.bodies) == 4
    assert seconds == pytest.approx(dp.FIRST_OUTPUT_SECONDS + SECOND + 1) and [row["won"] for row in result.second_requests] == [None, 2]


def test_a_first_request_that_fails_leaves_the_second():
    result, seconds, upstream = raced(Timed((SECOND + 1, {"type": "error", "code": "stream_incomplete"})), answering(4))
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1 and seconds == pytest.approx(SECOND + 4)
    # Failing before a second was sent, it is asked again as ever; when both fail, so is the call.
    result, seconds, upstream = raced(busy(), answering(1))
    assert result.attempts == 2 and result.second_requests == () and seconds == pytest.approx(1)
    result, seconds, upstream = raced(Timed((SECOND + 1, {"type": "error", "code": "stream_incomplete"})), busy(), answering(1))
    assert isinstance(result, dp.PlannerResult) and result.attempts == 2 and seconds == pytest.approx(SECOND + 2)


def test_an_answer_that_comes_only_with_its_last_event_wins_too():
    whole_at_once = Timed((3, {"type": "response.completed", "response": {
        "status": "completed", "output": writing(5)[-1][1]["response"]["output"], "usage": USAGE}}))
    result, seconds, _upstream = raced(answering(300), whole_at_once)
    assert isinstance(result, dp.PlannerResult) and seconds == pytest.approx(SECOND + 3)
    assert result.second_requests[0]["won"] == 2 and result.second_requests[0]["requests"][1]["first_output_seconds"] == 3.0


@pytest.mark.parametrize("first, second", [(SECOND + 1, 0), (SECOND + 1, 5)], ids=["second fails first", "second fails last"])
def test_when_both_fail_the_planners_own_failure_decides_on_another_try(first, second):
    # The second failure is one that would not be worth another try.
    answers = [(first, busy()), (second, httpx2.Response(400, text="bad")), (0, planned())]
    bodies = []

    async def upstream(request):
        bodies.append(request)
        pause, answer = answers[len(bodies) - 1]
        await asyncio.sleep(pause)  # noqa: TID251 -- run_virtual orders competing scripted failures.
        return answer

    result, _seconds = planner_seconds_of(upstream, "responses")
    assert isinstance(result, dp.PlannerResult) and result.attempts == 2 and len(bodies) == 3


def test_a_second_request_that_fails_leaves_the_first():
    result, seconds, upstream = raced(answering(SECOND + 3), busy())
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1 and seconds == pytest.approx(SECOND + 3)


def test_the_winner_may_still_fall_silent():
    stopped = Timed((1, writing(30)[0][1]), (1, writing(30)[1][1]), 300)
    result, seconds, upstream = raced(answering(300), stopped, answering(1))
    assert isinstance(result, dp.PlannerResult) and result.attempts == 2 and len(upstream.bodies) == 3
    assert seconds == pytest.approx(SECOND + 2 + dp.STALL_SECONDS + 1)


@pytest.mark.parametrize("after", [2, SECOND + 1, SECOND + 4.5])
def test_a_student_who_stops_stops_both(after):
    streams = [answering(300), answering(4)]
    streams[1].rows = (*streams[1].rows[:2], 300)  # begins to write and goes on
    upstream = served(*streams)

    async def stopped(planner):
        task = asyncio.create_task(planner)
        await asyncio.sleep(after)  # noqa: TID251 -- cancel each competing request at a fixed virtual point.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert asyncio.all_tasks() == {asyncio.current_task()}
        await asyncio.sleep(60)  # noqa: TID251 -- advance beyond the virtual retry window to detect leaked work.

    run_planner(upstream, run=lambda planner: run_virtual(stopped(planner)), budget_seconds=120)
    assert len(upstream.bodies) == (1 if after < SECOND else 2)
    assert all(stream.closed for stream in streams[:len(upstream.bodies)])


def test_the_second_request_ends_with_the_budget():
    upstream = served(answering(300), answering(300))
    result, seconds, tasks = run_planner(upstream, run=lambda planner: run_virtual(left_running(planner)), budget_seconds=15)
    assert result.reason == "timeout" and seconds == pytest.approx(10) and not tasks and len(upstream.bodies) == 2


def test_a_model_that_answers_in_one_piece_is_asked_once():
    async def slow(request):
        bodies.append(request)
        await asyncio.sleep(SECOND + 5)  # noqa: TID251 -- run_virtual tests a one-piece response after the second-request window.
        return planned(PLAN, "chat")

    bodies = []
    result, seconds = planner_seconds_of(slow, "chat")
    assert isinstance(result, dp.PlannerResult) and len(bodies) == 1 and seconds == pytest.approx(SECOND + 5)


def planner_seconds_of(upstream, protocol):
    async def clocked(planner):
        started = asyncio.get_running_loop().time()
        return await planner, asyncio.get_running_loop().time() - started

    return run_planner(upstream, protocol, run=lambda planner: run_virtual(clocked(planner)), budget_seconds=120)


THOUGHT_AND_PAGE = [{"type": "reasoning", "id": "r1", "encrypted_content": "sealed", "summary": []},
                    {"type": "function_call", "id": "f1", "call_id": "c1", "name": "open_page", "arguments": '{"id": "A1"}'}]


def opening_a_page(after):
    return Timed((after, {"type": "response.output_item.done", "output_index": 0, "item": THOUGHT_AND_PAGE[0]}),
                 (0, {"type": "response.completed", "response": {"status": "completed", "output": THOUGHT_AND_PAGE}}))


@pytest.mark.parametrize("second, asked", [("other", "o"), ("", "r"), ("chat", "r"), ("gone", "r")])
def test_the_second_request_may_go_to_another_model(second, asked):
    result, _seconds, upstream = raced(answering(300), answering(1), second_model=second)
    assert [body["model"] for body in upstream.bodies] == ["r", asked]
    assert result.second_requests[0]["requests"][1]["model"] == ("other" if asked == "o" else "resp")


def test_reasoning_goes_back_only_to_the_provider_it_came_from():
    for second, kinds in (("", ["reasoning", "function_call", "function_call_output"]),
                          ("resp", ["reasoning", "function_call", "function_call_output"]), ("other", ["function_call", "function_call_output"])):
        result, _seconds, upstream = raced(opening_a_page(1), answering(1), second_model=second)
        sent = after(upstream.bodies[1])
        assert isinstance(result, dp.PlannerResult) and [row["type"] for row in sent] == kinds
        assert ("id" in sent[-2]) is (second != "other")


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
