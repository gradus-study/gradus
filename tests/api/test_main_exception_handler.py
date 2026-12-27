# Modified by the Gradus project, 2026.
from __future__ import annotations

import logging
import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

SECRET_CAUSE = "GET http://10.0.0.7:8001/v1?token=SEKRET failed, see /app/data/admin/kb.json"


def _client_with_failing_route() -> TestClient:
    from deeptutor.api.main import app as production_app

    # Reuse the production stack, including the error boundary inside CORS,
    # without registering test routes on the shared application.
    app = FastAPI(middleware=production_app.user_middleware)

    @app.get("/api/health")
    def _health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/__test_unhandled_exception__")
    def _raise_unhandled() -> None:
        raise RuntimeError(SECRET_CAUSE)

    return TestClient(app, raise_server_exceptions=False)


def test_unhandled_exception_returns_a_reference_instead_of_its_text(caplog) -> None:
    with caplog.at_level(logging.ERROR, logger="deeptutor.api.main"):
        response = _client_with_failing_route().get("/api/__test_unhandled_exception__")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    reference = body["correlation_id"]
    assert re.fullmatch(r"[0-9a-f]{8}", reference)
    assert body == {
        "detail": f"Something went wrong on the server. Please try again. (Reference: {reference})",
        "correlation_id": reference,
    }
    (record,) = [r for r in caplog.records if r.name == "deeptutor.api.main"]
    logged = logging.Formatter().format(record)
    assert reference in logged and "/api/__test_unhandled_exception__" in logged
    # The log keeps the cause and the traceback, without the credential.
    assert "10.0.0.7:8001" in logged and "_raise_unhandled" in logged
    assert "SEKRET" not in logged


def test_each_unhandled_exception_has_its_own_reference() -> None:
    client = _client_with_failing_route()
    seen = {
        client.get("/api/__test_unhandled_exception__").json()["correlation_id"] for _ in range(3)
    }
    assert len(seen) == 3


@pytest.mark.parametrize(
    "header, start",
    [
        ("zh-CN,zh;q=0.9,en;q=0.8", "服务器出错了"),
        ("ja", "サーバーでエラーが発生しました"),
        ("en-US", "Something went wrong"),
        ("fr", "Something went wrong"),
    ],
)
def test_unhandled_exception_answers_in_the_callers_language(header, start) -> None:
    response = _client_with_failing_route().get(
        "/api/__test_unhandled_exception__", headers={"Accept-Language": header}
    )
    assert response.json()["detail"].startswith(start)


def test_unhandled_exception_response_carries_cors_headers() -> None:
    """The 500 must travel back out through CORSMiddleware.

    An ``@app.exception_handler(Exception)`` is installed on Starlette's
    outermost ServerErrorMiddleware, so its response skips CORS entirely and a
    cross-origin caller sees an opaque CORS failure rather than the JSON body
    above — defeating the point of returning JSON at all. The boundary is a
    middleware registered inside CORS precisely so this header survives.
    """
    client = _client_with_failing_route()
    origin = "http://localhost:3000"

    ok = client.get("/api/health", headers={"Origin": origin})
    error = client.get("/api/__test_unhandled_exception__", headers={"Origin": origin})

    assert error.status_code == 500
    # Whatever the CORS policy grants a normal response, it must also grant this one.
    assert error.headers.get("access-control-allow-origin") == ok.headers.get(
        "access-control-allow-origin"
    )
    assert error.headers.get("access-control-allow-origin") is not None
