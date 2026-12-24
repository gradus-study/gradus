"""Offline HTTP tests for ``OvisHttpTransport`` and ``ModalOvisEngine``.

Uses a local ``http.server.ThreadingHTTPServer`` on ``127.0.0.1`` (no network, no Modal)
and validates all HTTP payloads against the vendored ``ocr_jobs.v1.json`` and
``ocr_serving_batch.v1.json`` schemas.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from datetime import date
import email.parser
import email.policy
import gzip
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any
import urllib.error

from jsonschema import Draft202012Validator
import pytest

from deeptutor.services.ocr_incremental import cloud_http
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental.cloud_http import OvisHttpTransport
from deeptutor.services.ocr_incremental.spend import SpendLedger
from tests._support.timing import HANG_GUARD_S, ManualClock

from .test_incremental_runner import FakeEngine, SimClock, make_pdf, sha

ROOT = Path(__file__).resolve().parents[3]
VENDOR_OCR = ROOT / "contracts" / "vendor" / "gradus-ocr"
JOBS_SCHEMA = json.loads((VENDOR_OCR / "ocr_jobs.v1.json").read_text(encoding="utf-8"))
BATCH_SCHEMA = json.loads((VENDOR_OCR / "ocr_serving_batch.v1.json").read_text(encoding="utf-8"))
JOBS_VALIDATOR = Draft202012Validator(JOBS_SCHEMA)
BATCH_VALIDATOR = Draft202012Validator(BATCH_SCHEMA)


def _book_payload(
    book_sha: str, page_count: int = 1, failed: list[int] | None = None
) -> dict[str, Any]:
    pages = []
    vendor_raw = []
    for i in range(page_count):
        rel = f"raw/vendor/p{i:04d}.ovisocr3.json"
        pages.append(
            {
                "page_index": i,
                "source": "ocr",
                "engine": "ovisocr3",
                "image_width": 1240,
                "image_height": 1754,
                "bbox_space": "norm1000",
                "vendor_raw": rel,
                "audit": {"retries": 0, "repair_method": "none", "sampling": {}},
                "elements": [
                    {
                        "category": "text",
                        "bbox": [100.0, 100.0, 500.0, 200.0],
                        "content": f"SYNTH p{i}",
                    }
                ],
            }
        )
        vendor_raw.append(
            {"page_index": i, "relpath": rel, "payload": {"engine": "ovisocr3", "page": i}}
        )
    return {
        "sha256": book_sha,
        "page_count": page_count,
        "ocr_pages": {
            "schema": "ocr_pages",
            "version": 2,
            "engine": "ovisocr",
            "engine_version": "ovis-http-1",
            "pages": pages,
        },
        "status": {
            "pages": page_count,
            "ok_pages": page_count - len(failed or []),
            "failed_pages": len(failed or []),
            "manual_pages": 0,
            "repaired_pages": 0,
            "rerun_pages": 0,
            "retries_total": 0,
            "failed_page_indexes": list(failed or []),
        },
        "vendor_raw": vendor_raw,
    }


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], list[bytes]]:
    raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_msg)
    fields: dict[str, str] = {}
    files: list[bytes] = []
    for part in msg.iter_parts():
        name = part.get_param("name", header="Content-Disposition")
        payload = part.get_payload(decode=True) or b""
        if name == "files":
            files.append(payload)
        elif name:
            fields[name] = payload.decode("utf-8")
    return fields, files


class _FakeOvisServer:
    def __init__(self, handler_fn) -> None:
        self.handler_fn = handler_fn
        self.requests: list[tuple[str, str]] = []
        self.client_job_ids: list[str] = []
        self.deleted: list[str] = []
        self.cancelled: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self._dispatch("POST")

            def do_GET(self):
                self._dispatch("GET")

            def do_DELETE(self):
                self._dispatch("DELETE")

            def _dispatch(self, method: str):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length) if length else b""
                outer.requests.append((method, self.path))
                fields: dict[str, str] = {}
                files: list[bytes] = []
                ctype = self.headers.get("Content-Type", "")
                if method == "POST" and "multipart/form-data" in ctype:
                    fields, files = _parse_multipart(ctype, body)
                    if "client_job_id" in fields:
                        outer.client_job_ids.append(fields["client_job_id"])
                status, resp_body = outer.handler_fn(
                    method, self.path, self.headers, fields, files, outer
                )
                if resp_body == "__DROP__":
                    self.close_connection = True
                    return
                extra_headers: dict[str, str] = {}
                if (
                    isinstance(resp_body, tuple)
                    and len(resp_body) == 2
                    and isinstance(resp_body[0], bytes)
                ):
                    raw, extra_headers = resp_body
                else:
                    raw = b"" if resp_body is None else json.dumps(resp_body).encode("utf-8")
                self.send_response(status)
                if raw:
                    self.send_header("Content-Type", "application/json")
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def log_message(self, format, *args):  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._leaving = threading.Event()
        self.answered_held = False

    def hold(self) -> None:
        """Keep the current answer back until the test leaves the server (or the guard ends)."""
        self._leaving.wait(HANG_GUARD_S)
        self.answered_held = not self._leaving.is_set()

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self._leaving.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _job_envelope(
    job_id: str,
    state: str,
    books: list[dict[str, Any]],
    *,
    est: float = 0.12,
    act: float = 0.09,
    failures=None,
):
    return {
        "job_id": job_id,
        "state": state,
        "books": books,
        "failures": failures or [],
        "estimate_usd": est,
        "actual_usd": act,
        "gpu_s": 12.5,
        "cold_start": False,
        "over_cap": False,
        "created_at": "2026-11-28T00:00:00Z",
        "updated_at": "2026-11-28T00:01:00Z",
    }


def _clock():
    class Clock:
        def today(self) -> date:
            return date(2026, 11, 28)

        def now(self) -> float:
            return 0.0

    return Clock()


def test_http_succeeded_records_actual_usd_keeps_job_and_matches_contracts(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    state: dict[str, Any] = {"polls": 0, "sha": None, "book": None}

    def handle(method, path, headers, fields, files, srv):
        assert headers.get("Authorization") == "Bearer tok-ok"
        if method == "POST" and path == "/v1/jobs":
            assert set(fields) >= {
                "client_job_id",
                "max_usd",
                "max_usd_worst",
                "max_pages_per_call",
                "max_containers",
                "timeout_s",
            }
            assert len(files) == 1
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["sha"] = book_sha
            state["book"] = _book_payload(book_sha, 2)
            resp = {
                "job_id": "job-ok-1",
                "estimate_usd": 0.17,
                "worst_case_usd": 0.51,
                "books": [{"sha256": book_sha, "page_count": 2}],
            }
            assert list(JOBS_VALIDATOR.iter_errors(resp)) == []
            return 202, resp
        if method == "GET" and path == "/v1/jobs/job-ok-1":
            state["polls"] += 1
            if state["polls"] == 1:
                resp = _job_envelope(
                    "job-ok-1",
                    "running",
                    [{"sha256": state["sha"], "state": "pending"}],
                    est=0.17,
                    act=0.0,
                )
            else:
                resp = _job_envelope(
                    "job-ok-1",
                    "succeeded",
                    [{"sha256": state["sha"], "state": "done", "failed_page_indexes": []}],
                    est=0.17,
                    act=0.11,
                )
            assert list(JOBS_VALIDATOR.iter_errors(resp)) == []
            return 200, resp
        if method == "GET" and path == f"/v1/jobs/job-ok-1/books/{state['sha']}":
            batch_wrap = {
                "schema": "ocr_serving_batch",
                "version": 1,
                "gpu": "L4",
                "dt_commit": "0" * 40,
                "dt_code_fingerprint": "0" * 64,
                "timing": {"total_s": 1.0},
                "books": [state["book"]],
                "failures": [],
            }
            assert list(BATCH_VALIDATOR.iter_errors(batch_wrap)) == []
            return 200, state["book"]
        if method == "DELETE" and path == "/v1/jobs/job-ok-1":
            srv.deleted.append("job-ok-1")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-ok")
        ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())
        cfg = eng.ModalConfig(poll_s=0.01, timeout_s=30)
        engine = eng.ModalOvisEngine(cfg, ledger=ledger)
        result = engine.run(pdf, [0, 1], tmp_path / "out")

    assert result.status == "ok"
    assert sorted(result.pages) == [0, 1]
    assert engine.last_engine_version == "ovis-http-1"
    assert srv.deleted == []  # never deleted in-band: the service's retention removes it
    rows = ledger.entries()
    assert len(rows) == 1
    assert rows[0]["actual_usd"] == pytest.approx(0.11)
    # read but not durably stored by a caller (no runner here)
    assert rows[0]["needs_reconcile"] is True and rows[0]["reconcile"] == ["unsaved"]
    assert rows[0]["estimate_usd"] == pytest.approx(0.17)
    assert rows[0]["run_id"] == "job-ok-1"


def test_http_partial_fetches_done_book_and_falls_back_failed_book(tmp_path, monkeypatch):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    b = make_pdf(tmp_path / "b.pdf", 1, "b")
    state: dict[str, Any] = {"shas": [], "book_a": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            shas = [hashlib.sha256(f).hexdigest() for f in files]
            state["shas"] = shas
            state["book_a"] = _book_payload(shas[0], 1)
            return 202, {
                "job_id": "job-part-1",
                "estimate_usd": 0.10,
                "worst_case_usd": 0.30,
                "books": [{"sha256": s, "page_count": 1} for s in shas],
            }
        if method == "GET" and path == "/v1/jobs/job-part-1":
            sha_a, sha_b = state["shas"]
            resp = _job_envelope(
                "job-part-1",
                "partial",
                [
                    {"sha256": sha_a, "state": "done", "failed_page_indexes": []},
                    {"sha256": sha_b, "state": "failed"},
                ],
                failures=[{"sha256": sha_b, "stage": "ocr", "error": "oom"}],
                est=0.10,
                act=0.05,
            )
            assert list(JOBS_VALIDATOR.iter_errors(resp)) == []
            return 200, resp
        if method == "GET" and path == f"/v1/jobs/job-part-1/books/{state['shas'][0]}":
            return 200, state["book_a"]
        if method == "DELETE" and path == "/v1/jobs/job-part-1":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-part")
        engine = eng.ModalOvisEngine(eng.ModalConfig(poll_s=0.01, timeout_s=30))
        res_a, res_b = engine.run_many([(a, [0]), (b, [0])], tmp_path / "out")

    assert res_a.status == "ok" and list(res_a.pages) == [0]
    assert res_b.status == "partial" or res_b.status in ("error", "partial")
    assert res_b.failed_pages == [0]


def test_http_422_cost_refused_is_not_retried_and_bisects_then_falls_back(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            resp = {
                "error": {"code": "cost_refused", "message": "exceeds max_usd", "retryable": True},
                "estimate_usd": 0.9,
                "worst_case_usd": 1.8,
            }
            assert list(JOBS_VALIDATOR.iter_errors(resp)) == []
            return 422, resp
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-422")
        engine = eng.ModalOvisEngine(eng.ModalConfig(poll_s=0.01, timeout_s=30))
        mineru = FakeEngine("mineru-vlm")
        chain = eng.run_chain([engine, mineru, eng.ManualEngine()], pdf, [0], tmp_path / "w")

    # 1-page PDF cannot bisect further; 422 must NOT be retried at HTTP level
    assert len(srv.requests) == 1
    assert mineru.calls == [[0]]
    assert chain.pages[0].engine == "mineru-vlm"
    assert any(a.startswith("cost_refused:") for a in chain.alerts)


def test_http_503_busy_retries_with_same_client_job_id_and_succeeds(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    state: dict[str, Any] = {"posts": 0, "sha": None, "book": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            state["posts"] += 1
            if state["posts"] < 3:
                resp = {"error": {"code": "busy", "message": "queue full", "retryable": True}}
                assert list(JOBS_VALIDATOR.iter_errors(resp)) == []
                return 503, resp
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["sha"] = book_sha
            state["book"] = _book_payload(book_sha, 1)
            return 202, {
                "job_id": "job-retry-1",
                "estimate_usd": 0.05,
                "worst_case_usd": 0.15,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-retry-1":
            return 200, _job_envelope(
                "job-retry-1",
                "succeeded",
                [{"sha256": state["sha"], "state": "done", "failed_page_indexes": []}],
                est=0.05,
                act=0.04,
            )
        if method == "GET" and path == f"/v1/jobs/job-retry-1/books/{state['sha']}":
            return 200, state["book"]
        if method == "DELETE" and path == "/v1/jobs/job-retry-1":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url, poll_s=0.01, timeout_s=30, retry_backoff_s=0.01
        )
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=0.01, timeout_s=30), transport=transport
        )
        res = engine.run(pdf, [0], tmp_path / "out")

    assert res.status == "ok"
    assert state["posts"] == 3
    assert len(set(srv.client_job_ids)) == 1  # same client_job_id across all retries


def test_http_stop_calls_cancel_and_settles_actual_usd(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book_sha = sha(pdf)
    state = {"stop": False}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 202, {
                "job_id": "job-stop-1",
                "estimate_usd": 0.20,
                "worst_case_usd": 0.60,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-stop-1":
            state["stop"] = True
            return 200, _job_envelope(
                "job-stop-1",
                "running",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.20,
                act=0.03,
            )
        if method == "POST" and path == "/v1/jobs/job-stop-1/cancel":
            srv.cancelled.append("job-stop-1")
            return 202, _job_envelope(
                "job-stop-1",
                "cancelled",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.20,
                act=0.06,
            )
        if method == "DELETE" and path == "/v1/jobs/job-stop-1":
            srv.deleted.append("job-stop-1")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-stop")
        ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=0.01, timeout_s=30), ledger=ledger, stop=lambda: state["stop"]
        )
        res = engine.run(pdf, [0], tmp_path / "out")

    assert res.status == "stopped"
    assert srv.cancelled == ["job-stop-1"]
    assert srv.deleted == []
    rows = ledger.entries()
    assert len(rows) == 1
    assert rows[0]["status"] == "stopped"
    assert rows[0]["actual_usd"] == pytest.approx(0.06)
    # the book is still pending on a cancelled job: the service may backfill it
    assert rows[0]["reconcile"] == ["results"]


def test_missing_token_or_url_marks_ovis_unavailable_and_falls_back(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("GRADUS_OCR_URL", raising=False)
    monkeypatch.delenv("GRADUS_OCR_TOKEN", raising=False)
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    engine = eng.ModalOvisEngine(eng.ModalConfig())
    mineru = FakeEngine("mineru-vlm")
    with caplog.at_level(logging.WARNING):
        chain = eng.run_chain([engine, mineru, eng.ManualEngine()], pdf, [0, 1], tmp_path / "w")
    assert mineru.calls == [[0, 1]]
    assert {chain.pages[p].engine for p in (0, 1)} == {"mineru-vlm"}
    assert any("unavailable" in a for a in chain.alerts)
    assert any(
        "GRADUS_OCR_URL" in r.message and "GRADUS_OCR_TOKEN" in r.message for r in caplog.records
    )


def test_http_poll_timeout_cancels_and_keeps_job(tmp_path, monkeypatch):
    ManualClock().install(monkeypatch, cloud_http)
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book_sha = sha(pdf)

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 202, {
                "job_id": "job-to-1",
                "estimate_usd": 0.15,
                "worst_case_usd": 0.45,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-to-1":
            return 200, _job_envelope(
                "job-to-1", "running", [{"sha256": book_sha, "state": "pending"}], est=0.15, act=0.0
            )
        if method == "POST" and path == "/v1/jobs/job-to-1/cancel":
            srv.cancelled.append("job-to-1")
            return 202, _job_envelope(
                "job-to-1",
                "cancelled",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.15,
                act=0.04,
            )
        if method == "DELETE" and path == "/v1/jobs/job-to-1":
            srv.deleted.append("job-to-1")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url, poll_s=20, request_timeout_s=60, final_grace_s=60
        )
        ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=20, timeout_s=60), ledger=ledger, transport=transport
        )
        res = engine.run(pdf, [0], tmp_path / "out")

    assert res.status == "timeout"
    assert srv.cancelled == ["job-to-1"]
    assert srv.deleted == []
    rows = ledger.entries()
    assert len(rows) == 1
    assert rows[0]["status"] == "timeout"
    assert rows[0]["actual_usd"] == pytest.approx(0.04)
    assert rows[0]["reconcile"] == ["results"]


def test_http_slow_requests_respect_wall_timeout_and_cancel_on_slow_poll(tmp_path, monkeypatch):
    # The wall runs out on a manual clock exactly while the server holds its answer.
    clock = ManualClock()
    clock.install(monkeypatch, cloud_http)
    wall = 60.0
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book_sha = sha(pdf)

    # 1) Slow POST exceeds wall_timeout_s without waiting for request_timeout_s
    def handle_slow_post(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            clock.advance(wall)
            srv.hold()
            return 202, {
                "job_id": "job-slow-post",
                "estimate_usd": 0.1,
                "worst_case_usd": 0.3,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_slow_post) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url,
            poll_s=0.02,
            timeout_s=wall,
            request_timeout_s=10 * wall,
            retry_backoff_s=0.01,
        )
        res = transport.run_job(
            [(book_sha, pdf.read_bytes())],
            token="tok",
            max_usd=1.0,
            max_usd_worst=2.0,
            max_pages_per_call=10,
            max_containers=1,
            timeout_s=30,
            wall_timeout_s=wall,
        )
        assert not srv.answered_held
    assert res.status == "timeout"
    assert res.job_id is None

    # 2) Slow GET poll exceeds wall_timeout_s -> caps request timeout, cancels job, deletes job
    def handle_slow_poll(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 202, {
                "job_id": "job-slow-get",
                "estimate_usd": 0.1,
                "worst_case_usd": 0.3,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-slow-get":
            clock.advance(wall)
            srv.hold()
            return 200, _job_envelope(
                "job-slow-get", "running", [{"sha256": book_sha, "state": "pending"}]
            )
        if method == "POST" and path == "/v1/jobs/job-slow-get/cancel":
            srv.cancelled.append("job-slow-get")
            return 202, _job_envelope(
                "job-slow-get", "cancelling", [{"sha256": book_sha, "state": "pending"}], act=0.0
            )
        if method == "DELETE" and path == "/v1/jobs/job-slow-get":
            srv.deleted.append("job-slow-get")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_slow_poll) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url,
            poll_s=0.02,
            timeout_s=wall,
            request_timeout_s=10 * wall,
            retry_backoff_s=0.01,
            final_grace_s=wall,
        )
        res = transport.run_job(
            [(book_sha, pdf.read_bytes())],
            token="tok",
            max_usd=1.0,
            max_usd_worst=2.0,
            max_pages_per_call=10,
            max_containers=1,
            timeout_s=30,
            wall_timeout_s=wall,
        )
        assert not srv.answered_held
    assert res.status == "timeout"
    assert res.job_id == "job-slow-get"
    assert res.actual_usd is None
    assert res.needs_reconcile is True
    assert srv.cancelled == ["job-slow-get"]
    assert srv.deleted == []


def test_http_stop_cancelling_waits_for_terminal_or_marks_pending_reconcile(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book_sha = sha(pdf)

    # Case A: 202 cancelling -> subsequent GET settles to cancelled with actual_usd=0.07
    state_a = {"stop": False, "after_cancel_polls": 0}

    def handle_settle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 202, {
                "job_id": "job-cancelling-settle",
                "estimate_usd": 0.20,
                "worst_case_usd": 0.60,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-cancelling-settle":
            if not state_a["stop"]:
                state_a["stop"] = True
                return 200, _job_envelope(
                    "job-cancelling-settle",
                    "running",
                    [{"sha256": book_sha, "state": "pending"}],
                    est=0.20,
                    act=0.0,
                )
            state_a["after_cancel_polls"] += 1
            if state_a["after_cancel_polls"] < 2:
                return 200, _job_envelope(
                    "job-cancelling-settle",
                    "cancelling",
                    [{"sha256": book_sha, "state": "pending"}],
                    est=0.20,
                    act=0.0,
                )
            return 200, _job_envelope(
                "job-cancelling-settle",
                "cancelled",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.20,
                act=0.07,
            )
        if method == "POST" and path == "/v1/jobs/job-cancelling-settle/cancel":
            srv.cancelled.append("job-cancelling-settle")
            return 202, _job_envelope(
                "job-cancelling-settle",
                "cancelling",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.20,
                act=0.0,
            )
        if method == "DELETE" and path == "/v1/jobs/job-cancelling-settle":
            srv.deleted.append("job-cancelling-settle")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_settle) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url,
            poll_s=0.01,
            timeout_s=30,
            cancel_settle_s=HANG_GUARD_S,
            stop=lambda: state_a["stop"],
        )
        ledger = SpendLedger(tmp_path / "spend_a.json", clock=_clock())
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=0.01, timeout_s=30),
            ledger=ledger,
            stop=lambda: state_a["stop"],
            transport=transport,
        )
        res = engine.run(pdf, [0], tmp_path / "out_a")

    assert res.status == "stopped"
    assert state_a["after_cancel_polls"] == 2
    rows_a = ledger.entries()
    assert len(rows_a) == 1
    assert rows_a[0]["actual_usd"] == pytest.approx(0.07)
    assert rows_a[0]["reconcile"] == ["results"]  # cost settled; the pending book may backfill

    # Case B: stays cancelling past cancel_settle_s -> actual_usd is None and needs_reconcile is True
    state_b = {"stop": False}

    def handle_unsettled(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 202, {
                "job_id": "job-cancelling-unsettled",
                "estimate_usd": 0.20,
                "worst_case_usd": 0.60,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-cancelling-unsettled":
            state_b["stop"] = True
            return 200, _job_envelope(
                "job-cancelling-unsettled",
                "cancelling",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.20,
                act=0.0,
            )
        if method == "POST" and path == "/v1/jobs/job-cancelling-unsettled/cancel":
            srv.cancelled.append("job-cancelling-unsettled")
            return 202, _job_envelope(
                "job-cancelling-unsettled",
                "cancelling",
                [{"sha256": book_sha, "state": "pending"}],
                est=0.20,
                act=0.0,
            )
        if method == "DELETE" and path == "/v1/jobs/job-cancelling-unsettled":
            srv.deleted.append("job-cancelling-unsettled")
            return 409, {
                "error": {"code": "conflict", "message": "stop_unconfirmed", "retryable": True}
            }
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_unsettled) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url,
            poll_s=0.01,
            timeout_s=30,
            cancel_settle_s=0.05,
            stop=lambda: state_b["stop"],
        )
        ledger = SpendLedger(tmp_path / "spend_b.json", clock=_clock())
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=0.01, timeout_s=30),
            ledger=ledger,
            stop=lambda: state_b["stop"],
            transport=transport,
        )
        res = engine.run(pdf, [0], tmp_path / "out_b")

    assert res.status == "stopped"
    rows_b = ledger.entries()
    assert len(rows_b) == 1
    assert rows_b[0]["status"] == "stopped"
    assert rows_b[0]["actual_usd"] is None
    assert rows_b[0]["needs_reconcile"] is True


def test_http_post_response_lost_retries_same_client_job_id_and_preserves_on_timeout(
    tmp_path, monkeypatch
):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book_sha = sha(pdf)

    # Case 1: server accepts POST /v1/jobs and creates job, response is lost on attempt 0;
    # retry with same client_job_id receives 202 for the same job_id and completes.
    state_recover: dict[str, Any] = {"post_calls": 0, "jobs_by_cid": {}}

    def handle_recover(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            state_recover["post_calls"] += 1
            cid = fields["client_job_id"]
            if cid not in state_recover["jobs_by_cid"]:
                state_recover["jobs_by_cid"][cid] = "job-accepted-lost"
                return (
                    200,
                    "__DROP__",
                )  # server accepted job, then connection dropped before 202 response
            return 202, {
                "job_id": state_recover["jobs_by_cid"][cid],
                "estimate_usd": 0.10,
                "worst_case_usd": 0.20,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-accepted-lost":
            return 200, _job_envelope(
                "job-accepted-lost",
                "succeeded",
                [{"sha256": book_sha, "state": "done", "failed_page_indexes": []}],
                est=0.10,
                act=0.08,
            )
        if method == "GET" and path == f"/v1/jobs/job-accepted-lost/books/{book_sha}":
            return 200, _book_payload(book_sha, 1)
        if method == "DELETE" and path == "/v1/jobs/job-accepted-lost":
            srv.deleted.append("job-accepted-lost")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_recover) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url,
            poll_s=0.01,
            timeout_s=HANG_GUARD_S,
            request_timeout_s=HANG_GUARD_S,
            retry_backoff_s=0.01,
        )
        res = transport.run_job(
            [(book_sha, pdf.read_bytes())],
            token="tok",
            max_usd=1.0,
            max_usd_worst=2.0,
            max_pages_per_call=10,
            max_containers=1,
            timeout_s=30,
        )
    assert res.status == "ok"
    assert res.job_id == "job-accepted-lost"
    assert state_recover["post_calls"] == 2
    assert len(set(srv.client_job_ids)) == 1

    # Case 2: POST times out past wall_timeout_s after server accepted -> preserves client_job_id & needs_reconcile
    clock = ManualClock()
    clock.install(monkeypatch, cloud_http)
    wall = 60.0

    def handle_lost_timeout(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            clock.advance(wall)
            srv.hold()
            return 202, {
                "job_id": "job-never-seen",
                "estimate_usd": 0.10,
                "worst_case_usd": 0.20,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_lost_timeout) as srv:
        transport = OvisHttpTransport(
            base_url=srv.url,
            poll_s=0.01,
            timeout_s=wall,
            request_timeout_s=10 * wall,
            retry_backoff_s=0.01,
        )
        ledger = SpendLedger(tmp_path / "spend_lost.json", clock=_clock())
        res_t = transport.run_job(
            [(book_sha, pdf.read_bytes())],
            token="tok",
            max_usd=1.0,
            max_usd_worst=2.0,
            max_pages_per_call=10,
            max_containers=1,
            timeout_s=30,
            wall_timeout_s=wall,
        )
        assert res_t.status == "timeout"
        assert res_t.job_id is None
        assert res_t.client_job_id == srv.client_job_ids[0]
        assert res_t.needs_reconcile is True
        assert res_t.actual_usd is None

        # Also verify ModalOvisEngine records client_job_id and needs_reconcile in the ledger
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=0.01, timeout_s=0, per_page_s=wall),
            ledger=ledger,
            transport=transport,
        )
        inv = engine._invoke([pdf], [book_sha], 1, srv.url, "tok")
        engine._record_spend(inv, 1, 1)
        rows = ledger.entries()
        assert len(rows) == 1
        assert rows[0]["run_id"] is not None
        assert rows[0]["client_job_id"] == rows[0]["run_id"]
        assert rows[0]["needs_reconcile"] is True
        assert rows[0]["actual_usd"] is None


def test_http_needs_manual_reconcile_sets_flag_and_clears_actual_usd(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book_sha = sha(pdf)

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 202, {
                "job_id": "job-reconcile",
                "estimate_usd": 0.25,
                "worst_case_usd": 0.50,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path == "/v1/jobs/job-reconcile":
            env = _job_envelope(
                "job-reconcile",
                "failed",
                [{"sha256": book_sha, "state": "failed"}],
                est=0.25,
                act=0.19,
            )
            env["needs_manual_reconcile"] = True
            return 200, env
        if method == "DELETE" and path == "/v1/jobs/job-reconcile":
            srv.deleted.append("job-reconcile")
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        transport = OvisHttpTransport(base_url=srv.url, poll_s=0.01, timeout_s=30)
        ledger = SpendLedger(tmp_path / "spend_reconcile.json", clock=_clock())
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(poll_s=0.01, timeout_s=30), ledger=ledger, transport=transport
        )
        res = engine.run(pdf, [0], tmp_path / "out")

    assert res.status == "error"
    assert res.error == "needs_manual_reconcile"
    rows = ledger.entries()
    assert len(rows) == 1
    assert rows[0]["needs_reconcile"] is True
    assert rows[0]["actual_usd"] is None


def test_http_gzip_decompression_is_capped(tmp_path):
    # High-ratio gzip bomb: tiny compressed payload (< 1 KB) expanding to > 4 KB cap
    bomb = gzip.compress(b"x" * 20_000)
    assert len(bomb) < 1024
    ok_payload = gzip.compress(json.dumps({"ok": True}).encode("utf-8"))

    def handle(method, path, headers, fields, files, srv):
        if method == "GET" and path == "/bomb":
            return 200, (bomb, {"Content-Encoding": "gzip"})
        if method == "GET" and path == "/ok":
            return 200, (ok_payload, {"Content-Encoding": "gzip"})
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        transport = OvisHttpTransport(base_url=srv.url)
        bound = {"budget_s": HANG_GUARD_S, "deadline": time.monotonic() + HANG_GUARD_S}
        status, parsed = transport._request_json(
            "GET", "/ok", "tok", accept_gzip=True, max_bytes=4096, **bound
        )
        assert status == 200
        assert parsed == {"ok": True}
        with pytest.raises(RuntimeError, match="response too large"):
            transport._request_json(
                "GET", "/bomb", "tok", accept_gzip=True, max_bytes=4096, **bound
            )


# -- every exit path, one table ---------------------------------------------------------------
#
# A scripted service answers ``cloud_http._OVIS_OPENER.open`` with real ``http.client.HTTPResponse``
# objects read from in-memory streams (HTTP errors are raised as ``urllib.error.HTTPError`` around
# such a response, lost connections as ``URLError``), so the transport's own reads, deadlines and
# parsing run unchanged.  Each case goes through ModalOvisEngine -> OvisHttpTransport ->
# ``_record_spend`` into a real SpendLedger, and every row is checked against the invariants:
#
# 1. once a create POST may have reached the service, the row carries ``client_job_id`` (and the
#    ``job_id`` as ``run_id`` when known);
# 2. ``reconcile`` reasons: ``cost`` while no settled terminal cost was seen (then
#    ``actual_usd`` is None; an interim cost is never kept), ``results`` while not every
#    submitted book is done and read (pending and failed books can still be backfilled),
#    ``unsaved`` while books read are not durably stored by the caller (no runner here);
# 3. the transport never sends DELETE;
# 4. the call returns within the wall timeout plus the cancel grace.
#
# Transport and script share one manual clock, so sleeps cost no time and invariant 4 is exact.

JOB = "job-x"
BASE = "http://ovis.test"
GRACE_S = 0.05
TRICKLE_S = 0.02  # one read of a trickling body may straddle the deadline
COST, RESULTS, UNSAVED = "cost", "results", "unsaved"


class _MemSock:
    def __init__(self, stream: io.RawIOBase | bytes) -> None:
        self._raw = io.BytesIO(stream) if isinstance(stream, (bytes, bytearray)) else stream

    def makefile(self, mode: str, buffering: int | None = None) -> io.BufferedReader:
        return io.BufferedReader(self._raw)

    def close(self) -> None:
        pass


def _make_http_response(raw: bytes | io.RawIOBase) -> http.client.HTTPResponse:
    resp = http.client.HTTPResponse(_MemSock(raw))
    resp.begin()
    return resp


class _TrickleRaw(io.RawIOBase):
    """An HTTP response stream that yields one part per read, ``delay_s`` apart."""

    def __init__(self, parts: list[bytes], delay_s: float, sleep, on_first=None) -> None:
        self._parts = list(parts)
        self._idx = 0
        self._delay_s = delay_s
        self._sleep = sleep
        self._on_first = on_first

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        if self._idx >= len(self._parts):
            return 0
        if self._idx > 0:
            if self._idx == 1 and self._on_first is not None:
                self._on_first()
            self._sleep(self._delay_s)
        part = self._parts[self._idx]
        n = min(len(b), len(part))
        b[:n] = part[:n]
        if n < len(part):
            self._parts[self._idx] = part[n:]
        else:
            self._idx += 1
        return n


def _raw_json(status: int, payload: Any) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    return (
        f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode("ascii") + body


class _Script:
    """Scripted ``/v1/jobs`` service.  Routes map a key (create, poll, cancel, book0, book1) to
    a list of actions; the last action repeats.  An action is ``("json", status, payload)``,
    ``("raw", bytes)``, ``("trickle", status, body, delay_s[, stop_on_first])``, ``("drop",)``,
    ``("refused",)``, or a callable taking the script and returning an action."""

    def __init__(self, routes: dict[str, Any], job: str = JOB) -> None:
        self.job = job
        self.routes = {k: list(v) for k, v in routes.items()}
        self.stop = False
        self.log: list[str] = []
        self.shas: list[str] = []
        self.client_job_ids: list[str] = []
        self.unexpected: list[str] = []
        self.auth: list[str | None] = []
        self.clock = ManualClock()
        self.t0 = self.clock.monotonic()

    def install(self, monkeypatch) -> None:
        """Answer the transport's requests, on this script's clock."""
        monkeypatch.setattr(cloud_http._OVIS_OPENER, "open", self.open)
        self.clock.install(monkeypatch, cloud_http)

    def _key(self, method: str, path: str) -> str:
        if method == "POST" and path == "/v1/jobs":
            return "create"
        if path == f"/v1/jobs/{self.job}":
            return {"GET": "poll", "DELETE": "delete"}.get(method, f"{method} {path}")
        if method == "POST" and path == f"/v1/jobs/{self.job}/cancel":
            return "cancel"
        prefix = f"/v1/jobs/{self.job}/books/"
        if method == "GET" and path.startswith(prefix) and path[len(prefix) :] in self.shas:
            return f"book{self.shas.index(path[len(prefix) :])}"
        return f"{method} {path}"

    def open(self, req, timeout=None):
        method = req.get_method()
        path = req.full_url[len(BASE) :]
        key = self._key(method, path)
        if key == "create":
            fields, files = _parse_multipart(req.get_header("Content-type"), req.data)
            self.client_job_ids.append(fields["client_job_id"])
            self.shas = [hashlib.sha256(f).hexdigest() for f in files]
        self.log.append(key)
        self.auth.append(req.get_header("Authorization"))
        actions = self.routes.get(key)
        if not actions:
            self.unexpected.append(key)
            raise urllib.error.URLError(ConnectionResetError("unexpected request"))
        action = actions.pop(0) if len(actions) > 1 else actions[0]
        while callable(action):
            action = action(self)
        return self._respond(req, action)

    def _respond(self, req, action):
        kind = action[0]
        if kind == "drop":
            raise urllib.error.URLError(http.client.RemoteDisconnected("connection dropped"))
        if kind == "refused":
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        if kind == "dns":
            import socket

            raise urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))
        if kind == "redirect":  # 303 See Other, as Modal answers a request past ~150 s
            stream: Any = (
                f"HTTP/1.1 303 See Other\r\nLocation: {action[1]}\r\nContent-Length: 0\r\n\r\n"
            ).encode("ascii")
        elif kind == "json":
            payload = action[2](self) if callable(action[2]) else action[2]
            stream = _raw_json(action[1], payload)
        elif kind == "raw":
            stream = action[1]
        elif kind == "trickle":
            _, status, body, delay_s, *rest = action
            header = (
                f"HTTP/1.1 {status} X\r\nTransfer-Encoding: chunked\r\n"
                "Content-Type: application/json\r\n\r\n"
            ).encode("ascii")
            body = body(self) if callable(body) else body
            pieces = [body[i : i + 2] for i in range(0, len(body), 2)]
            parts = [f"{len(p):x}\r\n".encode() + p + b"\r\n" for p in pieces] + [b"0\r\n\r\n"]
            on_first = (lambda: setattr(self, "stop", True)) if rest and rest[0] else None
            stream = _TrickleRaw([header, *parts], delay_s, self.clock.sleep, on_first)
        else:
            raise AssertionError(f"bad action {action!r}")
        resp = _make_http_response(stream)
        if resp.status >= 300:  # what urllib raises (redirects are not followed by the opener)
            raise urllib.error.HTTPError(req.full_url, resp.status, "X", resp.headers, resp)
        return resp


def _env(state: str, books: list[str], act: float = 0.0, **extra: Any):
    def build(s: _Script) -> dict[str, Any]:
        items = []
        for i, st in enumerate(books):
            item: dict[str, Any] = {"sha256": s.shas[i], "state": st}
            if st == "done":
                item["failed_page_indexes"] = []
            items.append(item)
        env = _job_envelope(JOB, state, items, est=0.1, act=act)
        env.update(extra)
        assert list(JOBS_VALIDATOR.iter_errors(env)) == []
        return env

    return build


def _book(i: int):
    return lambda s: _book_payload(s.shas[i], 1)


def _set_stop(action):
    def act(s: _Script):
        s.stop = True
        return action

    return act


def _stop_after(seconds: float, action):
    def act(s: _Script):
        if s.clock.monotonic() - s.t0 >= seconds:
            s.stop = True
        return action

    return act


CREATED = (
    "json",
    202,
    lambda s: {
        "job_id": JOB,
        "estimate_usd": 0.1,
        "worst_case_usd": 0.3,
        "books": [{"sha256": h, "page_count": 1} for h in s.shas],
    },
)
ENDLESS = b"{" + b" " * 400 + b"}"
MALFORMED = b"HTTP/1.1 202 Accepted\r\nContent-Length: 15\r\n\r\n{not-valid-json"
TRUNCATED = (
    b"HTTP/1.1 202 Accepted\r\nTransfer-Encoding: chunked\r\n"
    b"Content-Type: application/json\r\n\r\n"
    b'10\r\n{"job_id": "abc"'
)
BAD_POLL = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n{oops"
ERR = {
    401: {"error": {"code": "unauthorized", "message": "expired", "retryable": False}},
    403: {"error": {"code": "unauthorized", "message": "forbidden", "retryable": False}},
    404: {"error": {"code": "not_found", "message": "no such job", "retryable": False}},
    422: {
        "error": {"code": "cost_refused", "message": "over max_usd", "retryable": False},
        "estimate_usd": 0.9,
        "worst_case_usd": 1.8,
    },
    500: {"error": {"code": "internal", "message": "boom", "retryable": True}},
}
RUNNING = ("json", 200, _env("running", ["pending"], act=0.05))
RUNNING2 = ("json", 200, _env("running", ["pending", "pending"], act=0.02))
CANCELLING = ("json", 202, _env("cancelling", ["pending"], act=0.05))


def _case(id: str, routes: dict[str, Any], status: str, reasons: set[str], **kw: Any):
    return pytest.param(dict(routes=routes, status=status, reasons=reasons, **kw), id=id)


EXITS = [
    # -- create ---------------------------------------------------------------------------
    _case("create-missing-job_id", {"create": [("json", 202, {"estimate_usd": 0.1})]},
          "error", {COST, RESULTS}, job_id=None, creates=4),
    _case("create-malformed-json", {"create": [("raw", MALFORMED)]},
          "error", {COST, RESULTS}, job_id=None, creates=4),
    _case("create-truncated-body", {"create": [("raw", TRUNCATED)]},
          "error", {COST, RESULTS}, job_id=None, creates=4),
    _case("create-lost-then-401", {"create": [("drop",), ("json", 401, ERR[401])]},
          "auth_failed", {COST, RESULTS}, job_id=None, creates=2),
    _case("create-lost-then-422", {"create": [("drop",), ("json", 422, ERR[422])]},
          "cost_refused", {COST, RESULTS}, job_id=None, creates=2),
    _case("create-500-until-out-of-attempts", {"create": [("json", 500, ERR[500])]},
          "error", {COST, RESULTS}, job_id=None, creates=4),
    _case("create-trickling-202", {"create": [("trickle", 202, ENDLESS, 0.02)]},
          "timeout", {COST, RESULTS}, job_id=None, wall=0.4),
    # confirmed refusals: nothing was created, nothing to reconcile
    _case("create-401-first-attempt", {"create": [("json", 401, ERR[401])]},
          "auth_failed", set(), job_id=None, creates=1),
    _case("create-422-first-attempt", {"create": [("json", 422, ERR[422])]},
          "cost_refused", set(), job_id=None, creates=1),
    _case("create-connection-refused", {"create": [("refused",)]},
          "error", set(), job_id=None, creates=4),
    # 303 See Other (Modal web endpoint past ~150 s): followed with GET, same origin only
    _case("create-303-then-success", {
        "create": [("redirect", BASE + "/fc/create-1")],
        "GET /fc/create-1": [("redirect", "/fc/create-1"), CREATED],
        "poll": [("json", 200, _env("succeeded", ["done"], act=0.08))],
        "book0": [("json", 200, _book(0))],
    }, "ok", {UNSAVED}, actual=0.08, read={0}, creates=1, follows=2),
    _case("create-303-chain-past-deadline", {
        "create": [("redirect", BASE + "/fc/create-2")],
        "GET /fc/create-2": [("redirect", "/fc/create-2")],
    }, "timeout", {COST, RESULTS}, job_id=None, wall=0.5),
    # a 303 proves the POST reached the service: a failing hop never clears "maybe created"
    _case("create-303-then-hop-401", {
        "create": [("redirect", "/fc/hop-401")],
        "GET /fc/hop-401": [("json", 401, ERR[401])],
    }, "auth_failed", {COST, RESULTS}, job_id=None, creates=1),
    _case("create-303-then-hop-refused-until-out-of-attempts", {
        "create": [("redirect", "/fc/hop-refused")],
        "GET /fc/hop-refused": [("refused",)],
    }, "error", {COST, RESULTS}, job_id=None, creates=4),
    _case("create-303-then-hop-dns-failure", {
        "create": [("redirect", "/fc/hop-dns")],
        "GET /fc/hop-dns": [("dns",)],
    }, "error", {COST, RESULTS}, job_id=None, creates=4),
    _case("create-303-cross-origin-refused", {
        "create": [("redirect", "https://elsewhere.example/fc/create-3")],
    }, "error", {COST, RESULTS}, job_id=None, creates=1),
    _case("poll-401", {"create": [CREATED], "poll": [RUNNING, ("json", 401, ERR[401])],
                       "cancel": [("json", 401, ERR[401])]},
          "auth_failed", {COST, RESULTS}),
    _case("poll-403", {"create": [CREATED], "poll": [RUNNING, ("json", 403, ERR[403])],
                       "cancel": [("json", 403, ERR[403])]},
          "auth_failed", {COST, RESULTS}),
    _case("poll-404", {"create": [CREATED], "poll": [RUNNING, ("json", 404, ERR[404])],
                       "cancel": [("json", 404, ERR[404])]},
          "error", {COST, RESULTS}),
    _case("poll-malformed-json", {"create": [CREATED], "poll": [RUNNING, ("raw", BAD_POLL)],
                                  "cancel": [CANCELLING]},
          "error", {COST, RESULTS}),
    _case("poll-json-without-state", {"create": [CREATED],
                                      "poll": [("json", 200, {"job_id": JOB, "actual_usd": 0.05})],
                                      "cancel": [CANCELLING]},
          "error", {COST, RESULTS}),
    _case("poll-303-then-terminal", {
        "create": [CREATED],
        "poll": [("redirect", "/fc/poll-1")],
        "GET /fc/poll-1": [("json", 200, _env("succeeded", ["done"], act=0.08))],
        "book0": [("json", 200, _book(0))],
    }, "ok", {UNSAVED}, actual=0.08, read={0}, follows=1),
    _case("poll-trickling-body", {"create": [CREATED], "poll": [("trickle", 200, ENDLESS, 0.02)],
                                  "cancel": [CANCELLING]},
          "timeout", {COST, RESULTS}, wall=0.4),
    _case("poll-timeout-cancel-settles-book-pending",
          {"create": [CREATED], "poll": [RUNNING],
           "cancel": [("json", 202, _env("cancelled", ["pending"], act=0.04))]},
          "timeout", {RESULTS}, actual=0.04, wall=0.3),
    _case("poll-server-needs-manual-reconcile",
          {"create": [CREATED],
           "poll": [("json", 200, _env("failed", ["failed"], act=0.19, needs_manual_reconcile=True))]},
          "error", {COST, RESULTS}),
    _case("poll-terminal-stop-unconfirmed",
          {"create": [CREATED],
           "poll": [("json", 200, _env("cancelled", ["pending"], act=0.03, stop_unconfirmed=True))]},
          "error", {COST, RESULTS}),
    _case("poll-partial-job-failed-book-may-backfill", {
        "create": [CREATED],
        "poll": [("json", 200, _env("partial", ["done", "failed"], act=0.07))],
        "book0": [("json", 200, _book(0))],
    }, "partial", {RESULTS, UNSAVED}, actual=0.07, books=2, read={0}),
    # -- download -------------------------------------------------------------------------
    _case("download-all", {
        "create": [CREATED], "poll": [("json", 200, _env("succeeded", ["done", "done"], act=0.08))],
        "book0": [("json", 200, _book(0))], "book1": [("json", 200, _book(1))],
    }, "ok", {UNSAVED}, actual=0.08, books=2, read={0, 1}),
    _case("download-stop-mid-body", {
        "create": [CREATED], "poll": [("json", 200, _env("succeeded", ["done", "done"], act=0.08))],
        "book0": [("trickle", 200, lambda s: json.dumps(_book_payload(s.shas[0], 1)).encode(),
                   0.0005, True)],
        "book1": [("json", 200, _book(1))],
    }, "ok", {UNSAVED}, actual=0.08, books=2, read={0, 1}),
    _case("download-stop-then-deadline", {
        "create": [CREATED], "poll": [("json", 200, _env("succeeded", ["done", "done"], act=0.08))],
        "book0": [_set_stop(("json", 200, _book(0)))],
        "book1": [("trickle", 200, ENDLESS, 0.02)],
    }, "partial", {RESULTS, UNSAVED}, actual=0.08, books=2, read={0}, wall=0.5),
    _case("download-500-second-book", {
        "create": [CREATED], "poll": [("json", 200, _env("succeeded", ["done", "done"], act=0.08))],
        "book0": [("json", 200, _book(0))], "book1": [("json", 500, ERR[500])],
    }, "partial", {RESULTS, UNSAVED}, actual=0.08, books=2, read={0}),
    _case("download-401", {
        "create": [CREATED], "poll": [("json", 200, _env("succeeded", ["done", "done"], act=0.08))],
        "book0": [("json", 401, ERR[401])],
    }, "auth_failed", {RESULTS}, actual=0.08, books=2, read=set()),
    # -- stop and cancel ------------------------------------------------------------------
    _case("stop-cancel-done-book-read-other-pending", {
        "create": [CREATED],
        "poll": [_set_stop(("json", 200, _env("running", ["done", "pending"], act=0.02)))],
        "cancel": [("json", 202, _env("cancelled", ["done", "pending"], act=0.06))],
        "book0": [("json", 200, _book(0))],
    }, "stopped", {RESULTS, UNSAVED}, actual=0.06, books=2, read={0}),
    _case("stop-cancel-reports-every-book-done", {
        "create": [CREATED], "poll": [_set_stop(RUNNING2)],
        "cancel": [("json", 202, _env("cancelled", ["done", "done"], act=0.06))],
        "book0": [("json", 200, _book(0))], "book1": [("json", 200, _book(1))],
    }, "stopped", {UNSAVED}, actual=0.06, books=2, read={0, 1}),
    _case("stop-cancel-done-and-failed", {
        "create": [CREATED], "poll": [_set_stop(RUNNING2)],
        "cancel": [("json", 202, _env("cancelled", ["done", "failed"], act=0.06))],
        "book0": [("json", 200, _book(0))],
    }, "stopped", {RESULTS, UNSAVED}, actual=0.06, books=2, read={0}),
    _case("stop-cancelling-never-settles", {
        "create": [CREATED],
        "poll": [_set_stop(RUNNING2), ("json", 200, _env("cancelling", ["done", "pending"], act=0.03))],
        "cancel": [("json", 202, _env("cancelling", ["pending", "pending"], act=0.03))],
        "book0": [("json", 200, _book(0))],
    }, "stopped", {COST, RESULTS, UNSAVED}, books=2, read={0}),
    _case("stop-near-deadline-books-unreadable", {
        "create": [CREATED],
        "poll": [_stop_after(0.3, ("json", 200, _env("running", ["pending"], act=0.02)))],
        "cancel": [("json", 202, _env("cancelled", ["done"], act=0.06))],
        "book0": [("trickle", 200, ENDLESS, 0.02)],
    }, "stopped", {RESULTS}, actual=0.06, wall=0.4),
    _case("stop-cancel-trickling-body", {
        "create": [CREATED], "poll": [_set_stop(RUNNING)],
        "cancel": [("trickle", 202, ENDLESS, 0.02)],
    }, "stopped", {COST, RESULTS}, wall=0.4),
    _case("stop-cancel-lost-settle-poll-settles", {
        "create": [CREATED],
        "poll": [_set_stop(RUNNING), ("json", 200, _env("cancelled", ["pending"], act=0.05))],
        "cancel": [("drop",)],
    }, "stopped", {RESULTS}, actual=0.05),
]  # fmt: skip


def _engine(script: _Script, tmp_path: Path, wall: float, pages: int, **cfg: Any):
    transport = OvisHttpTransport(
        base_url=BASE,
        poll_s=0.01,
        request_timeout_s=5.0,
        retry_backoff_s=0.01,
        cancel_settle_s=0.2,
        final_grace_s=GRACE_S,
        stop=lambda: script.stop,
    )
    ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())
    config = eng.ModalConfig(poll_s=0.01, timeout_s=0, per_page_s=wall / pages, **cfg)
    engine = eng.ModalOvisEngine(
        config, ledger=ledger, stop=lambda: script.stop, transport=transport
    )
    return engine, ledger


def _check_row(row: dict[str, Any], script: _Script, case: dict[str, Any]) -> None:
    # invariant 1: identity of a job that may exist
    assert len(set(script.client_job_ids)) == 1
    assert row["client_job_id"] == script.client_job_ids[0]
    job_id = case.get("job_id", JOB)
    assert row["run_id"] == (job_id or script.client_job_ids[0])
    # invariant 2: the reasons, and a cost only when settled
    reasons = set(case["reasons"])
    assert set(row.get("reconcile") or []) == reasons
    assert row.get("needs_reconcile", False) is bool(reasons)
    expected = case.get("actual")
    if COST in reasons or expected is None:
        assert row["actual_usd"] is None
    else:
        assert row["actual_usd"] == pytest.approx(expected)
    # invariant 3: never deleted in-band
    assert "delete" not in script.log


@pytest.mark.parametrize("case", EXITS)
def test_every_exit_keeps_billing_and_reconcile_info(case, tmp_path, monkeypatch):
    books = case.get("books", 1)
    wall = case.get("wall", 3.0)
    script = _Script(case["routes"])
    script.install(monkeypatch)
    pdfs = [make_pdf(tmp_path / f"b{i}.pdf", 1, f"b{i}") for i in range(books)]
    engine, ledger = _engine(script, tmp_path, wall, books)

    results = engine.run_many([(p, [0]) for p in pdfs], tmp_path / "out")
    elapsed = script.clock.monotonic() - script.t0

    assert script.unexpected == []
    assert elapsed <= wall + GRACE_S + TRICKLE_S, elapsed  # invariant 4
    if "creates" in case:
        assert script.log.count("create") == case["creates"]
    if "follows" in case:  # every followed 303 hop is a GET carrying the same token
        hops = [k for k in script.log if k.startswith("GET /fc/")]
        assert len(hops) == case["follows"]
    assert len(set(script.auth)) == 1 and script.auth[0]
    (row,) = ledger.entries()
    assert row["status"] == case["status"]
    _check_row(row, script, case)
    read = case.get("read", set())
    for i, res in enumerate(results):
        if i in read:
            assert res.pages[0].status == "ok", (i, res)
        else:
            assert res.failed_pages == [0], (i, res)


# -- the runner: ``unsaved`` goes only once the caller durably stored the result ---------------

TWO_PARTS_DONE = ("json", 200, _env("succeeded", ["done", "done"], act=0.08))

RUNNER_EXITS = [
    _case("runner-complete-result-published", {
        "create": [CREATED], "poll": [TWO_PARTS_DONE],
        "book0": [("json", 200, _book(0))], "book1": [("json", 200, _book(1))],
    }, "ok", set(), actual=0.08, outcome="ingested", ovis_pages={0, 1}),
    _case("runner-partial-fallback-stored", {
        "create": [CREATED],
        "poll": [("json", 200, _env("partial", ["done", "failed"], act=0.07))],
        "book0": [("json", 200, _book(0))],
    }, "partial", {RESULTS}, actual=0.07, outcome="ingested", ovis_pages={0}),
    _case("runner-stop-partial-chain-stopped", {
        "create": [CREATED], "poll": [_set_stop(RUNNING2)],
        "cancel": [("json", 202, _env("cancelled", ["done", "failed"], act=0.06))],
        "book0": [("json", 200, _book(0))],
    }, "stopped", {RESULTS, UNSAVED}, actual=0.06, outcome="interrupted"),
    _case("runner-stop-during-download-of-complete-result", {
        "create": [CREATED], "poll": [TWO_PARTS_DONE],
        "book0": [_set_stop(("json", 200, _book(0)))], "book1": [("json", 200, _book(1))],
    }, "ok", set(), actual=0.08, outcome="any", ovis_pages={0, 1}),
    _case("runner-gate-fails-nothing-stored", {
        "create": [CREATED], "poll": [TWO_PARTS_DONE],
        "book0": [("json", 200, _book(0))], "book1": [("json", 200, _book(1))],
    }, "ok", {UNSAVED}, actual=0.08, outcome="gate_failed"),
]  # fmt: skip


@pytest.mark.parametrize("case", RUNNER_EXITS)
def test_runner_clears_unsaved_only_after_durable_store(case, tmp_path, monkeypatch):
    """One 2-page document split into two parts (one book each) through the real runner:
    the row loses ``unsaved`` only when the merged document reached the OCR cache."""
    from deeptutor.services.ocr_incremental import runner as runner_mod
    from deeptutor.services.ocr_incremental.queue import BatchInterrupted

    from .test_incremental_runner import noop_steps, qfile

    script = _Script(case["routes"])
    script.install(monkeypatch)
    pdf = make_pdf(tmp_path / "doc.pdf", 2, "doc")
    engine, ledger = _engine(script, tmp_path, 3.0, 2, max_pages_per_call=1)
    fallback = FakeEngine("mineru-vlm")
    runner = runner_mod.IncrementalBatchRunner(
        [engine, fallback, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        stop=lambda: script.stop,
    )
    if case["outcome"] == "gate_failed":
        monkeypatch.setattr(runner, "_store", lambda *a, **k: "server-side gate failed: test")

    try:
        out = runner.run_batch([qfile("f1", "kb1", pdf)])
    except BatchInterrupted:
        out = None
    if case["outcome"] == "ingested":
        assert out == {"f1": None}
    elif case["outcome"] == "interrupted":
        assert out is None
        assert runner.cached_document(sha(pdf)) is None
    assert script.unexpected == []
    (row,) = ledger.entries()
    assert row["status"] == case["status"]
    _check_row(row, script, case)
    if "ovis_pages" in case:
        doc = json.loads(runner.cached_document(sha(pdf)).read_text(encoding="utf-8"))
        engines = {int(p["page_index"]): p.get("engine") for p in doc["pages"]}
        assert {i for i, e in engines.items() if e != "mineru-vlm"} == case["ovis_pages"]


# -- other exits ------------------------------------------------------------------------------


def test_unexpected_transport_failure_after_terminal_keeps_job_for_reconcile(tmp_path, monkeypatch):
    """A bug inside the transport still yields the job identity and leaves the job alone."""
    script = _Script(
        {"create": [CREATED], "poll": [("json", 200, _env("succeeded", ["done"], act=0.08))]}
    )
    script.install(monkeypatch)

    def boom(self, job, token, deadline):
        raise KeyError("bug")

    monkeypatch.setattr(OvisHttpTransport, "_download_done", boom)
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    transport = OvisHttpTransport(base_url=BASE, poll_s=0.01, timeout_s=3.0)
    ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())
    engine = eng.ModalOvisEngine(
        eng.ModalConfig(poll_s=0.01, timeout_s=3), ledger=ledger, transport=transport
    )
    res = engine.run(pdf, [0], tmp_path / "out")

    assert res.status == "error"
    (row,) = ledger.entries()
    _check_row(row, script, {"reasons": {RESULTS}, "actual": 0.08})


def test_engine_flags_a_raising_transport_for_reconcile(tmp_path):
    class Raising:
        def run_job(self, pdfs, **kwargs):
            raise RuntimeError("transport bug")

    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())
    engine = eng.ModalOvisEngine(eng.ModalConfig(), ledger=ledger, transport=Raising())
    res = engine.run(pdf, [0], tmp_path / "out")
    assert res.status == "error"
    (row,) = ledger.entries()
    assert row["needs_reconcile"] is True
    assert set(row["reconcile"]) == {COST, RESULTS}
    assert row["actual_usd"] is None


# -- absolute deadline on a real socket: headers and chunk framing ----------------------------


class _RawTrickleServer:
    """Loopback TCP server answering every request with ``head`` then ``trickle`` bytes one at
    a time, ``delay_s`` apart (a slow-loris response).

    The whole trickle lasts at least 20 s.  A client that left before half of it (10 s) was
    stopped by its sub-second deadline; one without a deadline stays to the end."""

    def __init__(
        self,
        head: bytes,
        trickle: bytes,
        delay_s: float = 0.01,
        *,
        wait_request: bool = True,
        tls: Any = None,
    ) -> None:
        import socket

        self.head, self.trickle, self.delay_s = head, trickle, delay_s
        self.wait_request = wait_request
        self.tls = tls  # a server SSLContext: TLS handshake first, then the slow answer
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.closed = threading.Event()
        self.sent = 0
        self.thread = threading.Thread(target=self._serve, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.sock.getsockname()
        return f"http://{host}:{port}"

    @property
    def cut_short(self) -> bool:
        return self.sent < len(self.trickle) // 2

    def _serve(self) -> None:
        while not self.closed.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(conn,), daemon=True).start()

    def _answer(self, conn) -> None:
        try:
            if self.tls is not None:
                conn = self.tls.wrap_socket(conn, server_side=True)
            data = b"" if self.wait_request else b"\r\n\r\n"
            while b"\r\n\r\n" not in data:
                more = conn.recv(65536)
                if not more:
                    return
                data += more
            head, _, rest = data.partition(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            while len(rest) < length:
                more = conn.recv(65536)
                if not more:
                    return
                rest += more
            conn.sendall(self.head)
            for i in range(len(self.trickle)):
                if self.closed.is_set():
                    return
                conn.sendall(self.trickle[i : i + 1])
                self.sent = i + 1
                time.sleep(self.delay_s)
        except OSError:
            return
        finally:
            conn.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.closed.set()
        self.sock.close()


#: a deadline that never decides: the request's own budget must
FAR = float("inf")
SLOW_HEADERS = (b"HTTP/1.1 200 OK\r\n", b"X-Pad: " + b"a" * 2000 + b"\r\n\r\n{}")
SLOW_CHUNK_SIZE_LINE = (
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: application/json\r\n\r\n",
    b"2;" + b"x" * 2000 + b"\r\n{}\r\n0\r\n\r\n",
)
SLOW_TRAILER = (
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: application/json\r\n\r\n"
    b"2\r\n{}\r\n0\r\n",
    b"X-Trailer: " + b"t" * 2000 + b"\r\n\r\n",
)


@pytest.mark.parametrize(
    "head,trickle",
    [SLOW_HEADERS, SLOW_CHUNK_SIZE_LINE, SLOW_TRAILER],
    ids=["headers", "chunk-size-line", "trailer"],
)
def test_request_deadline_is_absolute_on_a_real_socket(head, trickle):
    with _RawTrickleServer(head, trickle) as srv:
        transport = OvisHttpTransport(base_url=srv.url)
        with pytest.raises(TimeoutError):
            transport._request_json("GET", f"/v1/jobs/{JOB}", "tok", budget_s=0.12, deadline=FAR)
        assert srv.cut_short


def test_create_with_trickling_headers_keeps_client_job_id_within_wall(tmp_path):
    with _RawTrickleServer(*SLOW_HEADERS) as srv:
        transport = OvisHttpTransport(base_url=srv.url, retry_backoff_s=0.01, final_grace_s=0.05)
        pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
        res = transport.run_job(
            [(sha(pdf), pdf.read_bytes())],
            token="tok",
            max_usd=1.0,
            max_usd_worst=2.0,
            max_pages_per_call=10,
            max_containers=1,
            timeout_s=30,
            wall_timeout_s=1.0,
        )
        assert srv.cut_short
    assert res.status == "timeout"
    assert res.client_job_id and res.needs_reconcile is True
    assert set(res.reconcile) == {COST, RESULTS}
    assert res.actual_usd is None


# -- connect under the deadline: resolve, blackholed address, proxy CONNECT, TLS handshake -----


class _Blackhole:
    """A loopback port whose accept queue is full: a new connect hangs (SYNs are dropped)."""

    def __init__(self) -> None:
        import socket

        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(0)
        self.port = self.listener.getsockname()[1]
        self.fill = []
        for _ in range(4):
            c = socket.socket()
            c.setblocking(False)
            try:
                c.connect(("127.0.0.1", self.port))
            except BlockingIOError:
                pass
            self.fill.append(c)
        time.sleep(0.05)

    def close(self) -> None:
        for c in self.fill:
            c.close()
        self.listener.close()


def _addrs(*ports: int):
    import socket

    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)) for p in ports]


def test_blackholed_first_address_leaves_time_for_the_next(monkeypatch):
    hole = _Blackhole()

    def handle(method, path, headers, fields, files, srv):
        return 200, {"ok": True}

    try:
        with _FakeOvisServer(handle) as srv:
            port = srv.server.server_address[1]
            monkeypatch.setattr(cloud_http, "_resolve", lambda h, p, end: _addrs(hole.port, port))
            transport = OvisHttpTransport(base_url=f"http://ovis.test:{port}")
            t0 = time.monotonic()
            status, body = transport._request_json("GET", "/ok", "tok", budget_s=3.0, deadline=FAR)
            elapsed = time.monotonic() - t0
    finally:
        hole.close()
    assert (status, body) == (200, {"ok": True})
    # The first address did hang, for its half of the budget; the rest was left for the second.
    assert elapsed > 1.4, elapsed


def test_blackholed_only_address_times_out_at_the_deadline(monkeypatch):
    hole = _Blackhole()
    try:
        monkeypatch.setattr(cloud_http, "_resolve", lambda h, p, end: _addrs(hole.port))
        transport = OvisHttpTransport(base_url=f"http://ovis.test:{hole.port}")
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            transport._request_json("GET", "/ok", "tok", budget_s=0.2, deadline=FAR)
        elapsed = time.monotonic() - t0
    finally:
        hole.close()
    assert elapsed < HANG_GUARD_S, elapsed  # the kernel alone would retry for minutes


def test_slow_name_resolution_is_bounded(monkeypatch):
    import socket

    release, resolved = threading.Event(), threading.Event()

    def stuck(*args, **kwargs):
        release.wait(HANG_GUARD_S)
        resolved.set()
        return []

    monkeypatch.setattr(socket, "getaddrinfo", stuck)
    transport = OvisHttpTransport(base_url="http://ovis.test:8080")
    try:
        with pytest.raises(TimeoutError):
            transport._request_json("GET", "/ok", "tok", budget_s=0.15, deadline=FAR)
        assert not resolved.is_set()
    finally:
        release.set()


def test_slow_loris_proxy_connect_is_bounded(monkeypatch):
    reply = b"HTTP/1.1 200 Connection established\r\nX-Pad: " + b"p" * 2000 + b"\r\n\r\n"
    with _RawTrickleServer(b"", reply) as proxy:
        monkeypatch.setenv("HTTPS_PROXY", proxy.url)
        monkeypatch.setenv("https_proxy", proxy.url)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.setattr(cloud_http, "_OVIS_OPENER", cloud_http._build_ovis_opener())
        transport = OvisHttpTransport(base_url="https://ovis.example:443")
        with pytest.raises(TimeoutError):
            transport._request_json("GET", "/ok", "tok", budget_s=0.15, deadline=FAR)
        assert proxy.cut_short


def test_slow_loris_tls_handshake_is_bounded():
    record = b"\x16\x03\x03\x40\x00" + b"\x02" * 2000  # a handshake record that never completes
    with _RawTrickleServer(b"", record, wait_request=False) as srv:
        port = srv.sock.getsockname()[1]
        transport = OvisHttpTransport(base_url=f"https://127.0.0.1:{port}")
        with pytest.raises(TimeoutError):
            transport._request_json("GET", "/ok", "tok", budget_s=0.15, deadline=FAR)
        assert srv.cut_short


# -- a crash mid-job: the row is durable before the create, and the resubmit reuses the id -----


class _Crash(BaseException):
    """Stands for the process being killed (not caught by any ``except Exception``)."""


def _crash(_s):
    raise _Crash()


def _ovis(script: _Script, tmp_path: Path):
    monkey_open = script.open
    transport = OvisHttpTransport(
        base_url=BASE, poll_s=0.01, request_timeout_s=5.0, retry_backoff_s=0.01,
        cancel_settle_s=0.2, final_grace_s=GRACE_S, stop=lambda: script.stop,
    )  # fmt: skip
    ledger = SpendLedger(tmp_path / "spend.json", clock=_clock())  # same file: a "restart"
    engine = eng.ModalOvisEngine(
        eng.ModalConfig(poll_s=0.01, timeout_s=3), ledger=ledger, transport=transport
    )
    return engine, ledger, monkey_open


@pytest.mark.parametrize("crash_at", ["create-sent", "after-create-accepted", "during-download"])
def test_crash_mid_job_leaves_its_own_row_flagged_and_restart_never_touches_it(
    crash_at, tmp_path, monkeypatch
):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    first_routes: dict[str, Any] = {"create": [CREATED], "poll": [_crash]}
    if crash_at == "create-sent":
        first_routes = {"create": [_crash]}
    elif crash_at == "during-download":
        first_routes = {
            "create": [CREATED],
            "poll": [("json", 200, _env("succeeded", ["done"], act=0.08))],
            "book0": [_crash],
        }
    first = _Script(first_routes)
    first.install(monkeypatch)
    engine, ledger, _ = _ovis(first, tmp_path)
    with pytest.raises(_Crash):
        engine.run(pdf, [0], tmp_path / "out1")

    (old,) = ledger.entries()  # durable before any answer from the service
    cid = first.client_job_ids[0]
    assert old["status"] == "submitted"
    assert old["client_job_id"] == cid
    assert old["needs_reconcile"] is True and set(old["reconcile"]) == {COST, RESULTS}
    assert old["actual_usd"] is None
    assert old["run_id"] == (cid if crash_at == "create-sent" else JOB)

    # restart: new engine and transport, same ledger file -> a new invocation, a new row
    second = _Script(
        {
            "create": [CREATED],
            "poll": [("json", 200, _env("succeeded", ["done"], act=0.08))],
            "book0": [("json", 200, _book(0))],
        }
    )
    second.install(monkeypatch)
    engine2, ledger2, _ = _ovis(second, tmp_path)
    res = engine2.run(pdf, [0], tmp_path / "out2")

    assert res.status == "ok"
    assert len(second.client_job_ids) == 1 and second.client_job_ids[0] != cid
    rows = ledger2.entries()
    assert len(rows) == 2
    assert rows[0] == old  # the crashed invocation's row stays exactly as it was
    new = rows[1]
    assert new["entry_id"] != old["entry_id"]
    assert new["client_job_id"] == second.client_job_ids[0]
    assert new["status"] == "ok" and new["run_id"] == JOB
    assert new["actual_usd"] == pytest.approx(0.08)
    assert new["reconcile"] == [UNSAVED]  # no runner stored it here


def test_no_paid_call_without_a_durable_row(tmp_path, monkeypatch):
    script = _Script({})
    script.install(monkeypatch)

    class Unwritable(SpendLedger):
        def upsert(self, *a, **k):
            raise OSError("disk full")

    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    transport = OvisHttpTransport(base_url=BASE, poll_s=0.01, timeout_s=3.0)
    engine = eng.ModalOvisEngine(
        eng.ModalConfig(poll_s=0.01, timeout_s=3),
        ledger=Unwritable(tmp_path / "spend.json", clock=_clock()),
        transport=transport,
    )
    res = engine.run(pdf, [0], tmp_path / "out")
    assert res.status == "error" and "ledger" in (res.error or "")
    assert script.log == []  # nothing was sent


def _tls_pair(tmp_path: Path):
    """A throwaway self-signed certificate for 127.0.0.1: (server context, client context)."""
    import datetime as dt
    import ipaddress
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert_path, key_path)
    client = ssl.create_default_context(cafile=str(cert_path))
    return server, client


@pytest.mark.parametrize(
    "head,trickle",
    [SLOW_HEADERS, SLOW_CHUNK_SIZE_LINE, SLOW_TRAILER],
    ids=["headers", "chunk-size-line", "trailer"],
)
def test_https_deadline_holds_after_the_handshake(head, trickle, tmp_path, monkeypatch):
    """Verified TLS to a loopback server that trickles after the handshake: the watchdog
    follows the socket through the TLS wrap."""
    server_ctx, client_ctx = _tls_pair(tmp_path)
    monkeypatch.setattr(cloud_http, "_TLS_CONTEXT", client_ctx)
    with _RawTrickleServer(head, trickle, tls=server_ctx) as srv:
        port = srv.sock.getsockname()[1]
        transport = OvisHttpTransport(base_url=f"https://127.0.0.1:{port}")
        with pytest.raises(TimeoutError):
            transport._request_json("GET", f"/v1/jobs/{JOB}", "tok", budget_s=0.3, deadline=FAR)
        assert srv.cut_short


def test_https_request_succeeds_through_the_watched_wrap(tmp_path, monkeypatch):
    server_ctx, client_ctx = _tls_pair(tmp_path)
    monkeypatch.setattr(cloud_http, "_TLS_CONTEXT", client_ctx)
    body = b'{"ok": true}'
    head = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body
    with _RawTrickleServer(head, b"", tls=server_ctx) as srv:
        port = srv.sock.getsockname()[1]
        transport = OvisHttpTransport(base_url=f"https://127.0.0.1:{port}")
        status, parsed = transport._request_json(
            "GET", "/ok", "tok", budget_s=HANG_GUARD_S, deadline=FAR
        )
    assert (status, parsed) == (200, {"ok": True})


def test_303_is_followed_over_a_real_socket_with_the_token():
    seen: list[tuple[str, str, str | None]] = []

    def handle(method, path, headers, fields, files, srv):
        seen.append((method, path, headers.get("Authorization")))
        if path == "/v1/jobs":
            return 303, (b"{}", {"Location": "/__modal_function_call/fc-1"})
        if path == "/__modal_function_call/fc-1":
            return 200, {"ok": True}
        raise AssertionError(path)

    with _FakeOvisServer(handle) as srv:
        transport = OvisHttpTransport(base_url=srv.url)
        status, body = transport._request_json(
            "POST", "/v1/jobs", "tok", data=b"x", budget_s=HANG_GUARD_S, deadline=FAR
        )
    assert (status, body) == (200, {"ok": True})
    assert seen == [
        ("POST", "/v1/jobs", "Bearer tok"),
        ("GET", "/__modal_function_call/fc-1", "Bearer tok"),
    ]


def test_the_uploaded_file_is_released_while_the_job_runs(monkeypatch):
    held: list[str] = []

    def poll(self, job, token, deadline):
        held.extend(
            name
            for name, value in sys._getframe(1).f_locals.items()
            if isinstance(value, bytes) and len(value) > 1000
        )
        return job.result("ok", None)

    pdf = b"%PDF-" + b"x" * 5000
    sent: list[bytes] = []

    def handle(method, path, headers, fields, files, srv):
        sent.extend(files)
        return 202, {"job_id": "job-1", "estimate_usd": 0.1, "worst_case_usd": 0.2, "books": []}

    monkeypatch.setattr(OvisHttpTransport, "_poll", poll)
    with _FakeOvisServer(handle) as server:
        OvisHttpTransport(base_url=server.url).run_job(
            [("ab" * 32, pdf)],
            token="tok-ok",
            max_usd=1,
            max_usd_worst=1,
            max_pages_per_call=60,
            max_containers=1,
            timeout_s=30,
        )
    assert sent == [pdf]
    assert held == []
