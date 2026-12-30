"""Upload-route tests for ``ocr_mode == "modal_batch"`` KBs."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.ocr_incremental import service
from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from tests._support.clock import SimClock


class Runner:
    def __init__(self):
        self.outcome = None

    def run_batch(self, files):
        if self.outcome:
            return self.outcome(files)
        return {f.file_id: None for f in files}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    from deeptutor.services.config import loader

    settings = tmp_path / "settings"
    settings.mkdir()
    (settings / "main.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(loader, "get_runtime_settings_dir", lambda *_a: settings)
    from deeptutor.api.routers import knowledge as kb_router

    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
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
                "library_search_label": "synthetic-upload-route",
            }
        ),
        encoding="utf-8",
    )
    clock = SimClock(0)
    runner = Runner()
    queue = IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    monkeypatch.setattr(service, "get_queue", lambda: queue)
    monkeypatch.setattr(service, "default_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(service, "ensure_ticker", lambda: None)
    calls: list[dict] = []

    async def recorder(*args, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(kb_router, "run_upload_processing_task", recorder)
    app = FastAPI()
    app.include_router(kb_router.router, prefix="/api")
    with TestClient(app) as client:
        yield type(
            "Env",
            (),
            {
                "client": client,
                "queue": queue,
                "clock": clock,
                "runner": runner,
                "calls": calls,
                "kb_dir": kb_dir,
                "tmp": tmp_path,
                "router": kb_router,
                "manager": manager,
            },
        )


def _pdf(tag: str) -> bytes:
    return b"%PDF-1.4 SYNTH " + tag.encode()


def _file(name: str, payload: bytes):
    return ("files", (name, payload, "application/octet-stream"))


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def _register_library(manager, name: str) -> Path:
    kb_dir = manager.base_dir / name
    (kb_dir / "raw").mkdir(parents=True)
    manager.config.setdefault("knowledge_bases", {})[name] = {
        "path": name,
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
                "library_search_label": "synthetic-upload-route",
            }
        ),
        encoding="utf-8",
    )
    return kb_dir


def _add_existing_book(kb_dir: Path, raw_name: str, payload: bytes, title: str) -> str:
    (kb_dir / "raw" / raw_name).write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    metadata_path = kb_dir / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["file_hashes"] = {raw_name: digest}
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    (kb_dir / "doc_meta.json").write_text(
        json.dumps({raw_name: {"bib": {"title": title}}}), encoding="utf-8"
    )
    return digest


def test_same_basename_different_content_gives_two_entries_with_paths(env):
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("a.pdf", _pdf("one")), _file("a.pdf", _pdf("two"))],
        data={"rel_paths": ["d1/a.pdf", "d2/a.pdf"]},
    )
    assert r.status_code == 200, r.text
    rows = env.queue.list_files("kb")
    assert sorted(x.name for x in rows) == ["d1/a.pdf", "d2/a.pdf"]
    assert r.json()["task_id"] is None
    assert not [p for p in (env.kb_dir / "raw").rglob("*") if p.is_file()]
    # identical content in another request dedupes
    r2 = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("z.pdf", _pdf("one"))])
    assert r2.status_code == 200
    assert len(env.queue.list_files("kb")) == 2
    assert not list((env.tmp / "state" / "incoming").iterdir())  # staging cleaned


def test_non_pdf_bytes_are_a_400_and_nothing_is_queued(env):
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("ok.pdf", _pdf("ok")), _file("fake.pdf", b"not a pdf")],
    )
    assert r.status_code == 400 and "%PDF-" in r.json()["detail"]
    assert env.queue.list_files("kb") == [] and env.calls == []


def test_mixed_upload_enqueues_pdfs_last(env, monkeypatch):
    ok = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("notes.txt", b"hello"), _file("b.pdf", _pdf("b"))],
    )
    assert ok.status_code == 200
    assert len(env.calls) == 1 and len(env.queue.list_files("kb")) == 1
    assert ok.json()["ocr_queue"][0]["upload_status"] == "queued"

    real = env.router._save_uploaded_files_off_loop

    async def failing(files, target_dir, *a, **kw):
        if "incoming" in Path(target_dir).parts:
            return await real(files, target_dir, *a, **kw)
        raise RuntimeError("disk error")

    monkeypatch.setattr(env.router, "_save_uploaded_files_off_loop", failing)
    bad = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("n2.txt", b"x"), _file("c.pdf", _pdf("c"))],
    )
    assert bad.status_code == 500
    assert [r.name for r in env.queue.list_files("kb")] == ["b.pdf"]  # c.pdf never queued


def test_reupload_states(env):
    first = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("a.pdf", _pdf("a"))])
    fid = first.json()["ocr_queue"][0]["file_id"]
    env.runner.outcome = lambda files: {f.file_id: "ocr failed" for f in files}
    env.clock.set(60)
    env.queue.tick()
    assert env.queue.status(fid).state == "failed_or_manual"
    again = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("a.pdf", _pdf("a"))])
    assert env.queue.status(fid).state == "queued"
    assert again.json()["ocr_queue"][0]["upload_status"] == "queued"
    env.runner.outcome = None
    env.clock.set(120)
    env.queue.tick()
    done = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("a.pdf", _pdf("a"))])
    body = done.json()
    assert body["ocr_queue"][0]["upload_status"] == "already_ingested"
    assert "Queued" not in body["message"] and "already_ingested" in body["message"]


def test_existing_book_duplicate_is_skipped_and_not_enqueued(env):
    payload = _pdf("already-indexed")
    _add_existing_book(env.kb_dir, "original.pdf", payload, "Original Book")

    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("copy.pdf", payload)],
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["files"] == []
    assert body["ocr_queue"] == []
    assert body["skipped_files"] == [
        {
            "filename": "copy.pdf",
            "book_id": None,
            "document_key": "original.pdf",
            "title": "Original Book",
            "state": "library",
        }
    ]
    assert env.queue.list_files("kb") == []
    assert not (env.kb_dir / "raw" / "copy.pdf").exists()


def test_queued_unfinished_file_duplicate_is_skipped(env):
    payload = _pdf("still-waiting")
    first = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("first.pdf", payload)])
    first_id = first.json()["ocr_queue"][0]["file_id"]

    r = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("copy.pdf", payload)])

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["skipped_files"] == [
        {
            "filename": "copy.pdf",
            "book_id": first_id,
            "document_key": None,
            "title": "first.pdf",
            "state": "queued",
        }
    ]
    rows = env.queue.list_files("kb")
    assert [row.file_id for row in rows] == [first_id]
    assert body["ocr_queue"] == []


def test_duplicate_inside_one_batch_points_at_the_first_file(env):
    payload = _pdf("same-batch")
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("one.pdf", payload), _file("two.pdf", payload)],
    )

    assert r.status_code == 200, r.text
    body = r.json()
    rows = env.queue.list_files("kb")
    assert len(rows) == 1 and rows[0].name == "one.pdf"
    assert body["ocr_queue"][0]["file_id"] == rows[0].file_id
    assert body["skipped_files"] == [
        {
            "filename": "two.pdf",
            "book_id": rows[0].file_id,
            "document_key": None,
            "title": "one.pdf",
            "state": "queued",
        }
    ]


def test_duplicate_pdf_inside_a_zip_is_skipped(env):
    existing = _pdf("zipped-duplicate")
    _add_existing_book(env.kb_dir, "original.pdf", existing, "Original Book")
    payload = _zip({"book/copy.pdf": existing, "book/fresh.pdf": _pdf("fresh-inside-zip")})

    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[("files", ("pack.zip", payload, "application/zip"))],
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert [row.name for row in env.queue.list_files("kb")] == ["fresh.pdf"]
    assert body["skipped_files"] == [
        {
            "filename": "copy.pdf",
            "book_id": None,
            "document_key": "original.pdf",
            "title": "Original Book",
            "state": "library",
        }
    ]
    assert not (env.kb_dir / "raw" / "copy.pdf").exists()


def test_duplicate_of_an_ocr_running_file_is_skipped(env):
    payload = _pdf("still-running")
    first = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("first.pdf", payload)])
    first_id = first.json()["ocr_queue"][0]["file_id"]

    class Crash(BaseException):
        pass

    def crash(_files):
        raise Crash()

    env.runner.outcome = crash
    env.clock.set(60)
    with pytest.raises(Crash):
        env.queue.tick()
    assert env.queue.status(first_id).state == "ocr_running"

    r = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("copy.pdf", payload)])

    assert r.status_code == 200, r.text
    assert r.json()["skipped_files"] == [
        {
            "filename": "copy.pdf",
            "book_id": first_id,
            "document_key": None,
            "title": "first.pdf",
            "state": "ocr_running",
        }
    ]
    assert [row.file_id for row in env.queue.list_files("kb")] == [first_id]


def test_mixed_batch_uploads_the_rest_and_reports_skips(env):
    existing = _pdf("existing")
    _add_existing_book(env.kb_dir, "old.pdf", existing, "Old")

    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[
            _file("dup.pdf", existing),
            _file("fresh.pdf", _pdf("fresh")),
            _file("notes.txt", b"hello"),
        ],
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert [row.name for row in env.queue.list_files("kb")] == ["fresh.pdf"]
    assert body["files"] == ["notes.txt"]
    assert [row["name"] for row in body["ocr_queue"]] == ["fresh.pdf"]
    assert [item["filename"] for item in body["skipped_files"]] == ["dup.pdf"]
    assert (env.kb_dir / "raw" / "notes.txt").read_bytes() == b"hello"


def test_same_file_in_another_library_is_accepted(env):
    payload = _pdf("shared-content")
    first = env.client.post("/api/knowledge-bases/kb/upload", files=[_file("a.pdf", payload)])
    assert first.status_code == 200 and len(env.queue.list_files("kb")) == 1

    other = _register_library(env.manager, "kb2")
    second = env.client.post("/api/knowledge-bases/kb2/upload", files=[_file("a.pdf", payload)])

    assert second.status_code == 200, second.text
    assert second.json()["skipped_files"] == []
    assert [row.name for row in env.queue.list_files("kb2")] == ["a.pdf"]
    assert not (other / "raw" / "a.pdf").exists()


def test_upload_response_keeps_existing_fields_and_adds_skips(env):
    r = env.client.post(
        "/api/knowledge-bases/kb/upload",
        files=[_file("a.pdf", _pdf("shape"))],
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert {"message", "files", "task_id", "ocr_queue", "skipped_files"} <= set(body)
    assert body["task_id"] is None
    assert body["skipped_files"] == []
