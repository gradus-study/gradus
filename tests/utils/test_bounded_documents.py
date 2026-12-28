# MIT-licensed project file (not derived from DeepTutor sources).
"""A student's file can never stall the service or use up its memory."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import zipfile

import pytest

from deeptutor.multi_user.notes import docx_converter
from deeptutor.runtime import isolated_worker as iw
from deeptutor.services import office_preview
from deeptutor.services.practice import importing
from deeptutor.utils import document_extractor as de
from deeptutor.utils import pdf_backend, process_limits
from deeptutor.utils.pdf_backend import _pool
from tests._support.timing import HANG_GUARD_S, eventually
from tests.attachments import stored

needs_posix = pytest.mark.skipif(os.name != "posix", reason="memory limits need POSIX")

SHEET = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
MB = 1024 * 1024


def workbook(sheet: str | None = None, **parts: bytes) -> bytes:
    """A real one-sheet workbook, optionally with another sheet body and further parts."""
    from openpyxl import Workbook

    plain, output = io.BytesIO(), io.BytesIO()
    book = Workbook()
    book.active.append(["题目", "答案"])
    book.active.append(["1+1", 2])
    book.save(plain)
    with zipfile.ZipFile(plain) as source:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for info in source.infolist():
                replace = sheet is not None and info.filename == "xl/worksheets/sheet1.xml"
                target.writestr(info.filename, sheet if replace else source.read(info))
            for name, data in parts.items():
                target.writestr(name.replace("__", "."), data)
    return output.getvalue()


def sparse_workbook(rows: int) -> bytes:
    """Each row holds one value in the last column, so its text has 16,384 cells."""
    cells = (f'<row r="{n}"><c r="XFD{n}"><v>{n}</v></c></row>' for n in range(1, rows + 1))
    return workbook(SHEET + "".join(cells) + "</sheetData></worksheet>")


def document(text: str = "正文") -> bytes:
    from docx import Document

    doc, output = Document(), io.BytesIO()
    doc.add_paragraph(text)
    doc.save(output)
    return output.getvalue()


def record(name: str, data: bytes) -> dict:
    return {"id": name, "filename": name, "path": stored(data)}


def encrypted_pdf() -> bytes:
    import pikepdf

    output = io.BytesIO()
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        pdf.save(output, encryption=pikepdf.Encryption(owner="o", user="u"))
    return output.getvalue()


# ---- archives -----------------------------------------------------------------------------------


def test_ordinary_office_files_pass() -> None:
    de.check_office_archive(workbook(), "a.xlsx")
    de.check_office_archive(document(), "a.docx")
    # A blank picture compresses 1000 times and is harmless.
    de.check_office_archive(workbook(blank__bmp=bytes(3 * MB)), "a.xlsx")


@pytest.mark.parametrize(
    "limit,value,parts,message",
    [
        ("_OFFICE_MAX_MEMBERS", 5, {}, "too many parts"),
        ("_OFFICE_MAX_TOTAL_BYTES", 2 * MB, {"a__png": bytes(3 * MB)}, "unpacks to more than 2 MB"),
        ("_OFFICE_MAX_TEXT_MEMBER_BYTES", MB, {"a__xml": bytes(2 * MB)}, "text part over 1 MB"),
        ("_OFFICE_MAX_TEXT_BYTES", MB, {"a__xml": bytes(2 * MB)}, "more than 1 MB of text"),
        ("_OFFICE_MAX_TEXT_RATIO", 200, {"a__xml": bytes(2 * MB)}, "packed in an unusual way"),
        # A renamed part is not taken for a picture.
        ("_OFFICE_MAX_TEXT_RATIO", 200, {"a__bin": bytes(2 * MB)}, "packed in an unusual way"),
    ],
)
def test_oversized_archives_are_refused_before_unpacking(
    monkeypatch, limit, value, parts, message
) -> None:
    data = workbook(**parts)
    monkeypatch.setattr(de, limit, value)
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda *_: pytest.fail("unpacked"))
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *_: pytest.fail("unpacked"))
    with pytest.raises(de.DocumentTooLargeError, match=message):
        de.extract_text_from_bytes("a.xlsx", data)


def test_a_huge_archive_directory_is_refused_before_it_is_read(monkeypatch) -> None:
    data = bytearray(workbook())
    end = data.rfind(b"PK\x05\x06")
    data[end + 12 : end + 16] = (50 * MB).to_bytes(4, "little")
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("directory was read"))
    with pytest.raises(de.DocumentTooLargeError, match="too many parts"):
        de.check_office_archive(bytes(data), "a.xlsx")


def test_the_directory_format_for_huge_archives_is_refused_before_it_is_read(monkeypatch) -> None:
    """Its small-archive record may claim a tiny directory while the real one holds millions."""
    data = workbook()
    end = data.rfind(b"PK\x05\x06")
    locator = b"PK\x06\x07" + bytes(16)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("directory was read"))
    for ending in (data[end:], data[end:-2] + b"\x08\x00" + b"PK\x05\x06note"):
        with pytest.raises(de.DocumentTooLargeError, match="too many parts"):
            de.check_office_archive(data[:end] + locator + ending, "a.xlsx")


def test_a_second_end_record_cannot_hide_a_huge_directory(monkeypatch) -> None:
    data = bytearray(workbook())
    end = data.rfind(b"PK\x05\x06")
    data[end + 12 : end + 16] = (50 * MB).to_bytes(4, "little")
    comment = b"PK\x05\x06" + bytes(18)
    data[end + 20 : end + 22] = len(comment).to_bytes(2, "little")
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("directory was read"))
    with pytest.raises(de.DocumentTooLargeError, match="too many parts"):
        de.check_office_archive(bytes(data) + comment, "a.xlsx")


def test_a_sheet_may_be_larger_than_other_text(monkeypatch) -> None:
    monkeypatch.setattr(de, "_OFFICE_MAX_TEXT_MEMBER_BYTES", MB)
    monkeypatch.setattr(de, "_OFFICE_MAX_SHEET_BYTES", 2 * MB)
    monkeypatch.setattr(de, "_OFFICE_MAX_TEXT_RATIO", 10**6)
    de.check_office_archive(workbook(" " * (MB + 1)), "a.xlsx")
    with pytest.raises(de.DocumentTooLargeError, match="text part over 2 MB"):
        de.check_office_archive(workbook(" " * (2 * MB + 1)), "a.xlsx")
    with pytest.raises(de.DocumentTooLargeError, match="text part over 1 MB"):
        de.check_office_archive(workbook(xl__xml=bytes(MB + 1)), "a.xlsx")


def test_a_sheet_that_breaks_while_it_is_read_is_a_damaged_file() -> None:
    body = SHEET + '<row r="1"><c r="A1" t="s"><v>7</v></c></row></sheetData></worksheet>'
    with pytest.raises(de.CorruptDocumentError):
        de.extract_text_from_bytes("a.xlsx", workbook(body))


@pytest.mark.parametrize("ending", "mpg mpeg asf webm mkv aac glb MPG".split())
def test_videos_sounds_and_models_do_not_count_as_text(monkeypatch, ending) -> None:
    monkeypatch.setattr(de, "_OFFICE_MAX_TEXT_MEMBER_BYTES", MB)
    de.check_office_archive(workbook(**{f"ppt/media/media1__{ending}": bytes(2 * MB)}), "a.pptx")


# ---- the reading process ------------------------------------------------------------------------


@pytest.mark.wall_clock
@pytest.mark.asyncio
async def test_office_attachments_are_read_elsewhere_while_the_service_answers(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        pytest.fail("parsed inside the service")

    monkeypatch.setattr(de, "extract_documents_from_records", forbidden)
    ticks: list[float] = []

    async def ticker() -> None:
        while True:
            ticks.append(time.perf_counter())
            await asyncio.sleep(0.01)  # noqa: TID251 -- loop-responsiveness probe has no event source

    records = [
        record("a.xlsx", workbook()),
        record("a.docx", document()),
        record("bad.docx", b"PK\x03\x04 broken"),
    ]
    task = asyncio.create_task(ticker())
    texts, updated = await de.extract_chat_documents(records)
    task.cancel()
    assert "1+1\t2" in texts[0] and "正文" in texts[1]
    assert "could not be read" in texts[2]
    assert [item["filename"] for item in updated] == [item["filename"] for item in records]
    assert len(ticks) > 10
    assert max(b - a for a, b in zip(ticks, ticks[1:])) < 0.25

    texts, _ = await de.extract_chat_documents([record("locked.pdf", encrypted_pdf())])
    assert "encrypted" in texts[0]


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="memory limits need POSIX")
async def test_a_workbook_that_unfolds_in_memory_only_stops_its_own_process() -> None:
    # 2.9 MB of this kind once used up 3 GB. The archive itself looks ordinary.
    data = sparse_workbook(20_000)
    assert len(data) < MB
    de.check_office_archive(data, "sparse.xlsx")
    with pytest.raises(iw.IsolatedWorkerError) as error:
        await iw.run_in_isolated_process(
            "deeptutor.utils.document_extractor:extract_text_from_bytes",
            "sparse.xlsx",
            data,
            timeout=60,
            memory_bytes=250 * MB,
        )
    assert error.value.remote_type == "DocumentTooLargeError"
    assert "too much memory" in str(error.value)


def test_the_memory_limit_applies_to_blocking_calls_too() -> None:
    if os.name != "posix":
        pytest.skip("memory limits need POSIX")
    size = 200 * MB
    with pytest.raises(iw.IsolatedWorkerError) as error:
        iw.run_in_isolated_process_sync("builtins:bytearray", size, memory_bytes=100 * MB)
    assert error.value.remote_type == "MemoryError"


def text_pdf(path: Path, pages: int = 1) -> Path:
    import pikepdf

    with pikepdf.Pdf.new() as pdf:
        for number in range(pages):
            page = pdf.add_blank_page()
            page.obj.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(
                    F1=pikepdf.Dictionary(
                        Type=pikepdf.Name.Font,
                        Subtype=pikepdf.Name.Type1,
                        BaseFont=pikepdf.Name.Helvetica,
                    )
                )
            )
            text = f"BT /F1 12 Tf 50 700 Td (scanned book {number}) Tj ET"
            page.obj.Contents = pdf.make_stream(text.encode())
        pdf.save(path)
    return path


def allocate(_document, size: int) -> int:
    """A stand-in for a PDF operation that needs ``size`` bytes."""
    return len(bytearray(size))


def child_environment(_document, name: str) -> str | None:
    return os.environ.get(name)


@needs_posix
def test_limited_readers_start_and_read_with_this_python(tmp_path) -> None:
    """Free-threaded Python (production) once hit the limit while importing its libraries."""
    path = text_pdf(tmp_path / "book.pdf", pages=3)
    read = "deeptutor.utils.document_extractor:extract_text_from_path"
    assert "scanned book 2" in iw.run_in_isolated_process_sync(read, str(path))
    sheet = tmp_path / "sheet.xlsx"
    sheet.write_bytes(workbook())
    assert "1+1" in iw.run_in_isolated_process_sync(read, str(sheet))
    # Returning a value takes twice its size. That fits, and the limit still holds.
    limit = process_limits.DOCUMENT_MEMORY_BYTES
    assert len(iw.run_in_isolated_process_sync("builtins:bytes", limit // 4)) == limit // 4
    with pytest.raises(iw.IsolatedWorkerError) as error:
        iw.run_in_isolated_process_sync("builtins:bytearray", limit)
    assert error.value.remote_type == "MemoryError"


@needs_posix
def test_the_long_lived_pdf_readers_start_and_keep_their_limit(tmp_path) -> None:
    path = text_pdf(tmp_path / "book.pdf", pages=3)
    limit = process_limits.PDF_POOL_MEMORY_BYTES
    pdf_backend.shutdown()
    try:
        assert "scanned book 2" in pdf_backend.page_texts(path)[2]
        assert pdf_backend.render_page(path, 0).startswith(b"\x89PNG")
        assert _pool.call(allocate, path, limit // 2, timeout=60) == limit // 2
        with pytest.raises(MemoryError):
            _pool.call(allocate, path, limit, timeout=60)
        # The same process still works.
        assert pdf_backend.page_count(path) == 3
    finally:
        pdf_backend.shutdown()


@needs_posix
def test_limited_processes_get_the_startup_setting(monkeypatch, tmp_path) -> None:
    """Every kind of limited child needs it, whichever Python runs these tests."""
    names = list(process_limits.STARTUP_ENVIRONMENT)
    values = [process_limits.STARTUP_ENVIRONMENT[name] for name in names]
    path = text_pdf(tmp_path / "book.pdf")
    pdf_backend.shutdown()
    try:
        found = [_pool.call(child_environment, path, name, timeout=60) for name in names]
        assert found == values
    finally:
        pdf_backend.shutdown()
    for name in names:
        monkeypatch.delenv(name)
    assert [iw.run_in_isolated_process_sync("os:getenv", name) for name in names] == values
    assert asyncio.run(iw.run_in_isolated_process("os:getenv", names[0])) == values[0]


def running(marker: str) -> list[int]:
    found = []
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if marker in entry.read_bytes().decode(errors="replace").split("\0"):
                found.append(int(entry.parent.name))
        except OSError:
            continue
    return found


OLD_SLIDES = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 old format"
needs_proc = pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="needs /proc")


@needs_proc
@pytest.mark.asyncio
async def test_cancelling_or_timing_out_also_stops_processes_the_reader_started() -> None:
    async def started(marker: str) -> None:
        async with asyncio.timeout(20):
            while not running(marker):
                await asyncio.sleep(0.02)  # noqa: TID251 -- subprocess readiness has no event source

    call = asyncio.create_task(
        iw.run_in_isolated_process("subprocess:run", ["sleep", "3131.5"], timeout=60)
    )
    await started("3131.5")
    call.cancel()
    # The guard is shorter than the 45 s conversion limit: a stop that only lands at that limit fails here.
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(HANG_GUARD_S):
            await call
    assert running("3131.5") == []

    with pytest.raises(iw.IsolatedWorkerTimeout):
        await iw.run_in_isolated_process("subprocess:run", ["sleep", "3232.5"], timeout=1.5)
    assert running("3232.5") == []

    with pytest.raises(iw.IsolatedWorkerTimeout):
        await asyncio.to_thread(
            iw.run_in_isolated_process_sync, "subprocess:run", ["sleep", "3333.5"], timeout=1.5
        )
    assert running("3333.5") == []


@needs_proc
@pytest.mark.asyncio
async def test_many_students_never_start_more_readers_than_the_limit() -> None:
    calls = [
        asyncio.create_task(iw.run_in_isolated_process("time:sleep", 0.3, timeout=30))
        for _ in range(iw.MAX_CONCURRENT_ISOLATED_WORKERS * 3)
    ]
    most = 0
    while not all(call.done() for call in calls):
        children = Path(f"/proc/self/task/{os.getpid()}/children").read_text().split()
        readers = set(map(int, children)) & set(running("deeptutor.runtime.worker_process"))
        most = max(most, len(readers))
        await asyncio.sleep(0.02)  # noqa: TID251 -- subprocess slot observation has no event source
    await asyncio.gather(*calls)
    assert most == iw.MAX_CONCURRENT_ISOLATED_WORKERS


# ---- other ways a student's file gets in --------------------------------------------------------


@pytest.mark.asyncio
async def test_note_and_question_imports_are_isolated_and_keep_their_messages(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        pytest.fail("parsed inside the service")

    monkeypatch.setattr(docx_converter, "docx_to_markdown", forbidden)
    monkeypatch.setattr(importing, "preview", forbidden)
    convert = docx_converter.docx_to_markdown_isolated
    assert await convert(document("笔记"), "n.docx") == "笔记"
    with pytest.raises(docx_converter.DocxConversionError, match="not a valid Word document"):
        await convert(b"PK\x03\x04 broken", "n.docx")

    parsed = await importing.preview_isolated(workbook(), "q.xlsx")
    assert parsed["questions"][0]["question"] == "1+1"
    with pytest.raises(ValueError, match="not a zip file"):
        await importing.preview_isolated(b"broken", "q.xlsx")


@pytest.mark.asyncio
async def test_a_failed_import_hides_server_paths_but_logs_them(monkeypatch, caplog) -> None:
    async def denied(*_args, **_kwargs):
        raise iw.IsolatedWorkerError("denied: /srv/secret", remote_type="PermissionError")

    monkeypatch.setattr(importing, "run_in_isolated_process", denied)
    with pytest.raises(ValueError) as shown:
        await importing.preview_isolated(workbook(), "q.xlsx")
    assert "/srv" not in str(shown.value)
    assert "/srv/secret" in caplog.text


@pytest.mark.asyncio
async def test_a_stopped_reader_gives_import_errors_students_can_read(monkeypatch) -> None:
    async def late(*_args, **_kwargs):
        raise iw.IsolatedWorkerTimeout("late")

    monkeypatch.setattr(iw, "run_in_isolated_process", late)
    monkeypatch.setattr(importing, "run_in_isolated_process", late)
    with pytest.raises(docx_converter.DocxConversionError, match="too long"):
        await docx_converter.docx_to_markdown_isolated(document(), "n.docx")
    with pytest.raises(ValueError, match="too long"):
        await importing.preview_isolated(workbook(), "q.xlsx")
    with pytest.raises(de.DocumentTimeoutError, match="longer than"):
        await de.extract_text_from_bytes_isolated("n.docx", document())


@needs_proc
@pytest.mark.asyncio
async def test_office_conversion_checks_archives_shares_slots_and_stops(
    monkeypatch, tmp_path
) -> None:
    soffice = tmp_path / "soffice"
    soffice.write_text("#!/bin/sh\nsleep 3434.5\n")
    soffice.chmod(0o755)
    monkeypatch.setattr(office_preview.shutil, "which", lambda _: str(soffice))
    render = office_preview.render_office_pdf

    with pytest.raises(office_preview.OfficePreviewInvalid, match="unusual way"):
        await render(workbook(a__xml=bytes(2 * MB)), "a.xlsx", tmp_path / "cache")

    slots = iw._WORKER_SLOTS
    waiting = threading.Event()

    class ObservedSlots:
        def acquire(self, blocking: bool = True) -> bool:
            acquired = slots.acquire(blocking=blocking)
            if not acquired:
                waiting.set()
            return acquired

        def release(self) -> None:
            slots.release()

        @property
        def _value(self) -> int:
            return slots._value

    observed = ObservedSlots()
    monkeypatch.setattr(iw, "_WORKER_SLOTS", observed)
    held = [observed.acquire(blocking=False) for _ in range(2)]
    try:
        call = asyncio.create_task(render(OLD_SLIDES, "a.ppt", tmp_path / "cache"))
        assert await asyncio.to_thread(waiting.wait, HANG_GUARD_S)
        assert running("3434.5") == []
    finally:
        for taken in held:
            if taken:
                observed.release()
    async with asyncio.timeout(20):
        while not running("3434.5"):
            await asyncio.sleep(0.02)  # noqa: TID251 -- subprocess readiness has no event source
    call.cancel()
    # The guard is shorter than the 45 s conversion limit: a stop that only lands at that limit fails here.
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(HANG_GUARD_S):
            await call
    assert running("3434.5") == []
    assert iw._WORKER_SLOTS._value == iw.MAX_CONCURRENT_ISOLATED_WORKERS


@needs_proc
@pytest.mark.asyncio
async def test_office_conversion_runs_with_its_own_limits(monkeypatch, tmp_path) -> None:
    soffice = tmp_path / "soffice"
    report = tmp_path / "report"
    soffice.write_text(
        f"#!/bin/sh\n(ulimit -d; ulimit -t; cat /proc/self/oom_score_adj) > {report}\n"
        'while [ "$1" != --outdir ]; do shift; done\nprintf %%PDF-1.7 > "$2/source.pdf"\n'
    )
    soffice.chmod(0o755)
    monkeypatch.setattr(office_preview.shutil, "which", lambda _: str(soffice))
    render = office_preview.render_office_pdf
    assert await render(OLD_SLIDES, "a.ppt", tmp_path / "cache") == b"%PDF-1.7"
    # Converting on every core may use up the processor time long before the 45 seconds are over.
    processor = str(45 * (os.cpu_count() or 1) + 5)
    assert report.read_text().split() == [str(1024 * 1024), processor, "1000"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script,error",
    [
        ("kill -9 $$", "OfficePreviewUnavailable"),
        ("exit 137", "OfficePreviewUnavailable"),
        ("exit 127", "OfficePreviewUnavailable"),
        ("exit 1", "OfficePreviewConversionFailed"),
        ("exit 0", "OfficePreviewConversionFailed"),
        (None, "OfficePreviewUnavailable"),
    ],
)
async def test_a_killed_converter_does_not_blame_the_file(
    monkeypatch, tmp_path, script, error
) -> None:
    soffice = tmp_path / "soffice"
    if script:
        soffice.write_text(f"#!/bin/sh\n{script}\n")
        soffice.chmod(0o755)
    monkeypatch.setattr(office_preview.shutil, "which", lambda _: str(soffice))
    with pytest.raises(office_preview.OfficePreviewError) as raised:
        await office_preview.render_office_pdf(OLD_SLIDES, "a.ppt", tmp_path / "cache")
    assert type(raised.value).__name__ == error


@pytest.fixture
def no_free_reader():
    held = [iw._WORKER_SLOTS.acquire(blocking=False) for _ in range(2)]
    yield
    for taken in held:
        if taken:
            iw._WORKER_SLOTS.release()


@pytest.mark.asyncio
async def test_a_converted_preview_opens_while_all_readers_are_busy(
    monkeypatch, tmp_path, no_free_reader
) -> None:
    monkeypatch.setattr(office_preview.shutil, "which", lambda _: "/none/soffice")
    data = workbook()
    render = office_preview.render_office_pdf
    with pytest.raises(office_preview.OfficePreviewBusy):
        await render(data, "a.xlsx", tmp_path, wait=0.05)
    key = office_preview.hashlib.sha256(b"office-preview-v3\0.xlsx\0" + data).hexdigest()
    (tmp_path / f"{key}.pdf").write_bytes(b"%PDF-1.7 ready")
    assert await render(data, "a.xlsx", tmp_path, wait=0.05) == b"%PDF-1.7 ready"


@pytest.mark.asyncio
async def test_a_file_that_never_got_its_turn_is_not_called_slow(no_free_reader) -> None:
    with pytest.raises(de.DocumentReaderBusyError):
        await de.extract_native_pages_isolated(
            "a.docx", document(), max_bytes=MB, timeout=30, wait=0.1
        )
    texts, _ = await de.extract_chat_documents([record("a.docx", document())], timeout=0.1)
    assert "many files are being read" in texts[0]


@pytest.mark.asyncio
async def test_queueing_counts_as_the_reason_only_when_it_took_most_of_the_time(monkeypatch) -> None:
    class FakeTime:
        now = 0.0

        def monotonic(self) -> float:
            return self.now

    class ObservedSlots:
        def __init__(self, slots) -> None:
            self.slots = slots
            self.waiting = threading.Event()

        def acquire(self, blocking: bool = True) -> bool:
            acquired = self.slots.acquire(blocking=blocking)
            if not acquired:
                self.waiting.set()
            return acquired

        def release(self) -> None:
            self.slots.release()

    clock = FakeTime()
    monkeypatch.setattr(iw, "time", SimpleNamespace(monotonic=clock.monotonic))

    async def queued_call(queued: float) -> type[BaseException]:
        slots = ObservedSlots(iw._WORKER_SLOTS)
        monkeypatch.setattr(iw, "_WORKER_SLOTS", slots)
        held = [slots.acquire(blocking=False) for _ in range(2)]
        call = asyncio.create_task(
            iw.run_in_isolated_process("time:sleep", 30, timeout=30, wait=1.0)
        )
        assert await asyncio.to_thread(slots.waiting.wait, HANG_GUARD_S)
        clock.now = queued
        for taken in held:
            if taken:
                slots.release()
        try:
            await call
        except iw.IsolatedWorkerTimeout as exc:
            return type(exc)
        raise AssertionError("the long-running child should hit the remaining deadline")

    assert await queued_call(0.49) is iw.IsolatedWorkerTimeout
    clock.now = 0.0
    assert await queued_call(0.5) is iw.IsolatedWorkerTimeout
    clock.now = 0.0
    assert await queued_call(0.51) is iw.IsolatedWorkerBusy
    with pytest.raises(iw.IsolatedWorkerTimeout) as slow:
        await iw.run_in_isolated_process("time:sleep", 30, timeout=0.5, wait=0.5)
    assert not isinstance(slow.value, iw.IsolatedWorkerBusy)


@pytest.mark.asyncio
async def test_a_killed_or_unstartable_reader_is_not_called_a_damaged_file(monkeypatch) -> None:
    async def killed(*_args, **_kwargs):
        raise iw.IsolatedWorkerCrashed("exited without a result")

    async def unstartable(*_args, **_kwargs):
        raise OSError("no more processes")

    for failure in (killed, unstartable):
        monkeypatch.setattr(iw, "run_in_isolated_process", failure)
        with pytest.raises(de.DocumentReaderStoppedError):
            await de.extract_text_from_bytes_isolated("a.docx", document())
        with pytest.raises(docx_converter.DocxConversionError, match="may be fine"):
            await docx_converter.docx_to_markdown_isolated(document(), "a.docx")


# ---- a scanned book is never copied into the reading process ------------------------------------


def test_a_pdf_is_read_from_its_path(monkeypatch, tmp_path) -> None:
    import pikepdf

    # The physical name is a content hash; the logical name decides the format.
    path = tmp_path / "3f2a"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        page.obj.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=pikepdf.Name.Helvetica,
                )
            )
        )
        page.obj.Contents = pdf.make_stream(b"BT /F1 12 Tf 50 700 Td (scanned book) Tj ET")
        pdf.save(path)
    from_bytes = de.extract_text_from_bytes("book.pdf", path.read_bytes())
    monkeypatch.setattr(Path, "read_bytes", lambda _: pytest.fail("copied into memory"))
    assert "scanned book" in from_bytes
    assert de.extract_text_from_path(path, filename_hint="book.pdf") == from_bytes
    with pytest.raises(de.DocumentTooLargeError):
        de.extract_text_from_path(path, filename_hint="book.docx", max_bytes=10)
    broken = tmp_path / "broken.pdf"
    broken.write_text("not a PDF")
    with pytest.raises(de.CorruptDocumentError, match="bad header"):
        de.extract_text_from_path(broken)


# ---- a service that was killed -------------------------------------------------------------------


@needs_proc
def test_a_reader_outlives_a_killed_service_only_until_its_processor_limit(tmp_path) -> None:
    environment = {**os.environ, "TMPDIR": str(tmp_path)}
    service = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from deeptutor.runtime import isolated_worker as iw\n"
            "iw.EXTRA_CPU_SECONDS = 0\n"
            "iw.run_in_isolated_process_sync('timeit:timeit', kwargs={'number': 10**12}, timeout=3)",
        ],
        env=environment,
    )
    marker = ""
    before = tempfile.tempdir
    try:
        deadline = time.monotonic() + 30  # noqa: TID251 -- real subprocess lifetime has no injectable clock
        while not (requests := list(tmp_path.glob("*/request.pickle"))):
            assert time.monotonic() < deadline  # noqa: TID251 -- real subprocess lifetime has no injectable clock
            time.sleep(0.02)  # noqa: TID251 -- real subprocess readiness has no event source
        marker = str(requests[0])
        while not (readers := running(marker)):
            assert time.monotonic() < deadline  # noqa: TID251 -- real subprocess lifetime has no injectable clock
            time.sleep(0.02)  # noqa: TID251 -- real subprocess readiness has no event source
        service.kill()
        service.wait()
        assert running(marker) == readers
        directory = requests[0].parent
        os.utime(directory, (0, 0))
        tempfile.tempdir = str(tmp_path)
        assert iw.remove_abandoned_directories() == 0  # the reader still uses it
        while running(marker):
            assert time.monotonic() < deadline  # noqa: TID251 -- real subprocess lifetime has no injectable clock
            time.sleep(0.05)  # noqa: TID251 -- real subprocess readiness has no event source
        removed = 0
        while not removed:
            assert time.monotonic() < deadline  # noqa: TID251 -- real subprocess lifetime has no injectable clock
            time.sleep(0.05)  # noqa: TID251 -- real cleanup polling has no event source
            # The reader may have touched the directory while it ran.
            os.utime(directory, (0, 0))
            # A process that is ending leaves the process list before it lets go of its lock.
            removed = iw.remove_abandoned_directories()
        assert removed == 1
    finally:
        tempfile.tempdir = before
        service.kill()
        service.wait()
        # Without its limit the reader would run on for ever.
        for pid in running(marker) if marker else []:
            os.kill(pid, signal.SIGKILL)
    assert not directory.exists()


def test_only_our_own_unused_directories_are_removed(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def leftover(name: str, *, lock: bool = True, old: bool = True) -> Path:
        path = tmp_path / name
        path.mkdir()
        (path / "request.pickle").write_bytes(b"a student's file")
        if lock:
            (path / iw._LOCK_NAME).touch()
        if old:
            os.utime(path, (0, 0))
        return path

    kept = [
        leftover("deeptutor-worker-unmarked", lock=False),
        leftover("deeptutor-worker-new", old=False),
        leftover("someone-else"),
    ]
    abandoned = leftover("deeptutor-worker-old")
    (tmp_path / "deeptutor-worker-link").symlink_to(kept[2])
    with iw.worker_directory() as (in_use, _held):
        os.utime(in_use, (0, 0))
        assert iw.remove_abandoned_directories() == 1
        assert in_use.exists()
    assert not in_use.exists() and not abandoned.exists()
    assert all((path / "request.pickle").exists() for path in kept)


@pytest.mark.asyncio
async def test_first_startup_cleanup_removes_old_leftover_and_keeps_new_directory(
    monkeypatch, tmp_path
) -> None:
    from fastapi import FastAPI

    from deeptutor.api import main as api_main
    from deeptutor.app.container import ApplicationContainer

    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(api_main, "module_enabled", lambda _name: False)
    monkeypatch.setattr(api_main, "validate_tool_consistency", lambda: None)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def leftover(name: str) -> Path:
        path = tmp_path / name
        path.mkdir()
        (path / iw._LOCK_NAME).touch()
        (path / "request.pickle").write_bytes(b"synthetic document")
        return path

    old = leftover("deeptutor-worker-old-before-start")
    new = leftover("deeptutor-worker-new-before-start")
    os.utime(old, (0, 0))

    app = FastAPI()
    app.state.application_container = ApplicationContainer.build()
    async with api_main.lifespan(app):
        assert not old.exists(), "startup should remove an old leftover immediately"
        assert new.is_dir(), "startup must keep a newly created worker directory"
        assert (new / "request.pickle").read_bytes() == b"synthetic document"


@pytest.mark.asyncio
async def test_a_directory_left_just_before_a_restart_is_removed_later(monkeypatch, tmp_path):
    from fastapi import FastAPI

    from deeptutor.api import main as api_main

    @contextlib.asynccontextmanager
    async def inner(_app):
        yield

    monkeypatch.setattr(api_main, "_application_lifespan", inner)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert iw._ABANDONED_AFTER_SECONDS < iw._SECOND_CLEANUP_SECONDS <= 90
    monkeypatch.setattr(iw, "_SECOND_CLEANUP_SECONDS", 0.1)
    left = tmp_path / "deeptutor-worker-left"
    left.mkdir()
    (left / iw._LOCK_NAME).touch()
    async with api_main.lifespan(FastAPI()):
        assert left.exists()
        os.utime(left, (0, 0))  # The minute that makes it old enough has passed.
        async with asyncio.timeout(10):
            await eventually(lambda: not left.exists())
    # Stopping the service does not wait for the second cleanup.
    monkeypatch.setattr(iw, "_SECOND_CLEANUP_SECONDS", 60)
    async with api_main.lifespan(FastAPI()):
        await asyncio.sleep(0)
    names = {getattr(task.get_coro(), "__name__", "") for task in asyncio.all_tasks()}
    assert "remove_abandoned_directories_later" not in names
