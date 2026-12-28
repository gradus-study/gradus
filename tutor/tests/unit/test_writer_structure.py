"""Gateway streaming options, judge retries and the keep-alive wait (fakes only, no network)."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import httpx2
from virtual_time import run_virtual

_ROOT = Path(__file__).resolve().parents[2]


def _pipe():
    tp = importlib.import_module("teaching_pipe")
    p = tp.Pipe()
    p.valves.runtime_dir = str(_ROOT / "plugin" / "runtime")
    logs: list = []
    p._log = lambda level, event, **kw: logs.append((event, kw))

    async def _noop(*a, **k):
        return None

    p._emit = _noop
    p._stage = _noop
    return p, logs


def test_capabilities_drop_deepseek_chat():
    import json
    cap = json.loads((_ROOT / "plugin" / "runtime" / "model_capabilities.json").read_text(encoding="utf-8"))
    assert "deepseek-chat" not in cap
    assert cap["deepseek-flash"]["vision"] is True


def test_redact_secret_removes_image_payloads():
    gateway = importlib.import_module("plugin.tm.infra.model_gateway")
    b64 = "QUJD" * 80
    body = 'HTTP 400: {"url": "data:image/png;base64,' + b64 + '", "raw": "' + "Z" * 250 + '"}'
    out = gateway.ModelGateway._redact_secret(body, "sk-secret")
    assert b64 not in out and "Z" * 250 not in out and "data:image/[redacted]" in out
    assert gateway.ModelGateway._redact_secret("x sk-secret y", "sk-secret") == "x [redacted] y"


def test_chat_stream_requests_usage():
    gateway = importlib.import_module("plugin.tm.infra.model_gateway")
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content.decode("utf-8"))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n'
                b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    async def run():
        t = gateway.ModelGateway(transport=httpx2.MockTransport(handler))
        gateway.ModelGateway.clear_usage()
        result = await t.chat("http://x", "k", "m", [], 10, 0.1, 2.0, stream=True)
        return result, gateway.ModelGateway.take_usage()

    result, usage = asyncio.run(run())
    assert result == ("hi", None)
    assert seen["body"]["stream_options"] == {"include_usage": True}
    assert usage == {"prompt_tokens": 3, "completion_tokens": 1, "reasoning_tokens": 0}


def test_judge_logs_each_retry(monkeypatch, caplog):
    jev = importlib.import_module("plugin.tm.infra.judge")
    calls = []

    def _post(endpoint, key, body, timeout):
        calls.append(1)
        raise ConnectionError("boom")

    jc = jev.JevClient.__new__(jev.JevClient)
    monkeypatch.setattr(jc, "cfg", lambda: ("jev", "http://x", "k", "m"), raising=False)
    monkeypatch.setattr(jc, "timeout_of", lambda t=0.0: 1.0, raising=False)
    monkeypatch.setattr(jc, "_post", _post, raising=False)
    monkeypatch.setattr(jc, "_backoff_with", lambda *a, **k: True, raising=False)
    import logging
    with caplog.at_level(logging.INFO, logger="teaching_manifold"):
        assert jc.score("s", {"q": {"type": "noul", "instructions": "x"}}) is None
    retries = [r.getMessage() for r in caplog.records if "retry attempt=" in r.getMessage()]
    assert retries == ["[judge] retry attempt=1 err=ConnectionError", "[judge] retry attempt=2 err=ConnectionError",
                       "[judge] retry attempt=3 err=ConnectionError"]


def test_instance_stub_keeps_original_call_shape():
    p, _ = _pipe()
    seen = {}
    p._sysone = lambda state, q, timeout=0.0, **k: seen.update(timeout=timeout, kw=k) or {"answers": {}}
    p._call_sysone("s", {}, 0.0, deadline=1.0, max_state=16003, attempt_timeout=12.0)
    assert seen == {"timeout": 0.0, "kw": {"max_state": 16003}}


def test_nit3_stream_options_opt_out_on_400(caplog):
    gateway = importlib.import_module("plugin.tm.infra.model_gateway")
    gateway.ModelGateway._no_usage_opt_models.discard("m-optout")
    bodies = []

    def handler(req):
        b = json.loads(req.content.decode("utf-8"))
        bodies.append(b)
        if "stream_options" in b:
            return httpx2.Response(400, json={"error": "unknown field stream_options"})
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
        )

    t = gateway.ModelGateway(transport=httpx2.MockTransport(handler))
    import logging
    with caplog.at_level(logging.INFO, logger="teaching_manifold"):
        assert asyncio.run(t.chat("http://x", "k", "m-optout", [], 10, 0.1, 2.0, stream=True)) == ("ok", None)
        assert asyncio.run(t.chat("http://x", "k", "m-optout", [], 10, 0.1, 2.0, stream=True)) == ("ok", None)
    assert ["stream_options" in b for b in bodies] == [True, False, False]
    assert sum("usage_opt_out mid=m-optout" in r.getMessage() for r in caplog.records) == 1
    gateway.ModelGateway._no_usage_opt_models.discard("m-optout")


def test_writer_wait_emits_keepalive_even_when_status_feedback_off():
    p, _ = _pipe()
    p.valves.status_feedback = False
    p.valves.debug = False
    sent: list = []

    async def emitter(ev):
        sent.append(ev)

    async def slow():
        await asyncio.sleep(0.12)  # noqa: TID251 -- run_virtual advances the heartbeat window without wall time.
        return "ok"

    async def go():
        return await p.__class__._await_with_progress(p, slow(), emitter, "✍️ 写", every=0.03)

    assert run_virtual(go()) == "ok"
    assert sent and all(
        e["type"] == "status" and e["data"]["done"] is False
        and e["data"]["stage"] == "writing"
        for e in sent
    )
