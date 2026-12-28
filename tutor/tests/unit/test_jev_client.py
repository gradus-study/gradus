"""JevClient wire golden + retry/deadline/cancel semantics."""

from __future__ import annotations

import importlib
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from virtual_time import ManualClock

from tm.infra.judge import JevClient

KEY = "sk-jev"
ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
QUESTIONS = {"q1": {"type": "noul", "instructions": "test"}}


class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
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


def _valves(**overrides):
    values = {
        "systemone_provider": "jev",
        "systemone_endpoint": ENDPOINT,
        "systemone_model": "",
        "systemone_api_key": KEY,
        "systemone_timeout": 45.0,
        "openrouter_api_key": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _client(handler, **kwargs) -> JevClient:
    return JevClient({}, _valves(**kwargs), transport=httpx.MockTransport(handler))


def test_wire_matches_golden():
    rec = Recorder([httpx.Response(200, json={"answers": {"q1": {"noul": 0.75}}})])
    client = _client(rec)

    assert client.score("state", QUESTIONS) == {"answers": {"q1": {"noul": 0.75}}}

    request = rec.requests[0]
    assert request["method"] == "POST"
    assert request["url"] == ENDPOINT
    assert request["headers"]["authorization"] == f"Bearer {KEY}"
    assert request["headers"]["content-type"] == "application/json"
    assert request["json"] == {
        "model": "typesafe/jev-1.16",
        "state": "state",
        "questions": QUESTIONS,
    }


def test_registry_and_valve_model_overrides_are_preserved():
    client = JevClient(
        {"providers": {"jev": {"model": "registry/test-model"}}},
        _valves(),
    )
    assert client.cfg()[3] == "registry/test-model"
    client.valves.systemone_model = "valve/test-model"
    assert client.cfg()[3] == "valve/test-model"


def test_default_state_cap_is_4000_and_max_state_override_is_preserved():
    rec = Recorder([
        httpx.Response(200, json={"answers": {}}),
        httpx.Response(200, json={"answers": {}}),
    ])
    client = _client(rec)

    client.score("甲" * 6000, QUESTIONS)
    client.score("甲" * 6000, {"q": {"type": "choice"}}, max_state=16003)

    assert rec.requests[0]["json"]["state"] == "甲" * 4000
    assert rec.requests[1]["json"]["state"] == "甲" * 6000


def test_http_503_retries_once_then_succeeds(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(
        JevClient, "_sleep_unless_cancelled",
        classmethod(lambda cls, seconds, cancel_event=None: sleeps.append(seconds) or True),
    )
    rec = Recorder([
        httpx.Response(503),
        httpx.Response(200, json={"answers": {"q1": {"noul": 0.75}}}),
    ])
    client = _client(rec)

    assert client.score("state", QUESTIONS) == {"answers": {"q1": {"noul": 0.75}}}
    assert len(rec.requests) == 2
    assert sleeps == [6.0]


def test_connection_error_uses_existing_three_attempt_backoff(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(
        JevClient, "_sleep_unless_cancelled",
        classmethod(lambda cls, seconds, cancel_event=None: sleeps.append(seconds) or True),
    )
    calls: list[int] = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("down", request=request)

    client = _client(handler)

    assert client.score("state", QUESTIONS) is None
    assert len(calls) == 4
    assert sleeps == [3.0, 6.0, 9.0]


def test_http_200_rate_limit_message_retries(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(
        JevClient, "_sleep_unless_cancelled",
        classmethod(lambda cls, seconds, cancel_event=None: sleeps.append(seconds) or True),
    )
    rec = Recorder([
        httpx.Response(200, json={"message": "rate limiting, try later"}),
        httpx.Response(200, json={"answers": {}}),
    ])
    client = _client(rec)

    assert client.score("state", QUESTIONS) == {"answers": {}}
    assert len(rec.requests) == 2
    assert sleeps == [6.0]


def test_pre_cancelled_and_expired_deadline_do_not_send(monkeypatch):
    rec = Recorder([])
    client = _client(rec)

    assert client.score("state", QUESTIONS, cancel_event=lambda: True) is None
    assert client.score("state", QUESTIONS, deadline=0.0) is None
    assert rec.requests == []


def test_deadline_slices_per_attempt_timeout(monkeypatch):
    judge = importlib.import_module(JevClient.__module__)
    clock = ManualClock().install(monkeypatch, judge)

    timeouts: list[float] = []
    rec = Recorder([httpx.Response(200, json={"answers": {}})])
    client = _client(rec)

    def fake_post(endpoint, key, body, timeout):
        timeouts.append(timeout)
        return httpx.Response(200, json={"answers": {}})

    monkeypatch.setattr(client, "_post", fake_post)
    deadline = clock.monotonic() + 0.5
    assert client.score("state", QUESTIONS, timeout=10.0, deadline=deadline) == {"answers": {}}
    assert len(timeouts) == 1
    assert timeouts == [0.5]


def test_judge_score_deadline_stops_retries(monkeypatch) -> None:
    judge = importlib.import_module(JevClient.__module__)
    clock = ManualClock().install(monkeypatch, judge)
    calls: list = []

    def fake_post(endpoint, key, body, timeout):
        calls.append(timeout)
        raise ConnectionError("down")

    j = JevClient({}, _valves(systemone_timeout=0))
    monkeypatch.setattr(j, "_post", fake_post)
    # The first back-off (3 s) would end past the deadline. The clock has no ``sleep``, so any sleep fails.
    assert j.score("s", {"q": {}}, 10.0, deadline=clock.now + 1.0) is None
    assert calls == [pytest.approx(1.0)]
    calls.clear()
    assert j.score("s", {"q": {}}, 10.0, deadline=clock.now - 1) is None
    assert calls == []


def test_timeout_exception_retries_four_times(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(
        JevClient, "_sleep_unless_cancelled",
        classmethod(lambda cls, seconds, cancel_event=None: sleeps.append(seconds) or True),
    )
    calls: list[int] = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    client = _client(handler)
    assert client.score("state", QUESTIONS) is None
    assert len(calls) == 4
    assert sleeps == [3.0, 6.0, 9.0]


def test_http_4xx_body_key_is_redacted_from_logs(caplog):
    caplog.set_level(logging.WARNING, logger="teaching_manifold")
    rec = Recorder([
        httpx.Response(403, text=f"upstream rejected Authorization: Bearer {KEY}"),
    ])
    client = _client(rec)

    assert client.score("state", QUESTIONS) is None
    assert KEY not in caplog.text
    assert "[redacted]" in caplog.text
