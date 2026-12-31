# MIT-licensed project file (not derived from DeepTutor sources).
"""A scan in the student's library is recognized, whether they sent or uploaded it.

The library, its index, the OCR queue and the ingest are real; the recognition engine is a stand-in.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.access.account import account_context, get_current_user
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import attachments as attachment_router
from deeptutor.api.routers import knowledge
from deeptutor.knowledge import library_work
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.knowledge.textless import record_textless_files, textless_files
from deeptutor.knowledge.unfinished import unfinished_files
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services.kb_catalog.books import BookCatalog, CatalogRequest, OcrQueue, QueueKeys
from deeptutor.services.llm.usage_ledger import ledger_path
from deeptutor.services.ocr_incremental import engines, service
from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from deeptutor.services.ocr_incremental.review import ReviewStore
from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner
from deeptutor.services.ocr_incremental.steps import KbOps, ProductionSteps
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag import attachment_library, attachment_source, library_copies
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.document_parsing import LibraryDocumentParser
from deeptutor.services.session.attachments import resolve_attachment_original
from tests._support.clock import SimClock
from tests.adapters.test_tm_library_copies import MINE, book, long_scan
from tests.adapters.test_tm_library_copies import chat as chat
from tests.adapters.test_tm_own_materials import found, outcome
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.adapters.test_tm_source_attachment import scan
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared

# The shared accounts and the conversations replace them.
upload_task = knowledge.run_upload_processing_task
create_task = knowledge.run_initialization_task
SCAN = long_scan()
TEXT = "Spectral leakage and the Hann window"


class Engine:
    """Reads every page, and counts what would have been paid for."""

    name = "ovisocr3"

    def __init__(self) -> None:
        self.calls: list[int] = []
        self.broken = False
        self.unreadable: set[int] = set()

    def run(self, _pdf_path, page_map, _out_dir):
        self.calls.append(len(page_map))
        if self.broken:
            return engines.EngineResult(
                self.name, "error", {}, list(page_map), None, "engine is down", {}
            )
        pages, archive = {}, {}
        for page in page_map:
            if page in self.unreadable:
                continue
            path = f"raw/vendor/p{page:04d}.{self.name}.json"
            payload = {"engine": self.name, "meta": {}, "response": {"page": page}}
            text = {"category": "text", "content": f"{TEXT} {page}", "bbox": [0, 0, 500, 500]}
            record = {
                "page_index": page,
                "source": "ocr",
                "engine": self.name,
                "elements": [text],
                "vendor_raw": path,
            }
            pages[page] = engines.PageOutcome(page, self.name, "ok", record, payload, {}, None)
            archive[path] = payload
        missing = [page for page in page_map if page in self.unreadable]
        return engines.EngineResult(self.name, "ok", pages, missing, None, None, archive)


class Recognition:
    def __init__(self, chat, tmp_path: Path, monkeypatch) -> None:  # noqa: F811
        self.chat, self.engine, self.clock = chat, Engine(), SimClock(0)
        self.queue = IncrementalQueue(tmp_path / "state", clock=self.clock, runner=None)
        self.queue._runner = IncrementalBatchRunner(
            [self.engine],
            kb_base=tmp_path / "none",
            work_root=tmp_path / "state" / "work",
            steps=ProductionSteps().step_set(),
            review=ReviewStore(tmp_path / "state" / "review.json", clock=self.clock),
            cancelled=self.queue.is_cancelled,
        )
        for name, value in (
            ("_queue", self.queue),
            ("_review", self.queue._runner.review),
            ("_deleted_materials", None),
        ):
            monkeypatch.setattr(service, name, value)
        monkeypatch.setattr(service, "ensure_ticker", lambda: None)
        monkeypatch.setattr(service, "default_state_dir", lambda: tmp_path / "state")

    def index(self, user: str = "bob") -> None:
        """Run the uploads that the conversation started."""
        with account_context(user):
            # The task passes itself on once more to its owner's account.
            while self.chat.indexed:
                args, kwargs = self.chat.indexed.pop(0)
                asyncio.run(upload_task(*args, **kwargs))

    def upload(self, name: str, data: bytes, library: str = MINE) -> None:
        """What the upload page does with one file."""
        with account_context("bob"):
            base = account_kb_manager().base_dir
            path = base / library / "raw" / name
            path.write_bytes(data)
            owner = get_current_user()
            asyncio.run(upload_task(library, str(base), [str(path)], "task", owner=owner))

    def recognize(self) -> None:
        self.clock.advance(60)
        self.queue.tick()

    def states(self) -> list[str]:
        return [row.state for row in self.queue.list_files()]

    def folder(self, library: str = MINE) -> Path:
        with account_context("bob"):
            return account_kb_manager().base_dir / library

    def page_status(self, attachment: str = "a") -> dict:
        app = FastAPI()
        app.include_router(attachment_router.router, prefix="/files/attachments")
        with account_context("bob"), TestClient(app) as client:
            return client.get(f"/files/attachments/s/{attachment}/parse").json()

    def ask(self) -> dict:
        return self.chat.world.ask(material_kind="from_student", query="Hann window leakage")


@pytest.fixture
def ocr(chat, tmp_path, monkeypatch) -> Recognition:  # noqa: F811
    return Recognition(chat, tmp_path, monkeypatch)


def conversation_document_ids(session: str = "s") -> set[str]:
    from deeptutor.services.rag.attachment_catalog import conversation_documents

    with account_context("bob"):
        return {row["document_id"] for row in conversation_documents(session)}


def test_a_long_scan_that_was_sent_is_recognized_and_then_found(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    # Saved, but not looked at by the library yet.
    assert ocr.page_status()["state"] == "parsing"
    ocr.index()
    assert (ocr.states(), ocr.engine.calls) == (["queued"], [])
    status = ocr.page_status()
    assert (status["state"], status["failure"], status["saved_to_library"]) == (
        "parsing",
        None,
        True,
    )
    assert chat.read()["reason_code"] == "parsing"
    response = ocr.ask()
    assert found(response) == []
    assert "Student files not read yet: 1." in response["notes"]
    assert not any("unreadable" in note for note in response["notes"])

    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [151])
    assert textless_files(ocr.folder()) == set()
    assert (ocr.page_status()["state"], ocr.page_status()["failure"]) == ("parsed", None)
    assert (chat.read()["reason_code"], chat.read()["page_count"]) == ("too_long", 151)
    response = ocr.ask()
    assert outcome(response) == ("results", "retrieved")
    assert {row[1] for row in found(response)} == {
        Path(name).name for name in chat.libraries()[MINE]
    }
    assert not any("not read yet" in n or "unreadable" in n for n in response["notes"])


def test_the_students_page_of_materials_shows_the_state_of_the_same_book(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    folder = ocr.folder()
    key = QueueKeys.for_library(
        source="user", base_dir=folder.parent, name=folder.name, user_id=chat.id("bob")
    )
    (row,) = OcrQueue.for_scope(key)
    assert [row.name] == chat.libraries()[MINE]


def test_a_pending_scan_does_not_hide_an_indexed_attachment_and_is_found_after_ocr(chat, ocr):
    from tests.services.rag.long_attachment import store_attachment

    chat.send(("a", "scan.pdf", SCAN))
    with account_context("bob"):
        store_attachment(
            ["Hann window leakage in the sheet."],
            session_id="s",
            attachment_id="sheet",
            name="sheet.pdf",
        )
    ocr.index()
    response = ocr.ask()
    assert outcome(response) == ("results", "retrieved")
    assert {row["file_name"] for row in response["sources"]} == {"sheet.pdf"}
    assert "Student files not read yet: 1." in response["notes"]
    assert not any("unreadable" in note for note in response["notes"])
    sheet_ids = {row["chunk_id"] for row in response["sources"]}

    ocr.recognize()
    response = ocr.ask()
    assert outcome(response) == ("results", "retrieved")
    assert {Path(row["file_name"]).name for row in response["sources"]} == {
        "sheet.pdf",
        "scan.pdf",
    }
    assert {row["source_identity"] for row in response["sources"]} == {"from_student"}
    assert sheet_ids <= {row["chunk_id"] for row in response["sources"]}
    assert not any("not read yet" in note or "unreadable" in note for note in response["notes"])


@pytest.mark.parametrize("recognized", [False, True])
def test_a_book_is_paid_for_once_however_often_it_is_sent(chat, ocr, recognized):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    if recognized:
        ocr.recognize()
    chat.send(("b", "copy.pdf", SCAN), turn="turn-2")
    ocr.index()
    chat.send(("c", "scan.pdf", SCAN), session="other", turn="turn-3")
    ocr.index()
    for _ in range(3):
        ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [151])
    assert [len(files) for files in chat.libraries().values()] == [3]


def test_another_students_copy_is_read_from_the_same_result(chat, ocr):
    for user, turn in (("bob", "turn-1"), ("carol", "turn-2")):
        chat.send(("a", "scan.pdf", SCAN), user=user, turn=turn)
        ocr.index(user)
        ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested", "ingested"], [151])


def test_failed_recognition_is_shown_and_not_tried_again_by_itself(chat, ocr):
    ocr.engine.broken = True
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    assert ocr.states() == ["failed_or_manual"]
    calls = len(ocr.engine.calls)
    assert ocr.page_status()["state"] == "failed"
    assert ocr.page_status()["saved_to_library"] is True
    assert "Student files unreadable: 1." in ocr.ask()["notes"]
    chat.send(("b", "scan.pdf", SCAN), turn="turn-2")
    ocr.index()
    ocr.recognize()
    assert (len(ocr.engine.calls), ocr.states()) == (calls + 1, ["failed_or_manual"])
    # Both independently numbered documents remain available in the library.
    assert (ocr.folder() / "raw" / chat.libraries()[MINE][0]).read_bytes() == SCAN
    ocr.upload("note.md", b"# Sampling\n\nThe Nyquist frequency.")
    with account_context("bob"):
        assert account_kb_manager().get_kb_entry(MINE)["status"] == "ready"

    # Uploading it again is the way to try once more, as in any library.
    ocr.engine.broken = False
    ocr.upload(chat.libraries()[MINE][0], SCAN)
    ocr.recognize()
    assert ocr.states() == ["ingested"]


def test_a_pdf_with_text_is_not_recognized(chat, ocr):
    chat.send(("a", "book.pdf", book()))
    ocr.index()
    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == ([], [])
    assert textless_files(ocr.folder()) == set()


def test_a_scan_uploaded_by_hand_is_recognized_too(chat, ocr):
    chat.world.own("bob", "notes", {"lecture.md": "# Sampling\n\nThe Nyquist frequency."})
    ocr.upload("scan.pdf", scan(2), "notes")
    assert ocr.states() == ["queued"]
    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [2])
    assert {row[1] for row in found(ocr.ask())} >= {"scan.pdf"}


@pytest.mark.parametrize("others", [{}, {"note.md": b"# Sampling\n\nThe Nyquist frequency."}])
def test_a_scan_among_the_first_files_of_a_library_is_recognized(chat, ocr, others):
    with account_context("bob"):
        manager = account_kb_manager()
        base = manager.base_dir
        initializer = KnowledgeBaseInitializer(
            kb_name="new", base_dir=str(base), rag_provider="library_search"
        )
        initializer.create_directory_structure()
        manager.update_kb_status("new", "initializing")
        for name, data in {"scan.pdf": scan(2), **others}.items():
            (base / "new" / "raw" / name).write_bytes(data)
        initializer.owner = get_current_user()
        asyncio.run(create_task(initializer, "task"))
        assert account_kb_manager().get_kb_entry("new")["status"] == "ready"
    assert ocr.states() == ["queued"]
    ocr.recognize()
    assert ocr.states() == ["ingested"]
    assert textless_files(ocr.folder("new")) == set()


@pytest.mark.parametrize("when", ["queued", "running"])
def test_a_book_deleted_before_it_was_read_does_not_come_back(chat, ocr, when):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    key = ocr.queue.list_files()[0].kb_name

    def delete() -> None:
        chat.delete_copy()
        service.forget_deleted_materials(key)

    if when == "queued":
        delete()
        assert ocr.states() == []
    else:
        run = ocr.engine.run

        def deleted_meanwhile(*args):
            delete()
            return run(*args)

        ocr.engine.run = deleted_meanwhile
    ocr.recognize()
    assert (chat.libraries(), ocr.states()) == ({MINE: []}, [])
    assert len(ocr.engine.calls) == (when == "running")


def test_a_book_renamed_while_it_waits_is_indexed_under_its_new_name(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    raw = ocr.folder() / "raw"
    old = chat.libraries()[MINE][0]
    (raw / "chapter").mkdir()
    (raw / old).rename(raw / "chapter" / "new.pdf")
    knowledge._move_material_adders(ocr.folder(), [old], old, "chapter/new.pdf")
    ocr.recognize()
    assert ocr.states() == ["ingested"]
    assert chat.libraries()[MINE] == ["chapter/new.pdf"]


def test_a_queue_that_cannot_be_written_leaves_the_next_sending_to_try(chat, ocr, monkeypatch):
    with monkeypatch.context() as patch:

        def full(*_args, **_kwargs):
            raise OSError("No space left on device")

        patch.setattr(ocr.queue, "enqueue_many", full)
        chat.send(("a", "scan.pdf", SCAN))
        ocr.index()
    assert ocr.states() == []
    chat.send(("b", "scan.pdf", SCAN), turn="turn-2")
    ocr.index()
    assert ocr.states() == ["queued"]


def stop_after(chat, ocr, patch, step: str) -> None:
    """The server stops while the upload task is at ``step``; the last status stays."""

    class Stopped(BaseException):
        pass

    def stop(*_args, **_kwargs):
        raise Stopped

    with patch.context() as during:
        target = {
            "indexing": (knowledge.DocumentAdder, "process_new_documents"),
            "queueing": (knowledge, "_recognize_textless"),
        }[step]
        during.setattr(*target, stop)
        chat.send(("a", "scan.pdf", SCAN))
        with pytest.raises(Stopped):
            ocr.index()
    chat.indexed.clear()
    with account_context("bob"):
        manager = account_kb_manager()
        assert manager.get_kb_entry(MINE)["status"] == "processing"
        manager.config["knowledge_bases"][MINE]["updated_at"] = "2026-01-01T00:00:00"
        manager._save_config()


@pytest.mark.parametrize("step", ["indexing", "queueing"])
def test_a_stopped_upload_is_not_shown_as_running_and_sending_again_resumes_it(
    chat, ocr, monkeypatch, step
):
    stop_after(chat, ocr, monkeypatch, step)
    assert ocr.page_status()["state"] == "failed"
    chat.send(("b", "scan.pdf", SCAN), turn="turn-2")
    ocr.index()
    assert ocr.states() == ["queued"]
    ocr.recognize()
    assert (ocr.page_status("b")["state"], ocr.engine.calls) == ("parsed", [151])


def use(chat, attachment="a", name="scan.pdf") -> None:
    """The tutor looks at the file again in a later message."""

    async def act():
        await attachment_source.attachment_parse(
            "s",
            attachment,
            filename=name,
            media_type="application/pdf",
            original=resolve_attachment_original("s", attachment, name),
        )
        await asyncio.gather(*library_copies._running.values())

    with account_context("bob"):
        asyncio.run(act())


@pytest.mark.parametrize("step", ["indexing", "queueing"])
def test_the_next_use_of_a_file_resumes_its_stopped_upload(chat, ocr, monkeypatch, step):
    stop_after(chat, ocr, monkeypatch, step)
    use(chat)
    assert len(chat.indexed) == 1
    ocr.index()
    assert ocr.states() == ["queued"]
    use(chat)
    assert chat.indexed == []


def test_the_next_upload_resumes_a_stopped_one(chat, ocr, monkeypatch):
    stop_after(chat, ocr, monkeypatch, "indexing")
    (name,) = chat.libraries()[MINE]
    os.utime(ocr.folder() / "raw" / name, (1, 1))
    ocr.upload("notes.pdf", book(1))
    assert ocr.states() == ["queued"]
    assert audit_kb_coverage(ocr.folder())["status"] == "complete"


def test_a_file_that_cannot_be_read_is_not_tried_again_at_each_use(chat, ocr, monkeypatch):
    def unreadable(*_args, **_kwargs):
        raise RuntimeError("Failed to load page.")

    chat.send(("a", "scan.pdf", SCAN))
    with monkeypatch.context() as patch:
        patch.setattr(LibraryDocumentParser, "_load_pdf_pages", unreadable)
        ocr.index()
    assert ocr.page_status()["state"] == "failed"
    use(chat)
    assert chat.indexed == []


def test_two_long_files_sent_together_are_read_one_after_the_other(chat, ocr, monkeypatch):
    chat.send(("a", "scan.pdf", SCAN), ("b", "book.pdf", book(152)))
    load, at_once, most = LibraryDocumentParser._load_chunks, [], []
    first_started, release_first = threading.Event(), threading.Event()

    def slow(self, *args, **kwargs):
        at_once.append(1)
        most.append(len(at_once))
        if len(most) == 1:
            first_started.set()
            assert release_first.wait(10)
        try:
            return load(self, *args, **kwargs)
        finally:
            at_once.pop()

    monkeypatch.setattr(LibraryDocumentParser, "_load_chunks", slow)
    monkeypatch.setattr(knowledge, "run_upload_processing_task", upload_task)

    async def both():
        tasks = [asyncio.create_task(upload_task(*args, **kwargs)) for args, kwargs in chat.indexed]
        assert await asyncio.to_thread(first_started.wait, 1)
        release_first.set()
        await asyncio.gather(*tasks)

    with account_context("bob"):
        asyncio.run(both())
        assert account_kb_manager().get_kb_entry(MINE)["status"] == "ready"
    assert most == [1, 1]
    assert ocr.states() == ["queued"]
    coverage = audit_kb_coverage(ocr.folder())
    assert (coverage["status"], coverage["covered_documents"]) == ("complete", 1)
    assert unfinished_files(ocr.folder()) == []


def test_a_task_of_another_process_counts_as_running(chat, ocr, monkeypatch):
    stop_after(chat, ocr, monkeypatch, "indexing")
    code = (
        "import sys; from pathlib import Path\n"
        "from deeptutor.knowledge.library_work import working_on\n"
        "with working_on(Path(sys.argv[1])): print('ready', flush=True); sys.stdin.read()"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(ocr.folder())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as other:
        assert other.stdout.readline() == "ready\n"
        assert ocr.page_status()["state"] == "parsing"
        chat.send(("b", "scan.pdf", SCAN), turn="turn-2")
        assert chat.indexed == []
        other.kill()
    assert ocr.page_status()["state"] == "failed"


def test_a_scan_without_an_entry_in_the_queue_is_queued_when_sent_again(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    (row,) = ocr.queue.list_files()
    ocr.queue.forget([row.file_id])
    assert textless_files(ocr.folder())
    chat.send(("b", "scan.pdf", SCAN), turn="turn-2")
    ocr.index()
    assert ocr.states() == ["queued"]


@pytest.mark.parametrize("stopped", [False, True])
def test_a_book_deleted_and_sent_again_while_it_is_read_is_paid_for_once(chat, ocr, stopped):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    key = ocr.queue.list_files()[0].kb_name
    run = ocr.engine.run

    def meanwhile(*args):
        ocr.engine.run = run
        result = run(*args)
        chat.delete_copy()
        service.forget_deleted_materials(key)
        chat.send(("b", "scan.pdf", SCAN), turn="turn-2")
        ocr.index()
        assert ocr.page_status("b")["state"] == "parsing"
        if stopped:
            raise SystemExit
        return result

    # The student acts while the engine works in its own thread.
    def beside(*args):
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(meanwhile, *args).result()

    ocr.engine.run = beside
    if stopped:
        with pytest.raises(SystemExit):
            ocr.recognize()
        ocr.queue.recover()
    else:
        ocr.recognize()
    assert ocr.states() == ["queued"]
    ocr.recognize()
    assert (ocr.states(), ocr.page_status("b")["state"]) == (["ingested"], "parsed")
    assert len(chat.libraries()[MINE]) == 1
    if not stopped:
        assert ocr.engine.calls == [151]


def test_a_book_replaced_while_it_waits_is_not_paid_for(chat, ocr):
    chat.world.own("bob", "notes", {"lecture.md": "# Sampling\n\nThe Nyquist frequency."})
    ocr.upload("scan.pdf", scan(2), "notes")
    ocr.upload("scan.pdf", scan(3), "notes")
    ocr.recognize()
    assert (ocr.engine.calls, ocr.states()) == ([3], ["ingested"])


def test_missing_pages_are_told(chat, ocr):
    ocr.engine.unreadable = {4, 7}
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    status = ocr.page_status()
    assert (status["state"], status["unread_pages"]) == ("parsed", [4, 7])
    notes = ocr.ask()["notes"]
    assert "Student files with pages that could not be read: 2 pages." in notes


def test_a_scan_of_the_shared_library_is_shown_as_it_fares_there(chat, ocr):
    chat.world.textbook({"other.md": "# Sampling\n\nThe Nyquist frequency."})
    base = get_admin_path_service().get_knowledge_bases_root()
    (base / "textbooks" / "raw" / "book.pdf").write_bytes(SCAN)
    chat.send(("a", "scan.pdf", SCAN))
    assert (chat.libraries(), ocr.page_status()["state"]) == ({}, "failed")

    with account_context("operator"):
        owner = get_current_user()
        path = str(base / "textbooks" / "raw" / "book.pdf")
        asyncio.run(upload_task("textbooks", str(base), [path], "task", owner=owner))
    assert ocr.page_status()["state"] == "parsing"
    assert chat.read()["reason_code"] == "parsing"
    ocr.recognize()
    status = ocr.page_status()
    assert (status["state"], status["failure"]) == ("parsed", None)
    assert status["saved_to_library"] is False
    assert not any("unreadable" in note for note in ocr.ask()["notes"])
    assert ocr.engine.calls == [151]


@pytest.mark.parametrize("result_kept", [True, False])
def test_a_rebuild_does_not_lose_the_recognized_text(chat, ocr, result_kept):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    with account_context("bob"):
        for entry in get_path_service().get_parse_cache_root().iterdir():
            if entry.is_dir():
                shutil.rmtree(entry)
        if not result_kept:
            shutil.rmtree(ocr.queue.state_dir / "work")
        base = str(account_kb_manager().base_dir)
        owner = get_current_user()
        asyncio.run(
            knowledge.run_reindex_task(MINE, base, "rebuild", "library_search", owner=owner)
        )
        status = account_kb_manager().get_kb_entry(MINE)["status"]
    assert status == "ready"
    assert textless_files(ocr.folder()) == set()
    assert {row[1] for row in found(ocr.ask())} == {
        Path(name).name for name in chat.libraries()[MINE]
    }
    assert ocr.engine.calls == [151]


def rebuild(ocr) -> None:
    with account_context("bob"):
        base = str(account_kb_manager().base_dir)
        owner = get_current_user()
        asyncio.run(
            knowledge.run_reindex_task(MINE, base, "rebuild", "library_search", owner=owner)
        )
        assert account_kb_manager().get_kb_entry(MINE)["status"] == "ready"


def test_a_rebuild_recognizes_a_scan_from_before_recognition_existed(chat, ocr):
    chat.send(("a", "old.pdf", SCAN))
    ocr.index()
    # As it was then: the file is in the library, and nothing ever queued it.
    for row in ocr.queue.list_files():
        ocr.queue.drop_kb(row.kb_name)
    metadata = ocr.folder() / "metadata.json"
    known = json.loads(metadata.read_text())
    del known["adders"]
    metadata.write_text(json.dumps(known))

    rebuild(ocr)
    assert (ocr.states(), ocr.engine.calls) == (["queued"], [])
    rebuild(ocr)
    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [151])
    assert {row[1] for row in found(ocr.ask())} == {
        Path(name).name for name in chat.libraries()[MINE]
    }
    # Rebuilding gives nobody the right to change somebody's file.
    assert "adders" not in json.loads(metadata.read_text())

    rebuild(ocr)
    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [151])


def test_a_rebuild_is_complete_when_its_scans_cannot_be_queued(chat, ocr, monkeypatch):
    chat.send(("a", "old.pdf", SCAN))
    ocr.index()
    for row in ocr.queue.list_files():
        ocr.queue.drop_kb(row.kb_name)

    def full(*_args, **_kwargs):
        raise OSError("no space left")

    with monkeypatch.context() as patch:
        patch.setattr(ocr.queue, "enqueue_many", full)
        rebuild(ocr)
    assert ocr.states() == []
    rebuild(ocr)
    assert ocr.states() == ["queued"]


def test_an_upload_after_the_index_was_lost_does_not_pay_for_a_scan_again(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    for version in ocr.folder().glob("version-*"):
        shutil.rmtree(version)
    with account_context("bob"):
        for entry in get_path_service().get_parse_cache_root().iterdir():
            if entry.is_dir():
                shutil.rmtree(entry)
    ocr.upload("note.md", b"# Note")
    assert "scan.pdf" in {row[1] for row in found(ocr.ask())}
    ocr.recognize()
    assert ocr.engine.calls == [151]


def test_the_tutor_is_told_that_the_recognition_of_a_book_failed(chat, ocr):
    ocr.engine.broken = True
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    assert (chat.read()["outcome"], chat.read()["reason_code"]) == ("not_ready", "parsing")
    assert "Student files not read yet: 1." in ocr.ask()["notes"]
    ocr.recognize()
    # Not "too long, search it": no search can find anything in it.
    assert (chat.read()["outcome"], chat.read()["reason_code"]) == ("not_ready", "parse_failed")
    notes = ocr.ask()["notes"]
    assert "Student files unreadable: 1." in notes
    assert not any("not read yet" in note for note in notes)


@pytest.mark.parametrize("moment", ["before", "during"])
def test_a_book_waits_while_the_files_of_its_library_are_away(chat, ocr, moment):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    (row,) = ocr.queue.list_files()
    raw, away = ocr.folder() / "raw", ocr.folder() / "away"
    run = ocr.engine.run

    def leave(*args):
        raw.rename(away)
        return run(*args)

    if moment == "before":
        raw.rename(away)
    else:
        ocr.engine.run = leave
    ocr.recognize()
    service.forget_deleted_materials(row.kb_name)
    assert ocr.states() == ["queued"]
    assert ocr.engine.calls == ([] if moment == "before" else [151])
    away.rename(raw)
    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [151])


def test_a_book_of_a_library_that_is_gone_is_dropped(chat, ocr):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    shutil.rmtree(ocr.folder())
    ocr.recognize()
    assert (ocr.states(), ocr.engine.calls) == ([], [])


def test_another_file_that_vanishes_does_not_stop_a_book(chat, ocr, monkeypatch):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    raw = ocr.folder() / "raw"
    (raw / "conversation").rename(raw / "moved")
    # Sorted before the book, of the same size, and deleted once it has been listed.
    (raw / "gone.pdf").write_bytes(SCAN[:-1] + b"?")
    hashed = attachment_library.content_hash

    def vanishing(path):
        if path.name == "gone.pdf":
            path.unlink()
        return hashed(path)

    monkeypatch.setattr(attachment_library, "content_hash", vanishing)
    ocr.recognize()
    assert ocr.states() == ["ingested"]


def test_two_looks_at_once_do_not_take_each_other_for_a_task(tmp_path, monkeypatch):
    entry = {"status": "processing", "updated_at": "2026-01-01T00:00:00"}
    with library_work.working_on(tmp_path):
        assert library_work.is_worked_on(tmp_path, entry)
    with (tmp_path / library_work._LOCK).open("rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        # The other look ends while this one waits.
        ends = lambda _seconds: fcntl.flock(other, fcntl.LOCK_UN)  # noqa: E731
        monkeypatch.setattr(library_work, "time", SimpleNamespace(sleep=ends))
        assert not library_work.is_worked_on(tmp_path, entry)


def test_a_recognized_book_is_called_by_its_file_name_everywhere(chat, ocr):
    chat.send(("a", "lab guide.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    titles = {source["title"] for source in ocr.ask()["sources"]}
    with account_context("bob"):
        books = BookCatalog(is_admin=False, user_id=chat.id("bob"), request=CatalogRequest())
        (item,) = [book for book in books.build().items if book.kb_source == "user"]
    assert titles and item.file_name == "lab guide.pdf" and item.title == "lab guide"
    assert not any(re.search("[0-9a-f]{32}", title) for title in titles)


def test_a_second_book_of_the_same_name_is_told_apart_in_the_list(chat, ocr):
    chat.send(("a", "lab guide.pdf", SCAN), ("b", "lab guide.pdf", book(152)))
    ocr.index()
    with account_context("bob"):
        books = BookCatalog(is_admin=False, user_id=chat.id("bob"), request=CatalogRequest())
        titles = [book.title for book in books.build().items if book.kb_source == "user"]
    assert sorted(titles) == ["lab guide", "lab guide (2)"]


def test_the_discipline_label_is_charged_to_who_added_the_book(chat, ocr):
    paid_by = []

    class Labeler:
        def label(self, *_args):
            paid_by.append(ledger_path())
            return "engineering", ""

    ocr.queue._runner.discipline_labeler = Labeler()
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.recognize()
    with account_context("bob"):
        assert paid_by == [ledger_path()]


@pytest.mark.parametrize("when", ["before", "after"])
def test_the_same_scan_uploaded_beside_the_saved_one_is_read_too(chat, ocr, when):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    if when == "before":
        ocr.upload("mine.pdf", SCAN)
    ocr.recognize()
    if when == "after":
        ocr.upload("mine.pdf", SCAN)
    assert (ocr.states(), ocr.engine.calls) == (["ingested"], [151])
    assert (textless_files(ocr.folder()), audit_kb_coverage(ocr.folder())["status"]) == (
        set(),
        "complete",
    )


def test_a_file_whose_recognized_text_is_being_indexed_is_not_marked(chat, ocr, monkeypatch):
    chat.send(("a", "scan.pdf", SCAN))
    ocr.index()
    ocr.upload("note.md", b"# Sampling")
    (name,) = [name for name in chat.libraries()[MINE] if name.endswith(".pdf")]
    seen = []
    take_in = KbOps.index

    def index(self, path, **options):
        # As in a library with ``ocr_mode``: the file is stored just before it is indexed.
        record_textless_files(ocr.folder(), read=[name], textless=())
        os.utime(path, (0, 0))
        with account_context("bob"):
            files = asyncio.run(knowledge.list_kb_raw_files(MINE))["files"]
        seen.extend(row["name"] for row in files if row.get("textless"))
        return take_in(self, path, **options)

    monkeypatch.setattr(KbOps, "index", index)
    ocr.recognize()
    assert (seen, ocr.states()) == ([], ["ingested"])
