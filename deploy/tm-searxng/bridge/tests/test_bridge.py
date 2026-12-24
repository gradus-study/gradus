"""Offline bridge protocol tests for malformed JEV responses."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import searxng_bridge


class _Response:
    def __init__(
        self,
        payload: Any,
        *,
        status_code: int = 200,
        content: bytes | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.content = (
            content
            if content is not None
            else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
        self.headers = {"Content-Type": "application/json"}

    def json(self) -> Any:
        return self._payload


@pytest.mark.parametrize(
    "jev_payload",
    [
        [],
        None,
        {"answers": []},
        {"answers": {"category": []}},
        {"answers": {"category": {"choice": "it", "probabilities": []}}},
    ],
)
def test_malformed_jev_payload_falls_back_to_general(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    jev_payload: Any,
) -> None:
    monkeypatch.setattr(
        searxng_bridge.BridgeSettings,
        "JEV_KEY",
        "synthetic-bridge-test-key",
    )
    monkeypatch.setattr(
        searxng_bridge.requests,
        "post",
        lambda *args, **kwargs: _Response(jev_payload),
    )
    forwarded: dict[str, Any] = {}

    def fake_get(*args, **kwargs):
        del args
        forwarded.update(kwargs["params"])
        return _Response({"results": []})

    monkeypatch.setattr(
        searxng_bridge.requests,
        "get",
        fake_get,
    )
    searxng_bridge.QueryClassifier._cache.clear()
    caplog.set_level("INFO", logger="searxng_bridge")

    response = searxng_bridge.app.test_client().get(
        "/search",
        query_string={"q": f"query-{id(jev_payload)}"},
    )

    assert response.status_code == 200
    assert forwarded["categories"] == "general"
    assert "JEV response parse failed" in caplog.text


def test_health_endpoint() -> None:
    response = searxng_bridge.app.test_client().get("/health")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_success_logs_query_category_cache_and_elapsed_without_secret(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bridge_key = "synthetic-bridge-log-secret"
    monkeypatch.setattr(
        searxng_bridge.BridgeSettings,
        "JEV_KEY",
        bridge_key,
    )
    monkeypatch.setattr(
        searxng_bridge.requests,
        "post",
        lambda *args, **kwargs: _Response(
            {
                "answers": {
                    "category": {
                        "choice": "it",
                        "probabilities": {"it": 1.0},
                    }
                }
            }
        ),
    )
    monkeypatch.setattr(
        searxng_bridge.requests,
        "get",
        lambda *args, **kwargs: _Response({"results": []}),
    )
    searxng_bridge.QueryClassifier._cache.clear()
    caplog.set_level("INFO", logger="searxng_bridge")
    client = searxng_bridge.app.test_client()
    query = "rust async runtime comparison"

    assert client.get("/search", query_string={"q": query}).status_code == 200
    assert client.get("/search", query_string={"q": query}).status_code == 200

    assert "cache_hit=false" in caplog.text
    assert "cache_hit=true" in caplog.text
    assert "categories=it,general" in caplog.text
    assert "JEV request elapsed=" in caplog.text
    assert bridge_key not in caplog.text
    assert "Authorization" not in caplog.text


def test_non_200_and_forwarding_failure_log_only_safe_details(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bridge_key = "synthetic-non-200-secret"
    monkeypatch.setattr(
        searxng_bridge.BridgeSettings,
        "JEV_KEY",
        bridge_key,
    )
    monkeypatch.setattr(
        searxng_bridge.requests,
        "post",
        lambda *args, **kwargs: _Response(
            {"sensitive": "response-body-must-not-be-logged"},
            status_code=503,
        ),
    )

    def failed_get(*args, **kwargs):
        del args, kwargs
        raise searxng_bridge.requests.ConnectionError(
            "sensitive-upstream-message"
        )

    monkeypatch.setattr(searxng_bridge.requests, "get", failed_get)
    searxng_bridge.QueryClassifier._cache.clear()
    caplog.set_level("INFO", logger="searxng_bridge")

    response = searxng_bridge.app.test_client().get(
        "/search",
        query_string={"q": "unique non-200 query"},
    )

    assert response.status_code == 502
    assert "JEV returned HTTP 503" in caplog.text
    assert "SearXNG forwarding failed" in caplog.text
    assert bridge_key not in caplog.text
    assert "Authorization" not in caplog.text
    assert "response-body-must-not-be-logged" not in caplog.text
    assert "sensitive-upstream-message" not in caplog.text


@pytest.mark.parametrize(
    ("exception_type", "expected"),
    [
        ("timeout", "JEV request timed out"),
        ("network", "JEV network error=ConnectionError"),
    ],
)
def test_jev_transport_failures_are_warnings_without_secret(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exception_type: str,
    expected: str,
) -> None:
    bridge_key = "synthetic-transport-secret"
    monkeypatch.setattr(
        searxng_bridge.BridgeSettings,
        "JEV_KEY",
        bridge_key,
    )

    def failed_post(*args, **kwargs):
        del args, kwargs
        if exception_type == "timeout":
            raise searxng_bridge.requests.Timeout("private-timeout-detail")
        raise searxng_bridge.requests.ConnectionError("private-network-detail")

    monkeypatch.setattr(searxng_bridge.requests, "post", failed_post)
    monkeypatch.setattr(
        searxng_bridge.requests,
        "get",
        lambda *args, **kwargs: _Response({"results": []}),
    )
    searxng_bridge.QueryClassifier._cache.clear()
    caplog.set_level("INFO", logger="searxng_bridge")

    response = searxng_bridge.app.test_client().get(
        "/search",
        query_string={"q": f"transport-{exception_type}"},
    )

    assert response.status_code == 200
    assert expected in caplog.text
    assert bridge_key not in caplog.text
    assert "Authorization" not in caplog.text
    assert "private-timeout-detail" not in caplog.text
    assert "private-network-detail" not in caplog.text
