"""Synthetic transports check tool wire shapes, early SSE delivery and stateless replay."""

import asyncio
import json

import httpx2
import pytest

from tm.infra.model_gateway import ModelGateway


class _StepState:
    """Minimal add_step state machine for the gateway buffering test (no planner-mode coupling)."""

    def __init__(self):
        self.steps = []

    def invoke(self, name, raw):
        if name == "choose_manuals":
            return {"ok": True}
        args = json.loads(raw)
        self.steps.append({"goal": args["goal"]})
        return {"ok": True, "step_id": f"s{len(self.steps)}"}


def sse(event):
    return ("data: " + json.dumps(event) + "\n\n").encode()


def item(index, arguments='{"goal":"one"}'):
    return {"type": "function_call", "id": f"fc{index}", "call_id": f"call{index}",
            "name": "add_step", "arguments": arguments, "status": "completed"}


@pytest.mark.parametrize("finish", ["arguments_done", "item_done", "next_index"])
@pytest.mark.parametrize("arguments", ['{"goal":"one"}', '{"goal":'])
def test_responses_stream_delivers_before_completed_and_only_once(finish, arguments):
    seen, requests = [], []
    value = item(0, arguments)

    class Stream(httpx2.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield sse({"type": "response.created", "response": {"id": "r1"}})
            yield sse({"type": "response.reasoning_text.delta", "delta": "private reasoning"})
            yield sse({"type": "response.output_item.added", "output_index": 0,
                       "item": {**value, "arguments": ""}})
            for part in [arguments[:4], arguments[4:]]:
                yield sse({"type": "response.function_call_arguments.delta", "item_id": "fc0", "delta": part})
            if finish == "arguments_done":
                yield sse({"type": "response.function_call_arguments.done", "item_id": "fc0",
                           "arguments": arguments})
            elif finish == "item_done":
                yield sse({"type": "response.output_item.done", "output_index": 0, "item": value})
            else:
                yield sse({"type": "response.output_item.added", "output_index": 1,
                           "item": {"type": "message", "id": "msg", "role": "assistant", "content": []}})
            expected = 0 if finish == "next_index" and arguments == '{"goal":' else 1
            assert len(seen) == expected
            yield sse({"type": "response.output_item.done", "output_index": 0, "item": value})
            assert len(seen) == 1
            yield sse({"type": "response.completed", "response": {
                "status": "completed", "output": [value], "usage": {
                    "input_tokens": 50, "output_tokens": 20,
                    "input_tokens_details": {"cached_tokens": 32},
                    "output_tokens_details": {"reasoning_tokens": 7}}}})

        async def aclose(self):
            self.closed = True

    stream = Stream()

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def run():
        gateway = ModelGateway(transport=httpx2.MockTransport(handle))
        reply, error = await gateway.responses_tools(
            "http://stub/v1", "sk-stub", "m", [{"role": "user", "content": "question"}],
            100, 0.2, 5, {"effort": "low"}, instructions="static", tools=[],
            on_tool_call=seen.append)
        usage = ModelGateway.take_usage()
        assert error is None
        assert seen[0]["function"]["arguments"] == arguments
        assert len(reply["tool_calls"]) == len(reply["tool_completed_seconds"]) == 1
        assert reply["first_reasoning_seconds"] is not None
        assert reply["response_seconds"] >= reply["tool_completed_seconds"][0]
        assert usage == {"prompt_tokens": 50, "completion_tokens": 20, "reasoning_tokens": 7,
                         "cached_prompt_tokens": 32}
        assert reply["output"][0]["call_id"] == "call0"

    asyncio.run(run())
    assert stream.closed
    assert requests[0]["stream"] is True
    assert requests[0]["reasoning"] == {"effort": "low"}
    assert requests[0]["instructions"] == "static"
    assert requests[0]["parallel_tool_calls"] is True


@pytest.mark.parametrize("finish", ["arguments_done", "item_done"])
def test_interleaved_partial_arguments_wait_for_done_and_deliver_once(finish):
    seen = []

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield sse({"type": "response.output_item.added", "output_index": 0,
                       "item": {**item(0), "arguments": ""}})
            yield sse({"type": "response.function_call_arguments.delta", "item_id": "fc0",
                       "delta": '{"goal":'})
            yield sse({"type": "response.output_item.added", "output_index": 1,
                       "item": {**item(1), "arguments": ""}})
            assert seen == [], "a new index must not consume a still-partial call"
            if finish == "arguments_done":
                yield sse({"type": "response.function_call_arguments.done", "item_id": "fc0",
                           "arguments": item(0)["arguments"]})
            else:
                yield sse({"type": "response.output_item.done", "output_index": 0, "item": item(0)})
            assert [call["id"] for call in seen] == ["call0"]
            assert seen[0]["function"]["arguments"] == item(0)["arguments"]
            yield sse({"type": "response.output_item.done", "output_index": 0, "item": item(0)})
            yield sse({"type": "response.function_call_arguments.done", "item_id": "fc1",
                       "arguments": item(1)["arguments"]})
            assert [call["id"] for call in seen] == ["call0", "call1"]
            yield sse({"type": "response.completed", "response": {
                "status": "completed", "output": [item(0), item(1)]}})

    gateway = ModelGateway(transport=httpx2.MockTransport(lambda request: httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Stream())))
    reply, error = asyncio.run(gateway.responses_tools(
        "http://stub/v1", "key", "m", [], 100, 0.2, 5, instructions="static", tools=[],
        on_tool_call=seen.append))
    assert error is None and len(seen) == len(reply["tool_calls"]) == 2


@pytest.mark.parametrize("finish", ["arguments_done", "item_done", "response_completed"])
@pytest.mark.parametrize("prefix", [False, True])
def test_completed_calls_are_buffered_in_output_order_and_keep_step_ids(finish, prefix):
    seen, results = [], []
    state = _StepState()
    assert state.invoke("choose_manuals", '{"names":["concept"]}')["ok"]
    offset = int(prefix)
    values = [item(i, json.dumps({"goal": goal, "move": "explain_concept",
                                 "key_points": [goal]}))
              for i, goal in enumerate(["First explain sorting.", "Then explain the middle value."])]
    reasoning = {"type": "reasoning", "id": "reason", "summary": []}

    def validate(call):
        seen.append(call["id"])
        results.append(state.invoke(call["function"]["name"], call["function"]["arguments"]))

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            # Index 1 is observed and completes before index 0 has finished (or even appeared).
            yield sse({"type": "response.output_item.added", "output_index": offset + 1,
                       "item": {**values[1], "arguments": ""}})
            yield sse({"type": "response.function_call_arguments.done", "item_id": "fc1",
                       "arguments": values[1]["arguments"]})
            assert seen == [] and state.steps == []
            if prefix:
                yield sse({"type": "response.output_item.added", "output_index": 0, "item": reasoning})
                assert seen == []
            yield sse({"type": "response.output_item.added", "output_index": offset,
                       "item": {**values[0], "arguments": ""}})
            yield sse({"type": "response.function_call_arguments.delta", "item_id": "fc0",
                       "delta": '{"goal":'})
            assert seen == []
            if finish == "arguments_done":
                yield sse({"type": "response.function_call_arguments.done", "item_id": "fc0",
                           "arguments": values[0]["arguments"]})
            elif finish == "item_done":
                yield sse({"type": "response.output_item.done", "output_index": offset, "item": values[0]})
            if finish != "response_completed":
                assert seen == ["call0", "call1"], "release the ready prefix before response.completed"
                yield sse({"type": "response.output_item.done", "output_index": offset, "item": values[0]})
                yield sse({"type": "response.output_item.done", "output_index": offset + 1, "item": values[1]})
                assert seen == ["call0", "call1"]
            yield sse({"type": "response.completed", "response": {
                "status": "completed", "output": ([reasoning] if prefix else []) + values}})

    gateway = ModelGateway(transport=httpx2.MockTransport(lambda request: httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Stream())))
    reply, error = asyncio.run(gateway.responses_tools(
        "http://stub/v1", "key", "m", [], 100, 0.2, 5, instructions="static", tools=[],
        on_tool_call=validate))
    assert error is None
    assert seen == [call["id"] for call in reply["tool_calls"]] == ["call0", "call1"]
    assert results == [{"ok": True, "step_id": "s1"}, {"ok": True, "step_id": "s2"}]
    assert [step["goal"] for step in state.steps] == [
        "First explain sorting.", "Then explain the middle value."]


def test_chat_tools_preserves_calls_and_tool_result_messages():
    bodies = []

    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_progress", "arguments": "{}"}}]}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1}})

    async def run():
        gateway = ModelGateway(transport=httpx2.MockTransport(handle))
        tools = [{"type": "function", "function": {"name": "read_progress", "parameters": {"type": "object"}}}]
        message, error = await gateway.chat_tools("http://stub/v1", "key", "m", [], 20, 0.2, 5, tools=tools)
        assert error is None and message["tool_calls"][0]["id"] == "c1"
        messages = [message, {"role": "tool", "tool_call_id": "c1", "content": '{"ok":true}'}]
        await gateway.chat_tools("http://stub/v1", "key", "m", messages, 20, 0.2, 5,
                                 tools=tools, tool_choice="required", parallel_tool_calls=False)
        assert bodies[1]["messages"] == messages
        assert bodies[1]["tool_choice"] == "required"
        assert bodies[1]["parallel_tool_calls"] is False

    asyncio.run(run())


def test_mixed_text_stream_delivers_pending_function_call_after_text_done():
    seen = []
    waiting = asyncio.Event()
    release = asyncio.Event()
    message = {"type": "message", "id": "msg", "role": "assistant",
               "content": [{"type": "output_text", "text": "Checking."}]}

    class Stream(httpx2.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield sse({"type": "response.output_item.added", "output_index": 0,
                       "item": {**message, "content": []}})
            yield sse({"type": "response.output_text.done", "output_index": 0,
                       "content_index": 0, "item_id": "msg", "text": "Checking."})
            yield sse({"type": "response.output_item.added", "output_index": 1,
                       "item": {**item(0), "arguments": ""}})
            yield sse({"type": "response.output_item.done", "output_index": 0, "item": message})
            waiting.set()
            await release.wait()
            assert seen == []
            yield sse({"type": "response.function_call_arguments.done", "item_id": "fc0",
                       "arguments": item(0)["arguments"]})
            assert [call["id"] for call in seen] == ["call0"]
            yield sse({"type": "response.output_item.done", "output_index": 1, "item": item(0)})
            yield sse({"type": "response.completed", "response": {
                "status": "completed", "output": [message, item(0)]}})

        async def aclose(self):
            self.closed = True

    stream = Stream()
    gateway = ModelGateway(transport=httpx2.MockTransport(lambda request: httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream)))
    async def run():
        task = asyncio.create_task(
            gateway.responses_tools(
                "http://stub/v1",
                "key",
                "m",
                [],
                100,
                0.2,
                5,
                instructions="static",
                tools=[],
                on_tool_call=seen.append,
            )
        )
        try:
            await asyncio.wait_for(waiting.wait(), timeout=5)
            assert seen == []
        finally:
            release.set()
        return await task

    reply, error = asyncio.run(run())
    assert error is None
    assert reply["output"] == [message, item(0)]
    assert reply["tool_calls"] == seen and len(seen) == 1
    assert stream.closed


@pytest.mark.parametrize("kind", ["response.incomplete", "response.failed", "error", "truncated"])
def test_tool_stream_errors_never_become_a_complete_plan(kind):
    body = b"" if kind == "truncated" else sse({"type": kind})
    gateway = ModelGateway(transport=httpx2.MockTransport(lambda req: httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body)))
    reply, error = asyncio.run(gateway.responses_tools(
        "http://stub/v1", "key", "m", [], 20, 0.2, 5, instructions="static", tools=[]))
    assert reply == {} and error


def test_cancelling_tool_stream_closes_transport_after_early_validation():
    async def run():
        seen = []
        blocked = asyncio.Event()

        class Pending(httpx2.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                yield sse({"type": "response.output_item.added", "output_index": 0, "item": item(0)})
                yield sse({"type": "response.function_call_arguments.done", "output_index": 0,
                           "arguments": item(0)["arguments"]})
                blocked.set()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True

        pending = Pending()
        gateway = ModelGateway(transport=httpx2.MockTransport(lambda request: httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=pending)))
        call = asyncio.create_task(gateway.responses_tools(
            "http://stub/v1", "key", "m", [], 20, 0.2, 30,
            instructions="static", tools=[], on_tool_call=seen.append))
        await asyncio.wait_for(blocked.wait(), 30)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert len(seen) == 1 and pending.closed

    asyncio.run(run())
