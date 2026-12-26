"""Attachment saves exercise real account access, SQLite sessions and KB metadata."""

import asyncio
import io
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pikepdf
import pytest

from deeptutor.access.knowledge import account_kb_manager
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.add_documents import DocumentAdder, remove_raw_document
from deeptutor.knowledge.metadata import MetadataReadError
from deeptutor.knowledge.staging import content_hash
from deeptutor.services.rag.attachment_library import save_attachment_to_library, saved_material
from deeptutor.services.rag.upload_submission import UploadSubmission
from deeptutor.services.session import get_session_store
from deeptutor.services.session.attachments import get_attachment_store, resolve_attachment_original

PERSONAL = "account:kb:personal"


@pytest.mark.asyncio
async def test_corrupt_metadata_during_save_keeps_library_unchanged(library, monkeypatch):
    from deeptutor.services.rag import attachment_library

    manager, kb_dir = library
    await original()
    submit, calls = submission(manager)
    real_hash = attachment_library.content_hash
    damaged = b'{"attachment_saves":'

    def corrupt_after_lookup(path):
        digest = real_hash(path)
        (kb_dir / "metadata.json").write_bytes(damaged)
        return digest

    monkeypatch.setattr(attachment_library, "content_hash", corrupt_after_lookup)
    with pytest.raises(MetadataReadError):
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
    assert (kb_dir / "metadata.json").read_bytes() == damaged
    assert not list((kb_dir / "raw").rglob("*"))
    assert not (kb_dir / ".unfinished-copy").exists()
    assert not calls


@pytest.mark.asyncio
async def test_failed_save_cleanup_keeps_record_and_can_be_retried(library, caplog):
    manager, kb_dir = library
    await original()
    submit, calls = submission(manager)
    path = kb_dir / "metadata.json"
    recorded = None

    async def refuse(*args):
        nonlocal recorded
        recorded = path.read_bytes()
        path.write_bytes(b'{"attachment_saves":')
        raise ValueError("dispatch refused")

    submit.submit_saved = refuse
    with pytest.raises(ValueError, match="dispatch refused"):
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
    assert "Could not clean up attachment" in caplog.text
    saved = json.loads(recorded)
    material = saved["attachment_saves"]["attachment"]
    assert (kb_dir / "raw" / material).is_file()
    assert material in saved["unfinished_files"]
    assert path.read_bytes() == b'{"attachment_saves":'
    path.write_bytes(recorded)
    retry, _ = submission(manager)
    assert (
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=retry,
        )
        == material
    )


@pytest.mark.asyncio
async def test_conversation_delete_leaves_library_with_unreadable_metadata(library):
    manager, kb_dir = library
    await original()
    submit, _ = submission(manager)
    material = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    path = kb_dir / "metadata.json"
    path.write_bytes(b'{"adders":')
    assert await asyncio.wait_for(get_session_store().delete_session("session"), timeout=5)
    assert path.read_bytes() == b'{"adders":'
    assert (kb_dir / "raw" / material).is_file()


@pytest.fixture
def library():
    manager = account_kb_manager()
    kb_dir = manager.base_dir / "personal"
    (kb_dir / "raw").mkdir(parents=True)
    (kb_dir / "metadata.json").write_text("{}")
    manager.register_knowledge_base("personal")
    manager.set_default("personal")
    manager.config["knowledge_bases"]["personal"]["rag_provider"] = "tm_fts"
    manager._save_config()
    return manager, kb_dir


async def original(filename="notes.txt", data=b"conversation material", attachment="attachment"):
    store = get_session_store()
    if not await store.get_session("session"):
        await store.create_session(session_id="session")
    await store.add_message(
        "session", "user", "notes", attachments=[{"id": attachment, "filename": filename}]
    )
    await get_attachment_store().put(
        session_id="session", attachment_id=attachment, filename=filename, data=data
    )


def submission(manager, *, fail=False):
    calls = []

    def dispatch(_manager, name, paths, provider, snapshot):
        calls.append((paths, provider, snapshot))
        manager.update_kb_status(name, "error" if fail else "processing")
        return "task"

    return UploadSubmission(lambda _: None, lambda *_: None, dispatch, None), calls


@pytest.mark.asyncio
async def test_save_copies_and_is_idempotent(library):
    manager, kb_dir = library
    await original()
    submit, calls = submission(manager)
    first = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    assert (
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
        == first
    )
    assert len(calls) == 1
    assert (kb_dir / "raw" / first).read_bytes() == b"conversation material"
    metadata = json.loads((kb_dir / "metadata.json").read_text())
    assert metadata["attachment_saves"]["attachment"] == first
    assert metadata["adders"][first]


@pytest.mark.asyncio
async def test_failed_indexing_retries_same_copy(library):
    manager, kb_dir = library
    await original()
    submit, calls = submission(manager, fail=True)
    first = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    assert manager.get_kb_status("personal")["status"] == "error"
    assert (
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
        == first
    )
    assert len(calls) == 2
    assert len(list((kb_dir / "raw").rglob("*.txt"))) == 1


@pytest.mark.asyncio
async def test_rejection_before_dispatch_keeps_library_status(library):
    manager, _ = library
    await original()
    manager.update_kb_status("personal", "processing")

    def refuse(*_):
        raise ValueError("embedding binding changed")

    calls = []
    submit = UploadSubmission(refuse, lambda *_: None, lambda *a: calls.append(a), None)
    with pytest.raises(ValueError, match="binding changed"):
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
    assert manager.get_kb_status("personal")["status"] == "processing"
    assert not calls


@pytest.mark.asyncio
async def test_delete_then_save_clears_identity_even_without_index(library):
    manager, kb_dir = library
    await original()
    submit, _ = submission(manager)
    first = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    remove_raw_document(kb_dir, kb_dir / "raw" / first)
    metadata = json.loads((kb_dir / "metadata.json").read_text())
    assert first not in metadata["adders"]
    assert metadata["attachment_saves"] == {}
    second = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    assert (kb_dir / "raw" / second).exists()
    metadata = json.loads((kb_dir / "metadata.json").read_text())
    assert metadata["attachment_saves"] == {"attachment": second} and metadata["adders"][second]


@pytest.mark.asyncio
async def test_content_exists_records_identity_without_copy_or_adder_transfer(library):
    manager, kb_dir = library
    await original()
    existing = kb_dir / "raw" / "existing.txt"
    existing.write_bytes(b"conversation material")
    (kb_dir / "metadata.json").write_text(
        json.dumps(
            {
                "file_hashes": {"existing.txt": content_hash(existing)},
                "adders": {"existing.txt": "other"},
            }
        )
    )
    submit, calls = submission(manager)
    assert (
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
        == "existing.txt"
    )
    assert not calls
    assert list((kb_dir / "raw").iterdir()) == [existing]
    metadata = json.loads((kb_dir / "metadata.json").read_text())
    assert metadata["adders"]["existing.txt"] == "other"
    assert metadata["attachment_saves"]["attachment"] == "existing.txt"


@pytest.mark.asyncio
async def test_foreign_session_rejected_before_identity_lookup(library, make_user):
    from deeptutor.access.account import account_context

    manager, _ = library
    await original()
    submit, _ = submission(manager)
    await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    other = make_user("other-saver", role="user")
    with account_context(other.id), pytest.raises(PermissionError):
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )


@pytest.mark.asyncio
async def test_target_access_uses_real_access_error(library, make_user):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import admin_kb_manager

    manager, _ = library
    shared = admin_kb_manager()
    (shared.base_dir / "restricted" / "raw").mkdir(parents=True)
    shared.register_knowledge_base("restricted")
    student = make_user("saving-student", role="user")
    submit, calls = submission(manager)
    with account_context(student.id):
        await original()
        with pytest.raises(AccessError) as caught:
            await save_attachment_to_library(
                "session",
                "attachment",
                "admin:kb:restricted",
                resolve_original=resolve_attachment_original,
                submission=submit,
            )
    assert caught.value.status_code == 403
    assert not calls


def test_stale_index_metadata_cannot_overwrite_saves_or_adders(library):
    from deeptutor.knowledge.add_documents import _write_metadata

    manager, kb_dir = library
    path = kb_dir / "metadata.json"
    path.write_text(
        json.dumps({"attachment_saves": {"a": "notes.txt"}, "adders": {"notes.txt": "u"}})
    )
    _write_metadata(path, {"last_updated": "now"})
    manager.update_kb_status("personal", "error")
    metadata = json.loads(path.read_text())
    assert metadata["attachment_saves"] == {"a": "notes.txt"}
    assert metadata["adders"] == {"notes.txt": "u"}


def test_rename_moves_save_identity_with_adder(library):
    from deeptutor.api.routers.knowledge import _move_material_adders

    _, kb_dir = library
    path = kb_dir / "metadata.json"
    path.write_text(
        json.dumps(
            {"attachment_saves": {"a": "folder/notes.txt"}, "adders": {"folder/notes.txt": "u"}}
        )
    )
    _move_material_adders(kb_dir, ["folder/notes.txt"], "folder", "renamed")
    metadata = json.loads(path.read_text())
    assert metadata["attachment_saves"] == {"a": "renamed/notes.txt"}
    assert metadata["adders"] == {"renamed/notes.txt": "u"}


@pytest.mark.asyncio
async def test_real_upload_task_failure_and_retry(library, monkeypatch):
    from fastapi import BackgroundTasks

    from deeptutor.api.routers.knowledge import _upload_submission

    manager, kb_dir = library
    await original()
    attempts = []

    async def process(self, files):
        from deeptutor.knowledge.add_documents import DocumentIndexFailure, DocumentIndexResult

        attempts.append(files)
        if len(attempts) == 1:
            return DocumentIndexResult([], [DocumentIndexFailure(files[0], "engine offline")])
        for path in files:
            self._record_successful_hash(path)
        return DocumentIndexResult(files, [])

    monkeypatch.setattr(DocumentAdder, "process_new_documents", process)
    tasks = BackgroundTasks()
    first = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=_upload_submission(tasks),
    )
    await tasks()
    assert manager.get_kb_status("personal")["status"] == "error"
    tasks = BackgroundTasks()
    assert (
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=_upload_submission(tasks),
        )
        == first
    )
    await tasks()
    assert manager.get_kb_status("personal")["status"] == "ready"
    assert len(attempts) == 2
    assert first in json.loads((kb_dir / "metadata.json").read_text())["file_hashes"]


@pytest.mark.asyncio
async def test_scanned_pdf_queues_budget_failure_persists_and_retries(
    library, tmp_path, monkeypatch
):
    from fastapi import BackgroundTasks

    from deeptutor.api.routers.knowledge import _upload_submission
    from deeptutor.services.ocr_incremental import service
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.queue import IncrementalQueue

    manager, kb_dir = library
    manager.config["knowledge_bases"]["personal"]["ocr_mode"] = "modal_batch"
    manager._save_config()
    with pikepdf.Pdf.new() as document:
        document.add_blank_page()
        out = io.BytesIO()
        document.save(out)
    await original("scan.pdf", out.getvalue())

    class BudgetRefused:
        def run_batch(self, files):
            return {row.file_id: "budget_exhausted" for row in files}

    clock = SimClock(0)
    queue = IncrementalQueue(tmp_path / "queue", clock=clock, runner=BudgetRefused())
    monkeypatch.setattr(service, "get_queue", lambda: queue)
    monkeypatch.setattr(service, "ensure_ticker", lambda: None)
    tasks = BackgroundTasks()
    submit = _upload_submission(tasks)
    material = await save_attachment_to_library(
        "session",
        "attachment",
        PERSONAL,
        resolve_original=resolve_attachment_original,
        submission=submit,
    )
    assert not tasks.tasks
    (row,) = queue.list_files()
    assert row.name == material and row.state == "queued"
    clock.set(61)
    queue.tick()
    assert queue.status(row.file_id).state == "failed_or_manual"
    assert queue.status(row.file_id).error == "budget_exhausted"
    assert (
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
        == material
    )
    assert queue.status(row.file_id).state == "queued"
    assert len(list((kb_dir / "raw").rglob("*.pdf"))) == 1


@pytest.mark.parametrize("ocr_mode", [None, "modal_batch"])
@pytest.mark.asyncio
async def test_waiting_for_the_metadata_does_not_block_the_server(
    library, tmp_path, monkeypatch, ocr_mode
):
    from deeptutor.services.file_io import PathLock
    from deeptutor.services.ocr_incremental import service
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.queue import IncrementalQueue

    manager, kb_dir = library
    manager.config["knowledge_bases"]["personal"]["ocr_mode"] = ocr_mode
    manager._save_config()
    queue = IncrementalQueue(tmp_path / "queue", clock=SimClock(0), runner=None)
    monkeypatch.setattr(service, "get_queue", lambda: queue)
    monkeypatch.setattr(service, "ensure_ticker", lambda: None)
    await original("scan.pdf", b"%PDF-1.4 synthetic")
    submit, _ = submission(manager)
    submit.queue_scope = lambda _ref: SimpleNamespace(
        key="k", base_dir=str(manager.base_dir), owner="u", name="personal"
    )
    # Someone else may hold the lock at any step, so no step may take it on the loop's thread.
    # Held locks alone would miss a step that happens to run just after a release.
    loop_thread = threading.get_ident()
    takers = []
    locked = PathLock.locked

    def noted(self):
        if self.path == metadata_lock:
            takers.append(threading.get_ident())
        return locked(self)

    metadata_lock = PathLock((kb_dir / "metadata.json").resolve()).path
    monkeypatch.setattr(PathLock, "locked", noted)
    for _ in range(2):
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )
    assert takers and loop_thread not in takers


@pytest.mark.asyncio
async def test_a_saved_file_keeps_the_name_the_student_gave_it(library):
    _, kb_dir = library
    submit, _ = submission(library[0])
    names = []
    for index, data in enumerate((b"first", b"second")):
        await original("lab guide.txt", data, attachment=f"a{index}")
        names.append(
            await save_attachment_to_library(
                "session",
                f"a{index}",
                PERSONAL,
                resolve_original=resolve_attachment_original,
                submission=submit,
            )
        )
    assert [Path(name).name for name in names] == ["lab guide.txt", "lab guide (2).txt"]
    assert [(kb_dir / "raw" / name).read_bytes() for name in names] == [b"first", b"second"]
    # A file that vanished without being deleted here must not lend its name to an older record.
    (kb_dir / "raw" / names[0]).unlink()
    await original("lab guide.txt", b"third", attachment="a2")
    again = await save_attachment_to_library(
        "session", "a2", PERSONAL, resolve_original=resolve_attachment_original, submission=submit
    )
    assert again == names[0]
    assert (saved_material(kb_dir, "a0"), saved_material(kb_dir, "a2")) == (None, again)


@pytest.mark.parametrize("gone", ["moved", "deleted while another file is indexed"])
@pytest.mark.asyncio
async def test_a_used_name_is_not_given_to_another_file(library, gone):
    from deeptutor.api.routers.knowledge import _move_material_adders
    from deeptutor.knowledge.add_documents import _write_metadata

    manager, kb_dir = library
    submit, _ = submission(manager)

    async def save(attachment, data):
        await original("guide.txt", data, attachment=attachment)
        return await save_attachment_to_library(
            "session",
            attachment,
            PERSONAL,
            resolve_original=resolve_attachment_original,
            submission=submit,
        )

    first = await save("a", b"first")
    if gone == "moved":
        (kb_dir / "raw" / first).rename(kb_dir / "raw" / "guide.txt")
        _move_material_adders(kb_dir, [first], first, "guide.txt")
    else:
        before = json.loads((kb_dir / "metadata.json").read_text())
        remove_raw_document(kb_dir, kb_dir / "raw" / first)
        _write_metadata(kb_dir / "metadata.json", before)
    assert await save("b", b"second") != first
    assert not (kb_dir / "raw" / first).exists()
