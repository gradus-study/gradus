"""Route tests for incremental uploads: zip uploads, all-or-nothing commit, replacement upload, credentials."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import knowledge as kb_router
from deeptutor.api.routers import ocr_credentials as cred_router
from deeptutor.api.routers import ocr_review as review_router
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.ocr_incremental import service
from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from deeptutor.services.ocr_incremental.review import ReviewStore
from tests._support.clock import SimClock


class Runner:
    def run_batch(self, files):
        return {f.file_id: None for f in files}


@pytest.fixture()
def env(monkeypatch, tmp_path, explicit_account):
    from deeptutor.multi_user.paths import get_account_path_service

    manager = KnowledgeBaseManager(
        base_dir=str(get_account_path_service().get_knowledge_bases_root())
    )
    monkeypatch.setattr(kb_router, "get_kb_manager", lambda: manager)
    kb_dir = manager.base_dir / "kb"
    (kb_dir / "raw").mkdir(parents=True)
    manager.config.setdefault("knowledge_bases", {})["kb"] = {
        "path": "kb",
        "rag_provider": "library_search",
        "status": "ready",
        "ocr_mode": "modal_batch",
    }
    manager._save_config()
    (kb_dir / "metadata.json").write_text(
        json.dumps(
            {
                "rag_provider": "library_search",
                "needs_reindex": False,
                "library_search_label": "synthetic-upload-routes",
            }
        ),
        encoding="utf-8",
    )
    queue = IncrementalQueue(tmp_path / "state", clock=SimClock(0), runner=Runner())
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    monkeypatch.setattr(service, "get_queue", lambda: queue)
    monkeypatch.setattr(service, "default_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(service, "ensure_ticker", lambda: None)
    monkeypatch.setattr(review_router, "get_review_store", lambda: store)
    calls: list[dict] = []

    async def recorder(*args, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(kb_router, "run_upload_processing_task", recorder)
    app = FastAPI()
    app.include_router(kb_router.router, prefix="/api")
    app.include_router(review_router.router, prefix="/api")
    with TestClient(app) as client:
        yield type(
            "Env",
            (),
            {
                "client": client,
                "queue": queue,
                "store": store,
                "calls": calls,
                "kb_dir": kb_dir,
                "tmp": tmp_path,
            },
        )


def _pdf(tag: str) -> bytes:
    return b"%PDF-1.4 SYNTH " + tag.encode()


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def test_pdfs_inside_a_zip_go_through_the_queue(env):
    payload = _zip({"book/one.pdf": _pdf("one"), "notes.txt": b"hello"})
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[("files", ("pack.zip", payload, "application/zip"))],
    )
    assert r.status_code == 200, r.text
    assert [row.name for row in env.queue.list_files("kb")] == ["one.pdf"]
    assert (env.kb_dir / "raw" / "notes.txt").read_bytes() == b"hello"
    assert not (env.kb_dir / "raw" / "one.pdf").exists()
    assert len(env.calls) == 1 and env.calls[0]["uploaded_file_paths"] == [
        str(env.kb_dir / "raw" / "notes.txt")
    ]
    assert not list((env.tmp / "state" / "incoming").iterdir())


def test_new_files_do_not_take_the_names_of_deleted_ones(env):
    """Old conversations cite a deleted file by its name."""
    path = env.kb_dir / "metadata.json"
    gone = {"hash": "0" * 64, "attachments": []}
    names = ("one.pdf", "two.pdf", "notes.txt")
    path.write_text(
        json.dumps({**json.loads(path.read_text()), "deleted_files": dict.fromkeys(names, gone)})
    )
    payload = _zip({"two.pdf": _pdf("two"), "notes.txt": b"hello"})
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[
            ("files", ("one.pdf", _pdf("one"), "application/pdf")),
            ("files", ("pack.zip", payload, "application/zip")),
        ],
    )
    assert r.status_code == 200, r.text
    assert {row.name for row in env.queue.list_files("kb")} == {"one (2).pdf", "two (2).pdf"}
    assert (env.kb_dir / "raw" / "notes (2).txt").read_bytes() == b"hello"
    assert not (env.kb_dir / "raw" / "notes.txt").exists()


def test_zip_with_only_pdfs_is_queue_only(env):
    payload = _zip({"a.pdf": _pdf("a"), "b.pdf": _pdf("b")})
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[("files", ("pack.zip", payload, "application/zip"))],
        data={"dest_subdir": "sub"},
    )
    assert r.status_code == 200 and r.json()["task_id"] is None
    assert sorted(row.name for row in env.queue.list_files("kb")) == ["sub/a.pdf", "sub/b.pdf"]
    assert env.calls == []


def test_fake_pdf_inside_zip_is_400_and_nothing_is_kept(env):
    payload = _zip({"a.pdf": b"not a pdf", "n.txt": b"x"})
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[("files", ("pack.zip", payload, "application/zip"))],
    )
    assert r.status_code == 400
    assert env.queue.list_files("kb") == [] and env.calls == []
    assert not (env.kb_dir / "raw" / "n.txt").exists()


def test_failed_commit_removes_the_files_this_request_added(env, monkeypatch):
    (env.kb_dir / "raw" / "old.txt").write_bytes(b"keep")

    async def broken(scope, items):
        raise RuntimeError("queue disk full")

    monkeypatch.setattr(kb_router, "_commit_pdf_uploads", broken)
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[
            ("files", ("new.txt", b"n", "text/plain")),
            ("files", ("old.txt", b"o2", "text/plain")),
            ("files", ("a.pdf", _pdf("a"), "application/pdf")),
        ],
    )
    assert r.status_code == 500
    assert not (env.kb_dir / "raw" / "new.txt").exists()
    assert (env.kb_dir / "raw" / "old.txt").exists()  # it existed before this request
    assert env.calls == [] and env.queue.list_files("kb") == []
    from deeptutor.knowledge.document_registry import document_registry

    assert document_registry(env.kb_dir / "metadata.json") == {}


def test_replacement_upload_is_queued_with_the_link(env):
    env.store.add_gaps("kb", "old", "1" * 64, "a.pdf", "/x/a.pdf", [2], meta={"raw_name": "a.pdf"})
    url = "/api/knowledge-bases/kb/ocr-review/old/replacement"
    r = env.client.post(url, files={"file": ("a-fixed.pdf", _pdf("fixed"), "application/pdf")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["replaces"] == "old" and body["name"] == "a-fixed.pdf" and body["state"] == "queued"
    row = env.queue.status(body["file_id"])
    assert row.replaces_name == "a.pdf"
    assert (
        env.client.post(url, files={"file": ("x.pdf", b"nope", "application/pdf")}).status_code
        == 400
    )
    assert (
        env.client.post(
            "/api/knowledge-bases/kb/ocr-review/none/replacement",
            files={"file": ("x.pdf", _pdf("x"), "application/pdf")},
        ).status_code
        == 404
    )
    env.store.act("kb", "old", 2, "accept_empty")
    assert (
        env.client.post(url, files={"file": ("y.pdf", _pdf("y"), "application/pdf")}).status_code
        == 409
    )


def test_replacement_with_known_content_is_409(env):
    env.store.add_gaps("kb", "old", "1" * 64, "a.pdf", "/x/a.pdf", [2], meta={"raw_name": "a.pdf"})
    env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[("files", ("b.pdf", _pdf("same"), "application/pdf"))],
    )
    r = env.client.post(
        "/api/knowledge-bases/kb/ocr-review/old/replacement",
        files={"file": ("c.pdf", _pdf("same"), "application/pdf")},
    )
    assert r.status_code == 409 and "already" in r.json()["detail"]
    assert all(row.replaces is None for row in env.queue.list_files("kb"))


def test_zip_members_with_the_same_basename_are_all_kept(env):
    payload = _zip(
        {"v1/book.pdf": _pdf("one"), "v2/book.pdf": _pdf("two"), "x/n.txt": b"1", "y/n.txt": b"2"}
    )
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[("files", ("pack.zip", payload, "application/zip"))],
    )
    assert r.status_code == 200, r.text
    import hashlib

    tag = hashlib.sha256(b"v2/book.pdf").hexdigest()[:8]  # deterministic: from the member path
    assert {row.name for row in env.queue.list_files("kb")} == {"book.pdf", f"book-{tag}.pdf"}
    ntag = hashlib.sha256(b"y/n.txt").hexdigest()[:8]
    assert {p.name for p in (env.kb_dir / "raw").iterdir()} == {"n.txt", f"n-{ntag}.txt"}


def test_deleting_a_kb_clears_its_review_entries(env, monkeypatch):
    env.store.add_gaps("kb", "f1", "1" * 64, "a.pdf", "/x/a.pdf", [0])
    monkeypatch.setattr(service, "drop_review_kb", lambda key: env.store.drop_kb(key))
    r = env.client.delete("/api/knowledge-bases/kb")
    assert r.status_code == 200, r.text
    assert env.store.files("kb") == []


def test_deleted_and_recreated_kb_sees_no_old_queue_rows(env, monkeypatch):
    from deeptutor.api.routers import ocr_queue as queue_router

    env.client.post(
        "/api/knowledge-bases/kb/upload", files=[("files", ("a.pdf", _pdf("a"), "application/pdf"))]
    )
    assert len(env.queue.list_files("kb")) == 1
    monkeypatch.setattr(service, "drop_queue_kb", lambda key: env.queue.drop_kb(key))
    monkeypatch.setattr(service, "drop_review_kb", lambda key: env.store.drop_kb(key))
    assert env.client.delete("/api/knowledge-bases/kb").status_code == 200
    manager = kb_router.get_kb_manager()
    (manager.base_dir / "kb" / "raw").mkdir(parents=True, exist_ok=True)
    manager.config.setdefault("knowledge_bases", {})["kb"] = {
        "path": "kb",
        "rag_provider": "library_search",
        "status": "ready",
        "ocr_mode": "modal_batch",
    }
    manager._save_config()
    app = FastAPI()
    app.include_router(queue_router.router, prefix="/api")
    rows = TestClient(app).get("/api/knowledge-bases/kb/ocr-queue")
    assert rows.status_code == 200 and rows.json()["files"] == []


def test_running_rows_of_a_deleted_kb_do_not_ingest(tmp_path):
    from deeptutor.services.ocr_incremental import runner as runner_mod
    from deeptutor.services.ocr_incremental.engines import ManualEngine

    from .test_incremental_runner import FakeEngine, make_pdf, noop_steps

    clock = SimClock(0)
    ingested: list = []
    holder: dict = {}

    class DeletingEngine(FakeEngine):
        def run(self, pdf_path, page_map, out_dir):
            holder["queue"].drop_kb("kb")  # the KB is deleted while OCR runs
            return super().run(pdf_path, page_map, out_dir)

    queue = IncrementalQueue(tmp_path / "state", clock=clock, runner=None)
    runner = runner_mod.IncrementalBatchRunner(
        [DeletingEngine("ovisocr3"), ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(ingested),
        cancelled=queue.is_cancelled,
    )
    queue._runner = runner
    holder["queue"] = queue
    row = queue.enqueue("kb", make_pdf(tmp_path / "a.pdf", 1))
    queue.enqueue("other", make_pdf(tmp_path / "b.pdf", 1, "b"))
    clock.set(60)
    queue.tick()
    assert ingested and all(job.kb_id == "other" for job in ingested)  # kb's file never ingested
    assert [r.kb_name for r in queue.list_files()] == ["other"]
    with pytest.raises(KeyError):
        queue.status(row.file_id)


def test_credentials_routes_set_expiry_and_mark_replaced(tmp_path, monkeypatch):
    from datetime import date

    from deeptutor.services.ocr_incremental.credentials import CredentialRegistry

    class Clock:
        def now(self):
            return 1_800_000_000.0

    monkeypatch.setenv("DEEPTUTOR_OCR_SECRETS_FILE", str(tmp_path / "secrets.json"))
    reg = CredentialRegistry(tmp_path / "cred.json", clock=Clock())
    monkeypatch.setattr(
        cred_router.OcrCredentialsRouter, "get_credential_registry", staticmethod(lambda: reg)
    )
    app = FastAPI()
    app.include_router(cred_router.router)
    client = TestClient(app)
    r = client.put("/ocr-credentials/PADDLE_OCR_TOKEN/expiry", json={"expiry": "2030-01-01"})
    assert r.status_code == 200 and r.json()["expiry"] == "2030-01-01"
    assert (
        client.put(
            "/ocr-credentials/OPENAI_API_KEY/expiry", json={"expiry": "2030-01-01"}
        ).status_code
        == 404
    )
    assert (
        client.put("/ocr-credentials/PADDLE_OCR_TOKEN/expiry", json={"expiry": "soon"}).status_code
        == 422
    )
    reg.record_auth_failure("PADDLE_OCR_TOKEN")
    assert reg.status("PADDLE_OCR_TOKEN")["state"] == "needs_replacement"
    r = client.post("/ocr-credentials/PADDLE_OCR_TOKEN/replaced")
    assert r.status_code == 200 and r.json()["state"] == "ok"
    assert date.fromisoformat(client.get("/ocr-credentials").json()["credentials"][1]["expiry"])
