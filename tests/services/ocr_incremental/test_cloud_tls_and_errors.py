"""TLS context and visible cloud errors for the OCR fallback chain.

Offline: the TLS tests only build contexts, the cloud transports are doubles.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import http.client
import logging
import os
from pathlib import Path
import ssl
import urllib.request

import pytest

from deeptutor.services.ocr_incremental import cloud_http
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental.clock import SimClock
from deeptutor.services.ocr_incremental.spend import SpendLedger

from .test_incremental_runner import FakeEngine, make_pdf

SENTINEL = "SENTINEL-TOKEN-4B-DO-NOT-PRINT"


@pytest.fixture(autouse=True)
def _clean_ssl_env(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)


def _real_bundle() -> str:
    certifi = pytest.importorskip("certifi")
    return certifi.where()


def test_tls_context_uses_the_default_context_for_a_valid_env_bundle(monkeypatch):
    bundle = _real_bundle()
    monkeypatch.setenv("SSL_CERT_FILE", bundle)
    seen: list[dict] = []
    real_create = ssl.create_default_context

    def spy(*args, **kwargs):
        seen.append(dict(kwargs))
        return real_create(*args, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", spy)
    context = cloud_http._TlsContext.build()
    assert seen == [{}]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_tls_context_loads_certifi_when_the_env_bundle_is_missing(monkeypatch, tmp_path):
    bundle = _real_bundle()
    missing = tmp_path / "gone.pem"
    monkeypatch.setenv("SSL_CERT_FILE", str(missing))
    seen: list[dict] = []
    real_create = ssl.create_default_context

    def spy(*args, **kwargs):
        seen.append(dict(kwargs))
        return real_create(*args, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", spy)
    context = cloud_http._TlsContext.build()
    assert seen == [{"cafile": bundle}]
    assert not missing.exists()
    assert "SSL_CERT_FILE" not in os.environ
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_tls_context_never_turns_verification_off(monkeypatch):
    _real_bundle()
    contexts = []
    real_create = ssl.create_default_context

    def permissive(*args, **kwargs):
        context = real_create()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        contexts.append(context)
        return context

    monkeypatch.setattr(ssl, "create_default_context", permissive)
    context = cloud_http._TlsContext.build()
    assert contexts == [context]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_every_transport_path_uses_the_explicit_context(monkeypatch):
    contexts = [h for h in cloud_http._OPENER.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    redirect_contexts = [
        h for h in cloud_http._REDIRECT_OPENER.handlers if isinstance(h, urllib.request.HTTPSHandler)
    ]
    assert [h._context for h in contexts] == [cloud_http._TLS_CONTEXT]
    assert [h._context for h in redirect_contexts] == [cloud_http._TLS_CONTEXT]

    seen: list[ssl.SSLContext] = []

    class FakeConnection:
        def __init__(self, host, *, timeout, context):
            seen.append(context)

        def putrequest(self, *args, **kwargs):
            pass

        def putheader(self, *args, **kwargs):
            pass

        def endheaders(self):
            pass

        def send(self, data):
            pass

        def getresponse(self):
            return type("Response", (), {"status": 200, "read": lambda self: b""})()

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", FakeConnection)
    cloud_http._put_raw("https://storage.example/upload", b"data")
    assert seen == [cloud_http._TLS_CONTEXT]


def test_cloud_error_text_is_sanitized_and_capped():
    text = eng.CloudError.describe(
        RuntimeError(
            "GET https://api.example/v1/files?token=SENTINEL-TOKEN-4B-DO-NOT-PRINT failed; "
            "api_key=sk-live-0123456789abcdef; upstream says token " + SENTINEL
        )
    )
    assert text.startswith("RuntimeError: ")
    assert "SENTINEL" not in text and "sk-live" not in text
    assert "?" not in text
    bare = eng.CloudError.describe(RuntimeError(f"transport failed {SENTINEL}"))
    assert SENTINEL not in bare and "***" in bare
    capped = eng.CloudError.describe(RuntimeError("the upstream request failed " * 40))
    assert len(capped) == eng.CloudError.MAX_CHARS
    assert capped.endswith("...")


class ErrorTransport:
    def __init__(self, message: str) -> None:
        self.message = message
        self.calls = 0

    def convert(self, pdf_path, *, token, engine):
        self.calls += 1
        raise RuntimeError(self.message)


@pytest.mark.parametrize("transport_cls", [cloud_http.MinerUHttpTransport, cloud_http.PaddleHttpTransport])
def test_http_transports_keep_a_sanitized_type_and_message(monkeypatch, transport_cls):
    transport = transport_cls()

    def boom(*_args):
        raise RuntimeError(f"upstream rejected {SENTINEL}")

    monkeypatch.setattr(transport, "_convert", boom)
    result = transport.convert(Path("book.pdf"), token="secret", engine="cloud")
    assert result.status == "error"
    assert result.error.startswith("RuntimeError: ")
    assert SENTINEL not in result.error
    assert len(result.error) <= eng.CloudError.MAX_CHARS


def test_spend_row_and_alert_keep_the_sanitized_cloud_error(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MINERU_API_KEY", "not-a-real-key")
    ledger = SpendLedger(tmp_path / "spend.json", clock=SimClock(0))
    transport = ErrorTransport(
        "POST https://api.example/v1/jobs?signature=SENTINEL-TOKEN-4B-DO-NOT-PRINT "
        "failed: token=" + SENTINEL
    )
    pdf = make_pdf(tmp_path / "a.pdf", 1)
    caplog.set_level(logging.WARNING)
    result = eng.run_chain(
        [eng.mineru_engine(transport, ledger=ledger), eng.ManualEngine()],
        pdf, [0], tmp_path / "work",
    )
    assert result.pages[0].engine == "manual"
    assert result.pages[0].status == "needs_review"
    alert = next(a for a in result.alerts if a.startswith("error: mineru-vlm"))
    assert "RuntimeError:" in alert and SENTINEL not in alert
    warnings = [
        r.getMessage() for r in caplog.records
        if r.levelno == logging.WARNING and r.getMessage().startswith("ocr_incremental: mineru-vlm error:")
    ]
    assert len(warnings) == 1
    assert "pages fall back to the next engine" in warnings[0]
    assert SENTINEL not in warnings[0]
    rows = ledger.entries()
    assert len(rows) == 1
    assert rows[0]["status"] == "error"
    assert rows[0]["error"].startswith("RuntimeError: ")
    assert len(rows[0]["error"]) <= eng.CloudError.MAX_CHARS
    assert SENTINEL not in rows[0]["error"]


def test_one_warning_per_error_engine_per_chain_run(tmp_path, caplog):
    pdf = make_pdf(tmp_path / "a.pdf", 2)
    caplog.set_level(logging.WARNING)
    eng.run_chain(
        [FakeEngine("mineru-vlm", status="error"), FakeEngine("paddleocr-vl-1.6", status="error"),
         eng.ManualEngine()],
        pdf, [0, 1], tmp_path / "work",
    )
    warnings = [
        r.getMessage() for r in caplog.records
        if r.levelno == logging.WARNING and r.getMessage().startswith("ocr_incremental: ")
    ]
    assert len(warnings) == 2
    assert any("mineru-vlm error:" in w for w in warnings)
    assert any("paddleocr-vl-1.6 error:" in w for w in warnings)
