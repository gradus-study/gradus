"""Attachment saves exercise real account access, SQLite sessions and KB metadata."""

import asyncio
from datetime import datetime
import importlib
import io
import json
from pathlib import Path
import pickle
import subprocess
import threading
from types import SimpleNamespace

import pikepdf
import pytest
import pytest_asyncio

from deeptutor.access.knowledge import account_kb_manager
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.add_documents import DocumentAdder, add_documents, remove_raw_document
from deeptutor.knowledge.document_registry import (
    ensure_library_label,
)
from deeptutor.knowledge.metadata import MetadataReadError, read_library_metadata
from deeptutor.knowledge.staging import content_hash
from deeptutor.services.rag.attachment_library import (
    save_attachment_to_library as _save_attachment_to_library,
)
from deeptutor.services.rag.attachment_library import saved_material
from deeptutor.services.rag.upload_submission import UploadSubmission
from deeptutor.services.session import get_session_store
from deeptutor.services.session.attachments import get_attachment_store, resolve_attachment_original
from tests._support.libraries import create_library


async def save_attachment_to_library(*args, **kwargs):
    async def _verify_owner(sid: str) -> bool:
        return await get_session_store().get_session(sid) is not None

    async def _fallback_filename(sid: str, aid: str) -> str | None:
        for message in await get_session_store().get_messages(sid):
            for attachment in message.get("attachments") or ():
                if (
                    isinstance(attachment, dict)
                    and str(attachment.get("id") or attachment.get("attachment_id") or "") == aid
                ):
                    return str(attachment.get("filename") or "file")
        return None

    kwargs.setdefault("verify_owner", _verify_owner)
    kwargs.setdefault("fallback_filename", _fallback_filename)
    return await _save_attachment_to_library(*args, **kwargs)


PERSONAL = "account:kb:personal"


async def _service_search(service, query: str, metadata_file: Path) -> list[dict]:
    from deeptutor.services.rag.library_search_client import LibrarySearchClient

    client = LibrarySearchClient(service.url, service.token)
    result = await client.search(
        {
            "schema_version": "lib.search.v2",
            "library_ids": [ensure_library_label(metadata_file)],
            "plan": {
                "question": query,
                "keyword_queries": [{"query": query, "lane": "test", "recall_count": 20}],
                "candidate_cap": 20,
            },
            "limit": 20,
        }
    )
    return result["results"]


@pytest.mark.asyncio
async def test_uploaded_document_is_searchable_and_router_delete_removes_it(
    library, library_search, tmp_path
):
    from uuid import UUID

    from deeptutor.api.routers.knowledge import delete_kb_file

    manager, kb_dir = library
    source = tmp_path / "notes.txt"
    source.write_text("violet-orbit synthetic upload", encoding="utf-8")
    assert await add_documents("personal", [str(source)], str(manager.base_dir)) == 1

    found = await _service_search(library_search, "violet-orbit", kb_dir / "metadata.json")
    assert [row["passage"]["text"] for row in found] == ["violet-orbit synthetic upload"]
    UUID(found[0]["document_key"])
    UUID(found[0]["passage"]["chunk_id"])

    outcome = await delete_kb_file("personal", "notes.txt")
    assert outcome["status"] == "ok"
    assert not (kb_dir / "raw" / "notes.txt").exists()
    assert await _service_search(library_search, "violet-orbit", kb_dir / "metadata.json") == []


@pytest.mark.asyncio
async def test_failed_batch_coverage_writes_no_documents(library, library_search, tmp_path):
    from deeptutor.services.rag.library_search_client import LibrarySearchServiceError
    from deeptutor.services.rag.pipelines.library_search.coverage import (
        LibrarySearchCoverageError,
    )

    manager, _kb_dir = library
    readable = tmp_path / "readable.md"
    unreadable = tmp_path / "broken.docx"
    readable.write_text("amber-comet synthetic passage", encoding="utf-8")
    unreadable.write_bytes(b"not a document archive")

    with pytest.raises(RuntimeError, match="broken.docx"):
        await add_documents(
            "personal",
            [str(readable), str(unreadable)],
            str(manager.base_dir),
        )

    results = await _service_search(library_search, "amber-comet", _kb_dir / "metadata.json")
    assert [row["passage"]["text"] for row in results] == ["amber-comet synthetic passage"]


@pytest.mark.asyncio
async def test_mid_batch_service_failure_compensates_the_first_document(
    library, library_search, tmp_path, monkeypatch
):
    from deeptutor.services.rag.library_search_client import (
        LibrarySearchClient,
        LibrarySearchServiceError,
    )

    manager, kb_dir = library
    first = tmp_path / "first.md"
    second = tmp_path / "second.md"
    first.write_text("cobalt-planet first passage", encoding="utf-8")
    second.write_text("cobalt-moon second passage", encoding="utf-8")
    label = ensure_library_label(kb_dir / "metadata.json")
    client = LibrarySearchClient(library_search.url, library_search.token)
    await client.add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": "11111111-1111-4111-8111-111111111111",
            "vector_enabled": False,
            "passages": [
                {
                    "chunk_id": "00000000-0000-4000-8000-000000000007",
                    "text": "reserved synthetic chunk",
                    "search_view": "reserved synthetic chunk",
                    "page_index": None,
                    "source_digest": "synthetic-reservation",
                    "file_name": "reservation.md",
                    "page": None,
                    "page_label": None,
                    "locator_kind": "section",
                    "block_ids": [],
                    "page_source": None,
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "reserved synthetic chunk",
                    "section": None,
                    "ordinal": 0,
                    "metadata": {},
                }
            ],
        }
    )
    from uuid import UUID

    import deeptutor.services.rag.pipelines.library_search.pipeline as library_pipeline

    generated = iter(
        UUID(value)
        for value in (
            "00000000-0000-4000-8000-000000000008",
            "00000000-0000-4000-8000-000000000007",
        )
    )
    monkeypatch.setattr(library_pipeline, "uuid4", lambda: next(generated))

    with pytest.raises(
        LibrarySearchServiceError,
        match="add_document_http_409_operation_conflict",
    ):
        await add_documents(
            "personal",
            [str(first), str(second)],
            str(manager.base_dir),
        )

    assert await _service_search(library_search, "cobalt-planet", kb_dir / "metadata.json") == []
    assert [
        row["passage"]["text"]
        for row in await _service_search(library_search, "reserved", kb_dir / "metadata.json")
    ] == ["reserved synthetic chunk"]


@pytest_asyncio.fixture
async def recognition(monkeypatch, reset_ocr_service):
    from deeptutor.services.ocr_incremental import service
    from tests._support.clock import SimClock

    reset_ocr_service()
    clock = SimClock(0)
    monkeypatch.setattr(service, "SystemClock", lambda: clock)
    try:
        yield service.get_queue(), clock
    finally:
        await service.stop_ticker(timeout_s=1)
        reset_ocr_service()


@pytest.mark.asyncio
async def test_corrupt_metadata_during_save_keeps_library_unchanged(library):
    manager, kb_dir = library
    await original()
    submit, calls = submission(manager)
    damaged = b'{"attachment_saves":'

    def resolve_with_corrupt_metadata(*args):
        resolved = resolve_attachment_original(*args)
        (kb_dir / "metadata.json").write_bytes(damaged)
        return resolved

    with pytest.raises(MetadataReadError):
        await save_attachment_to_library(
            "session",
            "attachment",
            PERSONAL,
            resolve_original=resolve_with_corrupt_metadata,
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

    def refuse(*args):
        nonlocal recorded
        recorded = path.read_bytes()
        path.write_bytes(b'{"attachment_saves":')
        raise ValueError("dispatch refused")

    submit.dispatch = refuse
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
    create_library(manager, "personal")
    kb_dir = manager.base_dir / "personal"

    manager.set_default("personal")
    configure_library(manager, rag_provider="library_search")
    return manager, kb_dir


def configure_library(manager, **fields):
    path = manager.base_dir / "kb_config.json"
    catalog = json.loads(path.read_text())
    catalog["knowledge_bases"]["personal"].update(fields)
    path.write_text(json.dumps(catalog))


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

    def dispatch(_manager, name, paths, provider):
        calls.append((paths, provider))
        manager.update_kb_status(name, "error" if fail else "processing")
        return "task"

    return UploadSubmission(dispatch, None), calls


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

    # The library is bound to an embedding model the catalog no longer has.
    configure_library(manager, embedding_selection={"profile_id": "gone", "model_id": "gone"})

    calls = []
    submit = UploadSubmission(lambda *a: calls.append(a), None)
    with pytest.raises(ValueError, match="unavailable or changed"):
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
    create_library(shared, "restricted")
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


def test_stale_index_metadata_cannot_overwrite_saves_or_adders(library, monkeypatch):
    from deeptutor.knowledge import add_documents

    manager, kb_dir = library
    path = kb_dir / "metadata.json"
    adder = DocumentAdder("personal", str(manager.base_dir), rag_provider="library_search")

    class DuringIndexUpdate:
        @staticmethod
        def now():
            path.write_text(
                json.dumps(
                    {
                        "attachment_saves": {"a": "notes.txt"},
                        "adders": {"notes.txt": "u"},
                    }
                )
            )
            return datetime(2026, 1, 1)

    monkeypatch.setattr(add_documents, "datetime", DuringIndexUpdate)
    adder.update_metadata(1)
    manager.update_kb_status("personal", "error")
    metadata = json.loads(path.read_text())
    assert metadata["attachment_saves"] == {"a": "notes.txt"}
    assert metadata["adders"] == {"notes.txt": "u"}


@pytest.mark.asyncio
async def test_rename_moves_save_identity_with_adder(library):
    from deeptutor.api.routers.knowledge import MoveFilePayload, move_kb_file

    _, kb_dir = library
    path = kb_dir / "metadata.json"
    path.write_text(
        json.dumps(
            {"attachment_saves": {"a": "folder/notes.txt"}, "adders": {"folder/notes.txt": "u"}}
        )
    )
    source = kb_dir / "raw" / "folder" / "notes.txt"
    source.parent.mkdir()
    source.write_text("Synthetic notes")
    result = await move_kb_file(
        PERSONAL, MoveFilePayload(source="folder/notes.txt", dest_folder="renamed")
    )
    assert result == {"status": "ok", "path": "renamed/notes.txt"}
    assert not source.exists()
    assert (kb_dir / "raw" / "renamed" / "notes.txt").read_text() == "Synthetic notes"
    metadata = json.loads(path.read_text())
    assert metadata["attachment_saves"] == {"a": "renamed/notes.txt"}
    assert metadata["adders"] == {"renamed/notes.txt": "u"}


@pytest.mark.asyncio
async def test_real_upload_task_failure_and_retry(library, library_search, monkeypatch):
    from docx import Document
    from fastapi import BackgroundTasks

    from deeptutor.api.routers.attachments import AttachmentSaveRequest, save_attachment

    manager, kb_dir = library
    document = Document()
    document.add_paragraph("Synthetic conversation material")
    upload = io.BytesIO()
    document.save(upload)
    await original("notes.docx", upload.getvalue())
    attempts = []

    def process(command, **kwargs):
        attempts.append(command)
        if len(attempts) == 1:
            raise OSError("engine offline")
        # Keep extraction and indexing real while avoiding interpreter startup in this test.
        request = pickle.loads(Path(command[3]).read_bytes())
        module, name = request["callable_path"].split(":")
        result = getattr(importlib.import_module(module), name)(
            *request["args"], **request["kwargs"]
        )
        Path(command[4]).write_bytes(pickle.dumps({"ok": True, "result": result}))
        return SimpleNamespace(pid=2**30, poll=lambda: 0, communicate=lambda **_kwargs: (b"", b""))

    monkeypatch.setattr(subprocess, "Popen", process)
    tasks = BackgroundTasks()
    saved = await save_attachment(
        "session",
        "attachment",
        AttachmentSaveRequest(target_kb=PERSONAL),
        tasks,
    )
    first = saved.material_id
    await tasks()
    assert manager.get_kb_status("personal")["status"] == "error"
    tasks = BackgroundTasks()
    assert (
        await save_attachment(
            "session",
            "attachment",
            AttachmentSaveRequest(target_kb=PERSONAL),
            tasks,
        )
    ).material_id == first
    await tasks()
    assert manager.get_kb_status("personal")["status"] == "ready"
    assert len(attempts) == 2
    assert first in json.loads((kb_dir / "metadata.json").read_text())["file_hashes"]


@pytest.mark.asyncio
async def test_scanned_pdf_queues_budget_failure_persists_and_retries(library, recognition):
    from fastapi import BackgroundTasks

    from deeptutor.api.routers.attachments import AttachmentSaveRequest, save_attachment
    from deeptutor.services.ocr_incremental import service

    manager, kb_dir = library
    configure_library(manager, ocr_mode="modal_batch")
    with pikepdf.Pdf.new() as document:
        document.add_blank_page()
        out = io.BytesIO()
        document.save(out)
    await original("scan.pdf", out.getvalue())

    class BudgetRefused:
        def run_batch(self, files):
            return {row.file_id: "budget_exhausted" for row in files}

    queue, clock = recognition
    service.set_batch_runner(BudgetRefused())
    tasks = BackgroundTasks()
    saved = await save_attachment(
        "session",
        "attachment",
        AttachmentSaveRequest(target_kb=PERSONAL),
        tasks,
    )
    material = saved.material_id
    assert not tasks.tasks
    (row,) = queue.list_files()
    assert row.name == material and row.state == "queued"
    clock.set(61)
    queue.tick()
    assert queue.status(row.file_id).state == "failed_or_manual"
    assert queue.status(row.file_id).error == "budget_exhausted"
    assert (
        await save_attachment(
            "session",
            "attachment",
            AttachmentSaveRequest(target_kb=PERSONAL),
            tasks,
        )
    ).material_id == material
    assert queue.status(row.file_id).state == "queued"
    assert len(list((kb_dir / "raw").rglob("*.pdf"))) == 1


@pytest.mark.parametrize("ocr_mode", [None, "modal_batch"])
@pytest.mark.asyncio
async def test_waiting_for_the_metadata_does_not_block_the_server(
    library, recognition, ocr_mode, monkeypatch
):
    from deeptutor.services.file_io import PathLock

    manager, kb_dir = library
    configure_library(manager, ocr_mode=ocr_mode)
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
    metadata_lock = PathLock(kb_dir / "metadata.json").path

    def noted(self):
        if self.path == metadata_lock:
            takers.append(threading.get_ident())
        return locked(self)

    monkeypatch.setattr(PathLock, "locked", noted)
    for _ in range(2):
        held, release = threading.Event(), threading.Event()
        expired = []

        def hold_metadata():
            with PathLock(kb_dir / "metadata.json").locked():
                held.set()
                if not release.wait(timeout=2):
                    expired.append(True)

        holder = threading.Thread(target=hold_metadata)
        holder.start()
        assert await asyncio.to_thread(held.wait, 2)
        saving = asyncio.create_task(
            save_attachment_to_library(
                "session",
                "attachment",
                PERSONAL,
                resolve_original=resolve_attachment_original,
                submission=submit,
            )
        )
        try:
            await asyncio.sleep(0)
            assert not expired
            assert not saving.done()
        finally:
            release.set()
            await asyncio.to_thread(holder.join, 2)
            await asyncio.wait_for(saving, timeout=5)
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
async def test_a_used_name_is_not_given_to_another_file(library, gone, monkeypatch):
    from deeptutor.api.routers.knowledge import MoveFilePayload, move_kb_file
    from deeptutor.knowledge import add_documents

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
        manager.update_kb_status("personal", "ready")
        result = await move_kb_file(PERSONAL, MoveFilePayload(source=first, dest_folder=""))
        assert result == {"status": "ok", "path": "guide.txt"}
    else:
        adder = DocumentAdder("personal", str(manager.base_dir), rag_provider="library_search")

        class DuringIndexUpdate:
            @staticmethod
            def now():
                remove_raw_document(kb_dir, kb_dir / "raw" / first)
                return datetime(2026, 1, 1)

        monkeypatch.setattr(add_documents, "datetime", DuringIndexUpdate)
        adder.update_metadata(1)
    assert await save("b", b"second") != first
    assert not (kb_dir / "raw" / first).exists()
