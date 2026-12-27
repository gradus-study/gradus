"""The OCR engine chain and the ingest steps after it.

Offline only: synthetic PDFs (text ``SYNTH``) under pytest tmp_path; mock engines; a fake ``ocr_serving``
CLI package written into tmp_path (it honours the out-dir contract of the real CLI); a fake cloud transport.
No network (socket is blocked in the secret and key tests), no Modal, no GPU, no LLM, no MinerU/Paddle calls.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import builtins
import dataclasses
import errno
import hashlib
import importlib
import json
import os
from pathlib import Path
import socket
import sys
import time
from types import SimpleNamespace

import pytest

from tests.services.ocr_incremental.test_ovis_http_transport import (
    _book_payload,
    _FakeOvisServer,
    _job_envelope,
)

PKG = "deeptutor.services.ocr_incremental"
SENTINEL = "SENTINEL-KEY-4B-DO-NOT-PRINT"
DEFAULT_CHAIN = ("ovisocr3", "mineru-vlm", "paddleocr-vl-1.6", "manual")
STEP_ORDER = ["import_cache", "assemble", "add_documents", "write_doc_meta", "write_manifest"]


def _mod(name: str):
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: {name} ({exc})")


def _eng():
    return _mod(f"{PKG}.engines")


def make_pdf(path: Path, pages: int = 1, tag: str = "A") -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    doc = PDFBuilder()
    for i in range(pages):
        doc.add_page().text((72, 770), f"SYNTH {tag} page {i}")
    doc.write(path)
    return path


class FakeEngine:
    """Mock engine with the ``run(pdf_path, page_map, out_dir) -> EngineResult`` contract."""

    def __init__(self, name, *, failed=(), status="ok", token_env=None, elements_on_failed=False):
        self.name = name
        self.token_env = token_env
        self.failed = set(failed)
        self.status = status
        self.elements_on_failed = elements_on_failed
        self.calls: list[list[int]] = []

    def run(self, pdf_path, page_map, out_dir):
        eng = _eng()
        self.calls.append(list(page_map))
        if self.status != "ok":
            return eng.EngineResult(
                engine=self.name,
                status=self.status,
                pages={},
                failed_pages=list(page_map),
                notice=None,
                error=self.status,
                archive={},
            )
        pages, failed, archive = {}, [], {}
        for book in page_map:
            is_failed = book in self.failed
            if is_failed:
                failed.append(book)
            elements = (
                [{"category": "text", "content": "SYNTH half", "bbox": [0, 0, 500, 500]}]
                if is_failed and self.elements_on_failed
                else (
                    []
                    if is_failed
                    else [
                        {"category": "text", "content": f"SYNTH {book}", "bbox": [0, 0, 500, 500]}
                    ]
                )
            )
            rel = f"raw/vendor/p{book:04d}.{self.name}.json"
            payload = {"engine": self.name, "meta": {}, "response": {"page": book}}
            record = {
                "page_index": book,
                "source": "ocr",
                "engine": self.name,
                "elements": elements,
                "vendor_raw": rel,
            }
            pages[book] = eng.PageOutcome(
                book_page=book,
                engine=self.name,
                status="failed" if is_failed else "ok",
                record=record,
                vendor_payload=payload,
                audit={},
                notice=None,
            )
            archive[rel] = payload
        return eng.EngineResult(
            engine=self.name,
            status="partial" if failed else "ok",
            pages=pages,
            failed_pages=failed,
            notice=None,
            error=None,
            archive=archive,
        )


class FakeTransport:
    """Cloud transport double: ``convert(pdf_path, *, token, engine) -> CloudResult``."""

    def __init__(self, status="ok"):
        self.status = status
        self.calls: list[tuple[int, str]] = []

    def convert(self, pdf_path, *, token, engine):
        eng = _eng()
        import pypdfium2

        n = len(pypdfium2.PdfDocument(str(pdf_path)))
        self.calls.append((n, token))
        if self.status != "ok":
            return eng.CloudResult(status=self.status, pages=None, error=self.status)
        pages = []
        for k in range(n):
            record = {
                "page_index": k,
                "source": "ocr",
                "engine": engine,
                "elements": [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 10, 10]}],
                "vendor_raw": f"raw/vendor/p{k:04d}.{engine}.json",
            }
            pages.append((k, record, {"engine": engine, "meta": {}, "response": {"job_page": k}}))
        return eng.CloudResult(status="ok", pages=pages, error=None)


FAKE_OCR_SERVING_MAIN = r"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pypdfium2

MODE = os.environ.get("FAKE_OCR_MODE", "ok")
LOG = os.environ.get("FAKE_OCR_ARGV_LOG")
args = sys.argv[1:]
if LOG:
    Path(LOG).write_text(json.dumps(args), encoding="utf-8")
assert args and args[0] == "run", args
out = Path(args[args.index("--out") + 1])
pdfs = [Path(a) for a in args[1:] if a.endswith(".pdf")]
if MODE == "sleep":
    time.sleep(30)
if MODE == "refuse":
    print("cost refused", file=sys.stderr)
    sys.exit(3)
if MODE == "error":
    print("boom", file=sys.stderr)
    sys.exit(1)
run_id = "0123456789abcdef"
run_dir = out / run_id
for pdf in pdfs:
    sha16 = hashlib.sha256(pdf.read_bytes()).hexdigest()[:16]
    n = len(pypdfium2.PdfDocument(str(pdf)))
    failed = [1] if (MODE == "partial" and n > 1) else []
    book = run_dir / sha16
    (book / "raw" / "vendor").mkdir(parents=True, exist_ok=True)
    pages = []
    for i in range(n):
        vr = f"raw/vendor/p{i:04d}.ovisocr3.json"
        (book / vr).write_text(json.dumps({"engine": "ovisocr3", "meta": {}, "response": {"page": i}}), encoding="utf-8")
        elements = [] if i in failed else [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 500, 500]}]
        pages.append({"page_index": i, "source": "ocr", "engine": "ovisocr3", "elements": elements, "vendor_raw": vr})
    doc = {"schema": "ocr_pages", "version": 2, "engine": "ovisocr", "engine_version": "ovisocr3:fake", "pages": pages}
    (book / "ocr_pages.json").write_text(json.dumps(doc), encoding="utf-8")
    status = {"pages": n, "ok_pages": n - len(failed), "repaired_pages": 0, "rerun_pages": 0,
              "failed_pages": len(failed), "manual_pages": 0, "retries_total": 0, "timings_s": {},
              "gpu_s": 0.0, "failed_page_indexes": failed, "warnings": []}
    (book / "status.json").write_text(json.dumps(status), encoding="utf-8")
(run_dir / "summary.json").write_text(json.dumps({"run_id": run_id, "calls": 1, "gpu": "L40S"}), encoding="utf-8")
(run_dir / "failures.json").write_text("[]", encoding="utf-8")
print(json.dumps({"run_id": run_id, "calls": 1, "gpu": "L40S"}))
sys.exit(4 if MODE == "partial" else 0)
"""


def write_fake_ocr_serving(root: Path) -> Path:
    pkg = root / "ocr_serving"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__main__.py").write_text(FAKE_OCR_SERVING_MAIN, encoding="utf-8")
    return root


def _modal_engine(tmp_path: Path, repo: Path, *, timeout_s: int = 60):
    cfg_mod = _eng()
    return cfg_mod.ModalOvisEngine(
        cfg_mod.ModalConfig(
            python=Path(sys.executable),
            ocr_serving_repo=repo,
            pythonpath=(),
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=timeout_s,
        )
    )


def _run_chain(engines, pdf, pages, work):
    return _eng().run_chain(engines, pdf, list(pages), work)


# --- engine chain and configuration ---------------------------------


def test_default_chain_and_config_override(tmp_path, monkeypatch):
    eng = _eng()
    assert tuple(eng.DEFAULT_INCREMENTAL_CHAIN) == DEFAULT_CHAIN
    cfg = tmp_path / "ocr_engines.json"
    cfg.write_text(
        json.dumps({"version": 1, "ocr_chain": ["mineru-vlm", "manual"]}), encoding="utf-8"
    )
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(cfg))
    assert tuple(eng.load_incremental_chain()) == ("mineru-vlm", "manual")


def test_chain_stops_at_first_success_and_manual_is_last(tmp_path):
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 3, "a")
    ovis, mineru = FakeEngine("ovisocr3"), FakeEngine("mineru-vlm")
    result = _run_chain([ovis, mineru, eng.ManualEngine()], pdf, range(3), tmp_path / "w")
    assert mineru.calls == []
    assert {b: o.engine for b, o in result.pages.items()} == {
        0: "ovisocr3",
        1: "ovisocr3",
        2: "ovisocr3",
    }
    assert result.manual_pages == []


def test_only_failing_pages_go_to_the_next_engine(tmp_path):
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 5, "a")
    ovis = FakeEngine("ovisocr3", failed=[1, 3])
    mineru = FakeEngine("mineru-vlm")
    result = _run_chain([ovis, mineru, eng.ManualEngine()], pdf, range(5), tmp_path / "w")
    assert mineru.calls == [[1, 3]]
    assert {b: o.engine for b, o in result.pages.items()} == {
        0: "ovisocr3",
        1: "mineru-vlm",
        2: "ovisocr3",
        3: "mineru-vlm",
        4: "ovisocr3",
    }


def test_auth_failure_hands_pages_to_paddle_with_key_notice(tmp_path, monkeypatch):
    eng = _eng()
    monkeypatch.setenv("MINERU_API_KEY", SENTINEL)
    pdf = make_pdf(tmp_path / "a.pdf", 3, "a")
    ovis = FakeEngine("ovisocr3", failed=[1])
    mineru = FakeEngine("mineru-vlm", status="auth_failed", token_env="MINERU_API_KEY")
    paddle = FakeEngine("paddleocr-vl-1.6", token_env="PADDLE_OCR_TOKEN")
    result = _run_chain([ovis, mineru, paddle, eng.ManualEngine()], pdf, range(3), tmp_path / "w")
    assert mineru.calls == [[1]]
    assert paddle.calls == [[1]]
    text = " ".join(result.notices)
    assert "MINERU_API_KEY" in text and "更换密钥" in text
    assert SENTINEL not in text and SENTINEL not in repr(result)
    assert result.pages[1].engine == "paddleocr-vl-1.6"


def test_all_engines_failing_gives_manual_pages(tmp_path):
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 3, "a")
    ovis = FakeEngine("ovisocr3", failed=[0])
    mineru = FakeEngine("mineru-vlm", status="error")
    paddle = FakeEngine("paddleocr-vl-1.6", status="error")
    result = _run_chain([ovis, mineru, paddle, eng.ManualEngine()], pdf, range(3), tmp_path / "w")
    assert paddle.calls == [[0]]
    assert result.manual_pages == [0]
    # The state name of a page no engine could repair is "needs_review" (待处理), not "manual".
    assert result.pages[0].engine == "manual" and result.pages[0].status == "needs_review"
    assert result.pages[0].record["elements"] == []


def test_status_failed_indexes_are_authoritative(tmp_path):
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 4, "a")
    ovis = FakeEngine("ovisocr3", failed=[2], elements_on_failed=True)
    mineru = FakeEngine("mineru-vlm")
    _run_chain([ovis, mineru, eng.ManualEngine()], pdf, range(4), tmp_path / "w")
    assert mineru.calls == [[2]]


# --- merge, archive and server-side gate ----------------------------


def test_merged_v2_document_passes_gate_with_vendor_archive(tmp_path):
    eng = _eng()
    from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate

    pdf = make_pdf(tmp_path / "a.pdf", 3, "a")
    ovis = FakeEngine("ovisocr3", failed=[1])
    mineru = FakeEngine("mineru-vlm")
    result = _run_chain([ovis, mineru, eng.ManualEngine()], pdf, range(3), tmp_path / "w")
    doc = eng.build_document(result.pages, page_count=3, engine_version="ovisocr3:fake")
    assert doc["schema"] == "ocr_pages" and doc["version"] == 2 and doc["engine"] == "ovisocr"
    replaced = doc["pages"][1]
    assert replaced["engine"] == "mineru-vlm"
    assert replaced["vendor_raw"] == "raw/vendor/p0001.mineru-vlm.json"
    assert isinstance(replaced["audit"]["retries"], int)
    assert len(replaced["audit"]["replaced_text_sha256"]) == 64
    entry = tmp_path / "entry"
    eng.write_vendor_payloads(entry, result.archive)
    assert (entry / "raw/vendor/p0001.ovisocr3.json").is_file()
    assert (entry / "raw/vendor/p0001.mineru-vlm.json").is_file()
    report = ConsistencyGate(strict=True).check(doc, page_count=3, entry_dir=entry)
    assert report.ok, [i.to_dict() for i in report.issues]


def test_server_side_gate_validates_and_never_reruns(tmp_path):
    eng = _eng()
    doc = {
        "schema": "ocr_pages",
        "version": 2,
        "engine": "ovisocr",
        "pages": [
            {
                "page_index": 0,
                "source": "ocr",
                "engine": "bogus-engine",
                "elements": [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 10, 10]}],
                "vendor_raw": "raw/vendor/p0000.bogus-engine.json",
            }
        ],
    }
    fake = FakeEngine("ovisocr3")
    issues = eng.validate_server_side(doc, page_count=1, entry_dir=tmp_path / "entry")
    assert issues and any("page_engine" in s for s in issues)
    assert fake.calls == []


# --- splitting, cloud engines and offsets ---------------------------


def test_ovis_split_respects_the_per_call_cap(tmp_path):
    import pypdfium2

    eng = _eng()
    src = make_pdf(tmp_path / "big.pdf", 130, "A")
    parts = eng.split_pdf(src, tmp_path / "parts", max_pages=60)
    assert [len(p.page_map) for p in parts] == [60, 60, 10]
    assert [b for p in parts for b in p.page_map] == list(range(130))
    doc = pypdfium2.PdfDocument(str(parts[1].path))
    assert len(doc) == 60
    assert "page 60" in doc[0].get_textpage().get_text_range()


def test_paddle_split_200_pages_with_offsets(tmp_path, monkeypatch):
    eng = _eng()
    monkeypatch.setenv("PADDLE_OCR_TOKEN", SENTINEL)
    src = make_pdf(tmp_path / "big.pdf", 450, "A")
    transport = FakeTransport()
    engine = eng.paddle_engine(transport)
    result = engine.run(src, list(range(450)), tmp_path / "out")
    assert result.status == "ok"
    assert [n for n, _ in transport.calls] == [200, 200, 50]
    assert set(result.pages) == set(range(450))
    assert result.pages[200].record["page_index"] == 200
    assert result.pages[449].engine == "paddleocr-vl-1.6"


def test_missing_key_is_unavailable_and_makes_no_network_call(tmp_path, monkeypatch):
    eng = _eng()
    monkeypatch.delenv("MINERU_API_KEY", raising=False)

    def no_socket(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "socket", no_socket)
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    transport = FakeTransport()
    result = eng.mineru_engine(transport).run(pdf, [0, 1], tmp_path / "out")
    assert result.status == "unavailable"
    assert transport.calls == []
    assert "MINERU_API_KEY" in (result.notice or "")


# --- Modal subprocess boundary ---------------


def test_modal_engine_argv_and_out_contract(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 5, "a")
    captured: dict = {"fields": None, "sha": None, "book": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            captured["fields"] = dict(fields)
            assert len(files) == 1
            book_sha = hashlib.sha256(files[0]).hexdigest()
            captured["sha"] = book_sha
            captured["book"] = _book_payload(book_sha, 5)
            return 202, {
                "job_id": "job-b12",
                "estimate_usd": 0.12,
                "worst_case_usd": 0.24,
                "books": [{"sha256": book_sha, "page_count": 5}],
            }
        if method == "GET" and path == "/v1/jobs/job-b12":
            return 200, _job_envelope(
                "job-b12",
                "succeeded",
                [{"sha256": captured["sha"], "state": "done", "failed_page_indexes": []}],
            )
        if method == "GET" and path == f"/v1/jobs/job-b12/books/{captured['sha']}":
            return 200, captured["book"]
        if method == "DELETE" and path == "/v1/jobs/job-b12":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b12")
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=60,
            poll_s=0.01,
        )
        result = eng.ModalOvisEngine(cfg).run(pdf, list(range(5)), tmp_path / "out")

    assert result.status == "ok"
    assert sorted(result.pages) == [0, 1, 2, 3, 4]
    assert all(o.engine == "ovisocr3" for o in result.pages.values())
    assert "raw/vendor/p0000.ovisocr3.json" in result.archive
    fields = captured["fields"]
    assert fields is not None
    assert fields["max_usd"] == "0.5"
    assert fields["max_usd_worst"] == "1.0"
    assert fields["max_pages_per_call"] == "60"
    assert fields["max_containers"] == "2"
    assert fields["timeout_s"] == "60"
    assert bool(fields.get("client_job_id"))
    assert SENTINEL not in json.dumps(fields)


def test_partial_exit4_reports_failed_pages_from_status_json(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 5, "a")
    state: dict = {"sha": None, "book": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["sha"] = book_sha
            state["book"] = _book_payload(book_sha, 5, failed=[1])
            return 202, {
                "job_id": "job-b13",
                "estimate_usd": 0.12,
                "worst_case_usd": 0.24,
                "books": [{"sha256": book_sha, "page_count": 5}],
            }
        if method == "GET" and path == "/v1/jobs/job-b13":
            return 200, _job_envelope(
                "job-b13",
                "partial",
                [{"sha256": state["sha"], "state": "done", "failed_page_indexes": [1]}],
            )
        if method == "GET" and path == f"/v1/jobs/job-b13/books/{state['sha']}":
            return 200, state["book"]
        if method == "DELETE" and path == "/v1/jobs/job-b13":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b13")
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=60,
            poll_s=0.01,
        )
        result = eng.ModalOvisEngine(cfg).run(pdf, list(range(5)), tmp_path / "out")

    assert result.status == "partial"
    assert result.failed_pages == [1]
    assert result.pages[1].status == "failed"


def test_cost_refused_writes_nothing_and_falls_back_with_alert(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 5, "a")
    out = tmp_path / "out"
    mineru = FakeEngine("mineru-vlm")

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 422, {
                "error": {"code": "cost_refused", "message": "exceeds max_usd", "retryable": True},
                "estimate_usd": 0.9,
                "worst_case_usd": 1.8,
            }
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b14")
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=60,
            poll_s=0.01,
        )
        result = _run_chain(
            [eng.ModalOvisEngine(cfg), mineru, eng.ManualEngine()], pdf, range(5), tmp_path / "w"
        )

    assert not out.exists() or not any(out.iterdir())
    assert mineru.calls == [[0, 1, 2, 3, 4]]
    assert any("cost_refused" in a for a in result.alerts)


def test_timeout_is_an_error_and_is_bounded(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    state: dict = {"sha": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["sha"] = book_sha
            return 202, {
                "job_id": "job-b15",
                "estimate_usd": 0.1,
                "worst_case_usd": 0.2,
                "books": [{"sha256": book_sha, "page_count": 2}],
            }
        if method == "GET" and path == "/v1/jobs/job-b15":
            return 200, _job_envelope(
                "job-b15", "running", [{"sha256": state["sha"], "state": "pending"}]
            )
        if method == "DELETE" and path == "/v1/jobs/job-b15":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b15")
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=1,
            poll_s=0.05,
        )
        started = time.monotonic()
        result = eng.ModalOvisEngine(cfg).run(pdf, [0, 1], tmp_path / "out")

    assert result.status == "timeout"
    assert time.monotonic() - started < 20


def test_nonzero_exit_is_error_with_the_code(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    eng = _eng()
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")

    def handle_500(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            return 500, {"error": {"code": "internal_error", "message": "boom", "retryable": False}}
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_500) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b16")
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=60,
            poll_s=0.01,
        )
        result = eng.ModalOvisEngine(cfg).run(pdf, [0, 1], tmp_path / "out")

    assert result.status == "error"
    assert "500" in (result.error or "")
    assert "internal_error" in (result.error or "")

    state: dict = {"sha": None}

    def handle_failed(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["sha"] = book_sha
            return 202, {
                "job_id": "job-b16-fail",
                "estimate_usd": 0.1,
                "worst_case_usd": 0.2,
                "books": [{"sha256": book_sha, "page_count": 2}],
            }
        if method == "GET" and path == "/v1/jobs/job-b16-fail":
            return 200, _job_envelope(
                "job-b16-fail",
                "failed",
                [{"sha256": state["sha"], "state": "failed"}],
                failures=[{"sha256": state["sha"], "stage": "ocr", "error": "oom"}],
            )
        if method == "DELETE" and path == "/v1/jobs/job-b16-fail":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle_failed) as srv2:
        monkeypatch.setenv("GRADUS_OCR_URL", srv2.url)
        result2 = eng.ModalOvisEngine(cfg).run(pdf, [0, 1], tmp_path / "out2")

    assert result2.status == "error"
    assert "failed" in (result2.error or "")


def test_no_secret_value_in_outputs_logs_or_state(tmp_path, monkeypatch, capsys, caplog):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    eng = _eng()
    monkeypatch.setenv("GRADUS_OCR_TOKEN", SENTINEL)
    monkeypatch.setenv("MINERU_API_KEY", SENTINEL)
    monkeypatch.setenv("PADDLE_OCR_TOKEN", SENTINEL)
    pdf = make_pdf(tmp_path / "a.pdf", 3, "a")
    work = tmp_path / "w"
    state: dict = {"sha": None, "book": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["sha"] = book_sha
            state["book"] = _book_payload(book_sha, 3, failed=[1])
            return 202, {
                "job_id": "job-b17",
                "estimate_usd": 0.1,
                "worst_case_usd": 0.2,
                "books": [{"sha256": book_sha, "page_count": 3}],
            }
        if method == "GET" and path == "/v1/jobs/job-b17":
            return 200, _job_envelope(
                "job-b17",
                "partial",
                [{"sha256": state["sha"], "state": "done", "failed_page_indexes": [1]}],
            )
        if method == "GET" and path == f"/v1/jobs/job-b17/books/{state['sha']}":
            return 200, state["book"]
        if method == "DELETE" and path == "/v1/jobs/job-b17":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=60,
            poll_s=0.01,
        )
        engines = [
            eng.ModalOvisEngine(cfg),
            eng.mineru_engine(FakeTransport(status="auth_failed")),
            eng.paddle_engine(FakeTransport(status="error")),
            eng.ManualEngine(),
        ]
        result = _run_chain(engines, pdf, range(3), work)

    captured = capsys.readouterr()
    assert SENTINEL not in captured.out + captured.err
    assert SENTINEL not in caplog.text
    assert SENTINEL not in repr(result)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert SENTINEL.encode() not in path.read_bytes(), path.name


# --- dedupe, translations and kb_plan -------------------------------


def test_duplicate_within_a_kb_only_appends_the_upload_ref(tmp_path):
    dedupe = _mod(f"{PKG}.dedupe")
    sha = "a" * 64
    ref1 = {"kb": "KB-101", "file_id": "f1", "filename": "a.pdf"}
    ref2 = {"kb": "KB-002", "file_id": "f2", "filename": "copy.pdf"}
    docs = [{"raw_name": "a.pdf", "sha256": sha, "upload_refs": [ref1]}]
    assert dedupe.find_in_kb(docs, sha)["raw_name"] == "a.pdf"
    assert dedupe.register_duplicate(docs, sha, ref2) is True
    assert dedupe.register_duplicate(docs, sha, ref2) is False
    assert [r["file_id"] for r in docs[0]["upload_refs"]] == ["f1", "f2"]
    assert dedupe.find_in_kb(docs, "b" * 64) is None


def test_translation_split_reuses_kb_plan_split(tmp_path, monkeypatch):
    kb_plan = _mod("scripts.migrate.kb_plan")
    translations = _mod(f"{PKG}.translations")
    orig_sha, trans_sha = "1" * 64, "2" * 64
    signatures = {orig_sha: (3, 10, "lead text"), trans_sha: (3, 300, "lead text")}
    monkeypatch.setattr(kb_plan, "_pdf_signature", lambda path: signatures[path.name.split(".")[0]])
    calls = []
    real = kb_plan._split_translations

    def spy(docs, source_root):
        calls.append(len(docs))
        return real(docs, source_root)

    monkeypatch.setattr(kb_plan, "_split_translations", spy)
    docs = [
        {
            "raw_name": "orig.pdf",
            "sha256": orig_sha,
            "kind": "pdf",
            "source_path": f"{orig_sha}.pdf",
            "upload_refs": [{"kb": "KB-101", "file_id": "o", "filename": "orig.pdf"}],
        },
        {
            "raw_name": "trans.pdf",
            "sha256": trans_sha,
            "kind": "pdf",
            "source_path": f"{trans_sha}.pdf",
            "upload_refs": [{"kb": "KB-101", "file_id": "t", "filename": "trans.compare.pdf"}],
        },
    ]
    kept, dropped, _lonely = translations.split_translations(docs, tmp_path)
    assert [d["raw_name"] for d in kept] == ["orig.pdf"]
    assert len(dropped) == 1
    dropped_doc, original, reason = dropped[0]
    assert dropped_doc["raw_name"] == "trans.pdf" and original["raw_name"] == "orig.pdf"
    assert reason == kb_plan.TRANSLATION_REASON
    assert calls == [2]


def test_plan_update_is_pure_deterministic_and_clears_unexpected_raw(tmp_path):
    plan_update = _mod(f"{PKG}.plan_update")
    build_kbs = _mod("scripts.migrate.build_kbs")
    plan = {
        "schema": "kb_plan",
        "version": 1,
        "kbs": {
            "kb1": {
                "documents": [
                    {
                        "raw_name": "a.pdf",
                        "sha256": "1" * 64,
                        "kind": "pdf",
                        "source_path": "a.pdf",
                        "tags": [],
                        "discipline": "",
                        "source_kind": "book",
                        "upload_refs": [],
                    }
                ]
            }
        },
    }
    before = json.dumps(plan, sort_keys=True)
    new_doc = {
        "raw_name": "b.pdf",
        "sha256": "2" * 64,
        "kind": "pdf",
        "source_path": "b.pdf",
        "tags": [],
        "discipline": "",
        "source_kind": "book",
        "upload_refs": [{"kb": "KB-101", "file_id": "f", "filename": "b.pdf"}],
    }
    updated = plan_update.append_documents(plan, "kb1", [new_doc])
    assert json.dumps(plan, sort_keys=True) == before
    names = [d["raw_name"] for d in updated["kbs"]["kb1"]["documents"]]
    assert names == ["a.pdf", "b.pdf"]
    with pytest.raises(ValueError):
        plan_update.append_documents(updated, "kb1", [new_doc])
    p1, p2 = tmp_path / "p1.json", tmp_path / "p2.json"
    plan_update.write_plan(p1, updated)
    plan_update.write_plan(p2, updated)
    assert p1.read_bytes() == p2.read_bytes()
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.pdf").write_bytes(b"x")
    (raw / "b.pdf").write_bytes(b"y")
    docs = updated["kbs"]["kb1"]["documents"]
    assert build_kbs._unexpected_raw(raw, docs) == []
    (raw / "stray.pdf").write_bytes(b"z")
    assert build_kbs._unexpected_raw(raw, docs) == ["stray.pdf"]


# --- ingest chain -----------------------------------


def _job(tmp_path: Path, **over):
    ingest = _mod(f"{PKG}.ingest")
    base = tmp_path / "kbs"
    fields = dict(
        kb_id="kb1",
        kb_base=base,
        raw_name="a.pdf",
        sha256="1" * 64,
        source_pdf=tmp_path / "a.pdf",
        ocr_pages_path=tmp_path / "ocr_pages.json",
        tags=["教材"],
        discipline="",
        source_kind="book",
        upload_refs=[{"kb": "KB-101", "file_id": "f", "filename": "a.pdf"}],
    )
    fields.update(over)
    return ingest.IngestJob(**fields)


def test_ingest_order_and_doc_meta_only_after_the_doc_exists(tmp_path):
    ingest = _mod(f"{PKG}.ingest")
    order: list[str] = []

    def rec(name):
        def step(job):
            order.append(name)

        return step

    steps = ingest.StepSet(
        import_cache=rec("import_cache"),
        assemble=rec("assemble"),
        add_documents=rec("add_documents"),
        write_doc_meta=rec("write_doc_meta"),
        write_manifest=rec("write_manifest"),
    )
    job = _job(tmp_path)
    ingest.ingest_document(job, steps)
    assert order == STEP_ORDER

    job2 = _job(tmp_path, kb_id="kb2", raw_name="b.pdf")
    raw_dir = job2.kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "b.pdf").write_bytes(b"x")

    def failing_add(job):
        raise RuntimeError("index failed")

    steps2 = ingest.StepSet(
        import_cache=rec("import_cache"),
        assemble=rec("assemble"),
        add_documents=failing_add,
        write_doc_meta=ingest.write_doc_meta,
        write_manifest=rec("write_manifest"),
    )
    with pytest.raises(RuntimeError):
        ingest.ingest_document(job2, steps2)
    assert not (job2.kb_dir / "doc_meta.json").exists()


def test_manifest_records_upstream_and_keeps_existing_keys(tmp_path):
    manifest = _mod(f"{PKG}.manifest")
    entry = tmp_path / "entry"
    entry.mkdir()
    old = {"import_kind": "ocr_pages", "source_sha256": "1" * 64, "signature": "abc123"}
    (entry / "manifest.json").write_text(json.dumps(old), encoding="utf-8")
    upstream = {
        "dt_commit": "fac3baeb39759fabe482650f98fb6f062e97d71c",
        "ocr_serving_commit": "e2ca22f",
        "model_revision": "17f255e2c8ae6d18d5d5edb0a474bd4ed39aef90",
        "engines": {"ovisocr3": "ovisocr3:fake", "mineru-vlm": "mineru-v4-vlm"},
    }
    merged = manifest.add_upstream(entry, upstream)
    on_disk = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
    for key, value in old.items():
        assert on_disk[key] == value and merged[key] == value
    assert on_disk["upstream"] == upstream
    with pytest.raises(ValueError):
        manifest.add_upstream(entry, {"dt_commit": "fac3baeb39759fabe482650f98fb6f062e97d71c"})


def test_import_copies_the_vendor_archive_and_the_gate_passes(tmp_path):
    from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate

    import_ocr_cache = _mod("scripts.import_ocr_cache")
    import pypdfium2

    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    book = tmp_path / "book"
    (book / "raw" / "vendor").mkdir(parents=True)
    (book / "raw" / "vendor" / "p0000.ovisocr3.json").write_text(
        json.dumps({"engine": "ovisocr3", "meta": {}, "response": {}}), encoding="utf-8"
    )
    doc = {
        "schema": "ocr_pages",
        "version": 2,
        "engine": "ovisocr",
        "engine_version": "ovisocr3:fake",
        "pages": [
            {
                "page_index": 0,
                "source": "ocr",
                "engine": "ovisocr3",
                "elements": [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 500, 500]}],
                "vendor_raw": "raw/vendor/p0000.ovisocr3.json",
            }
        ],
    }
    (book / "ocr_pages.json").write_text(json.dumps(doc), encoding="utf-8")
    cache_root = tmp_path / "cache"
    import_ocr_cache._import_one(pdf, book / "ocr_pages.json", cache_root, engine="ovisocr")
    manifests = list(cache_root.rglob("manifest.json"))
    assert len(manifests) == 1
    entry = manifests[0].parent
    assert (entry / "raw/vendor/p0000.ovisocr3.json").is_file()
    stored = json.loads((entry / "ocr_pages.json").read_text(encoding="utf-8"))
    assert (
        ConsistencyGate(strict=True)
        .check(stored, page_count=len(pypdfium2.PdfDocument(str(pdf))), entry_dir=entry)
        .ok
    )


# --- batch runner integration ---------------------------------------


def _file(file_id, kb, sha, name, path, refs=()):
    return SimpleNamespace(
        file_id=file_id,
        kb_name=kb,
        sha256=sha,
        name=name,
        staged_path=str(path),
        upload_refs=list(refs),
    )


def test_runner_ocrs_each_unique_sha_once_and_ingests_per_kb(tmp_path):
    eng = _eng()
    ingest = _mod(f"{PKG}.ingest")
    runner_mod = _mod(f"{PKG}.runner")
    a = make_pdf(tmp_path / "a.pdf", 2, "a")
    b = make_pdf(tmp_path / "b.pdf", 2, "b")
    sha_a = hashlib.sha256(a.read_bytes()).hexdigest()
    sha_b = hashlib.sha256(b.read_bytes()).hexdigest()
    ovis = FakeEngine("ovisocr3")
    added: list[tuple[str, str]] = []
    steps = ingest.StepSet(
        import_cache=lambda job: None,
        assemble=lambda job: None,
        add_documents=lambda job: added.append((job.kb_id, job.sha256)),
        write_doc_meta=lambda job: None,
        write_manifest=lambda job: None,
    )
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
    )
    files = [
        _file("f1", "kb1", sha_a, "a.pdf", a, [{"file_id": "x1"}]),
        _file("f2", "kb2", sha_a, "a.pdf", a, [{"file_id": "x2"}]),
        _file("f3", "kb1", sha_b, "b.pdf", b),
    ]
    outcome = runner.run_batch(files)
    assert outcome == {"f1": None, "f2": None, "f3": None}
    assert len(ovis.calls) == 2
    assert sorted(added) == sorted([("kb1", sha_a), ("kb2", sha_a), ("kb1", sha_b)])


def test_all_engines_failing_ingests_with_gaps_marked_needs_review(tmp_path):
    # A file whose pages failed every engine is ingested with gaps, not rejected.
    # Every page is marked needs_review; the StepSet runs; the file outcome is success (None).
    eng = _eng()
    ingest = _mod(f"{PKG}.ingest")
    runner_mod = _mod(f"{PKG}.runner")
    review = _mod(f"{PKG}.review")
    a = make_pdf(tmp_path / "a.pdf", 2, "a")
    sha_a = hashlib.sha256(a.read_bytes()).hexdigest()
    added: list[str] = []
    steps = ingest.StepSet(
        import_cache=lambda job: None,
        assemble=lambda job: None,
        add_documents=lambda job: added.append(job.sha256),
        write_doc_meta=lambda job: None,
        write_manifest=lambda job: None,
    )
    store = review.ReviewStore(tmp_path / "review.json", clock=_Clock(0.0))
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", status="error"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
    )
    outcome = runner.run_batch([_file("f1", "kb1", sha_a, "a.pdf", a)])
    assert outcome == {"f1": None}
    assert added == [sha_a]
    rows = store.files("kb1")
    assert [[(p["page"], p["state"]) for p in r["pages"]] for r in rows] == [
        [(0, "needs_review"), (1, "needs_review")]
    ]


# --- key expiry and auth state -------------------------------------------------
# Registry: ``<settings_dir>/ocr_credentials.json`` (location decided at wiring; the gate passes a tmp path).
# Stores credential NAME, expiry date, last auth failure and state only. Never a secret value.


class DayClock:
    """Simulated clock at 12:00 UTC of a given day."""

    def __init__(self, day):
        from datetime import datetime, timezone

        self.t = datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc).timestamp()

    def now(self):
        return self.t

    def advance_days(self, n):
        self.t += 86400 * n


def _registry(tmp_path, clock, sub="cred.json"):
    cred = _mod(f"{PKG}.credentials")
    return cred.CredentialRegistry(tmp_path / sub, clock=clock)


def test_expiry_states_at_simulated_days(tmp_path):
    from datetime import date, timedelta

    base = date(2026, 11, 12)
    clock = DayClock(base)
    reg = _registry(tmp_path, clock)
    expected = {8: "ok", 7: "expiring", 1: "expiring", 0: "expiring", -1: "expired"}
    for days, state in expected.items():
        reg.set_expiry("MINERU_API_KEY", base + timedelta(days=days))
        row = reg.status("MINERU_API_KEY")
        assert row["days_left"] == days, (days, row)
        assert row["state"] == state, (days, row)


def test_auth_failure_marks_needs_replacement_and_switches_to_paddle(tmp_path, monkeypatch):
    from datetime import date, timedelta

    eng = _eng()
    monkeypatch.setenv("MINERU_API_KEY", SENTINEL)
    monkeypatch.setenv("PADDLE_OCR_TOKEN", SENTINEL)
    clock = DayClock(date(2026, 11, 12))
    reg = _registry(tmp_path, clock)
    reg.set_expiry("MINERU_API_KEY", date(2026, 12, 30))
    reg.set_expiry("PADDLE_OCR_TOKEN", date(2026, 12, 30))
    mineru_t, paddle_t = FakeTransport(status="auth_failed"), FakeTransport()
    engines = [
        eng.mineru_engine(mineru_t, credentials=reg),
        eng.paddle_engine(paddle_t, credentials=reg),
        eng.ManualEngine(),
    ]
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    result = eng.run_chain(engines, pdf, [0, 1], tmp_path / "w")
    assert result.pages[0].engine == "paddleocr-vl-1.6"
    row = reg.status("MINERU_API_KEY")
    assert row["state"] == "needs_replacement" and row["last_auth_failure"]
    assert reg.status("PADDLE_OCR_TOKEN")["state"] == "ok"
    # needs_replacement: MinerU is skipped on the next batch until the key is replaced
    clock.advance_days(1)
    eng.run_chain(
        [eng.mineru_engine(mineru_t, credentials=reg), eng.ManualEngine()],
        pdf,
        [0, 1],
        tmp_path / "w2",
    )
    assert len(mineru_t.calls) == 1
    reg.mark_replaced("MINERU_API_KEY")
    assert reg.status("MINERU_API_KEY")["state"] in ("ok", "expiring")


def test_expired_key_is_not_called_and_expiring_key_still_runs(tmp_path, monkeypatch):
    from datetime import date, timedelta

    eng = _eng()
    monkeypatch.setenv("MINERU_API_KEY", SENTINEL)
    clock = DayClock(date(2026, 11, 12))
    reg = _registry(tmp_path, clock)
    reg.set_expiry("MINERU_API_KEY", date(2026, 11, 11))
    expired_t = FakeTransport()
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    result = eng.mineru_engine(expired_t, credentials=reg).run(pdf, [0], tmp_path / "out")
    assert result.status == "unavailable"
    assert "过期" in (result.notice or "")
    assert expired_t.calls == []
    reg.set_expiry("MINERU_API_KEY", date(2026, 11, 12) + timedelta(days=3))
    ok_t = FakeTransport()
    result2 = eng.mineru_engine(ok_t, credentials=reg).run(pdf, [0], tmp_path / "out2")
    assert result2.status == "ok" and len(ok_t.calls) == 1


def test_daily_warning_once_per_credential_per_day(tmp_path, caplog):
    from datetime import date, timedelta
    import logging

    clock = DayClock(date(2026, 11, 12))
    reg = _registry(tmp_path, clock)
    reg.set_expiry("MINERU_API_KEY", date(2026, 11, 15))
    reg.set_expiry("PADDLE_OCR_TOKEN", date(2026, 11, 10))
    caplog.set_level(logging.WARNING)

    def warned():
        return [
            r
            for r in caplog.records
            if r.levelno == logging.WARNING and r.name.endswith("credentials")
        ]

    reg.daily_check()
    assert len(warned()) == 2
    reg.daily_check()
    assert len(warned()) == 2
    clock.advance_days(1)
    reg.daily_check()
    assert len(warned()) == 4


def test_status_api_has_no_secret_fields(tmp_path, monkeypatch):
    from datetime import date
    import re

    router_mod = _mod("deeptutor.api.routers.ocr_credentials")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MINERU_API_KEY", SENTINEL)
    clock = DayClock(date(2026, 11, 12))
    reg = _registry(tmp_path, clock)
    reg.set_expiry("MINERU_API_KEY", date(2026, 11, 19))
    monkeypatch.setattr(
        router_mod.OcrCredentialsRouter, "get_credential_registry", staticmethod(lambda: reg)
    )
    app = FastAPI()
    app.include_router(router_mod.router)
    body = TestClient(app).get("/ocr-credentials")
    assert body.status_code == 200
    text = body.text
    assert SENTINEL not in text
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", text)
    rows = body.json()["credentials"]
    assert rows and all(
        set(row) == {"name", "expiry", "days_left", "state", "last_auth_failure", "source"}
        for row in rows
    )
    assert all(row["source"] in {"settings", "env", "missing"} for row in rows)
    assert {row["name"] for row in rows} >= {"MINERU_API_KEY", "PADDLE_OCR_TOKEN"}


def test_registry_persists_and_rejects_unknown_names(tmp_path):
    from datetime import date

    clock = DayClock(date(2026, 11, 12))
    reg = _registry(tmp_path, clock)
    reg.set_expiry("PADDLE_OCR_TOKEN", date(2026, 11, 30))
    reg.record_auth_failure("PADDLE_OCR_TOKEN")
    before = reg.status("PADDLE_OCR_TOKEN")
    again = _registry(tmp_path, clock)
    assert again.status("PADDLE_OCR_TOKEN") == before
    assert before["state"] == "needs_replacement"
    with pytest.raises(ValueError):
        again.set_expiry("OPENAI_API_KEY", date(2026, 11, 30))
    with pytest.raises(ValueError):
        again.record_auth_failure("sk-" + "x" * 40)
    assert SENTINEL.encode() not in (tmp_path / "cred.json").read_bytes()


# --- partial ingest with gaps, OCR once and raw placement, spend ----
# Call surface: ingest.place_raw_file, review.ReviewStore,
# runner.IncrementalBatchRunner(review=...).run_retries, router ocr_review, spend.SpendLedger,
# engines.ModalOvisEngine(config, ledger=...).run_many. Each new test fails with pytest.fail until implemented.


class _Clock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def now(self):
        return self.t


def _r2_kb_manager(tmp_path: Path, monkeypatch, kb_router_mod):
    # Same KB access seam as the batch queue tests: kb1 is registered and accessible; kb-missing is not.
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    kb1_dir = manager.base_dir / "kb1"
    (kb1_dir / "raw").mkdir(parents=True, exist_ok=True)
    manager.config.setdefault("knowledge_bases", {})["kb1"] = {
        "path": "kb1",
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()
    (kb1_dir / "metadata.json").write_text(
        json.dumps({"rag_provider": "library_search", "needs_reindex": False}), encoding="utf-8"
    )
    monkeypatch.setattr(kb_router_mod, "get_kb_manager", lambda: manager)
    return manager


def _r2_steps(ingest, add=None):
    return ingest.StepSet(
        import_cache=lambda job: None,
        assemble=lambda job: None,
        add_documents=add or (lambda job: None),
        write_doc_meta=lambda job: None,
        write_manifest=lambda job: None,
    )


def _r2_all_fail_engines(eng):
    return [
        FakeEngine("ovisocr3", failed=[1]),
        FakeEngine("mineru-vlm", status="error"),
        FakeEngine("paddleocr-vl-1.6", status="error"),
        eng.ManualEngine(),
    ]


def test_file_with_unrecoverable_pages_is_ingested_with_gaps(tmp_path):
    # Page 1 failed every engine. The file is ingested; page 1 is kept as an empty
    # manual page (page count unchanged) and is listed for review as needs_review.
    eng = _eng()
    ingest = _mod(f"{PKG}.ingest")
    runner_mod = _mod(f"{PKG}.runner")
    review = _mod(f"{PKG}.review")
    a = make_pdf(tmp_path / "a.pdf", 3, "a")
    sha_a = hashlib.sha256(a.read_bytes()).hexdigest()
    added: list[str] = []
    store = review.ReviewStore(tmp_path / "review.json", clock=_Clock(0.0))
    runner = runner_mod.IncrementalBatchRunner(
        _r2_all_fail_engines(eng),
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=_r2_steps(ingest, add=lambda job: added.append(job.sha256)),
        review=store,
    )
    assert runner.run_batch([_file("f1", "kb1", sha_a, "a.pdf", a)]) == {"f1": None}
    assert added == [sha_a]
    doc = json.loads(
        (tmp_path / "work" / sha_a[:16] / "ocr_pages.json").read_text(encoding="utf-8")
    )
    assert len(doc["pages"]) == 3
    assert doc["pages"][1]["engine"] == "manual" and doc["pages"][1]["elements"] == []
    assert doc["pages"][0]["engine"] == "ovisocr3" and doc["pages"][2]["engine"] == "ovisocr3"
    rows = store.files("kb1")
    assert [(r["file_id"], [(p["page"], p["state"]) for p in r["pages"]]) for r in rows] == [
        ("f1", [(1, "needs_review")]),
    ]
    assert store.files("kb2") == []


def test_review_api_lists_and_applies_the_three_actions(tmp_path, monkeypatch):
    # Review actions: accept_empty (terminal), retry (pending, re-OCR later), replace (pending, no OCR).
    review = _mod(f"{PKG}.review")
    router_mod = _mod("deeptutor.api.routers.ocr_review")
    kb_router_mod = _mod("deeptutor.api.routers.knowledge")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _r2_kb_manager(tmp_path, monkeypatch, kb_router_mod)
    store = review.ReviewStore(tmp_path / "review.json", clock=_Clock(0.0))
    store.add_gaps("kb1", "f1", "1" * 64, "a.pdf", str(tmp_path / "a.pdf"), [1])
    store.add_gaps("kb1", "f2", "2" * 64, "b.pdf", str(tmp_path / "b.pdf"), [0])
    store.add_gaps("kb1", "f3", "3" * 64, "c.pdf", str(tmp_path / "c.pdf"), [2])
    monkeypatch.setattr(router_mod, "get_review_store", lambda: store)
    app = FastAPI()
    app.include_router(router_mod.router)
    client = TestClient(app)

    def page_url(file_id, page, kb="kb1"):
        return f"/knowledge-bases/{kb}/ocr-review/{file_id}/pages/{page}"

    def listed_states():
        body = client.get("/knowledge-bases/kb1/ocr-review")
        assert body.status_code == 200
        return {f["file_id"]: [p["state"] for p in f["pages"]] for f in body.json()["files"]}

    assert listed_states() == {
        "f1": ["needs_review"],
        "f2": ["needs_review"],
        "f3": ["needs_review"],
    }
    r = client.post(page_url("f1", 1), json={"action": "accept_empty"})
    assert r.status_code == 200 and r.json()["state"] == "accepted_empty"
    r = client.post(page_url("f2", 0), json={"action": "retry"})
    assert r.status_code == 200 and r.json()["state"] == "retry_queued"
    r = client.post(page_url("f3", 2), json={"action": "replace"})
    assert r.status_code == 200 and r.json()["state"] == "awaiting_replacement"
    assert listed_states() == {"f2": ["retry_queued"], "f3": ["awaiting_replacement"]}
    # refusals: invalid action 400 (checked first); wrong state 409; unknown file or page or KB 404
    assert client.post(page_url("f3", 2), json={"action": "bogus"}).status_code == 400
    assert client.post(page_url("f2", 0), json={"action": "accept_empty"}).status_code == 409
    assert client.post(page_url("f1", 1), json={"action": "accept_empty"}).status_code == 409
    assert client.post(page_url("no-such", 0), json={"action": "retry"}).status_code == 404
    assert client.post(page_url("f3", 9), json={"action": "retry"}).status_code == 404
    assert (
        client.post(page_url("f2", 0, kb="kb-missing"), json={"action": "retry"}).status_code == 404
    )


def test_retry_reocrs_only_the_gap_pages_and_resolves_them(tmp_path):
    # "Retry later": the next retry run sends only the gap page to the engines and
    # writes the repaired record back to the cached document; the review entry is resolved.
    eng = _eng()
    ingest = _mod(f"{PKG}.ingest")
    runner_mod = _mod(f"{PKG}.runner")
    review = _mod(f"{PKG}.review")
    a = make_pdf(tmp_path / "a.pdf", 3, "a")
    sha_a = hashlib.sha256(a.read_bytes()).hexdigest()
    store = review.ReviewStore(tmp_path / "review.json", clock=_Clock(0.0))
    steps = _r2_steps(ingest)
    first = runner_mod.IncrementalBatchRunner(
        _r2_all_fail_engines(eng),
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
    )
    assert first.run_batch([_file("f1", "kb1", sha_a, "a.pdf", a)]) == {"f1": None}
    store.act("kb1", "f1", 1, "retry")
    ovis_again = FakeEngine("ovisocr3")
    second = runner_mod.IncrementalBatchRunner(
        [ovis_again, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
    )
    assert second.run_retries("kb1") == {"f1": None}
    assert ovis_again.calls == [[1]]
    doc = json.loads(
        (tmp_path / "work" / sha_a[:16] / "ocr_pages.json").read_text(encoding="utf-8")
    )
    assert len(doc["pages"]) == 3
    assert doc["pages"][1]["engine"] == "ovisocr3" and doc["pages"][1]["elements"]
    assert store.files("kb1") == []


def test_same_pdf_for_two_kbs_is_ocrd_once_and_ingested_per_kb(tmp_path):
    # OCR once: one engine invocation per sha256, within a batch and across later batches (cache reuse).
    eng = _eng()
    ingest = _mod(f"{PKG}.ingest")
    runner_mod = _mod(f"{PKG}.runner")
    a = make_pdf(tmp_path / "a.pdf", 2, "a")
    sha_a = hashlib.sha256(a.read_bytes()).hexdigest()
    ovis = FakeEngine("ovisocr3")
    added: list[tuple[str, str]] = []
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=_r2_steps(ingest, add=lambda job: added.append((job.kb_id, job.sha256))),
    )
    outcome = runner.run_batch(
        [_file("f1", "kb1", sha_a, "a.pdf", a), _file("f2", "kb2", sha_a, "a.pdf", a)]
    )
    assert outcome == {"f1": None, "f2": None}
    assert len(ovis.calls) == 1
    assert runner.run_batch([_file("f3", "kb3", sha_a, "a.pdf", a)]) == {"f3": None}
    assert len(ovis.calls) == 1
    assert sorted(added) == sorted([("kb1", sha_a), ("kb2", sha_a), ("kb3", sha_a)])


def test_raw_file_is_hardlinked_on_the_same_filesystem(tmp_path):
    # Same content in several KBs shares one inode; deleting one KB's copy leaves the other intact.
    ingest = _mod(f"{PKG}.ingest")
    staged = make_pdf(tmp_path / "staged.pdf", 1, "h")
    raw1 = tmp_path / "kbs" / "kb1" / "raw" / "a.pdf"
    raw2 = tmp_path / "kbs" / "kb2" / "raw" / "a.pdf"
    raw1.parent.mkdir(parents=True)
    raw2.parent.mkdir(parents=True)
    assert ingest.place_raw_file(staged, raw1) == "hardlink"
    assert ingest.place_raw_file(staged, raw2) == "hardlink"
    assert raw1.stat().st_ino == raw2.stat().st_ino == staged.stat().st_ino
    assert raw1.stat().st_nlink == 3
    payload = raw2.read_bytes()
    staged.unlink()
    assert raw1.stat().st_nlink == 2 and raw2.stat().st_nlink == 2
    raw1.unlink()
    assert raw2.read_bytes() == payload
    assert raw2.stat().st_nlink == 1


def test_copy_fallback_on_exdev_and_never_overwrites(tmp_path, monkeypatch):
    ingest = _mod(f"{PKG}.ingest")
    src = make_pdf(tmp_path / "src.pdf", 1, "c")
    dst = tmp_path / "kbs" / "kb1" / "raw" / "a.pdf"
    dst.parent.mkdir(parents=True)

    def cross_device(*args, **kwargs):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", cross_device)
    assert ingest.place_raw_file(src, dst) == "copy"
    assert dst.read_bytes() == src.read_bytes()
    assert dst.stat().st_ino != src.stat().st_ino and dst.stat().st_nlink == 1
    monkeypatch.undo()
    before = dst.read_bytes()
    with pytest.raises(FileExistsError):
        ingest.place_raw_file(make_pdf(tmp_path / "other.pdf", 1, "o"), dst)
    assert dst.read_bytes() == before


def test_no_code_path_writes_an_existing_raw_file_in_place(tmp_path, monkeypatch):
    # Raw files are add/delete only. Guards on open(write), os.replace and os.rename refuse any
    # target under the KB raw dir that already exists. Ingest and a second batch (reindex) must pass.
    eng = _eng()
    ingest = _mod(f"{PKG}.ingest")
    runner_mod = _mod(f"{PKG}.runner")
    kb_raw = tmp_path / "kbs" / "kb1" / "raw"
    kb_raw.mkdir(parents=True)
    existing = make_pdf(kb_raw / "a.pdf", 1, "a")
    before_bytes, before_ino = existing.read_bytes(), existing.stat().st_ino
    raw_root = os.path.abspath(str(kb_raw)) + os.sep

    def guarded(target) -> bool:
        if not isinstance(target, (str, bytes, os.PathLike)):
            return False
        path = os.path.abspath(os.fsdecode(target))
        return path.startswith(raw_root) and os.path.exists(path)

    real_open, real_replace, real_rename = builtins.open, os.replace, os.rename

    def guarded_open(file, mode="r", *args, **kwargs):
        if isinstance(mode, str) and any(c in mode for c in "wax+") and guarded(file):
            raise AssertionError(f"in-place write to an existing raw file: {file}")
        return real_open(file, mode, *args, **kwargs)

    def guarded_replace(src, dst, *args, **kwargs):
        if guarded(dst):
            raise AssertionError(f"replace over an existing raw file: {dst}")
        return real_replace(src, dst, *args, **kwargs)

    def guarded_rename(src, dst, *args, **kwargs):
        if guarded(dst):
            raise AssertionError(f"rename over an existing raw file: {dst}")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "replace", guarded_replace)
    monkeypatch.setattr(os, "rename", guarded_rename)

    def place_step(job):
        ingest.place_raw_file(job.source_pdf, job.kb_dir / "raw" / job.raw_name)

    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=_r2_steps(ingest, add=place_step),
    )
    new_src = make_pdf(tmp_path / "b.pdf", 1, "b")
    assert runner.run_batch(
        [_file("f1", "kb1", hashlib.sha256(new_src.read_bytes()).hexdigest(), "b.pdf", new_src)]
    ) == {"f1": None}
    assert (kb_raw / "b.pdf").is_file()
    collide = make_pdf(tmp_path / "c.pdf", 1, "c")
    outcome = runner.run_batch(
        [_file("f2", "kb1", hashlib.sha256(collide.read_bytes()).hexdigest(), "a.pdf", collide)]
    )
    assert outcome["f2"] is not None
    assert existing.read_bytes() == before_bytes and existing.stat().st_ino == before_ino


def _spend_wrapper_package(root: Path) -> Path:
    # Same fake CLI as write_fake_ocr_serving, plus estimate_usd / actual_usd in summary.json
    # (the run summary keys of the real CLI).
    pkg = root / "ocr_serving"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "base_main.py").write_text(FAKE_OCR_SERVING_MAIN, encoding="utf-8")
    (pkg / "__main__.py").write_text(FAKE_SPEND_WRAPPER, encoding="utf-8")
    return root


FAKE_SPEND_WRAPPER = r"""
import json
import os
import runpy
import sys
from pathlib import Path

ARGS = sys.argv[1:]
OUT = Path(ARGS[ARGS.index("--out") + 1])
try:
    runpy.run_path(str(Path(__file__).with_name("base_main.py")), run_name="__main__")
except SystemExit:
    for summary in OUT.glob("*/summary.json"):
        data = json.loads(summary.read_text(encoding="utf-8"))
        data["estimate_usd"] = float(os.environ.get("FAKE_EST", "0.2"))
        data["actual_usd"] = float(os.environ.get("FAKE_ACT", "0.1"))
        summary.write_text(json.dumps(data), encoding="utf-8")
    raise
"""


def test_every_run_persists_estimate_and_actual_spend(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    # Each ocr_serving call records estimate and actual spend; the record survives a reload.
    spend = _mod(f"{PKG}.spend")
    eng = _eng()
    clock = DayClock(date_for_b39())
    ledger_path = tmp_path / "spend.json"
    pdf = make_pdf(tmp_path / "a.pdf", 3, "a")
    captured: dict = {"fields": None, "sha": None, "book": None}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            captured["fields"] = dict(fields)
            book_sha = hashlib.sha256(files[0]).hexdigest()
            captured["sha"] = book_sha
            captured["book"] = _book_payload(book_sha, 3)
            return 202, {
                "job_id": "0123456789abcdef",
                "estimate_usd": 0.42,
                "worst_case_usd": 1.0,
                "books": [{"sha256": book_sha, "page_count": 3}],
            }
        if method == "GET" and path == "/v1/jobs/0123456789abcdef":
            return 200, _job_envelope(
                "0123456789abcdef",
                "succeeded",
                [{"sha256": captured["sha"], "state": "done", "failed_page_indexes": []}],
                est=0.42,
                act=0.17,
            )
        if method == "GET" and path == f"/v1/jobs/0123456789abcdef/books/{captured['sha']}":
            return 200, captured["book"]
        if method == "DELETE" and path == "/v1/jobs/0123456789abcdef":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b39")
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(
                max_usd=0.5,
                max_usd_worst=1.0,
                max_pages_per_call=60,
                max_containers=2,
                timeout_s=60,
                poll_s=0.01,
            ),
            ledger=spend.SpendLedger(ledger_path, clock=clock),
        )
        result = engine.run(pdf, [0, 1, 2], tmp_path / "out")

    assert result.status == "ok"
    assert captured["fields"]["max_usd"] == "0.5"
    assert captured["fields"]["max_usd_worst"] == "1.0"
    rows = spend.SpendLedger(ledger_path, clock=clock).entries()
    assert len(rows) == 1
    row = rows[0]
    assert row["estimate_usd"] == pytest.approx(0.42) and row["actual_usd"] == pytest.approx(0.17)
    assert row["run_id"] == "0123456789abcdef" and row["day"] == "2026-11-12" and row["pages"] == 3


def date_for_b39():
    from datetime import date

    return date(2026, 11, 12)


def test_no_daily_spend_cap_refuses_new_book_runs(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    # No daily (or monthly) cap. Four calls on one day, total 1.60 USD above 1.00, all still run.
    spend = _mod(f"{PKG}.spend")
    eng = _eng()
    fields = {f.name for f in dataclasses.fields(eng.ModalConfig)}
    assert not any(("daily" in name or "per_day" in name or "month" in name) for name in fields), (
        fields
    )
    assert [n for n in dir(eng) if "daily" in n.lower()] == []
    clock = DayClock(date_for_b39())
    ledger = spend.SpendLedger(tmp_path / "spend.json", clock=clock)
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    state: dict = {"seq": 0, "jobs": {}}

    def handle(method, path, headers, req_fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            state["seq"] += 1
            job_id = f"job-b40-{state['seq']}"
            book_sha = hashlib.sha256(files[0]).hexdigest()
            state["jobs"][job_id] = {"sha": book_sha, "book": _book_payload(book_sha, 1)}
            return 202, {
                "job_id": job_id,
                "estimate_usd": 0.4,
                "worst_case_usd": 0.8,
                "books": [{"sha256": book_sha, "page_count": 1}],
            }
        if method == "GET" and path.startswith("/v1/jobs/") and "/books/" not in path:
            job_id = path.split("/")[-1]
            info = state["jobs"][job_id]
            return 200, _job_envelope(
                job_id,
                "succeeded",
                [{"sha256": info["sha"], "state": "done", "failed_page_indexes": []}],
                est=0.4,
                act=0.4,
            )
        if method == "GET" and "/books/" in path:
            parts = path.split("/")
            job_id = parts[3]
            return 200, state["jobs"][job_id]["book"]
        if method == "DELETE" and path.startswith("/v1/jobs/"):
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b40")
        engine = eng.ModalOvisEngine(
            eng.ModalConfig(
                max_usd=0.5,
                max_usd_worst=1.0,
                max_pages_per_call=60,
                max_containers=2,
                timeout_s=60,
                poll_s=0.01,
            ),
            ledger=ledger,
        )
        for i in range(4):
            result = engine.run(pdf, [0], tmp_path / f"out{i}")
            assert result.status == "ok", (i, result.status, result.error)

    rows = spend.SpendLedger(tmp_path / "spend.json", clock=clock).entries()
    assert len(rows) == 4
    assert sum(r["actual_usd"] for r in rows) == pytest.approx(1.6)


def test_several_pdfs_in_one_batch_share_one_modal_call(tmp_path, monkeypatch):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。"""
    # Container reuse within a batch: all part PDFs of one batch go in one HTTP /v1/jobs POST.
    eng = _eng()
    a = make_pdf(tmp_path / "a.pdf", 2, "a")
    b = make_pdf(tmp_path / "b.pdf", 3, "b")
    state: dict = {"posts": 0, "file_count": 0, "shas": [], "books": {}}

    def handle(method, path, headers, fields, files, srv):
        if method == "POST" and path == "/v1/jobs":
            state["posts"] += 1
            state["file_count"] = len(files)
            shas = [hashlib.sha256(f).hexdigest() for f in files]
            state["shas"] = shas
            state["books"][shas[0]] = _book_payload(shas[0], 2)
            state["books"][shas[1]] = _book_payload(shas[1], 3)
            return 202, {
                "job_id": "job-b41",
                "estimate_usd": 0.25,
                "worst_case_usd": 0.5,
                "books": [
                    {"sha256": shas[0], "page_count": 2},
                    {"sha256": shas[1], "page_count": 3},
                ],
            }
        if method == "GET" and path == "/v1/jobs/job-b41":
            return 200, _job_envelope(
                "job-b41",
                "succeeded",
                [{"sha256": s, "state": "done", "failed_page_indexes": []} for s in state["shas"]],
            )
        if method == "GET" and path.startswith("/v1/jobs/job-b41/books/"):
            book_sha = path.split("/")[-1]
            return 200, state["books"][book_sha]
        if method == "DELETE" and path == "/v1/jobs/job-b41":
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")

    with _FakeOvisServer(handle) as srv:
        monkeypatch.setenv("GRADUS_OCR_URL", srv.url)
        monkeypatch.setenv("GRADUS_OCR_TOKEN", "tok-b41")
        cfg = eng.ModalConfig(
            max_usd=0.5,
            max_usd_worst=1.0,
            max_pages_per_call=60,
            max_containers=2,
            timeout_s=60,
            poll_s=0.01,
        )
        results = eng.ModalOvisEngine(cfg).run_many([(a, [0, 1]), (b, [0, 1, 2])], tmp_path / "out")

    assert state["posts"] == 1
    assert state["file_count"] == 2
    assert len(results) == 2 and [r.status for r in results] == ["ok", "ok"]
    assert sorted(results[1].pages) == [0, 1, 2]
    assert results[0].pages[0].engine == "ovisocr3"
