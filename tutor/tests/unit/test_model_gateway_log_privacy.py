"""The openai SDK DEBUG logging must never render the request body.

What the SDK logs at DEBUG is its own choice and has included ``input`` / ``messages``.
A root logger set to DEBUG must not make the prompt visible in logs.
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx2
import pytest

from tm.infra.model_gateway import ModelGateway

SENTINEL = "SENTINEL_CARD_7f3a"


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self) -> str:
        formatter = logging.Formatter("%(levelname)s %(name)s %(message)s")
        parts = [formatter.format(record) for record in self.records]
        for record in self.records:
            if record.exc_info:
                parts.append(logging.Formatter().formatException(record.exc_info))
        return "\n".join(parts)


@pytest.fixture
def debug_root_logs():
    capture = _LogCapture()
    root = logging.getLogger()
    previous = root.level
    root.addHandler(capture)
    root.setLevel(logging.DEBUG)
    try:
        yield capture
    finally:
        root.removeHandler(capture)
        root.setLevel(previous)


def _response(protocol: str, stream: bool) -> httpx2.Response:
    if protocol == "responses":
        if stream:
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=(
                    'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
                    'data: {"type":"response.completed","response":{"usage":'
                    '{"input_tokens":1,"output_tokens":1}}}\n\n'
                ).encode("utf-8"),
            )
        return httpx2.Response(200, json={
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
        })
    if stream:
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                'data: [DONE]\n\n'
            ).encode("utf-8"),
        )
    return httpx2.Response(200, json={"choices": [{"message": {"content": "ok"}}]})


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True], ids=["non_stream", "stream"])
def test_openai_debug_request_body_never_reaches_logs(protocol, stream, debug_root_logs):
    bodies: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content.decode("utf-8")))
        return _response(protocol, stream)

    gateway = ModelGateway(transport=httpx2.MockTransport(handler))
    messages = [{"role": "user", "content": f"学生状态卡 {SENTINEL}"}]

    result = asyncio.run(getattr(gateway, protocol)(
        "http://gateway/v1", "sk-test", "m", messages, 16, 0.3, 5.0, stream=stream,
    ))

    assert result == ("ok", None)
    assert SENTINEL in json.dumps(bodies[0], ensure_ascii=False), "前置条件失败：请求体未带哨兵"
    assert SENTINEL not in debug_root_logs.text(), "请求体中的状态卡文本进入了日志"
    assert logging.getLogger("openai").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("openai._base_client").getEffectiveLevel() >= logging.WARNING
    assert "HTTP Request:" in debug_root_logs.text(), "httpx2 的 INFO 日志不应被关闭"
