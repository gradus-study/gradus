"""Regression tests for redacting upstream errors before truncation."""

from __future__ import annotations

import asyncio
import json

import httpx2

from tm.infra.model_gateway import ModelGateway

KEY = "cross-boundary-secret-0123456789"
MESSAGES = [{"role": "user", "content": "hello"}]


def _json_error_starting_at(position: int) -> dict:
    probe = json.dumps({"message": "x" * 1000 + KEY}, ensure_ascii=False)
    filler = 1000 + position - probe.index(KEY)
    error = {"message": "x" * filler + KEY}
    assert json.dumps(error, ensure_ascii=False).index(KEY) == position
    return error


def _gateway(status: int, body: bytes) -> ModelGateway:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, content=body, headers={"content-type": "application/json"})

    return ModelGateway(transport=httpx2.MockTransport(handler))


def _assert_secret_absent(error: str | None, limit: int) -> None:
    assert error is not None
    assert KEY[:8] not in error
    assert KEY not in error
    assert "[redacted]" in error
    assert len(error) <= limit


def test_responses_error_json_redacts_across_truncation_boundary() -> None:
    error = _json_error_starting_at(190)
    gateway = _gateway(200, json.dumps({"error": error}, ensure_ascii=False).encode("utf-8"))

    _, returned = asyncio.run(gateway.responses(
        "http://x/v1", KEY, "model", MESSAGES, 10, 0.1, 2.0
    ))

    _assert_secret_absent(returned, 200)


def test_responses_http_error_redacts_across_truncation_boundary() -> None:
    gateway = _gateway(500, ("x" * 190 + KEY + "tail").encode("utf-8"))

    _, returned = asyncio.run(gateway.responses(
        "http://x/v1", KEY, "model", MESSAGES, 10, 0.1, 2.0
    ))

    _assert_secret_absent(returned, len("HTTP 500: ") + 200)


def test_chat_http_error_redacts_across_truncation_boundary() -> None:
    gateway = _gateway(500, ("x" * 190 + KEY + "tail").encode("utf-8"))

    _, returned = asyncio.run(gateway.chat(
        "http://x/v1", KEY, "model", MESSAGES, 10, 0.1, 2.0
    ))

    _assert_secret_absent(returned, len("HTTP 500: ") + 200)
