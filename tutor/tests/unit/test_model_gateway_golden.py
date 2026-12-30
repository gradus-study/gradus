"""ModelGateway wire golden + streaming/error/timeout semantics."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx2
import pytest

from tm.infra.model_gateway import ModelGateway

MESSAGES = [{"role": "user", "content": "hello"}]
KEY = "sk-test"
EMAIL = "u@example.com"
ACCOUNT_ID = "acct-test-7f3a"

GOLDEN_RESPONSES = {
    "model": "m",
    "input": MESSAGES,
    "max_output_tokens": 16,
    "temperature": 0.3,
    "stream": False,
    "store": False,
    "reasoning": {"effort": "low"},
}
GOLDEN_CHAT = {
    "model": "m",
    "messages": MESSAGES,
    "max_tokens": 16,
    "temperature": 0.3,
    "stream": False,
    "enable_thinking": False,
    "reasoning_effort": "low",
}


class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "json": json.loads(request.content.decode("utf-8")),
            }
        )
        response = self.responses.pop(0)
        if callable(response):
            return response(request)
        return response


def _gateway(handler) -> ModelGateway:
    return ModelGateway(user_id=lambda: ACCOUNT_ID, transport=httpx2.MockTransport(handler))


def _run(coro):
    return asyncio.run(coro)


def _run_with_usage(coro):
    async def _inner():
        result = await coro
        return result, ModelGateway.take_usage()

    return asyncio.run(_inner())


def _json_response(payload: dict, status: int = 200) -> httpx2.Response:
    return httpx2.Response(status, json=payload)


def _sse(body: str, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        200 if status == 200 else status,
        headers={"content-type": "text/event-stream"},
        content=body.encode("utf-8"),
    )


class _BrokenStream(httpx2.AsyncByteStream):
    """SSE body that delivers ``body`` and then raises ``exc`` mid-stream."""

    def __init__(self, body: str, exc: Exception) -> None:
        self._body = body.encode("utf-8")
        self._exc = exc

    async def __aiter__(self):
        if self._body:
            yield self._body
        raise self._exc


def _sse_then_break(body: str, exc: Exception) -> httpx2.Response:
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=_BrokenStream(body, exc),
    )


def _wire_headers(request: dict, *, stream: bool) -> dict:
    headers = request["headers"]
    out = {
        "authorization": headers.get("authorization"),
        "content-type": headers.get("content-type"),
        "x-gradus-user": headers.get("x-gradus-user"),
    }
    if stream:
        out["accept"] = headers.get("accept")
    return out


def _assert_email_absent(request: dict) -> None:
    assert EMAIL not in json.dumps(request, sort_keys=True)


def test_responses_non_stream_wire_matches_golden():
    rec = Recorder([_json_response({
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}],
        "usage": {"input_tokens": 3, "output_tokens": 1},
    })])
    gateway = _gateway(rec)
    ModelGateway.clear_usage()

    result, usage = _run_with_usage(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, {"effort": "low"}
    ))
    assert result == ("hello", None)

    request = rec.requests[0]
    assert request["method"] == "POST"
    assert request["url"] == "http://gateway/v1/responses"
    assert request["json"] == GOLDEN_RESPONSES
    assert _wire_headers(request, stream=False) == {
        "authorization": f"Bearer {KEY}",
        "content-type": "application/json",
        "x-gradus-user": ACCOUNT_ID,
    }
    _assert_email_absent(request)
    assert usage == {
        "prompt_tokens": 3, "completion_tokens": 1, "reasoning_tokens": 0,
    }


def test_responses_stream_wire_and_parser_match_golden():
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: {"type":"response.output_text.delta","delta":" there"}\n\n'
        'data: {"type":"response.completed","response":{"usage":{"input_tokens":4,"output_tokens":2}}}\n\n'
    )])
    gateway = _gateway(rec)
    ModelGateway.clear_usage()

    result, usage = _run_with_usage(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, {"effort": "low"}, stream=True
    ))
    assert result == ("hi there", None)

    request = rec.requests[0]
    assert request["url"] == "http://gateway/v1/responses"
    assert request["json"] == {**GOLDEN_RESPONSES, "stream": True}
    assert _wire_headers(request, stream=True) == {
        "authorization": f"Bearer {KEY}",
        "content-type": "application/json",
        "x-gradus-user": ACCOUNT_ID,
        "accept": "text/event-stream",
    }
    _assert_email_absent(request)
    assert usage == {
        "prompt_tokens": 4, "completion_tokens": 2, "reasoning_tokens": 0,
    }


def test_chat_non_stream_wire_matches_golden():
    rec = Recorder([_json_response({
        "choices": [{"message": {"content": "hello"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1},
    })])
    gateway = _gateway(rec)
    gen = {"effort": "low", "thinking": {"on": False, "thinking_off_payload": {"enable_thinking": False}}}

    assert _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, gen
    )) == ("hello", None)

    request = rec.requests[0]
    assert request["url"] == "http://gateway/v1/chat/completions"
    assert request["json"] == GOLDEN_CHAT
    assert _wire_headers(request, stream=False) == {
        "authorization": f"Bearer {KEY}",
        "content-type": "application/json",
        "x-gradus-user": ACCOUNT_ID,
    }
    _assert_email_absent(request)


def test_chat_stream_wire_and_parser_match_golden():
    rec = Recorder([_sse(
        'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":" there"},"finish_reason":"stop"}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}\n\n'
        'data: [DONE]\n\n'
    )])
    gateway = _gateway(rec)
    gen = {"effort": "low", "thinking": {"on": False, "thinking_off_payload": {"enable_thinking": False}}}
    ModelGateway.clear_usage()

    result, usage = _run_with_usage(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, gen, stream=True
    ))
    assert result == ("hi there", None)

    request = rec.requests[0]
    assert request["url"] == "http://gateway/v1/chat/completions"
    assert request["json"] == {
        **GOLDEN_CHAT,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    assert _wire_headers(request, stream=True) == {
        "authorization": f"Bearer {KEY}",
        "content-type": "application/json",
        "x-gradus-user": ACCOUNT_ID,
        "accept": "text/event-stream",
    }
    _assert_email_absent(request)
    assert usage == {
        "prompt_tokens": 4, "completion_tokens": 2, "reasoning_tokens": 0,
    }


def test_image_content_parts_are_forwarded_unchanged():
    rmsgs = [{"role": "user", "content": [
        {"type": "input_text", "text": "look"},
        {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
    ]}]
    cmsgs = [{"role": "user", "content": [
        {"type": "text", "text": "look"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]}]
    rec = Recorder([
        _json_response({"status": "completed", "output": []}),
        _json_response({"choices": [{"message": {"content": "ok"}}]}),
    ])
    gateway = _gateway(rec)

    assert _run(gateway.responses(
        "http://gateway/v1", KEY, "m", rmsgs, 16, 0.3, 5.0
    )) == ("", None)
    assert _run(gateway.chat(
        "http://gateway/v1", KEY, "m", cmsgs, 16, 0.3, 5.0
    )) == ("ok", None)

    assert rec.requests[0]["json"]["input"] == rmsgs
    assert rec.requests[1]["json"]["messages"] == cmsgs


def test_missing_base_key_or_model_returns_existing_text_without_request():
    rec = Recorder([])
    gateway = _gateway(rec)

    assert _run(gateway.responses("", KEY, "m", MESSAGES, 1, 0.0, 1.0)) == (
        "", "未注册/未解析的模型（检查 model_registry.json 与 Valves）",
    )
    assert _run(gateway.responses("http://x", "", "m", MESSAGES, 1, 0.0, 1.0)) == (
        "", "缺少 API key",
    )
    assert _run(gateway.responses("http://x", KEY, "", MESSAGES, 1, 0.0, 1.0)) == (
        "", "未注册/未解析的模型（检查 model_registry.json 与 Valves）",
    )
    assert rec.requests == []


def test_client_is_configured_with_zero_sdk_retries_and_existing_timeout():
    gateway = _gateway(Recorder([]))
    client = gateway._client("http://gateway/v1", KEY, 7.5)
    try:
        assert client.max_retries == 0
        assert client.timeout == 7.5
    finally:
        _run(client.close())


def test_http_error_mapping_redacts_and_truncates_like_before():
    body = "x" * 190 + KEY + "tail"
    rec = Recorder([httpx2.Response(500, text=body)])
    gateway = _gateway(rec)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0
    ))

    assert text == ""
    assert err is not None
    assert err.startswith("HTTP 500: ")
    assert KEY not in err and "[redacted]" in err
    assert len(err) <= len("HTTP 500: ") + 200


def test_responses_failed_event_maps_to_redacted_error():
    rec = Recorder([_sse(
        'data: {"type":"response.failed","response":{"error":{"code":"x","message":"boom '
        + KEY + '"}}}\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert text == ""
    assert err is not None and "boom" in err
    assert KEY not in err and "[redacted]" in err
    assert len(err) <= 200


def test_incomplete_response_without_text_keeps_existing_error():
    rec = Recorder([_json_response({"status": "incomplete", "output": []})])
    gateway = _gateway(rec)

    assert _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0
    )) == ("", "response.status=incomplete（无文本产出，检查 max_output_tokens 是否过小）")


def test_chat_malformed_response_maps_to_error_instead_of_raising():
    rec = Recorder([_json_response({"choices": []})])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0
    ))

    assert text == ""
    assert err is not None and err.startswith("IndexError:")


def test_timeout_maps_to_error_without_sdk_retry():
    calls = []

    def timeout(request):
        calls.append(request)
        raise httpx2.ReadTimeout("slow upstream", request=request)

    gateway = _gateway(timeout)
    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 2.0
    ))

    assert text == ""
    assert err is not None and "ReadTimeout" in err and "slow upstream" in err
    assert len(calls) == 1


def test_a_request_refused_for_another_reason_keeps_the_usage_option():
    ModelGateway._no_usage_opt_models.discard("m-picture")
    gateway = _gateway(lambda request: httpx2.Response(400, json={"error": "image input"}))
    _text, err = _run(gateway.chat("http://gateway/v1", KEY, "m-picture", [], 10, 0.1, 2.0, stream=True))
    assert err.startswith("HTTP 400") and "m-picture" not in ModelGateway._no_usage_opt_models


@pytest.mark.parametrize("event", [
    {"type": "response.failed", "response": {"status": "failed", "error": {"code": "vision_unsupported"}}},
    {"type": "error", "code": "vision_unsupported"}])
def test_a_tool_stream_that_refuses_pictures_says_so(event):
    gateway = _gateway(lambda request: _sse("data: " + json.dumps(event) + "\n\n"))
    _reply, err = _run(gateway.responses_tools("http://gateway/v1", KEY, "m", [], 10, 0.1, 2.0,
                                               instructions="", tools=[]))
    assert err == "vision_unsupported"


def test_a_page_instead_of_a_tool_reply_counts_as_incomplete():
    gateway = _gateway(lambda request: httpx2.Response(200, html="<html>busy</html>"))
    _reply, err = _run(gateway.chat_tools("http://gateway/v1", KEY, "m", [], 10, 0.1, 2.0, tools=[]))
    assert err == "tool_response_incomplete"


def test_chat_stream_400_with_usage_option_retries_once_then_remembers(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="teaching_manifold")
    ModelGateway._no_usage_opt_models.discard("m-optout")
    bodies = []

    def handler(request):
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if "stream_options" in body:
            return httpx2.Response(400, json={"error": "unknown field stream_options"})
        return _sse(
            'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
            'data: [DONE]\n\n'
        )

    gateway = _gateway(handler)
    try:
        assert _run(gateway.chat(
            "http://gateway/v1", KEY, "m-optout", [], 10, 0.1, 2.0, stream=True
        )) == ("ok", None)
        assert _run(gateway.chat(
            "http://gateway/v1", KEY, "m-optout", [], 10, 0.1, 2.0, stream=True
        )) == ("ok", None)
    finally:
        ModelGateway._no_usage_opt_models.discard("m-optout")

    assert ["stream_options" in body for body in bodies] == [True, False, False]
    assert sum("usage_opt_out mid=m-optout" in r.getMessage() for r in caplog.records) == 1


def test_chat_stream_bad_line_after_delta_drops_partial_text():
    rec = Recorder([_sse(
        'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        'data: not-json\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "stream_truncated: JSONDecodeError")


def test_chat_stream_error_chunk_after_delta_drops_partial_text():
    rec = Recorder([_sse(
        'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        'data: {"error":{"message":"boom ' + KEY + '"}}\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "stream_truncated: APIError")


def test_responses_stream_bad_line_after_delta_drops_partial_text():
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: not-json\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "stream_truncated: JSONDecodeError")


def test_chat_stream_connection_error_after_delta_drops_partial_text(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")

    def handler(request):
        return _sse_then_break(
            'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n',
            httpx2.ReadError("connection lost", request=request),
        )

    gateway = _gateway(handler)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "stream_truncated: ReadError")
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=chat" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


def test_responses_stream_connection_error_after_delta_drops_partial_text():
    def handler(request):
        return _sse_then_break(
            'data: {"type":"response.output_text.delta","delta":"hi"}\n\n',
            httpx2.ReadError("connection lost", request=request),
        )

    gateway = _gateway(handler)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "stream_truncated: ReadError")


def test_responses_stream_without_completed_drops_partial_text(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "stream_truncated: no response.completed")
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=responses" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


def test_responses_stream_incomplete_drops_partial_text_and_records_usage(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: {"type":"response.incomplete","response":{"status":"incomplete",'
        '"incomplete_details":{"reason":"max_output_tokens"},'
        '"usage":{"input_tokens":3,"output_tokens":16}}}\n\n'
    )])
    gateway = _gateway(rec)

    (text, err), usage = _run_with_usage(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "output_too_long")
    assert usage == {
        "prompt_tokens": 3, "completion_tokens": 16, "reasoning_tokens": 0,
    }
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=responses" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


@pytest.mark.parametrize("location", ["missing", "details", "usage_flat", "event", "response"])
@pytest.mark.parametrize("text", ["", "可见正文"])
def test_incomplete_usage_logs_visible_chars_and_alternate_reasoning_counts(location, text):
    from types import SimpleNamespace

    usage = {"input_tokens": 3, "output_tokens": 16000}
    terminal = {"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
        "usage": usage,
    }}
    events = []
    if location == "details":
        usage["output_tokens_details"] = {"reasoning_tokens": 15000}
    elif location == "usage_flat":
        usage["reasoning_tokens"] = 15000
    elif location == "response":
        terminal["response"]["reasoning_tokens"] = 15000
    elif location == "event":
        events.append({"type": "response.created", "usage": {"reasoning_tokens": 15000}})
    events += [{"type": "response.output_text.delta", "delta": text}, terminal]

    class Stream:
        async def __aiter__(self):
            for event in events:
                yield SimpleNamespace(model_dump=lambda exclude_none, value=event: value)

        async def close(self):
            pass

    async def run():
        ModelGateway.clear_usage()
        result = await ModelGateway()._consume_responses_stream(Stream(), "")
        usage = ModelGateway.take_usage()
        fields = ModelGateway.usage_log_fields()
        ModelGateway.clear_usage()
        assert ModelGateway.usage_log_fields() == {
            "visible_output_chars": 0, "reasoning_tokens_known": False,
            "reasoning_sources": [],
            "first_delta_seconds": None, "first_text_seconds": None, "response_seconds": None,
        }
        return result, usage, fields

    result, normalized, fields = _run(run())
    assert result == ("", "output_too_long")
    assert normalized == {"prompt_tokens": 3, "completion_tokens": 16000,
                          "reasoning_tokens": 0 if location == "missing" else 15000}
    assert fields["visible_output_chars"] == len(text)
    assert fields["reasoning_tokens_known"] is (location != "missing")
    assert 0 <= fields["first_delta_seconds"] <= fields["response_seconds"]
    assert fields["first_text_seconds"] is None if not text else (
        fields["first_delta_seconds"] == fields["first_text_seconds"])


def test_reasoning_details_zero_and_malformed_flat_count_do_not_break_normalization():
    for value, expected in [(0, 0), ("7", 7), ("unknown", 0)]:
        assert ModelGateway.normalize_usage({
            "input_tokens": 1, "output_tokens": 2, "reasoning_tokens": value,
        })["reasoning_tokens"] == expected
    assert ModelGateway.normalize_usage({
        "input_tokens": 1, "output_tokens": 2,
        "completion_tokens_details": {"other": 1},
        "output_tokens_details": {"reasoning_tokens": 7},
    })["reasoning_tokens"] == 7


@pytest.mark.parametrize("location", ["flat", "completion_tokens_details", "output_tokens_details"])
@pytest.mark.parametrize("with_totals", [False, True])
@pytest.mark.parametrize("value,known,count", [
    ("unknown", False, 0), ([1], False, 0), ({}, False, 0),
    (float("inf"), False, 0), (None, False, 0), (0, True, 0), ("7", True, 7),
])
def test_reasoning_tokens_known_requires_a_numeric_count(location, with_totals, value, known, count):
    usage = {"reasoning_tokens": value} if location == "flat" else {
        location: {"reasoning_tokens": value},
    }
    if with_totals:
        usage.update(input_tokens=1, output_tokens=2)
    ModelGateway.clear_usage()
    try:
        ModelGateway._set_usage(usage)
        assert ModelGateway.usage_log_fields()["reasoning_tokens_known"] is known
        normalized = ModelGateway.take_usage()
        if with_totals or known:
            assert normalized["reasoning_tokens"] == count
        else:
            assert normalized is None
    finally:
        ModelGateway.clear_usage()


@pytest.mark.parametrize("response", ["not-an-object", [1], 42, None])
@pytest.mark.parametrize("event_type", [
    "response.created", "response.output_text.delta", "response.completed",
    "response.incomplete", "response.failed",
])
def test_responses_stream_non_dict_response_does_not_raise_or_truncate(response, event_type):
    from types import SimpleNamespace

    event = {"type": event_type, "response": response}
    events = [{"type": "response.output_text.delta", "delta": "正文"}]
    if event_type == "response.output_text.delta":
        event["delta"] = "。"
    events += [event, {"type": "response.completed", "response": {"status": "completed"}}]
    closed = []

    class Stream:
        async def __aiter__(self):
            for item in events:
                yield SimpleNamespace(model_dump=lambda exclude_none, value=item: value)

        async def close(self):
            closed.append(True)

    text, error = _run(ModelGateway()._consume_responses_stream(Stream(), ""))
    if event_type == "response.incomplete":
        assert (text, error) == ("", "response.incomplete (incomplete)")
    elif event_type == "response.failed":
        assert text == "" and json.loads(error) == event
    else:
        assert (text, error) == ("正文。" if event_type == "response.output_text.delta" else "正文", None)
    assert closed == [True]


def test_responses_stream_completed_with_incomplete_status_drops_partial_text(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: {"type":"response.completed","response":{"status":"incomplete",'
        '"incomplete_details":{"reason":"max_output_tokens"},'
        '"usage":{"input_tokens":4,"output_tokens":10}}}\n\n'
    )])
    gateway = _gateway(rec)

    (text, err), usage = _run_with_usage(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "output_too_long")
    assert usage == {
        "prompt_tokens": 4, "completion_tokens": 10, "reasoning_tokens": 0,
    }
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=responses" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


def test_responses_stream_incomplete_content_filter_returns_content_filtered(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: {"type":"response.incomplete","response":{"status":"incomplete",'
        '"incomplete_details":{"reason":"content_filter"},'
        '"usage":{"input_tokens":2,"output_tokens":1}}}\n\n'
    )])
    gateway = _gateway(rec)

    (text, err), usage = _run_with_usage(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "content_filtered")
    assert usage == {
        "prompt_tokens": 2, "completion_tokens": 1, "reasoning_tokens": 0,
    }
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=responses" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


@pytest.mark.parametrize("terminal", ["json", "response.incomplete", "response.completed"])
@pytest.mark.parametrize(
    ("reason", "classification", "error"),
    [
        ("content_filter", "content_filter", "content_filtered"),
        ("max_output_tokens", "max_output_tokens", "output_too_long"),
        ("length", "length", "output_too_long"),
        ("incomplete", "incomplete", "response.incomplete (incomplete)"),
        ("PRIVATE_LEARNER_SUMMARY", "unknown", "response.incomplete (unknown)"),
        ("PRIVATE_LEARNER_SUMMARY-学生摘要", "unknown", "response.incomplete (unknown)"),
        ({"echo": "PRIVATE_LEARNER_SUMMARY"}, "unknown", "response.incomplete (unknown)"),
    ],
    ids=["filtered", "tokens", "length", "incomplete", "echo-id", "echo-text", "echo-object"],
)
def test_responses_incomplete_reason_is_a_local_classification_not_provider_text(
    terminal, reason, classification, error, caplog
):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    payload = {
        "status": "incomplete", "incomplete_details": {"reason": reason},
        "output": [], "usage": {"input_tokens": 3, "output_tokens": 1},
    }
    response = _json_response(payload) if terminal == "json" else _sse(
        "data: " + json.dumps({"type": terminal, "response": payload}, ensure_ascii=False) + "\n\n"
    )
    rec = Recorder([response])
    gateway = _gateway(rec)

    async def request():
        result = await gateway.responses(
            "http://gateway/v1", KEY, "m",
            [{"role": "user", "content": "<learner_record>PRIVATE_LEARNER_SUMMARY</learner_record>"}],
            16, 0.3, 5.0, stream=terminal != "json",
        )
        return result, gateway.usage_log_fields()

    result, fields = _run(request())
    assert "PRIVATE_LEARNER_SUMMARY" not in caplog.text
    assert "PRIVATE_LEARNER_SUMMARY" not in json.dumps(fields)
    assert result == ("", error)
    assert fields["incomplete_reason"] == classification
    assert "丢弃截断" in caplog.text
    assert len(rec.requests) == 1


def test_chat_stream_missing_finish_reason_returns_text_with_warning(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        'data: [DONE]\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("hi", None)
    logged = " ".join(r.getMessage() for r in caplog.records if "缺少 finish_reason" in r.getMessage())
    assert "caller=chat" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


def test_chat_stream_finish_reason_length_drops_partial_text(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"length"}]}\n\n'
        'data: [DONE]\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "output_too_long")
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=chat" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


def test_chat_stream_finish_reason_content_filter_returns_content_filtered(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"content_filter"}]}\n\n'
        'data: [DONE]\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert (text, err) == ("", "content_filtered")
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "caller=chat" in logged and "model=m" in logged and "chars=2" in logged
    assert "hi" not in logged


def test_chat_stream_bad_line_without_delta_returns_redacted_error():
    rec = Recorder([_sse('data: not-json ' + KEY + '\n\n')])
    gateway = _gateway(rec)

    text, err = _run(gateway.chat(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert text == ""
    assert err is not None and err.startswith("JSONDecodeError:")
    assert KEY not in err


def test_responses_stream_connection_error_without_delta_returns_redacted_error():
    def handler(request):
        return _sse_then_break(
            "",
            httpx2.ReadError(f"connection lost {KEY}", request=request),
        )

    gateway = _gateway(handler)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert text == ""
    assert err is not None and err.startswith("ReadError:")
    assert KEY not in err and "[redacted]" in err


def test_responses_stream_failed_event_after_delta_returns_redacted_failure():
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: {"type":"response.failed","response":{"error":{"message":"boom ' + KEY + '"}}}\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert text == ""
    assert err is not None and "boom" in err
    assert KEY not in err and "[redacted]" in err


def test_cancellation_propagates_instead_of_becoming_an_error():
    """Turn cancellation must stop the in-flight request, not turn into ("", error)."""

    class BlockingTransport(httpx2.AsyncBaseTransport):
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def handle_async_request(self, request):
            self.started.set()
            await asyncio.Event().wait()

    async def run() -> None:
        transport = BlockingTransport()
        gateway = ModelGateway(transport=transport)
        task = asyncio.create_task(
            gateway.chat("http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0)
        )
        await transport.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(run())


def test_responses_stream_error_event_maps_to_stream_truncated_with_reason(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([_sse(
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        'data: {"type":"error","code":"upstream_timeout","message":"SECRET prompt echo","param":null}\n\n'
    )])
    gateway = _gateway(rec)

    text, err = _run(gateway.responses(
        "http://gateway/v1", KEY, "m", MESSAGES, 16, 0.3, 5.0, stream=True
    ))

    assert text == "" and err == "stream_truncated: upstream_error code=upstream_timeout"
    logged = " ".join(r.getMessage() for r in caplog.records if "丢弃截断" in r.getMessage())
    assert "upstream_timeout" in logged and "chars=2" in logged
    assert "SECRET" not in logged and "SECRET" not in err
