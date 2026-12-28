"""Reasoning liveness and terminal usage through the SDK and llm_usage."""

from __future__ import annotations

import asyncio
import json

import httpx2
import pytest
from test_gateway_first_token_timeout import _events, _FakeStream, _TimedStream
from virtual_time import run_virtual

from tm.infra.model_gateway import ModelGateway

_CHANNELS = [
    ("responses", "response.reasoning_text.delta"),
    ("responses", "response.reasoning_summary_text.delta"),
    ("chat", "reasoning_content"),
    ("chat", "reasoning"),
]


def _reasoning(protocol, channel, value="PRIVATE-REASONING"):
    if protocol == "responses":
        return {"type": channel, "delta": value}
    return {"choices": [{"delta": {channel: value}}]}


@pytest.mark.parametrize("protocol,channel", _CHANNELS)
def test_reasoning_outlives_first_text_timeout_then_completes(protocol, channel):
    stream = _TimedStream([_reasoning(protocol, channel)] * 12 + _events(protocol, ["answer."]))

    async def run():
        gateway = ModelGateway()
        gateway.clear_usage()
        result = await getattr(gateway, f"_consume_{protocol}_stream")(
            stream, "", first_token_timeout=0.05, stall_timeout=0.1, call_timeout=0.8,
            rate_window=0.01, min_text_rate=100000)
        return result, gateway.usage_log_fields()

    result, fields = run_virtual(run())
    assert result == ("answer.", None)
    assert 0 <= fields["first_delta_seconds"] < 0.05 < fields["first_text_seconds"]
    assert fields["visible_output_chars"] == len("answer.")
    assert stream.closed


@pytest.mark.parametrize("protocol,channel", _CHANNELS)
@pytest.mark.parametrize("first,stall,expected", [
    (0.03, 0.06, "first_text_timeout"),  # the sliding first-text window ends first
    (0.06, 0.03, "stall"),               # the stall limit ends first
])
def test_reasoning_suspends_first_text_deadline_but_silence_still_stalls(
        protocol, channel, first, stall, expected):
    stream = _FakeStream([_reasoning(protocol, channel)] + _events(protocol, ["answer."]),
                         stall_before=1, stall_seconds=0.2)
    result = run_virtual(getattr(ModelGateway(), f"_consume_{protocol}_stream")(
        stream, "", first_token_timeout=first, stall_timeout=stall, call_timeout=0.8))
    assert result == ("", expected)
    assert stream.closed


@pytest.mark.parametrize("protocol,channel", _CHANNELS)
def test_reasoning_before_any_text_cannot_extend_call_cap(protocol, channel):
    stream = _TimedStream([_reasoning(protocol, channel)] * 30)
    result = run_virtual(getattr(ModelGateway(), f"_consume_{protocol}_stream")(
        stream, "", first_token_timeout=0.03, stall_timeout=0.1, call_timeout=0.08))
    assert result == ("", "call_timeout")
    assert stream.closed


@pytest.mark.parametrize("protocol,channel", _CHANNELS)
@pytest.mark.parametrize("value", ["", None, 123, {}])
def test_empty_or_invalid_reasoning_does_not_suspend_first_text_timeout(protocol, channel, value):
    stream = _TimedStream([_reasoning(protocol, channel, value)] * 30)
    result = run_virtual(getattr(ModelGateway(), f"_consume_{protocol}_stream")(
        stream, "", first_token_timeout=0.04, stall_timeout=0.1, call_timeout=0.8))
    assert result == ("", "first_text_timeout")
    assert stream.closed


@pytest.mark.parametrize("channel", ["response.reasoning_text.delta", "response.reasoning_summary_text.delta"])
@pytest.mark.parametrize("value", ["PRIVATE-REASONING", ""])
def test_tool_stream_first_delta_deadline_requires_nonempty_delta(channel, value):
    from test_gateway_first_token_timeout import _COMPLETED

    stream = _TimedStream([_reasoning("responses", channel, value)] * 10 + [_COMPLETED])

    async def run():
        return await ModelGateway()._consume_tool_stream(
            stream, None, asyncio.get_running_loop().time(), first_token_timeout=0.04)

    reply, error = run_virtual(run())
    assert error == (None if value else "first_token_timeout")
    assert bool(reply) is bool(value)


@pytest.mark.parametrize("layout", ["completion_tokens_details", "output_tokens_details", "both"])
@pytest.mark.parametrize("text_done", [False, True])
def test_terminal_only_reasoning_usage_is_reported(layout, text_done):
    usage = {"input_tokens": 12, "output_tokens": 34}
    details = (["completion_tokens_details", "output_tokens_details"] if layout == "both" else [layout])
    usage.update({name: {"reasoning_tokens": 5 + index} for index, name in enumerate(details)})
    events = [{"type": "response.reasoning_summary_text.delta", "delta": "PRIVATE-REASONING"},
              {"type": "response.output_text.delta", "delta": "PRIVATE-ANSWER"}]
    if text_done:
        events.append({"type": "response.output_text.done", "text": "PRIVATE-ANSWER"})
    events.append({"type": "response.completed", "response": {"status": "completed", "usage": usage}})
    body = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
    gateway = ModelGateway(transport=httpx2.MockTransport(lambda request: httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body)))

    async def call():
        # The caller takes usage before it reads the diagnostic fields, so both operations run in
        # the real calling task, including the bounded post-text grace.
        result = await gateway.responses("http://stub/v1", "key", "m", [], 100, 0.0, 1, stream=True)
        return result, gateway.take_usage(), gateway.usage_log_fields()

    result, taken, fields = asyncio.run(call())
    assert result == ("PRIVATE-ANSWER", None)
    assert fields["reasoning_tokens_known"] is True
    assert taken["reasoning_tokens"] == 5 + len(details) - 1
    assert fields["reasoning_sources"] == sorted(f"response.usage.{name}.reasoning_tokens" for name in details)
    assert fields["terminal_event"] == "response.completed"
    assert "PRIVATE" not in json.dumps(fields)


def test_keepalive_after_reasoning_does_not_hold_first_text_open():
    """Only nonempty reasoning slides the first-text window, not keepalives."""
    from tm.infra.stream_watchdog import StreamTimeout, StreamWatchdog

    async def run():
        watchdog = StreamWatchdog(first_token_timeout=0.1, stall_timeout=10.0, call_timeout=10.0)
        watchdog.delta(reasoning=True)
        for _ in range(15):  # 0.3 s of keepalive-like progress, no reasoning text
            watchdog.event("response.in_progress")
            await asyncio.sleep(0.02)  # noqa: TID251 -- run_virtual advances keepalives past the reasoning deadline.
        await watchdog.wait(lambda: asyncio.sleep(0))  # already 0.3 s past the only reasoning

    with pytest.raises(StreamTimeout) as raised:
        run_virtual(run())
    assert str(raised.value) == "first_text_timeout"


def test_steady_reasoning_keeps_sliding_the_first_text_window():
    from tm.infra.stream_watchdog import StreamWatchdog

    async def run():
        watchdog = StreamWatchdog(first_token_timeout=0.1, stall_timeout=10.0, call_timeout=10.0)
        for _ in range(15):
            watchdog.delta(reasoning=True)
            await asyncio.sleep(0.02)  # noqa: TID251 -- run_virtual spaces reasoning deltas across successive timeout windows.
        return await watchdog.wait(lambda: asyncio.sleep(0, result="ok"))

    assert run_virtual(run()) == "ok"
