"""Signals that a returned text lost part of its body.

The scenarios replay staging-shaped Responses event sequences. No network and no model calls.
"""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest
from test_gateway_responses_completion import _DelayedStream, _item, _part, _text
from virtual_time import run_virtual

A = "要证明 $2^{340}\\equiv 1\\pmod{341}$，先拆 $341=11\\times 31$。"
B = "其中 $m_1$、$m_2$ 为两个互素的模数，于是得证。" * 4
USAGE = {"input_tokens": 25000, "output_tokens": 2700}


def _completed(output=None):
    response = {"status": "completed", "usage": USAGE}
    if output is not None:
        response["output"] = output
    return {"type": "response.completed", "response": response}


def _reasoning_item(kind, index):
    return _item(kind, index, item_type="reasoning")


def _deltas(text, index=1, pieces=4):
    step = max(1, len(text) // pieces)
    return [_text("delta", index, 0, text[i:i + step]) for i in range(0, len(text), step)]


def _head():
    # Reasoning first, then the message whose text stops after A.
    return [_reasoning_item("added", 0),
            {"type": "response.reasoning_text.delta", "output_index": 0, "delta": "think"},
            _reasoning_item("done", 0), _item("added", 1), _part("added", 1, 0), *_deltas(A)]


@pytest.fixture
def gw(monkeypatch):
    module = importlib.import_module("plugin.tm.infra.model_gateway")
    monkeypatch.setattr(module, "_STREAM_USAGE_GRACE_SECONDS", 0.02)
    return module


def _consume(gw, events, delays=None):
    stream = _DelayedStream(events, delays or {})

    async def run():
        gateway = gw.ModelGateway()
        gateway.clear_usage()
        result = await gateway._consume_responses_stream(
            stream, "", stall_timeout=0.5, call_timeout=2.0)
        return result, gateway.take_usage(), gateway.usage_log_fields()

    result, usage, fields = run_virtual(run())
    assert stream.closed
    return result, usage, fields


def _paced(events, start):
    return {index: 0.01 for index in range(start, start + len(events))}


# ── gateway ────────────────────────────────────────────────────────────────


def test_early_text_done_then_paced_deltas_is_truncated(gw):  # repro 5t
    tail = _deltas(B, pieces=8)
    events = [*_head(), _text("done", 1, 0, A), *tail, _completed()]
    result, _, fields = _consume(gw, events, _paced(tail, len(_head()) + 1))
    assert result == ("", "stream_truncated: deltas_after_done")
    assert fields["grace_exit"] == "timeout" and fields["dropped_delta_chars"] > 0


def test_early_item_done_then_paced_deltas_is_truncated(gw):  # repro 14t
    tail = _deltas(B, pieces=8)
    events = [*_head(), _item("done", 1, content=[{"type": "output_text", "text": A}]), *tail,
              _completed()]
    result, _, _ = _consume(gw, events, _paced(tail, len(_head()) + 1))
    assert result == ("", "stream_truncated: deltas_after_done")


def test_refusal_after_text_is_content_filtered(gw):  # repro 9
    events = [*_head(),
              {"type": "response.content_part.added", "output_index": 1, "content_index": 1,
               "part": {"type": "refusal", "refusal": ""}},
              {"type": "response.refusal.delta", "output_index": 1, "content_index": 1, "delta": B},
              _text("done", 1, 0, A), _completed()]
    result, _, fields = _consume(gw, events)
    assert result == ("", "content_filtered: refusal")
    assert fields["refusal_seen"] is True


@pytest.mark.parametrize("kind", ["response.reasoning_text.delta",
                                  "response.reasoning_summary_text.delta"])
def test_reasoning_after_answer_is_counted_without_rejection(gw, kind):
    late = [{"type": kind, "output_index": 2, "delta": B[i:i + 10]}
            for i in range(0, len(B), 10)]
    events = [*_head(), _reasoning_item("added", 2), *late, _text("done", 1, 0, A),
              _item("done", 1, content=[{"type": "output_text", "text": A}]), _completed()]
    result, usage, fields = _consume(gw, events, _paced(late, len(_head()) + 1))
    assert result == (A, None)
    assert usage["completion_tokens"] == 2700
    assert fields["trailing_nontext_chars"] == 0
    assert fields["nontext_delta_types"] == {}
    assert fields["reasoning_chars_after_text"] == len(B)


def test_unknown_delta_type_after_text_is_truncated(gw):  # repro 16t
    late = [{"type": "response.vendor<b>.delta", "output_index": 1, "delta": "x" * 35}] * 6
    events = [*_head(), *late, _text("done", 1, 0, A), _completed()]
    result, _, fields = _consume(gw, events, _paced(late, len(_head())))
    assert result == ("", "stream_truncated: nontext_after_text")
    assert fields["nontext_delta_types"] == {"response.vendorb.delta": 6}  # sanitized name


def test_text_resuming_after_reasoning_is_complete(gw):
    events = [*_head(), {"type": "response.reasoning_text.delta", "output_index": 2, "delta": "x"},
              *_deltas(B), _text("done", 1, 0, A + B), _completed()]
    result, _, fields = _consume(gw, events)
    assert result == (A + B, None)
    assert fields["nontext_after_text_chars"] == 0 and fields["trailing_nontext_chars"] == 0
    assert fields["reasoning_chars_after_text"] == 1


def test_reasoning_without_token_count_makes_ratio_unknown(gw):
    events = [*_head(), {"type": "response.in_progress"}, _text("done", 1, 0, A),
              _item("done", 1, content=[{"type": "output_text", "text": A}]), _completed()]
    result, usage, fields = _consume(gw, events, {len(_head()): 0.05})
    assert result == (A, None)
    assert fields["visible_output_chars"] == len(A) and usage["completion_tokens"] == 2700
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.ratio_signal(usage, fields) is None


def test_completed_output_longer_than_deltas_is_preferred(gw):
    output = [{"type": "reasoning", "id": "rs"},
              {"type": "message", "content": [{"type": "output_text", "text": A + B}]}]
    events = [*_head(), _completed(output)]
    result, _, fields = _consume(gw, events)
    assert result == (A + B, None)
    assert fields["used_final_output"] is True and fields["delta_text_chars"] == len(A)
    assert fields["final_output_text_chars"] == len(A + B) and fields["visible_output_chars"] == len(A + B)
    assert fields["final_output_item_types"] == {"reasoning": 1, "message": 1}


def test_healthy_stream_summary_has_counts_only(gw):
    events = [*_head(), *_deltas(B), _text("done", 1, 0, A + B), _part("done", 1, 0, A + B),
              _item("done", 1, content=[{"type": "output_text", "text": A + B}]),
              _completed([{"type": "message", "content": [{"type": "output_text", "text": A + B}]}])]
    result, _, fields = _consume(gw, events)
    assert result == (A + B, None)
    assert fields["terminal_event"] == "response.completed" and fields["response_status"] == "completed"
    assert fields["output_items"] == 2 and fields["text_parts"] == 1
    assert fields["final_output_text_parts"] == 1 and fields["used_final_output"] is False
    assert fields["trailing_nontext_chars"] == 0 and fields["grace_exit"] in (None, "usage")
    dumped = json.dumps(fields, ensure_ascii=False)
    assert A[:6] not in dumped and "think" not in dumped
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.ratio_signal({"completion_tokens": 2000}, {"visible_output_chars": 1900}) is None


def test_incomplete_reason_is_recorded(gw):
    events = [*_head(), {"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "usage": USAGE}}]
    result, _, fields = _consume(gw, events)
    assert result == ("", "output_too_long")
    assert fields["terminal_event"] == "response.incomplete"
    assert fields["incomplete_reason"] == "max_output_tokens"


def test_summary_failure_never_changes_the_text(gw, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("log")

    monkeypatch.setattr(gw, "_output_summary", boom)
    events = [*_head(), _text("done", 1, 0, A), _completed()]
    result, _, fields = _consume(gw, events)
    assert result == (A, None) and "terminal_event" not in fields


# ── completeness of the returned text ──────────────────────────────────────

HALF = "前段完整。" * 50 + "\n\n要证明 2^{340}，由 $\\gcd(m_1,x"
FULL = "完整的讲解正文。" * 120
# open_ending only judges drafts of 200+ characters, so cut-off fixtures carry a full lead-in.
LEAD = "前段完整。" * 50 + "\n\n"


@pytest.mark.parametrize("usage,visible,known,expected", [
    (None, 10, False, None),                                         # usage trailer missing
    ({"completion_tokens": 150}, 10, False, None),                   # too short to judge
    ({"completion_tokens": 2700, "reasoning_tokens": 2000}, 600, True, None),   # subtracted
    ({"completion_tokens": 2700, "reasoning_tokens": 2000}, 300, True, "low_visible_ratio"),
    ({"completion_tokens": 2409}, 636, False, "low_visible_ratio"),  # staging 08:11
    ({"completion_tokens": 1904}, 1886, False, None),                # staging healthy
])
def test_ratio_signal(usage, visible, known, expected):
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    fields = {"visible_output_chars": visible, "reasoning_tokens_known": known}
    assert truncation.ratio_signal(usage, fields) == expected


# ── refusals and late text ─────────────────────────────────────────────


def test_longer_terminal_snapshot_still_runs_refusal_check(gw):
    # Text A, a refusal delta, then a completed response whose output text is A + "x"
    # and which also carries a refusal part.
    output = [{"type": "reasoning", "id": "rs"},
              {"type": "message", "content": [{"type": "output_text", "text": A + "x"},
                                              {"type": "refusal", "refusal": "no"}]}]
    events = [*_head(),
              {"type": "response.refusal.delta", "output_index": 1, "content_index": 1, "delta": "no"},
              _completed(output)]
    result, _, fields = _consume(gw, events)
    assert result == ("", "content_filtered: refusal")
    assert fields["used_final_output"] is True


def test_refusal_part_only_in_terminal_output_is_rejected(gw):
    output = [{"type": "message", "content": [{"type": "output_text", "text": A},
                                              {"type": "refusal", "refusal": "no"}]}]
    events = [_item("added", 0), _text("delta", 0, 0, A), _completed(output)]
    result, _, _ = _consume(gw, events)
    assert result == ("", "content_filtered: refusal")


def test_reasoning_item_after_answer_in_terminal_output_is_counted(gw):
    output = [{"type": "message", "content": [{"type": "output_text", "text": A}]},
              {"type": "reasoning", "content": [{"type": "reasoning_text", "text": B}]}]
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A), _completed(output)]
    result, _, fields = _consume(gw, events)
    assert result == (A, None)
    assert fields["terminal_nontext_items"] == 0
    assert fields["reasoning_chars_after_text"] == len(B)
    assert fields["final_output_reasoning_chars"] == len(B)


def test_other_part_snapshot_does_not_clear_dropped_text(gw):
    # Part 0 completes with A, a later delta B for part 0 is dropped, part 1 completes
    # with C, then EOF: B must not be silently lost.
    C = "第二部分。"
    events = [_item("added", 0), _part("added", 0, 0), _text("delta", 0, 0, A),
              _text("done", 0, 0, A), _text("delta", 0, 0, B),
              _part("added", 0, 1), _text("delta", 0, 1, C), _text("done", 0, 1, C)]
    result, _, fields = _consume(gw, events)
    assert result == ("", "stream_truncated: deltas_after_done")
    assert fields["uncovered_dropped_chars"] == len(B) and fields["grace_exit"] == "eof"


def test_longer_snapshot_of_the_same_part_covers_dropped_text(gw):
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A),
              _text("delta", 0, 0, B), _text("done", 0, 0, A + B)]
    result, _, fields = _consume(gw, events)
    assert result == (A + B, None) and fields["uncovered_dropped_chars"] == 0


def test_stale_terminal_part_never_replaces_newer_streamed_text(gw):
    # Item 0's accepted done snapshot is A + B; the terminal output has a stale item 0
    # with A plus an unseen item 1 with C, where len(C) > len(B).
    C = "补充说明。" * 30
    assert len(C) > len(B)
    output = [{"type": "message", "content": [{"type": "output_text", "text": A}]},
              {"type": "message", "content": [{"type": "output_text", "text": C}]}]
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A + B),
              _item("done", 0, content=[{"type": "output_text", "text": A + B}]), _completed(output)]
    result, _, fields = _consume(gw, events)
    assert result == (A + B + C, None)
    assert fields["used_final_output"] is True and fields["delta_text_chars"] == len(A + B)


# ── one check per invariant ────────────────────


def _message(item_id, *parts):
    item = {"type": "message", "content": list(parts)}
    if item_id:
        item["id"] = item_id
    return item


def _out_text(text):
    return {"type": "output_text", "text": text}


_REFUSAL = {"type": "refusal", "refusal": "no"}


def test_terminal_refusal_without_streamed_text_is_content_filtered(gw):  # review :295
    events = [{"type": "response.completed", "response": {
        "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 100},
        "output": [_message("msg", _out_text(A), _REFUSAL)]}}]
    result, _, fields = _consume(gw, events)
    assert result == ("", "content_filtered: refusal") and fields["refusal_seen"] is True


def test_terminal_items_follow_terminal_order_and_ids(gw):  # review :277
    events = [{"type": "response.output_item.added", "output_index": 1,
               "item": {"type": "message", "id": "B", "content": []}},
              _text("delta", 1, 0, "second"), _text("done", 1, 0, "second"),
              _completed([_message("A", _out_text("first ")), _message("B", _out_text("second"))])]
    result, _, _ = _consume(gw, events)
    assert result == ("first second", None)


def test_dropped_text_then_new_part_then_eof_is_truncated(gw):  # review :1307
    C = "第二部分。"
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A),
              _text("delta", 0, 0, B), _part("added", 0, 1), _text("delta", 0, 1, C)]
    result, _, fields = _consume(gw, events)
    assert result == ("", "stream_truncated: deltas_after_done")
    assert fields["terminal_event"] == "none" and fields["uncovered_dropped_chars"] == len(B)


def test_refusal_in_streamed_item_snapshot_is_content_filtered(gw):  # review :317
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A),
              {"type": "response.output_item.done", "output_index": 0,
               "item": _message("item-0", _out_text(A), _REFUSAL)}]
    result, _, _ = _consume(gw, events)
    assert result == ("", "content_filtered: refusal")


def test_terminal_merge_compares_raw_lengths_and_keeps_separator(gw):  # review :284
    events = [_item("added", 0), _text("delta", 0, 0, "hello"), _text("done", 0, 0, "hello"),
              _completed([_message("item-0", _out_text("hello "), _out_text("world"))])]
    result, _, _ = _consume(gw, events)
    assert result == ("hello world", None)


def test_terminal_ids_never_seen_do_not_duplicate_unidentified_stream(gw):
    events = [_text("delta", 0, 0, A), _text("done", 0, 0, A),
              _completed([_message("msg_x", _out_text(A))])]
    result, _, fields = _consume(gw, events)
    assert result == (A, None) and fields["used_final_output"] is False


# ── unfinished parts and lost events ─────────────────────────────────────────────


def test_unfinished_later_part_at_eof_is_truncated(gw):  # review :1230
    # Message 0 streams A and completes (grace opens); message 1 is added (grace cancelled),
    # emits C and never completes; EOF without response.completed.
    C = "第二条消息。"
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A),
              _item("done", 0, content=[_out_text(A)]), _item("added", 1), _text("delta", 1, 0, C)]
    result, _, fields = _consume(gw, events)
    assert result == ("", "stream_truncated: unfinished_part")
    assert fields["unfinished_delta_parts"] == 1 and fields["terminal_event"] == "none"


def test_unfinished_part_before_completed_is_still_accepted(gw):
    # response.completed is authoritative; only exits without it apply the rule.
    events = [_item("added", 0), _text("delta", 0, 0, A), _completed()]
    result, _, _ = _consume(gw, events)
    assert result == (A, None)


class _Dumped:
    def __init__(self, data):
        self.data = data

    def model_dump(self, exclude_none=True):
        return dict(self.data)


class _NonStreamClient:
    def __init__(self, data, delay=0.0):
        self.kwargs = None
        outer = self

        async def create(**kwargs):
            outer.kwargs = kwargs
            if delay:
                await asyncio.Event().wait()
            return _Dumped(data)

        self.responses = type("R", (), {"create": staticmethod(create)})()
        self.chat = type("C", (), {"completions": type("CC", (), {"create": staticmethod(create)})()})()

    async def close(self):
        pass


@pytest.mark.parametrize("text", [HALF, FULL])
def test_nonstream_reply_feeds_the_completeness_gate(gw, text):
    writer_truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    data = {"status": "completed", "usage": {"input_tokens": 25000, "output_tokens": 900},
            "output": [{"type": "reasoning", "summary": []}, _message("m1", _out_text(text))]}
    client = _NonStreamClient(data)

    async def run():
        gateway = gw.ModelGateway()
        gateway.clear_usage()
        result = await gateway._responses_call(
            client, False, "m", [{"role": "user", "content": "q"}], 3000, 0.4, None, "",
            timing=gw.StreamWatchdog(None, None, None, None, None))
        gateway.take_usage()   # collecting the usage must not hide it from last_usage
        return result, gateway.last_usage(), gateway.usage_log_fields()

    (out, err), usage, fields = asyncio.run(run())
    assert client.kwargs["stream"] is False and err is None and out == text
    assert fields["visible_output_chars"] == len(text)
    assert fields["final_output_text_chars"] == len(text)
    assert writer_truncation.ratio_signal(usage, fields) == (
        "low_visible_ratio" if text == HALF else None)
    assert writer_truncation.open_ending_signal(out) == ("open_ending" if text == HALF else None)


def _nonstream(gw, data):
    async def run():
        gateway = gw.ModelGateway()
        gateway.clear_usage()
        return await gateway._responses_call(
            _NonStreamClient(data), False, "m", [{"role": "user", "content": "q"}], 3000, 0.4,
            None, "", timing=gw.StreamWatchdog())

    return asyncio.run(run())


@pytest.mark.parametrize("tail,expected", [
    ({"type": "vendor_extra", "content": [{"type": "x", "text": B}]},
     "stream_truncated: nontext_after_text"),
    (_message("m2", _REFUSAL), "content_filtered: refusal"),
])
def test_nonstream_terminal_structure_is_checked_like_a_stream(gw, tail, expected):
    data = {"status": "completed", "usage": USAGE, "output": [_message("m1", _out_text(A)), tail]}
    assert _nonstream(gw, data) == ("", expected)


def test_nonstream_incomplete_refusal_without_text_is_content_filtered(gw):
    data = {"status": "incomplete", "output": [_message("m1", _REFUSAL)]}
    assert _nonstream(gw, data) == ("", "content_filtered: refusal")


def test_nonstream_reasoning_before_the_answer_is_accepted(gw):
    data = {"status": "completed", "usage": USAGE,
            "output": [{"type": "reasoning", "summary": [{"type": "summary_text", "text": "t"}]},
                       _message("m1", _out_text(A))]}
    assert _nonstream(gw, data) == (A, None)


@pytest.mark.parametrize("field", ["content", "summary"])
def test_nonstream_reasoning_after_the_answer_is_accepted(gw, field):
    data = {"status": "completed", "usage": USAGE,
            "output": [_message("m1", _out_text(A)),
                       {"type": "reasoning", field: [{"type": "summary_text", "text": B}]}]}
    assert _nonstream(gw, data) == (A, None)


@pytest.mark.parametrize("path", ["reasoning_tokens", "completion_reasoning_tokens",
                                  "output_tokens_details.reasoning_tokens",
                                  "completion_tokens_details.reasoning_tokens",
                                  "output_tokens_details.completion_reasoning_tokens",
                                  "completion_tokens_details.completion_reasoning_tokens"])
def test_positive_reasoning_usage_survives_zero_and_missing_trailers(gw, path):
    usage = dict(USAGE)
    if "." in path:
        parent, key = path.split(".")
        usage[parent] = {key: 600}
    else:
        usage[path] = 600
    terminal = _completed()
    terminal["usage"] = usage
    terminal["response"]["usage"] = {
        **USAGE, "reasoning_tokens": None, "output_tokens_details": {"reasoning_tokens": 0}}
    events = [_item("added", 0), _text("delta", 0, 0, A), _text("done", 0, 0, A), terminal]
    result, collected, fields = _consume(gw, events)
    assert result == (A, None)
    assert collected["reasoning_tokens"] == 600
    assert fields["reasoning_tokens_known"] is True
    assert f"data.usage.{path}" in fields["reasoning_sources"]
    assert "response.usage.output_tokens_details.reasoning_tokens" in fields["reasoning_sources"]


def test_reasoning_maximum_across_events_and_competing_fields(gw):
    first = {"type": "response.in_progress", "usage": {
        **USAGE, "reasoning_tokens": 0, "completion_reasoning_tokens": 600,
        "completion_tokens_details": {"reasoning_tokens": 200},
        "output_tokens_details": {"reasoning_tokens": 400}}}
    terminal = _completed()
    terminal["completion_reasoning_tokens"] = 500
    terminal["response"]["reasoning_tokens"] = 300
    terminal["response"]["usage"] = {**USAGE, "output_tokens_details": {"reasoning_tokens": 0}}
    result, collected, fields = _consume(gw, [
        first, _item("added", 0), _text("done", 0, 0, A), terminal])
    assert result == (A, None) and collected["reasoning_tokens"] == 600
    assert "data.completion_reasoning_tokens" in fields["reasoning_sources"]
    assert "response.reasoning_tokens" in fields["reasoning_sources"]


@pytest.mark.parametrize("items", [
    {"reasoning_items": 1, "reasoning_text_chars": 0, "reasoning_encrypted": False},
    {"final_output_item_types": {"message": 1, "reasoning": 1},
     "final_output_reasoning_chars": 0, "final_output_reasoning_encrypted": False},
])
def test_empty_reasoning_items_do_not_disable_ratio(items):
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.ratio_signal(
        {"completion_tokens": 2700, "reasoning_tokens": 0},
        {"visible_output_chars": 50, **items}) == "low_visible_ratio"


@pytest.mark.parametrize("details", ["prompt_tokens_details", "input_tokens_details"])
def test_input_reasoning_counts_are_never_output_reasoning(gw, details):
    terminal = _completed()
    terminal["usage"] = {**USAGE, details: {"reasoning_tokens": 9000}}
    terminal["response"]["usage"] = {
        **USAGE, "output_tokens_details": {"reasoning_tokens": 200}}
    result, usage, fields = _consume(gw, [_text("done", 0, 0, A), terminal])
    assert result == (A, None) and usage["reasoning_tokens"] == 200
    assert all(details not in path for path in fields["reasoning_sources"])
    assert gw.ModelGateway.normalize_usage({
        **USAGE, details: {"reasoning_tokens": 9000}})["reasoning_tokens"] == 0
    gw.ModelGateway.clear_usage()
    try:
        gw.ModelGateway._set_usage({**USAGE, details: {"reasoning_tokens": 9000}})
        assert gw.ModelGateway.usage_log_fields()["reasoning_tokens_known"] is False
        assert gw.ModelGateway.usage_log_fields()["reasoning_sources"] == []
    finally:
        # Set outside asyncio.run, so it would stay in this context and every later test inherit it.
        gw.ModelGateway.clear_usage()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("content", [
    {}, {"summary": []}, {"content": [{"type": "reasoning_text", "text": ""}]},
    {"content": [{"type": "reasoning_text", "text": "synthetic"}]},
    {"summary": [{"type": "summary_text", "text": "synthetic"}]},
    {"encrypted_content": "synthetic-secret"},
])
def test_gateway_reports_actual_reasoning_content_only(gw, stream, content):
    item = {"type": "reasoning", **content}
    output = [item, _message("m1", _out_text(A))]
    if stream:
        result, usage, fields = _consume(gw, [
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            _text("done", 1, 0, A), _completed()])
        text_chars = fields["reasoning_text_chars"]
        encrypted = fields["reasoning_encrypted"]
    else:
        async def run():
            gateway = gw.ModelGateway()
            gateway.clear_usage()
            result = await gateway._responses_call(
                _NonStreamClient({"status": "completed", "usage": USAGE, "output": output}),
                False, "m", [{"role": "user", "content": "q"}], 3000, 0.4, None, "",
                timing=gw.StreamWatchdog())
            return result, gateway.take_usage(), gateway.usage_log_fields()

        result, usage, fields = asyncio.run(run())
        text_chars = fields["final_output_reasoning_chars"]
        encrypted = fields["final_output_reasoning_encrypted"]
    assert result == (A, None)
    expected_chars = sum(len(part["text"]) for key in ("summary", "content")
                         for part in content.get(key, []))
    has_content = bool(content.get("encrypted_content") or expected_chars)
    assert text_chars == expected_chars
    assert encrypted == bool(content.get("encrypted_content"))
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.ratio_signal(usage, fields) == (None if has_content else "low_visible_ratio")
    assert "synthetic" not in json.dumps(fields)


@pytest.mark.parametrize("ending", [
    "由此可以得到", "代入 $x+y", "$$\nx+y", "$$\nx+y。", r"代入 \(x+y",
    r"代入 \[x+y", r"代入 \\(x+y", r"代入 \\[x+y",
    r"- 即便是列表也不能漏掉 \(x", "# 这里有未闭合的 $$x",
    "# 标题\n正文截断了", "结果 ≈ 3.14 米", "第 3 章", "答案：42", "——完",
    "Ends in a letter", "Ends in 42", "截断𠀀",
])
def test_open_ending_detects_cut_off_prose_and_math(ending):
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.open_ending_signal(LEAD + ending) == "open_ending"


@pytest.mark.parametrize("ending", [
    "完整。", "完整？", "Complete.", "完整！", "完整……", "完整；", "完整：",
    "$$\nx+y\n$$", r"\[x+y\]", "最终得到 $x+y$", "**完整**",
    "- 一个列表项", "1. 一个列表项", "* 一个列表项", "+ 一个列表项",
    ":::note\n一个指令块\n:::", ":::note", "| 项目 | 值 |", "# 标题", "## 标题",
    "```\nx+y\n```", "~~~text\nx+y\n~~~", "标题\n---", "标题\n===",
    r"成本是 \$20。", r"完整的 \(x+y\)。", r"完整的 \\(x+y\\)。",
    "😀", "🎉", "✅", "《原理》", "*斜体*", "_斜体_", "大约是 5%",
    "https://example.com/page42", "以 `code42`", "∎", "——", "~",
    r"\end{align}", "---", "***", "___", "> 引用文字", "[1] 书 p.3",
    "【1】书籍", "[^note]: 参考资料", "价格是 $20。", "$20 和 $30。",
    "参考[1]", "参考【1】", "参考[^note]", "括号（", "括号）", "引号“", "引号”",
    "- 第三点是", "# 标题\n- 第三点是", "代入 $x+y。",
    "```text\n价格 $20 和 $$\n```", "<!-- $$ -->。", "最终得到 $x+y$。",
    r"仅代码 `\(`", r"仅代码 `$$`", "不把 $$$ 当成公式。",
])
def test_open_ending_accepts_closed_or_structural_endings(ending):
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.open_ending_signal(LEAD + ending + " \n") is None


def test_open_ending_keeps_minimum_length():
    truncation = importlib.import_module("plugin.tm.services.writer_truncation")
    assert truncation.open_ending_signal("字" * 199) is None
    assert truncation.open_ending_signal("字" * 200) == "open_ending"


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_nonstream_call_has_a_wall_clock_deadline(gw, protocol):
    data = {"status": "completed", "output": [_message("m1", _out_text(A))],
            "choices": [{"message": {"content": A}}]}
    client = _NonStreamClient(data, delay=5.0)

    async def run():
        gateway = gw.ModelGateway()
        gateway._client = lambda base, key, timeout: client
        fn = gateway.responses if protocol == "responses" else gateway.chat
        return await asyncio.wait_for(
            fn("http://gw", "k", "m", [{"role": "user", "content": "q"}], 3000, 0.4, 240.0,
               stream=False, call_timeout=0.05), timeout=2.0)

    assert run_virtual(run()) == ("", "call_timeout")
    assert client.kwargs["stream"] is False
