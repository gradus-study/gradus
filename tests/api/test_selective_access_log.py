# Modified by the Gradus project, 2026.
"""Tests for the selective_access_log middleware in main.py.

Verifies that non-200 responses are logged with the 5-element args tuple
(client_addr, method, full_path, http_version, status_code) — the shape that
was needed for uvicorn's AccessFormatter in #334 — while 200s stay silent.

The real middleware logs through the ``deeptutor.access`` logger, which carries
its own stdout handler with ``propagate=False`` (uvicorn's own access log is
disabled on every launch path). Because it does not propagate to root, we
capture by attaching a handler directly to that logger rather than via caplog.
"""

from __future__ import annotations

import logging

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse

from deeptutor.logging.redaction import install_oidc_log_redaction

ACCESS_LOGGER = "deeptutor.access"


def _build_app_with_middleware():
    """Build a minimal app that replicates the selective_access_log middleware."""
    test_app = FastAPI()
    _access_logger = logging.getLogger(ACCESS_LOGGER)

    @test_app.middleware("http")
    async def selective_access_log(request: Request, call_next):
        response = await call_next(request)
        if response.status_code != 200:
            _access_logger.info(
                '%s - "%s %s HTTP/%s" %d',
                request.client.host if request.client else "-",
                request.method,
                request.url.path,
                request.scope.get("http_version", "1.1"),
                response.status_code,
            )
        return response

    @test_app.get("/ok")
    def ok():
        return {"status": "ok"}

    @test_app.get("/not-found")
    def not_found():
        return JSONResponse({"error": "not found"}, status_code=404)

    return test_app


class _RecordCollector(logging.Handler):
    """Capture emitted records directly on the access logger (no propagation)."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _CaptureAccess:
    def __enter__(self) -> _RecordCollector:
        self._logger = logging.getLogger(ACCESS_LOGGER)
        self._handler = _RecordCollector()
        self._prev_level = self._logger.level
        self._logger.setLevel(logging.INFO)
        self._logger.addHandler(self._handler)
        return self._handler

    def __exit__(self, *exc) -> None:
        self._logger.removeHandler(self._handler)
        self._logger.setLevel(self._prev_level)


class TestSelectiveAccessLog:
    """selective_access_log middleware must emit 5-arg tuples for the formatter."""

    def test_non_200_log_has_five_args(self):
        """Non-200 response log record args must have 5 elements (#334)."""
        app = _build_app_with_middleware()
        with _CaptureAccess() as cap:
            with TestClient(app) as client:
                client.get("/not-found")

        assert len(cap.records) >= 1
        record = cap.records[0]
        assert len(record.args) == 5, (
            f"Expected 5-element args for AccessFormatter, got {len(record.args)}"
        )
        client_addr, method, path, http_version, status_code = record.args
        assert method == "GET"
        assert path == "/not-found"
        assert http_version in ("1.0", "1.1", "2")
        assert status_code == 404

    def test_200_not_logged(self):
        """200 responses should not produce deeptutor.access log records."""
        app = _build_app_with_middleware()
        with _CaptureAccess() as cap:
            with TestClient(app) as client:
                client.get("/ok")

        ok_records = [
            r for r in cap.records if r.args and len(r.args) >= 3 and "/ok" in str(r.args[2])
        ]
        assert len(ok_records) == 0


class TestOidcLogRedaction:
    @pytest.fixture(autouse=True)
    def install_redaction(self):
        install_oidc_log_redaction()

    def test_access_args_keep_shape_and_redact_query_credentials(self):
        path = "/api/logout?id_token_hint=synthetic-token&state=synthetic-state&other=ok"
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info(
                '%s - "%s %s HTTP/%s" %d', "testclient", "GET", path, "1.1", 302
            )

        record = cap.records[0]
        assert record.msg == '%s - "%s %s HTTP/%s" %d'
        assert record.args == (
            "testclient",
            "GET",
            "/api/logout?id_token_hint=[REDACTED]&state=[REDACTED]&other=ok",
            "1.1",
            302,
        )
        assert "synthetic-" not in record.getMessage()

    def test_numeric_diagnostics_keep_their_args(self):
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info("raw=%d projected=%d", 5000, 2100)

        assert cap.records[0].args == (5000, 2100)
        assert cap.records[0].getMessage() == "raw=5000 projected=2100"

    def test_mapping_args_keep_keys_and_numeric_values(self):
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info(
                "%(path)s %(status)d",
                {"path": "/api/logout?state=synthetic-state", "status": 302},
            )

        assert cap.records[0].args == {
            "path": "/api/logout?state=[REDACTED]",
            "status": 302,
        }
        assert cap.records[0].getMessage() == "/api/logout?state=[REDACTED] 302"

    def test_literal_message_is_redacted(self):
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info(
                "/api/logout?id_token_hint=synthetic-token&state=synthetic-state"
            )

        assert cap.records[0].args == ()
        assert cap.records[0].getMessage() == (
            "/api/logout?id_token_hint=[REDACTED]&state=[REDACTED]"
        )

    @pytest.mark.parametrize(
        "name",
        [
            "token",
            "access_token",
            "id_token",
            "refresh_token",
            "code",
            "id_token_hint",
            "state",
            "session_state",
            "nonce",
            "code_verifier",
        ],
    )
    @pytest.mark.parametrize("encoding", ["plain", "upper", "percent", "percent_upper"])
    def test_credential_names_are_decoded_and_case_insensitive(self, name, encoding):
        if encoding == "upper":
            name = name.upper()
        elif encoding == "percent":
            name = f"%{ord(name[0]):02x}" + name[1:]
        elif encoding == "percent_upper":
            name = "".join(f"%{ord(char):02X}" for char in name.upper())
        path = f"/ws?other=visible&{name}=synthetic-credential&next=ok"
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info("GET %s", path)

        assert cap.records[0].args == (f"/ws?other=visible&{name}=[REDACTED]&next=ok",)
        assert "synthetic-credential" not in cap.records[0].getMessage()

    @pytest.mark.parametrize("name", ["my_token", "not-token", "stateful", "tokens", "%2573tate"])
    def test_unrelated_parameter_names_are_unchanged(self, name):
        path = f"/ws?{name}=visible"
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info("GET %s", path)

        assert cap.records[0].getMessage() == "GET " + path

    @pytest.mark.parametrize("prefix", ["url=", "request_url=", "error=request_url="])
    def test_credentials_in_urls_inside_other_fields_are_redacted(self, prefix):
        message = prefix + "https://app.example/ws?%74oken=synthetic-credential&other=ok"
        with _CaptureAccess() as cap:
            logging.getLogger(ACCESS_LOGGER).info(message)

        assert cap.records[0].getMessage() == (
            prefix + "https://app.example/ws?%74oken=[REDACTED]&other=ok"
        )

    @pytest.mark.parametrize("value_type", [httpx.URL, ValueError])
    @pytest.mark.parametrize("position", ["message", "tuple", "mapping"])
    def test_url_and_exception_objects_are_redacted(self, value_type, position):
        value = value_type("https://app.example/ws?%74oken=synthetic-credential&other=ok")
        with _CaptureAccess() as cap:
            logger = logging.getLogger(ACCESS_LOGGER)
            if position == "message":
                logger.info(value)
            elif position == "tuple":
                logger.info("GET %s %d", value, 403)
            else:
                logger.info("GET %(path)s %(status)d", {"path": value, "status": 403})

        record = cap.records[0]
        assert "synthetic-credential" not in record.getMessage()
        assert "%74oken=[REDACTED]&other=ok" in record.getMessage()
        if position == "tuple":
            assert isinstance(record.args, tuple)
            assert len(record.args) == 2
            assert record.args[1] == 403
        elif position == "mapping":
            assert isinstance(record.args, dict)
            assert set(record.args) == {"path", "status"}
            assert record.args["status"] == 403

    @pytest.mark.parametrize(
        "template,args,expected_args,expected_message",
        [
            (
                "GET /ws?token=%s %d",
                ("synthetic-credential", 403),
                ("[REDACTED]", 403),
                "GET /ws?token=[REDACTED] 403",
            ),
            (
                "GET /ws?code=%d %d",
                (123456, 403),
                (0, 403),
                "GET /ws?code=0 403",
            ),
            (
                "GET %*d /ws?token=%s %d",
                (3, 200, "synthetic-credential", 403),
                (3, 200, "[REDACTED]", 403),
                "GET 200 /ws?token=[REDACTED] 403",
            ),
            (
                "GET /ws?state=%(value)s %(status)d",
                {"value": "synthetic-credential", "status": 403},
                {"value": "[REDACTED]", "status": 403},
                "GET /ws?state=[REDACTED] 403",
            ),
        ],
    )
    def test_query_format_fields_preserve_args(
        self, template, args, expected_args, expected_message
    ):
        with _CaptureAccess() as cap:
            logger = logging.getLogger(ACCESS_LOGGER)
            if isinstance(args, dict):
                logger.info(template, args)
            else:
                logger.info(template, *args)

        assert cap.records[0].args == expected_args
        assert cap.records[0].getMessage() == expected_message
