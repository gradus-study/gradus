"""Responses completion across output items, content parts and accounting grace."""

import asyncio
import importlib
from types import SimpleNamespace

import pytest
from test_gateway_first_token_timeout import _COMPLETED, _FakeStream
from virtual_time import run_virtual


async def _virtual_delay(seconds: float) -> None:
    loop = asyncio.get_running_loop()
    reached = loop.create_future()
    timer = loop.call_later(seconds, reached.set_result, None)
    try:
        await reached
    finally:
        timer.cancel()


def _item(kind, index, *, content=None, item_type="message"):
    value = {"type": item_type, "id": f"item-{index}"}
    if item_type == "message":
        value.update(role="assistant", content=content or [])
    elif item_type == "reasoning":
        value["summary"] = []
    else:
        value.update(call_id="call-1", name="lookup", arguments='{"query":"topic"}')
    return {"type": f"response.output_item.{kind}", "output_index": index, "item": value}


def _part(kind, item_index, part_index, text=""):
    return {"type": f"response.content_part.{kind}", "output_index": item_index,
            "item_id": f"item-{item_index}", "content_index": part_index,
            "part": {"type": "output_text", "text": text}}


def _text(kind, item_index, part_index, text):
    return {"type": f"response.output_text.{kind}", "output_index": item_index,
            "item_id": f"item-{item_index}", "content_index": part_index,
            "delta" if kind == "delta" else "text": text}


class _DelayedStream(_FakeStream):
    def __init__(self, events, delays=None):
        super().__init__(events)
        self.delays = delays or {}
        self.seen = []

    async def __aiter__(self):
        for index, data in enumerate(self.events):
            if index in self.delays:
                await _virtual_delay(self.delays[index])
            self.seen.append(data)
            yield SimpleNamespace(model_dump=lambda exclude_none, value=data: value)


@pytest.fixture
def gateway_module(monkeypatch):
    module = importlib.import_module("plugin.tm.infra.model_gateway")
    monkeypatch.setattr(module, "_STREAM_USAGE_GRACE_SECONDS", 0.02)
    return module


@pytest.mark.parametrize("completed", [False, True])
def test_two_content_parts_preserve_part_order_and_final_snapshots(gateway_module, completed, monkeypatch):
    monkeypatch.setattr(gateway_module, "_STREAM_USAGE_GRACE_SECONDS", 0.06)
    events = [_item("added", 0), _part("added", 0, 0), _part("added", 0, 1),
              _text("delta", 0, 1, "partial second"), _text("done", 0, 1, "second"),
              _part("done", 0, 1, "second"), _text("delta", 0, 0, "partial first"),
              _text("done", 0, 0, "first "), _part("done", 0, 0, "first "),
              _item("done", 0, content=[{"type": "output_text", "text": text}
                                        for text in ["first ", "second"]])]
    if completed:
        events.append(_COMPLETED)
    stream = _DelayedStream(events, {6: 0.04})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.1, call_timeout=0.5))
    assert result == ("first second", None)
    assert stream.seen == events and stream.closed


@pytest.mark.parametrize("completed", [False, True])
def test_two_message_items_preserve_output_order(gateway_module, completed, monkeypatch):
    monkeypatch.setattr(gateway_module, "_STREAM_USAGE_GRACE_SECONDS", 0.06)
    events = [_item("added", 1), _item("added", 0),
              _text("done", 1, 0, "second"), _item("done", 1),
              _text("done", 0, 0, "first "), _item("done", 0)]
    if completed:
        events.append(_COMPLETED)
    stream = _DelayedStream(events, {4: 0.04})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.1, call_timeout=0.5))
    assert result == ("first second", None)
    assert stream.seen == events and stream.closed


def test_pending_function_call_after_text_done_is_consumed_before_completion(gateway_module):
    events = [_item("added", 0), _text("done", 0, 0, "answer"),
              _item("added", 1, item_type="function_call"), _item("done", 0),
              {"type": "response.function_call_arguments.delta", "item_id": "item-1", "delta": "{}"},
              {"type": "response.function_call_arguments.done", "item_id": "item-1", "arguments": "{}"},
              _item("done", 1, item_type="function_call"), _COMPLETED]
    stream = _DelayedStream(events, {4: 0.04, 6: 0.04})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.1, call_timeout=0.5))
    assert result == ("answer", None)
    assert stream.seen == events and stream.closed


@pytest.mark.parametrize("timeout,options", [
    ("stall", {"stall_timeout": 0.04}),
    ("call_timeout", {"stall_timeout": 1, "call_timeout": 0.04}),
])
def test_pending_function_call_keeps_normal_deadlines(gateway_module, timeout, options):
    events = [_item("added", 0), _item("added", 1, item_type="function_call"),
              _text("done", 0, 0, "answer"), _item("done", 0),
              _item("done", 1, item_type="function_call")]
    stream = _DelayedStream(events, {4: 0.2})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(stream, "", **options))
    assert result == ("", timeout)
    assert stream.seen == events[:4] and stream.closed


@pytest.mark.parametrize("item_type", ["message", "function_call"])
def test_new_item_during_grace_resumes_normal_streaming(gateway_module, item_type):
    events = [_item("added", 0), _text("done", 0, 0, "first"), _item("done", 0),
              _item("added", 1, item_type=item_type)]
    if item_type == "message":
        events += [_part("added", 1, 0), _text("done", 1, 0, " second")]
    events += [_item("done", 1, item_type=item_type), _COMPLETED]
    stream = _DelayedStream(events, {3: 0.005, 4: 0.04})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.1, call_timeout=0.5))
    assert result == ("first second" if item_type == "message" else "first", None)
    assert stream.seen == events and stream.closed


def test_progress_after_new_item_refreshes_stall_deadline(gateway_module):
    events = [_item("added", 0), _text("done", 0, 0, "first"), _item("done", 0),
              _item("added", 1)]
    events += [{"type": "response.reasoning_summary_text.delta", "delta": "thinking"}] * 5
    events += [_text("done", 1, 0, " second"), _item("done", 1), _COMPLETED]
    stream = _DelayedStream(events, {index: 0.02 for index in range(4, 10)})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.06, call_timeout=0.5))
    assert result == ("first second", None)
    assert stream.seen == events and stream.closed


@pytest.mark.parametrize("timeout,options", [
    ("stall", {"stall_timeout": 0.04}),
    ("call_timeout", {"stall_timeout": 1, "call_timeout": 0.04}),
])
def test_new_item_during_grace_restores_normal_deadlines(gateway_module, timeout, options):
    events = [_item("added", 0), _text("done", 0, 0, "first"), _item("done", 0),
              _item("added", 1), _text("done", 1, 0, " second")]
    stream = _DelayedStream(events, {3: 0.005, 4: 0.2})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(stream, "", **options))
    assert result == ("", timeout)
    assert stream.seen == events[:4] and stream.closed


def test_single_part_fast_finish_waits_only_for_usage_grace(gateway_module):
    events = [_item("added", 0), _part("added", 0, 0),
              _text("delta", 0, 0, "partial"), _text("done", 0, 0, "full answer"),
              _part("done", 0, 0, "full answer"), _item("done", 0), _COMPLETED]
    stream = _DelayedStream(events, {6: 0.2})

    async def run():
        started = asyncio.get_running_loop().time()
        result = await gateway_module.ModelGateway()._consume_responses_stream(
            stream, "", stall_timeout=0.01, call_timeout=0.5)
        return result, asyncio.get_running_loop().time() - started

    result, elapsed = run_virtual(run())
    assert result == ("full answer", None)
    assert elapsed == pytest.approx(0.02)
    assert stream.seen == events[:6] and stream.closed


@pytest.mark.parametrize("progress", [False, True])
def test_missing_item_done_finishes_within_grace(gateway_module, progress):
    events = [_item("added", 0), _text("done", 0, 0, "answer")]
    if progress:
        events += [{"type": "response.in_progress"}] * 30
    events += [_COMPLETED]
    stream = _DelayedStream(events, {index: 0.005 if progress else 0.2
                                     for index in range(2, len(events))})

    async def run():
        gateway = gateway_module.ModelGateway()
        gateway.clear_usage()
        started = asyncio.get_running_loop().time()
        result = await gateway._consume_responses_stream(
            stream, "", stall_timeout=0.01, call_timeout=0.5)
        return result, asyncio.get_running_loop().time() - started

    result, elapsed = run_virtual(run())
    assert result == ("answer", None)
    assert elapsed == pytest.approx(0.02)
    assert _COMPLETED not in stream.seen and stream.closed


@pytest.mark.parametrize("unfinished_output", ["part", "message"])
def test_done_text_bounds_wait_for_other_observed_output(gateway_module, unfinished_output):
    events = [_item("added", 0)]
    events.append(_part("added", 0, 1) if unfinished_output == "part" else _item("added", 1))
    events += [_text("done", 0, 0, "answer"), _COMPLETED]
    stream = _DelayedStream(events, {3: 0.2})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.01, call_timeout=0.5))
    assert result == ("answer", None)
    assert stream.seen == events[:3] and stream.closed


def test_tool_completion_starts_grace_even_with_an_unfinished_part(gateway_module):
    events = [_item("added", 0), _part("added", 0, 1),
              _item("added", 1, item_type="function_call"), _text("done", 0, 0, "answer"),
              _item("done", 1, item_type="function_call"), _COMPLETED]
    stream = _DelayedStream(events, {4: 0.04, 5: 0.2})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.1, call_timeout=0.5))
    assert result == ("answer", None)
    assert stream.seen == events[:5] and stream.closed


def test_missing_item_done_still_collects_usage_within_grace(gateway_module):
    usage = {"input_tokens": 12, "output_tokens": 34}
    events = [_item("added", 0), _text("done", 0, 0, "answer"),
              {"type": "response.usage", "usage": usage}, _COMPLETED]
    stream = _DelayedStream(events, {2: 0.005})

    async def run():
        gateway = gateway_module.ModelGateway()
        gateway.clear_usage()
        result = await gateway._consume_responses_stream(stream, "", call_timeout=0.5)
        return result, gateway.take_usage()

    result, collected_usage = run_virtual(run())
    assert result == ("answer", None)
    assert collected_usage == {"prompt_tokens": 12, "completion_tokens": 34, "reasoning_tokens": 0}
    assert stream.seen == events[:3] and stream.closed


@pytest.mark.parametrize("reasoning_first", [False, True])
def test_unclosed_reasoning_item_never_blocks_text_completion(gateway_module, reasoning_first):
    reasoning = _item("added", 1, item_type="reasoning")
    events = [_item("added", 0), _text("done", 0, 0, "answer")]
    events.insert(0 if reasoning_first else 2, reasoning)
    events.append(_COMPLETED)
    stream = _DelayedStream(events, {3: 0.2})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.01, call_timeout=0.5))
    assert result == ("answer", None)
    assert stream.seen == events[:3] and stream.closed


@pytest.mark.parametrize("pending_tool", [False, True])
@pytest.mark.parametrize("text_done", [False, True])
def test_eof_accepts_done_text_only_without_pending_tools(gateway_module, pending_tool, text_done):
    events = [_item("added", 0)]
    if pending_tool:
        events.append(_item("added", 1, item_type="function_call"))
    events.append(_text("done" if text_done else "delta", 0, 0, "answer"))
    stream = _FakeStream(events)
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(stream, ""))
    assert result == (("answer", None) if text_done and not pending_tool else
                      ("", "stream_truncated: no response.completed"))
    assert stream.closed


@pytest.mark.parametrize("delayed_terminal", [False, True])
@pytest.mark.parametrize("snapshot", ["added", "done", "item_done"])
def test_late_empty_snapshots_preserve_completed_text(gateway_module, snapshot, delayed_terminal):
    events = [_item("done", 0, content=[{"type": "output_text", "text": "answer"}])]
    events.append(_item("done", 0, content=[{"type": "output_text", "text": ""}])
                  if snapshot == "item_done" else _part(snapshot, 0, 0))
    events.append(_COMPLETED)
    stream = _DelayedStream(events, {2: 0.2} if delayed_terminal else {})
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(
        stream, "", stall_timeout=0.01, call_timeout=0.5))
    assert result == ("answer", None)
    assert stream.seen == (events[:2] if delayed_terminal else events) and stream.closed


def test_longest_done_snapshot_wins_over_deltas_and_late_snapshots(gateway_module):
    events = [_item("added", 0), _text("delta", 0, 0, "a much longer draft"),
              _text("done", 0, 0, "answer"), _part("done", 0, 0, "answer expanded"),
              _item("done", 0, content=[{"type": "output_text", "text": "answer"}]),
              _part("added", 0, 0, "an even longer nonauthoritative snapshot"),
              _text("delta", 0, 0, "ignored"), _COMPLETED]
    stream = _DelayedStream(events)
    result = run_virtual(gateway_module.ModelGateway()._consume_responses_stream(stream, ""))
    assert result == ("answer expanded", None)
    assert stream.seen == events and stream.closed
