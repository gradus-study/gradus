"""First-token watchdog in the model gateway stream consumers (opt-in per call).

Fakes only; no network. Callers that do not pass ``first_token_timeout`` keep the old behaviour.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest
from virtual_time import _VirtualLoop

_ROOT = Path(__file__).resolve().parents[2]


def run_virtual(main):
    """Advance gateway and watchdog clocks without replacing the process clock."""
    with asyncio.Runner(loop_factory=_VirtualLoop) as runner, pytest.MonkeyPatch.context() as patch:
        clock = SimpleNamespace(monotonic=runner.get_loop().time)
        for name in ("plugin.tm.infra.model_gateway", "plugin.tm.infra.stream_watchdog"):
            patch.setattr(importlib.import_module(name), "time", clock)
        return runner.run(main)


async def _virtual_delay(seconds: float) -> None:
    loop = asyncio.get_running_loop()
    reached = loop.create_future()
    timer = loop.call_later(seconds, reached.set_result, None)
    try:
        await reached
    finally:
        timer.cancel()


def _gateway():
    return importlib.import_module("plugin.tm.infra.model_gateway").ModelGateway


class _FakeStream:
    """Async event stream with an optional stall before event ``stall_before``."""

    def __init__(self, events, stall_before=None, stall_seconds=0.5):
        self.events = events
        self.stall_before = stall_before
        self.stall_seconds = stall_seconds
        self.closed = False
        self.started = asyncio.Event()

    async def __aiter__(self):
        self.started.set()
        for index, data in enumerate(self.events):
            if index == self.stall_before:
                await _virtual_delay(self.stall_seconds)
            yield SimpleNamespace(model_dump=lambda exclude_none, value=data: value)

    async def close(self):
        self.closed = True


def _delta(text):
    return {"type": "response.output_text.delta", "delta": text}


_COMPLETED = {"type": "response.completed", "response": {"status": "completed"}}


def test_responses_stall_before_first_delta_returns_first_text_timeout():
    stream = _FakeStream([_delta("正文"), _COMPLETED], stall_before=0)
    out, err = run_virtual(_gateway()()._consume_responses_stream(
        stream, "", caller="responses", model="m", first_token_timeout=0.05))
    assert out == "" and err == "first_text_timeout"
    assert stream.closed


def test_responses_watchdog_disarms_after_first_delta():
    # The stall is *after* the first delta: the watchdog must not fire mid-stream.
    stream = _FakeStream([_delta("正文"), _COMPLETED], stall_before=1, stall_seconds=0.15)
    out, err = run_virtual(_gateway()()._consume_responses_stream(
        stream, "", caller="responses", model="m", first_token_timeout=0.05))
    assert (out, err) == ("正文", None)


def test_responses_without_timeout_keeps_the_old_behavior():
    stream = _FakeStream([_delta("正文"), _COMPLETED], stall_before=0, stall_seconds=0.05)
    out, err = run_virtual(_gateway()()._consume_responses_stream(stream, ""))
    assert (out, err) == ("正文", None)


def _chat_chunk(content=None, finish=None, reasoning=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    choice = {"delta": delta}
    if finish:
        choice["finish_reason"] = finish
    return {"choices": [choice]}


def test_chat_stall_before_first_delta_returns_first_text_timeout():
    stream = _FakeStream([_chat_chunk("正文", finish="stop")], stall_before=0)
    out, err = run_virtual(_gateway()()._consume_chat_stream(
        stream, "", caller="chat", model="m", first_token_timeout=0.05))
    assert out == "" and err == "first_text_timeout"
    assert stream.closed


def test_chat_watchdog_disarms_after_first_delta():
    stream = _FakeStream([_chat_chunk("正文"), _chat_chunk(finish="stop")],
                         stall_before=1, stall_seconds=0.15)
    out, err = run_virtual(_gateway()()._consume_chat_stream(
        stream, "", caller="chat", model="m", first_token_timeout=0.05))
    assert (out, err) == ("正文", None)


class _TimedStream(_FakeStream):
    def __init__(self, events, interval=0.01):
        super().__init__(events)
        self.interval = interval

    async def __aiter__(self):
        for data in self.events:
            await _virtual_delay(self.interval)
            yield SimpleNamespace(model_dump=lambda exclude_none, value=data: value)


def _events(protocol, pieces):
    if protocol == "responses":
        return [_delta(piece) for piece in pieces] + [_COMPLETED]
    return [_chat_chunk(piece) for piece in pieces] + [_chat_chunk(finish="stop")]


def _consume(gateway, protocol):
    return getattr(gateway, f"_consume_{protocol}_stream")


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("kind", ["empty_reasoning", "empty", "metadata"])
def test_non_text_events_never_extend_first_text_deadline(protocol, kind):
    if protocol == "responses":
        event = {
            "empty_reasoning": {"type": "response.reasoning_text.delta", "delta": ""},
            "empty": _delta(""),
            "metadata": {"type": "response.created"},
        }[kind]
    else:
        event = {
            "empty_reasoning": _chat_chunk(reasoning=""),
            "empty": _chat_chunk(""),
            "metadata": {"choices": [{"delta": {"role": "assistant"}}]},
        }[kind]
    stream = _TimedStream([event] * 30)
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", first_token_timeout=0.06))
    assert result == ("", "first_text_timeout")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_stall_discards_partial_text_and_closes_stream(protocol):
    stream = _FakeStream(_events(protocol, ["PRIVATE-PARTIAL", "later"]), stall_before=1)
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", first_token_timeout=0.2, stall_timeout=0.04, call_timeout=0.5))
    assert result == ("", "stall")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_steady_text_stream_outlives_stall_window(protocol):
    stream = _TimedStream(_events(protocol, ["word"] * 12))
    async def run():
        gateway = _gateway()()
        result = await _consume(gateway, protocol)(
            stream, "", first_token_timeout=0.2, stall_timeout=0.08, call_timeout=0.8)
        return result, gateway.usage_log_fields()
    result, timing = run_virtual(run())
    assert result == ("word" * 12, None)
    assert timing["response_seconds"] > 0.08
    assert 0 <= timing["first_delta_seconds"] <= timing["first_text_seconds"] < timing["response_seconds"]
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_steady_long_text_stream_is_not_cancelled_by_rate_window(protocol):
    # Scaled down in wall-clock time: the stream represents 3,000 CJK chars over
    # a much longer interval while remaining comfortably above 20 tokens/s.
    stream = _TimedStream(_events(protocol, ["中" * 30] * 100), interval=0.005)
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", first_token_timeout=0.2, stall_timeout=0.2, call_timeout=1.0,
        rate_window=0.08, min_text_rate=20.0))
    assert result == ("中" * 3000, None)
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_trickle_text_stream_is_cancelled_with_slow_stream(protocol):
    # One ASCII character is estimated as a quarter token.  At this scaled
    # interval the whole-period rate is below the configured threshold.
    stream = _TimedStream(_events(protocol, ["x"] * 30), interval=0.03)
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", first_token_timeout=0.2, stall_timeout=0.2, call_timeout=1.0,
        rate_window=0.08, min_text_rate=20.0))
    assert result == ("", "slow_stream")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_total_call_timeout_fires_despite_steady_text(protocol):
    stream = _TimedStream(_events(protocol, ["word"] * 50))
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", first_token_timeout=0.2, stall_timeout=0.2, call_timeout=0.07))
    assert result == ("", "call_timeout")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_reasoning_refreshes_stall_deadline(protocol):
    reasoning = ({"type": "response.reasoning_text.delta", "delta": "think"}
                 if protocol == "responses" else _chat_chunk(reasoning="think"))
    # Text resumes after the reasoning; reasoning that ends the answer is a
    # truncation (see test_truncated_writer_body.py).
    terminal = _events(protocol, ["comp", "lete"])
    stream = _TimedStream(terminal[:1] + [reasoning] * 10 + terminal[1:])
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", stall_timeout=0.05, call_timeout=0.8))
    assert result == ("complete", None)
    assert stream.closed


@pytest.mark.parametrize("event_type", ["response.output_item.added", "response.reasoning_summary_text.delta",
                                       "response.content_part.added"])
def test_responses_non_text_progress_refreshes_stall_deadline(event_type):
    stream = _TimedStream([_delta("complete")] + [{"type": event_type}] * 10 + [_COMPLETED])
    result = run_virtual(_gateway()()._consume_responses_stream(
        stream, "", stall_timeout=0.05, call_timeout=0.8))
    assert result == ("complete", None)
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_reasoning_progress_remains_capped_by_call_timeout(protocol):
    reasoning = ({"type": "response.reasoning_summary_text.delta", "delta": "PRIVATE"}
                 if protocol == "responses" else _chat_chunk(reasoning="PRIVATE"))
    stream = _TimedStream(_events(protocol, ["partial"])[:1] + [reasoning] * 30)
    result = run_virtual(_consume(_gateway()(), protocol)(
        stream, "", stall_timeout=0.05, call_timeout=0.08))
    assert result == ("", "call_timeout")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("trailer_delay,known", [(0.005, True), (0.5, False)])
def test_final_text_bounds_usage_wait_and_closes_stream(protocol, trailer_delay, known, monkeypatch):
    module = importlib.import_module("plugin.tm.infra.model_gateway")
    monkeypatch.setattr(module, "_STREAM_USAGE_GRACE_SECONDS", 0.04)
    usage = {"input_tokens": 12, "output_tokens": 34, "output_tokens_details": {"reasoning_tokens": 5}}
    if protocol == "responses":
        events = [_delta("earlier"), {"type": "response.output_text.done", "text": "full answer"},
                  {"type": "response.completed", "response": {"status": "completed", "usage": usage}}]
    else:
        events = [_chat_chunk("full answer"), _chat_chunk(finish="stop"), {"choices": [], "usage": usage}]
    stream = _FakeStream(events, stall_before=2, stall_seconds=trailer_delay)

    async def run():
        gateway = module.ModelGateway()
        gateway.clear_usage()
        started = asyncio.get_running_loop().time()
        result = await _consume(gateway, protocol)(
            stream, "", stall_timeout=0.02, call_timeout=0.8,
            rate_window=0.01, min_text_rate=100000)
        elapsed = asyncio.get_running_loop().time() - started
        return result, gateway.take_usage(), gateway.usage_log_fields(), elapsed

    result, normalized, fields, elapsed = run_virtual(run())
    assert result == ("full answer", None)
    # The trailer when it comes within the 0.04 s grace, else exactly the grace; never the 0.5 s stall.
    assert elapsed == pytest.approx(min(trailer_delay, 0.04))
    assert stream.closed
    assert fields["visible_output_chars"] == len("full answer")
    assert fields["reasoning_tokens_known"] is known
    assert normalized == ({"prompt_tokens": 12, "completion_tokens": 34, "reasoning_tokens": 5} if known else None)


def test_responses_done_snapshot_without_deltas_is_complete():
    stream = _FakeStream([{"type": "response.output_text.done", "text": "full answer"}])
    result = run_virtual(_gateway()()._consume_responses_stream(stream, "", first_token_timeout=0.1))
    assert result == ("full answer", None)
    assert stream.closed


@pytest.mark.parametrize("text", [None, "", 123])
def test_responses_invalid_done_does_not_accept_partial_text(text):
    stream = _FakeStream([_delta("partial"), {"type": "response.output_text.done", "text": text}, _COMPLETED],
                         stall_before=2)
    result = run_virtual(_gateway()()._consume_responses_stream(stream, "", stall_timeout=0.03))
    assert result == ("", "stall")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_final_text_usage_grace_respects_total_call_budget(protocol, monkeypatch):
    module = importlib.import_module("plugin.tm.infra.model_gateway")
    monkeypatch.setattr(module, "_STREAM_USAGE_GRACE_SECONDS", 1.0)
    events = ([_delta("full"), {"type": "response.output_text.done", "text": "full"}, _COMPLETED]
              if protocol == "responses" else [_chat_chunk("full"), _chat_chunk(finish="stop"), {"choices": []}])
    stream = _FakeStream(events, stall_before=2)

    async def run():
        started = asyncio.get_running_loop().time()
        result = await _consume(module.ModelGateway(), protocol)(stream, "", call_timeout=0.04)
        return result, asyncio.get_running_loop().time() - started

    result, elapsed = run_virtual(run())
    assert result == ("full", None)
    assert elapsed == pytest.approx(0.04)  # the call budget, not the 1 s grace
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_timeout_logs_only_event_enum_and_elapsed_time(protocol, caplog):
    module = importlib.import_module("plugin.tm.infra.model_gateway")
    events = _events(protocol, ["PRIVATE-PARTIAL", "later"])
    stream = _FakeStream(events, stall_before=1)

    async def run():
        gateway = module.ModelGateway()
        return await _consume(gateway, protocol)(stream, "", stall_timeout=0.03)

    result = run_virtual(run())
    assert result == ("", "stall")
    records = [record for record in caplog.records if record.name == "teaching_manifold"]
    assert len(records) == 2
    timeout_record = next(record for record in records
                          if record.getMessage().startswith("[stream_timeout]"))
    expected_event_type = ("response.output_text.delta" if protocol == "responses" else "chat.delta")
    match = re.fullmatch(
        r"\[stream_timeout\] reason=stall last_event_type=(?P<event_type>\S+)"
        r" seconds_since_last_event=(?P<seconds>\S+)",
        timeout_record.getMessage(),
    )
    assert match
    assert match["event_type"] == expected_event_type
    assert float(match["seconds"]) == pytest.approx(0.03)
    assert "PRIVATE" not in caplog.text


def test_unknown_event_type_is_never_logged_verbatim(caplog):
    stream = _FakeStream([_delta("partial"), {"type": "PRIVATE arbitrary upstream text"}, _COMPLETED],
                         stall_before=2)
    result = run_virtual(_gateway()()._consume_responses_stream(stream, "", stall_timeout=0.03))
    assert result == ("", "stall")
    assert "last_event_type=unknown" in caplog.text
    assert "PRIVATE" not in caplog.text


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_upstream_timeout_logs_last_event_and_discards_partial_text(protocol, caplog):
    class Stream(_FakeStream):
        async def __aiter__(self):
            for event in self.events:
                yield SimpleNamespace(model_dump=lambda exclude_none, value=event: value)
            raise TimeoutError("PRIVATE transport message")

    stream = Stream(_events(protocol, ["PRIVATE partial"])[:1])
    result = run_virtual(_consume(_gateway()(), protocol)(stream, ""))
    assert result == ("", "stream_truncated: TimeoutError")
    assert "reason=upstream_timeout" in caplog.text
    assert "seconds_since_last_event=" in caplog.text
    assert "PRIVATE" not in caplog.text
    assert stream.closed


@pytest.mark.parametrize("terminal", [None, _COMPLETED])
def test_reasoning_only_usage_without_totals_is_unknown_after_done(terminal):
    events = [{"type": "response.created", "usage": {"reasoning_tokens": 5}},
              {"type": "response.output_text.done", "text": "full"}]
    if terminal:
        events.append(terminal)

    async def run():
        gateway = _gateway()()
        gateway.clear_usage()
        result = await gateway._consume_responses_stream(_FakeStream(events), "")
        return result, gateway.take_usage(), gateway.usage_log_fields()

    result, usage, fields = run_virtual(run())
    assert result == ("full", None)
    assert usage is None
    assert fields["reasoning_tokens_known"] is False


def test_final_text_does_not_hide_incomplete_trailer():
    stream = _FakeStream([{"type": "response.output_text.done", "text": "full"},
                          {"type": "response.incomplete", "response": {
                              "incomplete_details": {"reason": "max_output_tokens"}}}])
    result = run_virtual(_gateway()()._consume_responses_stream(stream, ""))
    assert result == ("", "output_too_long")
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_external_cancellation_during_usage_grace_closes_stream(protocol):
    events = ([{"type": "response.output_text.done", "text": "full"}, _COMPLETED]
              if protocol == "responses" else [_chat_chunk("full", finish="stop"), {"choices": []}])
    stream = _FakeStream(events, stall_before=1)

    async def run():
        task = asyncio.create_task(_consume(_gateway()(), protocol)(stream, ""))
        await stream.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run_virtual(run())
    assert stream.closed


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("reason,options", [
    ("first_text_timeout", {"first_token_timeout": 0.04}),
    ("call_timeout", {"call_timeout": 0.04}),
])
def test_deadlines_include_connection_setup(protocol, reason, options, monkeypatch):
    gateway = _gateway()()
    closed = []
    cancelled = []

    async def create(**kwargs):
        try:
            await _virtual_delay(0.5)
        finally:
            cancelled.append(True)

    async def close():
        closed.append(True)

    endpoint = SimpleNamespace(create=create)
    client = SimpleNamespace(responses=endpoint, chat=SimpleNamespace(completions=endpoint), close=close)
    monkeypatch.setattr(gateway, "_client", lambda *a: client)
    result = run_virtual(getattr(gateway, protocol)(
        "http://stub/v1", "key", "m", [], 100, 0.0, 1, stream=True, **options))
    assert result == ("", reason)
    assert closed == [True] and cancelled == [True]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_external_cancellation_is_not_a_retryable_timeout(protocol):
    stream = _FakeStream(_events(protocol, ["text"]), stall_before=0)

    async def run():
        task = asyncio.create_task(_consume(_gateway()(), protocol)(
            stream, "", first_token_timeout=1, stall_timeout=1, call_timeout=1))
        await stream.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run_virtual(run())
    assert stream.closed


