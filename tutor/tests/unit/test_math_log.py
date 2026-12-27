"""Delimiter-count diagnostics (counts only, never text)."""

from __future__ import annotations

import asyncio
import time

import httpx2

from tm.infra import model_gateway
from tm.infra.model_gateway import ModelGateway
from tm.services import math_delimiters
from tm.services.math_delimiters import delimiter_stats, log_delimiter_stats

ORPHAN_DRAFT = "取 \\alpha\\neq 0\\\\) 即为。\n\n设 \\\\(x\\\\) 与 $y$。"


# ── helper ───────────────────────────────────────────────────────────────

def test_stats_count_single_double_and_dollar_delimiters():
    stats = delimiter_stats(r"\(a\) \\(b\\) \[c\] \\[d\\] $e$ $$f$$ \$5")
    assert {k: v for k, v in stats.items() if k not in ("chars", "sha1")} == {
        "paren_open": 1, "paren_close": 1, "paren_open_dbl": 1, "paren_close_dbl": 1,
        "bracket_open": 1, "bracket_close": 1, "bracket_open_dbl": 1, "bracket_close_dbl": 1,
        "dollar": 2, "dollar_dbl": 2, "orphan_close": 0,
    }


def test_stats_find_orphan_closers_per_paragraph():
    stats = delimiter_stats(ORPHAN_DRAFT)
    assert stats["orphan_close"] == 1
    assert stats["paren_close_dbl"] == 2 and stats["paren_open_dbl"] == 1
    # An opener in an earlier paragraph cannot pair with a later closer.
    assert delimiter_stats("\\(x\n\ny\\)")["orphan_close"] == 1
    assert delimiter_stats("\\[\nx\n\\]")["orphan_close"] == 0


def test_stats_ignore_long_backslash_runs_and_escaped_dollars():
    stats = delimiter_stats(r"\\\(x\\\) \$a\$ \\$b$")
    assert stats["paren_open"] == stats["paren_open_dbl"] == stats["orphan_close"] == 0
    assert stats["dollar"] == 2


def test_stats_carry_length_and_short_hash_but_no_text():
    stats = delimiter_stats("秘密正文 \\(x\\)")
    assert stats["chars"] == len("秘密正文 \\(x\\)")
    assert len(stats["sha1"]) == 10 and stats["sha1"] == delimiter_stats("秘密正文 \\(x\\)")["sha1"]
    assert all(isinstance(v, int) for k, v in stats.items() if k != "sha1")
    assert delimiter_stats("") ["chars"] == 0 and delimiter_stats(None)["orphan_close"] == 0


def test_stats_are_linear_on_large_input():
    text = ("\\\\(x\\\\) $y$ " * 20000 + "\n\n") * 10
    started = time.thread_time()
    stats = delimiter_stats(text)
    assert time.thread_time() - started < 2.0
    assert stats["paren_open_dbl"] == stats["paren_close_dbl"] == 200000


# ── gateway snapshot mismatch ────────────────────────────────────────────

def _stream(done_text):
    body = (
        'data: {"type":"response.output_text.delta","delta":"\\\\\\\\(x\\\\\\\\) y"}\n\n'
        'data: {"type":"response.output_text.done","text":' + done_text + '}\n\n'
        'data: {"type":"response.completed","response":{"usage":{"input_tokens":4,"output_tokens":2}}}\n\n'
    )

    def handler(request):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                              content=body.encode("utf-8"))

    return ModelGateway(transport=httpx2.MockTransport(handler))


def _call(gateway):
    async def inner():
        ModelGateway.clear_usage()
        result = await gateway.responses("http://g/v1", "k", "m", [{"role": "user", "content": "q"}],
                                         16, 0.3, 5.0, {}, stream=True)
        return result, ModelGateway.take_snapshot_mismatches()

    return asyncio.run(inner())


def test_done_text_differing_from_deltas_is_recorded_without_text():
    (text, err), mismatches = _call(_stream('"x\\\\\\\\) y!"'))
    assert err is None and text == "x\\\\) y!"
    assert len(mismatches) == 1
    record = mismatches[0]
    assert record["delta_chars"] == len("\\\\(x\\\\) y") and record["done_chars"] == len(text)
    assert record["first_diff"] == 0 and len(record["done_sha1"]) == 10
    assert set(record) == {"output_index", "content_index", "delta_chars", "done_chars",
                           "first_diff", "delta_sha1", "done_sha1", "after_done"}
    assert record["after_done"] is False


def test_matching_done_text_records_nothing():
    (_text, err), mismatches = _call(_stream('"\\\\\\\\(x\\\\\\\\) y"'))
    assert err is None and mismatches == []


# ── logging never changes or aborts the turn ──────────────────

class _Unprintable:
    def __str__(self):
        raise RuntimeError("no str")


def test_stats_are_total_for_surrogates_and_non_str_values():
    stats = delimiter_stats("取 \ud800 \\(x\\)")
    assert stats["chars"] == len("取 \ud800 \\(x\\)") and stats["paren_open"] == 1
    assert len(stats["sha1"]) == 10
    assert delimiter_stats(12)["chars"] == 2
    assert delimiter_stats(b"\\(x")["chars"] == len(str(b"\\(x"))
    assert delimiter_stats(_Unprintable())["chars"] == 0


def _sse_gateway(*events):
    body = "".join(f"data: {e}\n\n" for e in events) + (
        'data: {"type":"response.completed","response":{"usage":{"input_tokens":4,"output_tokens":2}}}\n\n')

    def handler(request):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                              content=body.encode("utf-8"))

    return ModelGateway(transport=httpx2.MockTransport(handler))


def test_gateway_stream_with_a_lone_surrogate_keeps_its_text():
    gateway = _sse_gateway('{"type":"response.output_text.delta","delta":"ab\\ud800"}',
                           '{"type":"response.output_text.done","text":"ab\\ud800c"}')
    (text, err), mismatches = _call(gateway)
    assert err is None and text == "ab\ud800c"
    assert len(mismatches) == 1 and mismatches[0]["first_diff"] == 3


def test_gateway_text_survives_a_failing_mismatch_record(monkeypatch):
    def boom(*a, **k):
        raise UnicodeEncodeError("utf-8", "x", 0, 1, "boom")

    monkeypatch.setattr(model_gateway, "_snapshot_mismatch", boom)
    gateway = _sse_gateway('{"type":"response.output_text.delta","delta":"ab"}',
                           '{"type":"response.output_text.done","text":"abc"}')
    (text, err), mismatches = _call(gateway)
    assert (text, err) == ("abc", None) and mismatches == []


def test_later_done_snapshot_replacing_an_earlier_done_is_recorded():
    gateway = _sse_gateway(
        '{"type":"response.output_text.delta","output_index":0,"content_index":0,"delta":"abc"}',
        '{"type":"response.output_text.done","output_index":0,"content_index":0,"text":"abc"}',
        '{"type":"response.output_item.done","output_index":0,"item":{"type":"message",'
        '"content":[{"type":"output_text","text":"abcd"}]}}')
    (text, err), mismatches = _call(gateway)
    assert (text, err) == ("abcd", None)
    assert len(mismatches) == 1
    assert mismatches[0]["after_done"] is True
    assert (mismatches[0]["delta_chars"], mismatches[0]["done_chars"], mismatches[0]["first_diff"]) == (3, 4, 3)


def test_log_helper_swallows_failures_with_one_typed_event(monkeypatch):
    logs = []

    def log(level, code, **fields):
        if code == "writer_math":
            raise ValueError("journal down")
        logs.append((level, code, fields))

    log_delimiter_stats(log, "writer_math", "x", stage="phase_b")
    assert logs == [("warning", "writer_math_log_error",
                     {"failed": "writer_math", "error": "ValueError"})]

    def boom(text):
        raise KeyError("x")

    monkeypatch.setattr(math_delimiters, "delimiter_stats", boom)
    logs.clear()
    log_delimiter_stats(lambda *a, **k: logs.append((a, k)), "writer_math", "x")
    assert logs == [(("warning", "writer_math_log_error"), {"failed": "writer_math", "error": "KeyError"})]
    log_delimiter_stats(lambda *a, **k: 1 / 0, "writer_math", "x")  # nothing left to report to
